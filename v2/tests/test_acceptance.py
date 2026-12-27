"""Acceptance tests from the v2 specification, section 9."""
import copy, json, math, subprocess, sys
from datetime import timedelta
from pathlib import Path
import numpy as np
import pytest
from v2.lm2 import cal, cli, events, experiment as X, export, flows, frozen_r1, futures, pilot, publish, reader, snapshot, sources
from v2.lm2.pillars import Engine, midrank_pct, raw_regime, regime_path
from v2.lm2.store import Store
from v2.lm2.util import config, iso, local_to_utc, parse_utc, read_jsonl

CUT = "2026-12-24T14:20:00Z"  # 09:20 ET
ROOT = Path(__file__).resolve().parents[2]


# ---- 1. release and receipt cutoffs --------------------------------------
def test_release_due_0830_received_0832_absent_at_0831(tmp_path):
    s = Store(tmp_path)
    s.add("NFCICREDIT", [("2026-12-18", 0.01)], "2026-12-23T13:32:00Z", "live", release_actual={"2026-12-18": "2026-12-23T13:30:00Z"})
    assert s.as_of("NFCICREDIT", "2026-12-23T13:31:00Z") == []
    assert s.as_of("NFCICREDIT", "2026-12-23T13:32:00Z")[-1]["value"] == 0.01


def test_later_revision_does_not_change_replay(tmp_path):
    s = Store(tmp_path); s.add("SOFR", [("2026-12-22", 4.17)], "2026-12-23T13:05:00Z")
    before = s.as_of("SOFR", "2026-12-23T14:20:00Z")
    s.add("SOFR", [("2026-12-22", 4.21)], "2026-12-24T13:05:00Z")
    assert s.as_of("SOFR", "2026-12-23T14:20:00Z") == before
    new = s.as_of("SOFR", "2026-12-24T14:20:00Z")[-1]
    assert (new["value"], new["vintage"], new["supersedes"]) == (4.21, 2, before[-1]["obs_id"])
    assert len(read_jsonl(tmp_path / "SOFR.jsonl")) == 2  # the first print is kept


def test_backfill_is_not_visible_before_it_was_collected(make_store):
    assert make_store().as_of("SOFR", "2026-12-01T14:20:00Z") == []


def test_snapshot_replay_identical_after_future_data(make_store, aux):
    st = make_store(); a = snapshot.build(st, CUT, "pre_us_open", aux, "r1", computed_at=CUT)
    st.add("VIX", [("2026-12-24", 99.0)], "2026-12-28T13:00:00Z"); st.add("SOFR", [("2026-12-22", 9.9)], "2026-12-28T13:00:00Z")
    b = snapshot.build(st, CUT, "pre_us_open", aux, "r2", computed_at="2026-12-29T00:00:00Z")
    assert a["numeric_hash"] == b["numeric_hash"] and a["snapshot_id"] == b["snapshot_id"]


# ---- 2. late publication --------------------------------------------------
def _fc(feed, sid="S1", d="2026-12-16"):
    publish.append_jsonl(feed / "ledgers/forecasts.jsonl", [{"forecast_id": f"F-{sid}", "snapshot_id": sid, "instrument": "ES", "first_anchor_session": d, "matures_session": cal.shift(d, 5), "prediction": -4.0, "null_reason": None, "model": "M0_mean"}], "forecast_id")


def _rc(feed, sid, at, cut="2026-12-16T14:20:00Z", path="x"):
    publish.append_jsonl(feed / "ledgers/receipts.jsonl", [{"snapshot_id": sid, "session": "pre_us_open", "information_cutoff": cut, "data_confirmed_at": at, "path": path}], "snapshot_id")
    publish.availability(feed, [sid], at, "test")


def _anchors(priv, start="2026-12-16", n=6, k="ESH27", drop=()):
    pilot.append_jsonl(priv / "anchors.jsonl", [{"key": f"{k}:{cal.shift(start, i) if i else start}", "contract": k, "date": cal.shift(start, i) if i else start, "price": 7000 + 10 * i, "origin": "live", "received_at": "2026-12-28T00:00:00Z"} for i in range(n) if i not in drop], "key")


