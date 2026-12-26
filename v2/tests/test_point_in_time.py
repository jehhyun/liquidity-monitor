"""Eligibility, revisions, Treasury coverage, roll-linked windows, cohort and paired statistics."""
import copy, http.server, json, math, threading
import numpy as np
import pytest
from v2.lm2 import cal, experiment as X, export, flows, pilot, publish, reader, snapshot
from v2.lm2.pillars import Engine
from v2.lm2.util import append_jsonl, config, parse_utc, read_jsonl

CUT = "2026-12-24T14:20:00Z"


def snap(store, aux, cut=CUT, session="pre_us_open", **k):
    return snapshot.build(store, cut, session, aux, computed_at=k.pop("at", cut), **k)


# ---- eligibility ----------------------------------------------------------
@pytest.fixture
def feed(tmp_path, make_store, aux):
    f = tmp_path / "feed"; publish.feed_marker(f); s = snapshot.redact(snap(make_store(), aux)); publish.write_snapshot(f, s)
    return f, s


def test_receipt_visible_after_0930_is_excluded_everywhere(feed):
    f, s = feed; i = s["snapshot_id"]
    publish.receipt(f, s, "2026-12-24T14:29:59Z", {}); publish.availability(f, [i], "2026-12-24T14:30:05Z", "test")  # 09:29:59 and 09:30:05 ET
    assert reader.read_as_of(f, "2026-12-24T14:30:00Z")["usability"] == "none" and reader.read_as_of(f, "2026-12-24T14:30:05Z")["snapshot"]["snapshot_id"] == i
    assert export.rows(f, as_of="2026-12-24T14:30:00Z") == [] and len(export.rows(f, as_of="2026-12-24T14:30:05Z")) == 1
    append_jsonl(f / "ledgers/forecasts.jsonl", [{"forecast_id": "F", "snapshot_id": i, "instrument": "ES", "first_anchor_session": "2026-12-24", "matures_session": "2027-01-04", "prediction": -4.0, "null_reason": None, "model": "M0_mean"}], "forecast_id")
    pilot.grade(f, f, "2027-01-05T00:00:00Z"); o = read_jsonl(f / "ledgers/outcomes.jsonl")[0]; assert (o["status"], o["reason"]) == ("missed_run", "available_at_or_after_0930_et")


def test_receipt_without_availability_is_not_replayable(feed):
    f, s = feed; publish.receipt(f, s, "2026-12-24T14:24:00Z", {})
    r = reader.read_as_of(f, "2026-12-28T14:00:00Z"); assert r["usability"] == "none" and r["reason"] == "availability_not_confirmed" and export.rows(f) == []


def test_consumer_log_overrides_publisher(feed, tmp_path):
    f, s = feed; log = tmp_path / "seen.jsonl"; publish.receipt(f, s, "2026-12-24T14:24:00Z", {}); publish.availability(f, [s["snapshot_id"]], "2026-12-24T14:24:05Z", "test")
    assert len(reader.observe(f, log, parse_utc("2026-12-24T14:31:00Z"))) == 1 and reader.observe(f, log, parse_utc("2026-12-24T15:00:00Z")) == []  # first sighting is kept
    assert reader.read_as_of(f, "2026-12-24T14:30:00Z")["snapshot"] and reader.read_as_of(f, "2026-12-24T14:30:00Z", log)["snapshot"] is None
    r = reader.read_as_of(f, "2026-12-24T14:31:00Z", log); assert r["availability_basis"] == "consumer_first_seen" and export.rows(f, log)[0]["availability_basis"] == "consumer_first_seen"


def test_feed_errors_are_errors(feed, tmp_path):
    f, s = feed
    assert reader.read_as_of(f, CUT)["reason"] == "no_snapshot_published_yet"  # valid new feed, no ledgers
    with pytest.raises(reader.FeedError):
        reader.read_as_of(tmp_path / "nothing", CUT)
    (f / "ledgers").mkdir(exist_ok=True); (f / "ledgers/receipts.jsonl").write_text('{"snapshot_id": "x"\n')
    with pytest.raises(reader.FeedError):
        reader.read_as_of(f, CUT)
    (f / "ledgers/receipts.jsonl").write_text('{"snapshot_id": "x"}\n')
    with pytest.raises(reader.FeedError):
        reader.read_as_of(f, CUT)