@pytest.mark.parametrize("at,status", [("2026-12-16T14:31:00Z", "missed_run"), ("2026-12-16T14:30:00Z", "missed_run"), ("2026-12-16T14:24:00Z", "graded"), (None, "missed_run")])
def test_0920_snapshot_published_0931_is_a_missed_run(tmp_path, at, status):
    _fc(tmp_path); _anchors(tmp_path)
    if at:
        _rc(tmp_path, "S1", at)
    assert pilot.grade(tmp_path, tmp_path, "2026-12-30T00:00:00Z") == 1
    assert read_jsonl(tmp_path / "ledgers/outcomes.jsonl")[0]["status"] == status
    assert pilot.grade(tmp_path, tmp_path, "2026-12-31T00:00:00Z") == 0  # never graded twice


# ---- 3. target window, calendar, daylight saving, roll --------------------
def test_missing_anchors_do_not_extend_window():
    days = ["2026-12-16"] + [cal.shift("2026-12-16", i) for i in range(1, 9)]
    A = {("ESH27", d): 7000.0 + i for i, d in enumerate(days)}
    assert futures.realized_vol("ES", "2026-12-16", A)[1] is None
    for x in (days[2], days[3]):
        A.pop(("ESH27", x))
    v, why = futures.realized_vol("ES", "2026-12-16", A)
    assert v is None and why.startswith("missing_anchor")


def test_holiday_and_early_close():
    assert cal.shift("2026-12-24", 1) == "2026-12-28" and not cal.is_session("2026-12-25")
    assert cal.is_early_close("2026-12-24") and not cal.is_early_close("2026-12-23")
    slot = next(s for s in config("schedule.json")["slots"] if s["id"] == "post_us_close")
    assert iso(cal.slot_cutoff(slot, "2026-12-24")) == "2026-12-24T18:30:00Z" and iso(cal.slot_cutoff(slot, "2026-12-23")) == "2026-12-23T21:30:00Z"
    assert cal.slot_cutoff(slot, "2026-12-25") is None


def test_daylight_saving():
    slot = next(s for s in config("schedule.json")["slots"] if s["id"] == "pre_us_open")
    assert iso(cal.slot_cutoff(slot, "2027-03-12")) == "2027-03-12T14:20:00Z" and iso(cal.slot_cutoff(slot, "2027-03-15")) == "2027-03-15T13:20:00Z"
    asia = next(s for s in config("schedule.json")["slots"] if s["id"] == "asia_open")
    assert iso(cal.slot_cutoff(asia, "2027-03-15")) == "2027-03-14T23:45:00Z"


def test_roll_uses_matched_contracts():
    spec = config("futures.json")["roots"]["ES"]
    assert cal.active_contract("ES", spec, "2026-12-11")["contract"] == "ESZ26" and cal.active_contract("ES", spec, "2026-12-14")["contract"] == "ESH27"
    days = ["2026-12-10"] + [cal.shift("2026-12-10", i) for i in range(1, 6)]
    A = {("ESZ26", d): 7000.0 for d in days[:3]}; A.update({("ESH27", d): 7070.0 for d in days[2:]})  # 1% carry gap between contracts
    v, why = futures.realized_vol("ES", "2026-12-10", A)
    assert why is None and v == 0.0  # the gap is not counted
    A.pop(("ESZ26", days[2]))
    assert futures.realized_vol("ES", "2026-12-10", A)[0] is None  # unscorable rather than stitched


def test_anchor_tolerance():
    b = [("2026-12-23T14:25:00Z", 1.0), ("2026-12-23T14:35:00Z", 2.0)]
    assert futures.pick_anchor(b, "2026-12-23")["price"] == 2.0
    assert futures.pick_anchor([("2026-12-23T14:45:00Z", 2.0)], "2026-12-23") is None


# ---- 4. missing data ------------------------------------------------------
def test_stale_required_input_suppresses_score(make_store, aux):
    st = make_store(stop={"HY_OAS": "2026-12-10"}); s = snapshot.build(st, CUT, "pre_us_open", aux, computed_at=CUT)
    c = s["pillars"]["credit"]
    assert c["condition"] is None and "hy_oas_level" in c["null_reason"] and s["composites"]["four_pillar_average"] is None
    assert s["pillars"]["liquidity"]["condition"] is not None and s["data_quality"]["level"] == "degraded" and s["regime"]["raw_state"] == "UNCLASSIFIED"
    snapshot.validate(snapshot.redact(s))