def test_http_404_is_no_data_but_500_is_an_error():
    class H(http.server.BaseHTTPRequestHandler):
        code = 404
        def do_GET(self):
            ok = self.path.endswith("feed.json"); self.send_response(200 if ok else H.code); self.end_headers()
            if ok: self.wfile.write(b'{"format":"lm2-feed","interface_version":"2.0.0"}')
        def log_message(self, *a): pass
    s = http.server.HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=s.serve_forever, daemon=True).start(); u = f"http://127.0.0.1:{s.server_port}"
    assert reader.read_as_of(u, CUT)["usability"] == "none"
    H.code = 500
    with pytest.raises(reader.FeedError):
        reader.read_as_of(u, CUT)
    s.shutdown(); s.server_close()
    with pytest.raises(reader.FeedError):
        reader.read_as_of(u, CUT)


# ---- revisions, issued against recalculated -------------------------------
def test_two_vintage_bases_differ_only_where_they_should(make_store):
    st = make_store(end="2026-12-28", received="2026-12-29T14:00:00Z"); C = "2026-12-29T15:00:00Z"; old = Engine(st, C).history(30)[0]
    st.add("HY_OAS", [("2026-12-11", 9.0)], "2026-12-29T14:30:00Z")
    known, cur = Engine(st, C), Engine(st, C, basis="current_vintage")
    assert known.history(30)[0] == old and cur.history(30)[0] != old and known.run()["regime"]["basis"] == "as_known"
    assert known.scores_at(parse_utc(C))["credit"]["score"] == cur.scores_at(parse_utc(C))["credit"]["score"]  # today both use the correction


def test_old_period_arriving_late_does_not_block_newer_ones(tmp_path, make_store):
    st = make_store(end="2026-12-28", received="2026-12-29T14:00:00Z"); C = parse_utc("2026-12-29T15:00:00Z"); before = Engine(st, C).series["vix_level"].latest(C)
    p = st.root / "VIX.jsonl"; rows = [x for x in p.read_text().splitlines() if '"period":"2026-08-06"' not in x]; p.write_text("\n".join(rows) + "\n"); st._cache.clear()
    gap = Engine(st, C); past = parse_utc("2026-12-22T14:20:00Z"); was = gap.scores_at(past)["volatility"]["score"]
    st.add("VIX", [("2026-08-06", 17.0)], "2026-12-29T14:30:00Z"); e = Engine(st, C)
    assert e.series["vix_level"].latest(C) == before and e.scores_at(past)["volatility"]["score"] == was


def test_issued_momentum_uses_only_issued_snapshots(tmp_path, make_store, aux):
    st = make_store(end="2026-12-23")
    d = tmp_path / "snapshots"; d.mkdir(); s = snap(st, aux)
    assert all(m["issued"]["value"] is None and m["issued"]["reason"] == "no_issued_snapshots" and m["recalculated"]["value"] is not None for m in s["pillars"]["credit"]["momentum"].values())
    prev = copy.deepcopy(s); prev.update(information_cutoff="2026-12-23T14:20:00Z", computed_at="2026-12-23T14:20:09Z", snapshot_id="prev"); prev["pillars"]["credit"]["condition"] = 40.0; (d / "prev.json").write_text(json.dumps(prev))
    n = snap(st, aux, issued_from=d); m = n["pillars"]["credit"]["momentum"]
    assert m["d1"]["issued"]["value"] == round(n["pillars"]["credit"]["condition"] - 40.0, 4) and m["d5"]["issued"]["reason"] == "no_comparable_snapshot_issued_that_session" and m["d1"]["recalculated"]["value"] == s["pillars"]["credit"]["momentum"]["d1"]["recalculated"]["value"]
    for k, v in (("config_hash", "other"), ("calculation_version", "other"), ("session", "manual"), ("computed_at", "2026-12-25T00:00:00Z")):
        (d / "prev.json").write_text(json.dumps(dict(prev, **{k: v}))); assert snap(st, aux, issued_from=d)["pillars"]["credit"]["momentum"]["d1"]["issued"]["value"] is None


# ---- Treasury -------------------------------------------------------------
def test_evidence_can_only_lower_completeness(make_store, aux):
    st = make_store(); full = snap(st, aux)["flows"]["windows"]["next_5"]; assert full["coverage"]["status"] == "complete" and full["announced_net_settlement_b"] == -69.817
    def w(f):
        a = copy.deepcopy(aux); f(a); s = snap(st, a); snapshot.validate(snapshot.redact(s)); return s["flows"]["windows"]["next_5"], s["data_quality"]
    for f, st_, val in ((lambda a: a.pop("mspd"), "unknown", True), (lambda a: a["mspd"].update(rows=[]), "unknown", True), (lambda a: a["mspd"].update(record_date="2026-10-31"), "unknown", True), (lambda a: a["mspd"].update(received_at="2026-12-20T00:00:00Z"), "unknown", True),
                        (lambda a: a["treasury"].update(received_at="2026-12-20T00:00:00Z"), "unknown", True), (lambda a: a["treasury"].update(records=[]), "unavailable", False), (lambda a: a.pop("treasury"), "unavailable", False)):
        x, q = w(f); assert x["complete"] is False and x["coverage"]["status"] == st_ and (x["announced_net_settlement_b"] is not None) == val and q["level"] == "degraded" and q["sections"]["pillars"] == "ok"


def test_settlement_day_is_separate_from_next_windows(make_store, aux):
    s = snap(make_store(), aux)["flows"]; c = s["current_session"]
    assert c["date"] == "2026-12-24" and c["phase"] == "before_open" and c["settlement_state"] == "not_verified" and c["offering_amounts_b"] == 321.0 and c["private_maturities_b"] == 311.806
    assert s["windows"]["next_1"]["first_date"] == "2026-12-28" and not set(c["event_ids"]) & set(s["windows"]["next_20"]["event_ids"])
    e = flows.evidence(aux, CUT); ev = flows.from_treasury(aux["treasury"]["records"], CUT); assert flows.current_session(ev, "2026-12-26", "2026-12-26T10:00:00Z", e)["null_reason"] == "not_a_session"


def test_net_is_labelled_as_par_and_lists_what_it_leaves_out(make_store, aux):
    w = snap(make_store(), aux)["flows"]["windows"]["next_5"]; assert w["private_maturities_b"] - w["offering_amounts_b"] == pytest.approx(w["announced_net_settlement_b"], abs=1e-3)
    assert "at par" in w["definition"] and any("reserves" in x for x in w["excludes"]) and any("tax" in x for x in w["excludes"]) and not any("liquidity" in k for k in w)


# ---- roll-linked windows --------------------------------------------------
def _path(days, k, base=7000.0):
    return {(k, d): base * math.exp(0.001 * i) for i, d in enumerate(days)}


def test_drawdown_window_cases():
    s = "2027-04-15"; D = [cal.shift(s, -i) for i in range(41, 0, -1)]; roll = "2027-03-15"; A = {}
    for i, d in enumerate(D):  # rises 0.1% a session; the new contract trades 1% higher
        lvl = math.exp(0.001 * i)
        if d <= roll: A[("ESH27", d)] = 7000 * lvl
        if d >= roll: A[("ESM27", d)] = 7070 * lvl
    f = pilot.baseline_features("ES", s, A, 17); assert f[X.DRAWDOWN] == 0.0 and f["log_rv20"] == pytest.approx(math.log(0.001 * 5 ** .5), abs=1e-6)  # carry gap is not a move
    B = dict(A); B[("ESM27", D[-1])] *= 0.95; assert pilot.baseline_features("ES", s, B, 17)[X.DRAWDOWN] == pytest.approx(-0.05, abs=1e-3)
    C = dict(A); [C.pop((k, D[-3]), None) for k in ("ESH27", "ESM27")]; g = pilot.baseline_features("ES", s, C, 17); assert g[X.DRAWDOWN] == 0.0 and g["window_reasons"][X.DRAWDOWN]["missing_sessions"] == 1 and g["log_rv5"] is None and "missing_1_of_5" in g["window_reasons"]["log_rv5"]["reason"]
    E = dict(A); E.pop(("ESH27", roll)); assert pilot.baseline_features("ES", s, E, 17)["window_reasons"][X.DRAWDOWN]["reason"]  # no matched contract over the roll
    one = pilot.baseline_features("ES", s, {("ESM27", D[-1]): 7000.0}, 17); assert one[X.DRAWDOWN] is None and one["window_reasons"][X.DRAWDOWN]["reason"] == "no_anchor_at_window_start"
    for d in D[5:11]: C.pop(("ESH27", d), None)
    assert pilot.baseline_features("ES", s, C, 17)[X.DRAWDOWN] is None