def test_optional_input_redistributes_and_reports(make_store, aux):
    s = snapshot.build(make_store(skip=("MOVE",)), CUT, "pre_us_open", aux, computed_at=CUT); v = s["pillars"]["volatility"]
    assert v["condition"] is not None and v["data_quality"]["weights_redistributed"] and v["data_quality"]["coverage"] == 0.55
    assert abs(sum(c["weight_effective"] or 0 for c in v["components"]) - 1) < 1e-5


def test_weekly_series_is_current_all_week(make_store):
    st = make_store()
    assert st.freshness("NFCICREDIT", "2026-12-24T14:20:00Z")["status"] == "current"
    assert st.freshness("WALCL", "2026-12-26T12:00:00Z")["status"] == "current"  # release officially moved to 28 December


def test_outage_never_becomes_a_value(tmp_path):
    class Down:
        name = "down"
        def get(self, k, u): raise sources.Unavailable(k)
    st = Store(tmp_path); rep, aux = sources.collect(st, Down())
    assert all(r["status"] == "unavailable" for r in rep.values()) and set(aux) == {"futures_quotes"} and aux["futures_quotes"]["quotes"] == {} and len(aux["futures_quotes"]["errors"]) == 5 and not list(tmp_path.glob("*.jsonl"))
    s = snapshot.build(st, CUT, "manual", {}, computed_at=CUT)
    assert all(p["condition"] is None and p["null_reason"] for p in s["pillars"].values()) and s["data_quality"]["level"] == "unusable" and all(w["coverage"]["status"] == "unavailable" and w["announced_net_settlement_b"] is None for w in s["flows"]["windows"].values())
    snapshot.validate(snapshot.redact(s))


def test_missing_consensus_is_null_not_zero():
    act = {"value": 0.3, "released_at": "2027-01-13T13:30:00Z"}
    r = events.surprise(act, None); assert r["value"] is None and r["reason"]
    assert events.surprise(act, {"value": 0.3, "observed_at": "2027-01-13T13:30:00Z"})["value"] is None  # not strictly before the release
    ok = events.surprise(act, {"value": 0.2, "observed_at": "2027-01-12T20:00:00Z"})
    assert ok["value"] == 0.1 and ok["standardized"] is None and "needs_8" in ok["reason"]


def test_settlement_inside_tga_projection_counts_once():
    e = [{"event_id": "A", "route": "treasury_debt_settlement", "kind": "issuance_settlement", "settlement_date": "2026-12-28", "amount_b": 50.0, "signed_par_b": -50.0, "description": "x"}]
    tga = {"change_b": 50.0, "contains": ["A"]}
    r = flows.aggregate(e, tga, "2026-12-24", 5)
    assert r["announced_net_settlement_b"] == -50.0 and r["contained_in_tga_projection"] == ["A"] and r["offering_amounts_b"] == 50.0
    assert flows.aggregate(e, None, "2026-12-24", 5)["announced_net_settlement_b"] == -50.0


def test_repeated_maturity_amount_counts_once(aux):
    ev = flows.from_treasury(aux["treasury"]["records"], "2026-12-24T13:00:00Z"); m = [x for x in ev if x["kind"] == "maturity" and x["settlement_date"] == "2026-12-31"]
    assert sorted(round(x["amount_b"], 1) for x in m) == [147.8, 270.4]


# ---- 5. publication safety ------------------------------------------------
@pytest.fixture
def pub(make_store, aux):
    st = make_store()
    return lambda cut=CUT, **k: snapshot.redact(snapshot.build(st, cut, "pre_us_open", aux, computed_at=k.get("at", cut)))