def test_roll_fallback_never_mixes_contracts():
    from v2.lm2 import futures
    D = ["2027-03-11"] + [cal.shift("2027-03-11", i) for i in range(1, 6)]; A = {("ESH27", d): 7000.0 for d in D[:2]}; A.update({("ESM27", d): 7070.0 for d in D[1:]})  # no ESH27 price on roll day, Monday the 15th
    v, why, used = futures.realized_vol("ES", D[0], A, detail=True); assert v == 0.0 and used == ["ESH27"] + ["ESM27"] * 4
    A.pop(("ESM27", D[1])); v, why = futures.realized_vol("ES", D[0], A); assert v is None and why == "missing_anchor:ESH27:2027-03-15"


def test_complete_252_session_history_uses_only_the_named_window():
    s = "2027-09-15"; A = {}
    for i in range(253, 0, -1):
        d = cal.shift(s, -i); k = cal.active_contract("ES", config("futures.json")["roots"]["ES"], d)["contract"]; p = 9000.0 if i == 200 else 7000.0
        A[(k, d)] = p; prev = cal.active_contract("ES", config("futures.json")["roots"]["ES"], cal.shift(d, -1))["contract"]; A[(prev, d)] = p
    f = pilot.baseline_features("ES", s, A, 17); assert f[X.DRAWDOWN] == 0.0 and X.DRAWDOWN == "drawdown_40s_v1"  # the high 200 sessions ago is outside the 40-session window


# ---- statistics and cohort ------------------------------------------------
def test_absolute_and_relative_changes_are_separate():
    g = np.random.default_rng(0); y = g.normal(size=200); a = y + g.normal(size=200) * 1.1; b = y + g.normal(size=200)
    r = X.paired(y, a, b); assert r["absolute_loss_difference"] == pytest.approx(r["loss_a"] - r["loss_b"]) and r["relative_loss_change_pct"] == pytest.approx(100 * (r["loss_a"] / r["loss_b"] - 1))
    lo, hi = r["absolute_ci95"]; assert [100 * lo / r["loss_b"], 100 * hi / r["loss_b"]] != pytest.approx(r["relative_ci95_pct"], rel=1e-3)
    assert X.paired(y[:12], a[:12], b[:12])["relative_ci95_pct"] is None and X.compare([])["n"] == 0


def test_cohort_counts_each_expected_session_once(tmp_path):
    d0 = "2027-01-04"; days = [cal.shift(d0, i) if i else d0 for i in range(5)]; L = tmp_path / "ledgers"
    def add(i, d, at, sfx="", fc=True):
        c = pilot.local_to_utc(d, "09:20", "America/New_York").strftime("%Y-%m-%dT%H:%M:%SZ"); k = f"S{i}{sfx}"
        append_jsonl(L / "receipts.jsonl", [{"snapshot_id": k, "session": "pre_us_open", "information_cutoff": c, "path": "x"}], "snapshot_id")
        if at: publish.availability(tmp_path, [k], d + at, "t")
        if fc: append_jsonl(L / "forecasts.jsonl", [{"forecast_id": f"{k}-{r}-{m}", "experiment": pilot.EXPERIMENT, "snapshot_id": k, "instrument": r, "model": m, "first_anchor_session": d, "prediction": None, "eligible_training_rows": 0, "training_rows_needed": 126} for r in ("ES", "NQ") for m in X.MODELS], "forecast_id")
    add(9, "2026-12-31", "T14:35:00Z")  # late, before the cohort: does not start it
    add(0, days[0], "T14:24:00Z"); add(0, days[0], "T14:25:00Z", "dup"); add(1, days[1], "T14:31:00Z"); add(2, days[2], None)  # days[3] missed
    add(4, days[4], "T14:22:00Z")
    c = pilot.cohort(tmp_path, days[4] + "T20:00:00Z"); assert c["start"] == d0 and len(c["sessions"]) == 60 and [s["status"] for s in c["sessions"][:6]] == ["on_time", "late", "availability_unconfirmed", "missed", "on_time", "upcoming"]
    r = pilot.report(tmp_path, at=days[4] + "T20:00:00Z"); assert "Sessions so far: 5 of 60" in r and "| Available on time | 2 |" in r and "not a prediction" in r and "no matched M2 and M3 forecasts yet" in r


def test_matched_evaluation_starts_when_both_models_forecast(tmp_path):
    L = tmp_path / "ledgers"; g = np.random.default_rng(3); F, O = [], []
    for i in range(40):
        d = cal.shift("2027-07-06", i) if i else "2027-07-06"; y = float(g.normal())
        for m in ("M2_baseline", "M3_average"):
            k = f"{d}{m}"; p = None if i < 5 and m == "M3_average" else y + float(g.normal()) * .3; F.append({"forecast_id": k, "experiment": pilot.EXPERIMENT, "instrument": "ES", "model": m, "first_anchor_session": d, "prediction": p}); O.append({"forecast_id": k, "status": "graded" if p is not None else "no_prediction", "outcome": y})
    append_jsonl(L / "forecasts.jsonl", F, "forecast_id"); append_jsonl(L / "outcomes.jsonl", O, "forecast_id"); e = pilot.evaluation(tmp_path)
    assert e["ES"]["primary"]["n"] == 35 and e["ES"]["primary"]["relative_ci95_pct"] and e["NQ"]["primary"]["n"] == 0


def test_forecast_uses_only_rows_and_anchors_received_by_the_cutoff(tmp_path):
    append_jsonl(tmp_path / "features.jsonl", [{"key": f"{r}{d}", "experiment": pilot.EXPERIMENT, "root": "ES", "date": d, "recorded_at": r} for d, r in (("2026-12-10", "2026-12-10T14:21:00Z"), ("2026-12-11", "2026-12-11T14:31:00Z"), ("2026-12-14", "2026-12-24T14:25:00Z"))], "key")
    append_jsonl(tmp_path / "anchors.jsonl", [{"key": f"{k}{d}", "contract": k, "date": d, "price": 7000.0 + i, "origin": "live", "received_at": "2026-12-24T14:20:01Z" if d == "2026-12-17" else "2026-12-18T21:00:00Z"} for i, d in enumerate(cal.shift("2026-12-10", j) if j else "2026-12-10" for j in range(6)) for k in ("ESZ26", "ESH27")], "key")
    t = pilot.training_table(tmp_path, "ES", "2026-12-24", CUT); assert [r["date"] for r in t] == ["2026-12-10"] and t[0]["y"] is None  # one anchor arrived a second too late
    assert pilot.training_table(tmp_path, "ES", "2026-12-24", "2026-12-24T14:20:01Z")[0]["y"] is not None


def test_frozen_r1_ignores_live_spec_changes_and_keeps_its_result():
    import hashlib, inspect
    from pathlib import Path
    from v2.lm2 import frozen_r1, study
    assert "config(\"experiment.json\")" not in inspect.getsource(study) and frozen_r1.FROZEN_SPEC["spec_version"] == "1.0.0" and frozen_r1.BASE[-1] == "drawdown"
    f = Path(__file__).parents[1] / "samples/study_R1_result.json"; assert hashlib.sha256(f.read_bytes()).hexdigest() == "b02012dcc835df984218ff495b73ef08a46f11a96bc3e9e4323a76ed5d7ee8db"