def test_retry_out_of_order_and_failed_write(tmp_path, pub, monkeypatch):
    new = pub(); old = pub("2026-12-24T13:25:00Z"); feed = tmp_path / "feed"
    rel, a = publish.write_snapshot(feed, new, snapshot.validate); assert a and publish.update_latest(feed, new, rel)
    assert publish.write_snapshot(feed, pub(at="2026-12-24T14:21:00Z"))[1] is False and len(list(feed.glob("history/*/*/*/*.json"))) == 1
    r2, _ = publish.write_snapshot(feed, old); assert publish.update_latest(feed, old, r2) is False
    before = (feed / "latest.json").read_text(); assert json.loads(before)["snapshot_id"] == new["snapshot_id"]
    bad = copy.deepcopy(new); bad["public_numeric_hash"] = "x"
    with pytest.raises(ValueError):
        publish.write_snapshot(feed, bad)
    later = pub("2026-12-24T15:00:00Z")
    monkeypatch.setattr("v2.lm2.util.os.replace", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        publish.write_snapshot(feed, later)
    assert (feed / "latest.json").read_text() == before and not list(feed.rglob(".tmp-*"))


def test_publish_to_a_git_remote(tmp_path, pub):
    """Uses a local bare repository in place of GitHub."""
    g = lambda d, *x: subprocess.run(["git", "-C", str(d), "-c", "user.name=t", "-c", "user.email=t@t", *x], check=True, capture_output=True, text=True).stdout.strip()
    rem, wk, other = tmp_path / "r.git", tmp_path / "w", tmp_path / "o"; subprocess.run(["git", "init", "-q", "--bare", "-b", "v2-data", str(rem)], check=True)
    for d in (wk, other):
        subprocess.run(["git", "clone", "-q", str(rem), str(d)], check=True, capture_output=True); g(d, "config", "user.name", "t"); g(d, "config", "user.email", "t@t"); g(d, "checkout", "-q", "-B", "v2-data")
    feed = wk / "feed"; s = pub(); rel, _ = publish.write_snapshot(feed, s); publish.update_latest(feed, s, rel)
    run = lambda: cli.main(["--feed", str(feed), "--private", str(tmp_path / "p"), "publish", "--retry-wait", "0"])
    run(); r = read_jsonl(feed / "ledgers/receipts.jsonl"); assert len(r) == 1 and r[0]["snapshot_id"] == s["snapshot_id"] and parse_utc(r[0]["data_confirmed_at"]) > parse_utc(s["information_cutoff"])
    run(); assert len(read_jsonl(feed / "ledgers/receipts.jsonl")) == 1
    g(other, "pull", "-q", "origin", "v2-data"); (other / "x.txt").write_text("1"); g(other, "add", "x.txt"); g(other, "commit", "-qm", "x"); g(other, "push", "-q", "origin", "HEAD:v2-data")
    s2 = pub("2026-12-24T15:00:00Z"); rel, _ = publish.write_snapshot(feed, s2); publish.update_latest(feed, s2, rel); run()  # the remote moved first
    assert len(read_jsonl(feed / "ledgers/receipts.jsonl")) == 2 and (wk / "x.txt").exists()
    g(wk, "remote", "set-url", "origin", str(tmp_path / "gone")); s3 = pub("2026-12-24T16:00:00Z"); publish.write_snapshot(feed, s3); before = len(read_jsonl(feed / "ledgers/availability.jsonl"))
    with pytest.raises(SystemExit):
        run()
    assert len(read_jsonl(feed / "ledgers/availability.jsonl")) == before and read_jsonl(feed / "ledgers/run_health.jsonl")[-1]["status"] == "publish_failed"


@pytest.mark.parametrize("mut", [lambda s: s["pillars"]["credit"].update(condition=140), lambda s: s["pillars"]["credit"].update(condition=float("nan")), lambda s: s["pillars"]["credit"].update(condition=1.0), lambda s: s.pop("regime"), lambda s: s.update(surprise_field=1)])
def test_invalid_values_rejected_before_write(tmp_path, pub, mut):
    s = pub(); mut(s)
    with pytest.raises(Exception):
        publish.write_snapshot(tmp_path, s, snapshot.validate)
    assert not list(tmp_path.rglob("*.json")) or not (tmp_path / "history").exists()


def test_restricted_values_never_reach_public_files(make_store, aux, tmp_path):
    st = make_store(); s = snapshot.build(st, CUT, "pre_us_open", aux, computed_at=CUT); p = snapshot.redact(s)
    assert all(o["value"] is None for o in p["observations"] if o["redistribution"] == "restricted") and all(q["price"] is None for q in p["futures"])
    for c in [c for v in p["pillars"].values() for c in v["components"] if c["withheld"]]:
        assert c["raw_value"] is c["trailing_mean"] is c["trailing_sd"] is None and c["contribution_points"] is not None
    for sid in ("VIX", "MOVE", "HY_OAS", "IG_OAS"):
        assert all(r["value"] is None and r["withheld"] for r in read_jsonl(st.public_root / f"{sid}.jsonl"))


def test_reader_eligibility_and_staleness(tmp_path, pub):
    s = pub(); rel, _ = publish.write_snapshot(tmp_path, s); publish.feed_marker(tmp_path); publish.receipt(tmp_path, s, "2026-12-24T14:23:50Z", {}); publish.availability(tmp_path, [s["snapshot_id"]], "2026-12-24T14:24:00Z", "test")
    f = lambda t: reader.read_as_of(tmp_path, t)
    assert f("2026-12-24T14:23:59Z")["usability"] == "none"
    r = f("2026-12-24T14:24:00Z"); assert r["snapshot"]["snapshot_id"] == s["snapshot_id"] and r["age_seconds"] == 240 and r["availability_basis"] == "publisher_receipt_check"
    assert [f(t)["usability"] for t in ("2026-12-28T15:19:00Z", "2026-12-28T15:21:00Z", "2026-12-29T15:21:00Z")] == ["usable", "degraded", "unusable"]
    with pytest.raises(ValueError):
        f("2026-12-24T14:24:00")


# ---- 6. experiment integrity ----------------------------------------------
def _rows(n=260, seed=0):
    g = np.random.default_rng(seed); raw = ["raw_a", "raw_b"]; out = []
    for i in range(n):
        r = {c: float(g.normal()) for c in X.BASE + ["drawdown", "avg", "liquidity", "credit", "inflation", "volatility"] + raw}
        out.append(dict(r, idx=i, date=str(i), y=float(0.5 * r["log_vix"] + g.normal() * .1), matured=i + 5))
    return out, raw


SPEC = {"fit": config("experiment.json")["P1_primary"]["fit"]}


def test_unmatured_labels_never_train_and_future_changes_nothing():
    rows, raw = _rows(); a = X.walk_forward(rows, raw, SPEC)
    first = next(p["idx"] for p in a if len(p["pred"]) == 6); assert first == 126 + 5  # 126 matured labels, each needing 5 more sessions
    mod = copy.deepcopy(rows)
    for r in mod:
        if r["matured"] >= 200: r["y"] = 1e3
    b = X.walk_forward(mod, raw, SPEC)
    ref = max(i for i in range(first, 201, 21))
    assert all(x["pred"] == y["pred"] for x, y in zip(a, b) if x["idx"] < ref + 21 and x["idx"] <= 200)
    assert [p["pred"] for p in X.walk_forward(rows[:180], raw, SPEC)] == [p["pred"] for p in a[:180]]


def test_all_models_graded_on_matched_dates():
    rows, raw = _rows(); rows[150]["raw_a"] = None; rows[151]["y"] = None
    c = frozen_r1.compare(frozen_r1.walk_forward(rows, raw, SPEC)); assert c["common_dates"] == 260 - 131 - 2 and set(c["mse"]) == set(frozen_r1.MODELS)  # R1: one common date set
    p = X.walk_forward(rows, raw, SPEC); a = X.compare(p); b = X.compare(p, "M5_raw", "M2_baseline"); assert a["n"] == 260 - 131 - 1 and b["n"] == a["n"] - 1  # live: each pair matched


def test_features_do_not_change_when_future_rows_are_added(make_store):
    st = make_store(end="2026-12-23"); e = Engine(st, CUT); c = parse_utc("2026-11-16T14:20:00Z"); a = {k: v["score"] for k, v in e.scores_at(c).items()}
    st.add("VIX", [("2026-12-24", 60.0)], "2026-12-28T13:00:00Z"); b = {k: v["score"] for k, v in Engine(st, "2026-12-28T14:20:00Z").scores_at(c).items()}
    assert a == b


def test_export_has_no_outcomes(tmp_path, pub):
    s = pub(); publish.write_snapshot(tmp_path, s); publish.feed_marker(tmp_path); publish.receipt(tmp_path, s, "2026-12-24T14:23:50Z", {}); publish.availability(tmp_path, [s["snapshot_id"]], "2026-12-24T14:24:00Z", "test"); _fc(tmp_path, s["snapshot_id"])
    r = export.rows(tmp_path); assert len(r) == 1 and not [k for k in r[0] if any(w in k for w in ("outcome", "target", "forecast", "error", "realized"))]


def test_forecasts_are_never_rewritten(tmp_path, pub):
    s = pub(); T = "2026-12-24T14:21:00Z"; n = pilot.issue(tmp_path, tmp_path, s, T); a = (tmp_path / "ledgers/forecasts.jsonl").read_text()
    assert n == 12 and pilot.issue(tmp_path, tmp_path, s, T) == 0 and pilot.issue(tmp_path / "late", tmp_path / "late", s, "2026-12-24T14:30:00Z") == 0 and (tmp_path / "ledgers/forecasts.jsonl").read_text() == a
    assert all(json.loads(l)["prediction"] is None and json.loads(l)["null_reason"] for l in a.splitlines())


def test_live_models_start_after_enough_matured_history(tmp_path, pub):
    s = pub(); s["data_quality"]["level"] = "ok"; days = [cal.shift("2026-12-24", -i) for i in range(400, 0, -1)] + ["2026-12-24"]; g = np.random.default_rng(1); px = 7000.0; A = []; raw = {}
    snap = copy.deepcopy(s)
    for p in snap["pillars"].values():
        for c in p["components"]: c["raw_value"] = c["raw_value"] or 17.0
    names = [f"raw_{c['feature']}" for p in snap["pillars"].values() for c in p["components"]]
    spec = config("futures.json")["roots"]
    for d in days:
        px *= math.exp(g.normal() * .01)
        for root in ("ES", "NQ"):
            for k in {cal.active_contract(root, spec[root], d)["contract"], cal.active_contract(root, spec[root], cal.shift(d, -1))["contract"]}:
                A.append({"key": f"{k}:{d}", "contract": k, "date": d, "price": px, "origin": "live", "received_at": d + "T20:00:00Z"})
    pilot.append_jsonl(tmp_path / "anchors.jsonl", A, "key")
    # price path within one contract is needed for trailing features, so add the current contract for the lookback
    pilot.append_jsonl(tmp_path / "anchors.jsonl", [{"key": f"{k}:{r['date']}", "contract": k, "date": r["date"], "price": r["price"], "origin": "live", "received_at": r["received_at"]} for r in A[-260:] for k in ("ESH27", "NQH27")], "key")
    F = [dict({"key": f"{r}:{d}", "experiment": pilot.EXPERIMENT, "recorded_at": d + "T13:21:00Z", "root": r, "date": d, "log_vix": 2.8 + g.normal() * .1, "log_rv5": -4 + g.normal() * .1, "log_rv20": -4 + g.normal() * .1, X.DRAWDOWN: -.02, "avg": 50 + g.normal(), **{p: 50 + g.normal() for p in snap["pillars"]}}, **{n: float(g.normal()) for n in names}) for d in days[-140:-1] for r in ("ES", "NQ")]
    pilot.append_jsonl(tmp_path / "features.jsonl", F, "key")
    assert pilot.issue(tmp_path, tmp_path, snap, "2026-12-24T14:21:00Z") == 12
    fc = read_jsonl(tmp_path / "ledgers/forecasts.jsonl"); assert all(f["prediction"] is not None for f in fc) and all(f["eligible_training_rows"] >= f["training_rows_needed"] for f in fc)


def test_fresh_runner_keeps_history_and_does_not_duplicate(tmp_path):
    a = Store(tmp_path / "p1", tmp_path / "pub"); a.add("SOFR", [("2026-12-22", 4.17)], "2026-12-23T13:05:00Z"); a.add("VIX", [("2026-12-22", 17.0)], "2026-12-23T01:00:00Z")
    b = Store(tmp_path / "p2", tmp_path / "pub"); b.hydrate(); b.add("SOFR", [("2026-12-22", 4.17), ("2026-12-23", 4.19)], "2026-12-24T13:05:00Z"); b.add("VIX", [("2026-12-22", 17.0)], "2026-12-24T01:00:00Z")
    assert [r["received_at"] for r in b.rows("SOFR")] == ["2026-12-23T13:05:00Z", "2026-12-24T13:05:00Z"]
    assert len(read_jsonl(tmp_path / "pub/SOFR.jsonl")) == 2 and len(read_jsonl(tmp_path / "pub/VIX.jsonl")) == 1


# ---- 7. small units -------------------------------------------------------
def test_scoring_direction_and_contributions(make_store, aux):
    s = snapshot.build(make_store(), CUT, "pre_us_open", aux, computed_at=CUT)
    for p in s["pillars"].values():
        assert abs(50 + sum(c["contribution_points"] for c in p["components"]) - p["condition"]) < 1e-2
        for c in p["components"]:
            assert (c["subscore"] - 50) * c["z"] * c["sign"] >= 0


def test_percentile_ties_and_regime_persistence():
    assert midrank_pct(2, [1, 2, 2, 3]) == 50
    p = {"STRESS": 2, "RESTRICTIVE": 3, "SUPPORTIVE": 3, "MIXED": 3}
    path, log = regime_path(list("abcdefgh"), ["MIXED"] * 3 + ["STRESS", "MIXED", "STRESS", "STRESS", "UNCLASSIFIED"], p)
    assert [x["state"] for x in path] == [None, None, "MIXED", "MIXED", "MIXED", "MIXED", "STRESS", "STRESS"] and len(log) == 2


def test_transition_metrics():
    r = X.regime_transition_metrics({10, 40}, {13, 70}); assert (r["precision"], r["recall"], r["median_warning_sessions"]) == (0.5, 0.5, 3.0)


def test_parsers():
    assert sources.parse_fred_csv("observation_date,X\n2026-01-01,.\n2026-01-02,3.5\n") == [("2026-01-01", None), ("2026-01-02", 3.5)]
    with pytest.raises(sources.Unavailable):
        sources.parse_fred_csv("<html>blocked</html>")
    b = json.dumps({"data": [{"record_date": "2026-12-23", "account_type": "Treasury General Account (TGA) Closing Balance", "open_today_bal": "872525", "close_today_bal": "null"}]})
    assert sources.parse_dts_tga(b) == [("2026-12-23", 872525.0)]
    a = json.dumps({"observations": [{"date": "2026-01-01", "value": "1.5", "realtime_start": "2026-01-09", "realtime_end": "9999-12-31"}]})
    assert sources.parse_alfred_json(a) == [("2026-01-01", 1.5, "2026-01-09")]


def test_flag_disables_everything(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("LM2_ENABLED", "0")
    assert cli.main(["--feed", str(tmp_path / "f"), "--private", str(tmp_path / "p"), "snapshot"]) == 0
    assert "disabled" in capsys.readouterr().out and not (tmp_path / "f").exists()


# ---- 8. v1 is untouched ----------------------------------------------------
def test_v1_files_unchanged_from_baseline():
    base = (ROOT / "v2/tests/fixtures/v1_baseline_commit.txt").read_text().strip()
    try:
        ch = subprocess.run(["git", "-C", str(ROOT), "log", "--format=", "--name-only", f"{base}..HEAD", "--", "docs/index.html", "docs/METHODOLOGY.md"], capture_output=True, text=True, check=True).stdout.split()
    except subprocess.CalledProcessError:
        pytest.skip("baseline commit not in this clone (shallow checkout)")
    assert ch == []


def test_v1_data_still_loads():
    d = json.loads((ROOT / "docs/data/latest.json").read_text(encoding="utf-8"))
    for k in ("meta", "scores", "regime_confidence", "bias", "korea_gate", "v2"):  # fields read by index.html and the two trading skills
        assert k in d
    idx = json.loads((ROOT / "docs/data/history/_index.json").read_text())
    for x in idx:
        json.loads((ROOT / f"docs/data/history/{x}.json").read_text(encoding="utf-8"))
