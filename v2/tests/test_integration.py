"""Work order of 27 December 2026: calendars, providers, point-in-time publication and backward compatibility."""
import importlib.util, json, math, shutil, subprocess, sys
from datetime import date
from pathlib import Path
import jsonschema, pytest
from v2.lm2 import cal, frozen_r1, futures, job, pilot, providers, publish, sources, util
from v2.lm2.pillars import Engine
from v2.lm2.store import Store, counts, registry
from v2.lm2.util import config, parse_utc, read_jsonl
from .simvendor import FULL, Vendor
from .test_decoupling import NEXT, Broken, ok_macro, snaps
from .test_persistence_and_job import POST, PRE, _revise, g, world  # noqa: F401

OLD = Path(__file__).parent / "fixtures/interface_2_0_0"


# ---- calendars ------------------------------------------------------------
def test_each_calendar_treats_known_days_correctly():
    t = lambda d: tuple(cal.is_session(d, c) for c in ("XNYS", "BOND", "FED"))
    assert t("2026-10-12") == (True, False, False)   # Columbus Day: stocks open, bonds and Fed closed
    assert t("2026-04-03") == (False, True, True)    # Good Friday 2026: jobs report, short bond session
    assert t("2025-04-18") == (False, False, True)   # Good Friday 2025: Fed open only
    assert t("2025-01-09") == (False, True, True)    # NYSE closed for a national day of mourning
    assert t("2026-07-03") == (False, False, True)   # Friday before a Saturday holiday
    assert t("2026-07-05") == t("2026-12-25") == (False, False, False)


def _with_noise(make_store, name, noise):
    st = make_store(name=name)
    for sid, rows in noise.items():
        st.add(sid, rows, "2026-12-24T13:00:00Z", "backfill", "fixture")
    return Engine(st, "2026-12-24T14:20:00Z"), st


def test_holiday_copies_and_weekend_month_ends_change_no_score(make_store):
    """A copied holiday value and a genuine month-end value on a Sunday are both kept, and neither adds a step to a window."""
    clean = Engine(make_store(), "2026-12-24T14:20:00Z").run()
    noise = {"HY_OAS": [("2026-05-31", 9.9), ("2026-11-26", FULL["HY_OAS"].get("2026-11-25", 3.5))], "IG_OAS": [("2026-05-31", 9.9)], "VIX": [("2026-09-07", 55.0), ("2026-11-26", 60.0)], "MOVE": [("2026-10-12", 200.0)]}
    e, st = _with_noise(make_store, "noisy", noise)
    # synthetic histories contain NYSE dates; dates outside a series' calendar are dropped in both stores
    r = e.run(); assert {k: v["condition"] for k, v in r["pillars"].items()} == {k: v["condition"] for k, v in clean["pillars"].items()} and r["history"] == clean["history"]
    assert "2026-05-31" in {x["period"] for x in st.rows("HY_OAS")} and "2026-05-31" in {x["period"] for x in read_jsonl(st.public_root / "HY_OAS.jsonl")}
    old = Engine(st, "2026-12-24T14:20:00Z", cfg=frozen_r1.PILLARS).run(); assert old["pillars"]["credit"]["condition"] != r["pillars"]["credit"]["condition"]  # the original rules still behave as before


def test_real_observation_on_an_nyse_holiday_is_used(tmp_path):
    s = registry(); assert counts(s["DGS5"], "2026-04-03") and counts(s["TGA_DAILY"], "2026-07-03") and counts(s["IORB"], "2026-07-04") and counts(s["WALCL"], "2026-12-23")
    assert not counts(s["VIX"], "2026-04-03") and not counts(s["HY_OAS"], "2026-05-31")


def test_columbus_day_is_not_reported_as_a_delay(tmp_path):
    st = Store(tmp_path); st.add("SOFR", [("2026-10-09", 4.1)], "2026-10-12T12:30:00Z")
    assert st.freshness("SOFR", "2026-10-12T13:20:00Z")["missed_releases"] == 0


def test_only_the_calendar_rule_changed():
    a, b = frozen_r1.PILLARS, config("pillars.json"); strip = lambda c: {k: v for k, v in c.items() if k not in ("calc_version", "sampling")}
    assert strip(a) == strip(b) and (a["calc_version"], b["calc_version"]) == ("1.0.0", "1.1.0") and "sampling" not in a


def test_r1_files_are_untouched():
    import hashlib
    h = lambda n: hashlib.sha256((job.ROOT / "samples" / n).read_bytes()).hexdigest()
    assert h("study_R1_result.json").startswith("b02012dcc835df98") and h("study_R1_supplement.json") == "3aaa62ddc55c5e039a149a08b5043f089f730d58392ef9ffa3dbdc5def323d3b"


# ---- futures providers ----------------------------------------------------
def _provider(monkeypatch, name, extra=None):
    real = util.config

    def cfg(n):
        c = real(n)
        if n == "futures.json":
            c = {**c, "provider": name}
        return c
    from v2.lm2 import futures as F, snapshot as S
    for m in (job, pilot, providers, F, S, util):
        monkeypatch.setattr(m, "config", cfg)
    if extra:
        monkeypatch.setitem(providers.PROVIDERS, extra.id, extra)


@pytest.mark.parametrize("name", ["none", "does_not_exist"])
def test_without_a_futures_provider_macro_is_published_and_forecasts_are_null(world, monkeypatch, name):
    _provider(monkeypatch, name); assert world.go(PRE, initialize=True)[0] == 0
    s, = snaps(world); f = read_jsonl(world.public() / "ledgers/forecasts.jsonl"); assert ok_macro(s) and len(f) == 12 and {x["null_reason"] for x in f} == {f"futures_provider_not_registered_for_P1_v2:{name}"}


def test_a_second_provider_plugs_in_but_never_enters_p1(world, monkeypatch):
    class Other(providers.Yahoo):
        id = "other"

        def quote(self, transport, k):
            return {"price": 1234.5, "traded_at": "2027-01-04T14:10:00Z", "received_at": util.iso(util.now()), "vendor": "other"}
    _provider(monkeypatch, "other", Other); code, f, w = world.go(PRE, initialize=True); assert code == 0
    s, = snaps(world); assert not any(x["null_reason"] for x in s["futures"]) and not read_jsonl(w / "private/features.jsonl")
    A = read_jsonl(w / "private/anchors.jsonl"); assert A and {a["provider"] for a in A} == {"other"} and pilot.anchors_from(A, "2027-01-05T00:00:00Z") == {}


# ---- stale and missing inputs --------------------------------------------
def test_stale_futures_quote_is_flagged_and_weekends_are_not_stale():
    q = lambda traded, cut: futures.quote_status({"null_reason": None, "traded_at": traded, "session_calendar": "CMES"}, cut)["status"]
    assert q("2026-12-24T17:59:00Z", "2026-12-26T14:59:19Z") == "available"  # Saturday, last trade before the early close
    assert q("2026-12-28T14:10:00Z", "2026-12-28T14:20:00Z") == "available" and q("2026-12-24T17:59:00Z", "2026-12-28T14:20:00Z") == "stale" and q("2026-12-28T13:40:00Z", "2026-12-28T14:20:00Z") == "stale"


def test_quote_from_an_earlier_run_is_refused_even_if_it_is_offered():
    q = lambda rec: {"ESH27.CME": {"price": 7000.0, "traded_at": "2026-12-28T13:00:00Z", "received_at": rec}}
    es = lambda rec: next(r for r in futures.observe(q(rec), "2026-12-28T14:20:00Z") if r["root"] == "ES")
    assert es("2026-12-28T13:19:00Z")["null_reason"] == "not_collected" and es("2026-12-28T14:16:00Z")["null_reason"] is None


def test_stale_quote_reaches_the_quality_section(world):
    class Old(Vendor):
        def get(self, key, url):
            b, t = super().get(key, url)
            if key.startswith("FUT_ES"):
                j = json.loads(b); j["chart"]["result"][0]["meta"]["regularMarketTime"] -= 7200 * 24; b = json.dumps(j)
            return b, t
    assert world.go(PRE, initialize=True, vendor=lambda c: Old(c))[0] == 0; s, = snaps(world); q, = read_jsonl(world.public() / "ledgers/input_quality.jsonl")
    assert "futures_stale:ES" in s["data_quality"]["reasons"] and q["groups"]["futures_prices"]["roots"]["ES"]["status"] == "stale" and q["groups"]["futures_prices"]["roots"]["CL"]["status"] == "available" and ok_macro(s)


@pytest.mark.parametrize("down,group,pillar_null", [(("VIX", "VIX_FALLBACK"), "vix", True), (("MOVE",), "move", False), (("HY_OAS", "IG_OAS"), "credit_spreads", None)])
def test_market_indicator_outages_are_separate_and_named(world, down, group, pillar_null):
    """First run with no stored history: the missing group is named, the others are unaffected."""
    assert world.go(PRE, initialize=True, vendor=lambda c: Broken(c, "down", (), down))[0] == 0
    s, = snaps(world); q, = read_jsonl(world.public() / "ledgers/input_quality.jsonl"); st = {k: v["status"] for k, v in q["groups"].items()}
    assert st.pop(group) == "missing" and set(st.values()) == {"available"} and s["pillars"]["liquidity"]["condition"] is not None and s["pillars"]["inflation"]["condition"] is not None
    if group == "vix":
        assert s["pillars"]["volatility"]["condition"] is None
    if group == "move":  # optional input: the pillar survives on VIX and says its weights were shared out
        assert s["pillars"]["volatility"]["condition"] is not None and s["pillars"]["volatility"]["data_quality"]["weights_redistributed"]
    if group == "credit_spreads":
        assert s["pillars"]["credit"]["condition"] is None
    f = read_jsonl(world.public() / "ledgers/forecasts.jsonl"); assert len(f) == 12 and all(x["null_reason"] for x in f)


def test_one_day_outage_uses_stored_history_and_says_it_was_not_collected(world):
    assert world.go(PRE, initialize=True)[0] == 0 and world.go(POST)[0] == 0
    assert world.go(NEXT, vendor=lambda c: Broken(c, "down", (), ("VIX", "VIX_FALLBACK", "MOVE")))[0] == 0
    q = read_jsonl(world.public() / "ledgers/input_quality.jsonl")[-1]["groups"]; v = q["vix"]["series"]["VIX"]
    assert v["collected_this_run"] is False and v["error"] and v["latest_period"] < v["expected_period"] and v["status"] == "delayed"


def test_fallback_never_revises_the_primary_source(world):
    assert world.go(PRE, initialize=True)[0] == 0
    class Diff(Broken):
        def get(self, key, url):
            b, t = super().get(key, url)
            return (b.replace(".", ".9") if key == "VIX_FALLBACK" else b), t
    code, f, w = world.go(NEXT, vendor=lambda c: Diff(c, "down", (), ("VIX",))); assert code == 0
    assert all(r["vintage"] == 1 for r in read_jsonl(w / "private/observations/VIX.jsonl"))


def test_missing_es_anchor_gives_null_with_a_named_cause(world):
    """ES bars unavailable from the start: NQ is unaffected and every ES model that needs trailing prices says why."""
    class NoBars(Vendor):
        def get(self, key, url):
            if key.startswith("BARS_ES"):
                raise sources.Unavailable("HTTP 429")
            return super().get(key, url)
    assert world.go(PRE, initialize=True, vendor=lambda c: NoBars(c))[0] == 0; assert world.go(NEXT, vendor=lambda c: NoBars(c))[0] == 0
    f = [x for x in read_jsonl(world.public() / "ledgers/forecasts.jsonl") if x["information_cutoff"].startswith("2027-01-05")]
    es = next(x for x in f if x["instrument"] == "ES" and x["model"] == "M2_baseline"); nq = next(x for x in f if x["instrument"] == "NQ" and x["model"] == "M2_baseline")
    assert es["unavailable_inputs"] == ["log_rv5", "log_rv20", "drawdown_40s_v1"] and es["unavailable_input_reasons"]["log_rv5"] == "no_anchor_at_window_start" and nq["unavailable_inputs"] == []
    H = [h for h in read_jsonl(world.public() / "ledgers/run_health.jsonl") if h["slot"] == "after_publication"][-1]; assert H["status"] == "after_publication_degraded" and H["detail"]["anchors"]["ESH27.CME"]["status"] == "unavailable" and H["detail"]["anchors"]["NQH27.CME"]["status"] == "ok"


def test_missed_evening_anchor_is_retried_before_the_next_cutoff(world):
    """Monday evening's run never happens. Tuesday's pre-open run still has Monday's opening price before its cutoff."""
    world.go("2026-12-31T13:45:00Z", initialize=True); code, f, w = world.go("2027-01-05T13:45:00Z"); assert code == 0
    a = next(r for r in read_jsonl(w / "private/anchors.jsonl") if r["contract"] == "ESH27" and r["date"] == "2027-01-04"); assert parse_utc(a["received_at"]) < parse_utc("2027-01-05T14:20:00Z")
    x = next(r for r in read_jsonl(w / "private/features.jsonl") if r["root"] == "ES" and r["date"] == "2027-01-05"); assert x["log_rv5"] is not None


def test_observed_opening_time_is_recorded_when_it_is_late():
    a = futures.pick_anchor([("2026-12-23T14:35:00Z", 7000.0)], "2026-12-23"); assert (a["intended_at"], a["at"], a["offset_seconds"]) == ("2026-12-23T14:30:00Z", "2026-12-23T14:35:00Z", 300)


# ---- publication order and immutability -----------------------------------
def test_forecasts_arrive_with_the_snapshot_and_before_its_receipt(world):
    assert world.go(PRE, initialize=True)[0] == 0; first = {}
    for c in g(world.pub, "rev-list", "--reverse", "v2-data").split():
        for name in ("history", "ledgers/forecasts.jsonl", "ledgers/receipts.jsonl", "ledgers/availability.jsonl"):
            if g(world.pub, "ls-tree", "-r", "--name-only", c, "--", f"feed/{name}"):
                first.setdefault(name, c)
    order = g(world.pub, "rev-list", "--reverse", "v2-data").split().index
    assert first["history"] == first["ledgers/forecasts.jsonl"] and order(first["history"]) < order(first["ledgers/receipts.jsonl"]) < order(first["ledgers/availability.jsonl"])
    s, = snaps(world); f = read_jsonl(world.public() / "ledgers/forecasts.jsonl"); a, = read_jsonl(world.public() / "ledgers/availability.jsonl")
    assert a["on_time"] is True and a["deadline"] == "2027-01-04T14:30:00Z" and all(x["config_hash"] == s["config_hash"] and x["experiment_spec_version"] == "2.1.0" and x["futures_provider"] == "yahoo" for x in f)


def test_forecast_cannot_be_added_after_confirmation(world, tmp_path):
    code, f, w = world.go(PRE, initialize=True); s = json.loads(next((w / "private/snapshots").glob("*.json")).read_text()); shutil.copytree(f, tmp_path / "feed"); (tmp_path / "feed/ledgers/forecasts.jsonl").unlink()
    assert pilot.issue(tmp_path / "feed", w / "private", s, "2027-01-04T14:25:00Z") == 0
    with (f / "ledgers/forecasts.jsonl").open("a") as h:
        h.write(json.dumps({"forecast_id": "late", "snapshot_id": s["snapshot_id"]}) + "\n")
    with pytest.raises(job.Rewritten):
        job.check_append_only(f)


@pytest.mark.parametrize("what", ["edit_snapshot", "delete_snapshot", "edit_ledger", "truncate_ledger", "edit_observation"])
def test_published_history_cannot_be_changed(world, what):
    code, f, w = world.go(PRE, initialize=True); snap = next(f.glob("history/*/*/*/*.json")); led = f / "ledgers/forecasts.jsonl"; obs = f / "observations/SOFR.jsonl"; before = g(world.pub, "rev-parse", "v2-data")
    if what == "edit_snapshot": snap.write_text(snap.read_text().replace('"MIXED"', '"STRESS"').replace('"pre_us_open"', '"manual"', 1))
    if what == "delete_snapshot": snap.unlink()
    if what == "edit_ledger": led.write_text(led.read_text().replace("insufficient", "Insufficient", 1))
    if what == "truncate_ledger": led.write_text("\n".join(led.read_text().splitlines()[:-1]) + "\n")
    if what == "edit_observation": obs.write_text(obs.read_text().replace('"vintage":1', '"vintage":2', 1))
    with pytest.raises(job.Rewritten):
        job.push(f, "v2-data", "x", 0)
    assert g(world.pub, "rev-parse", "v2-data") == before


def test_duplicate_run_adds_no_forecast(world):
    code, f, w = world.go(PRE, initialize=True); r = world.runner(); assert world.go("2027-01-04T14:19:00Z", runner=r)[0] == 0
    p = world.public(); ids = [x["forecast_id"] for x in read_jsonl(p / "ledgers/forecasts.jsonl")]; assert len(ids) == len(set(ids)) == 12 and len(snaps(world)) == 1


def test_publication_after_the_deadline_is_marked_late(tmp_path):
    publish.append_jsonl(tmp_path / "ledgers/receipts.jsonl", [{"snapshot_id": "A", "session": "pre_us_open", "information_cutoff": "2027-01-04T14:20:00Z", "path": "x"}, {"snapshot_id": "B", "session": "post_us_close", "information_cutoff": "2027-01-04T21:30:00Z", "path": "x"}], "snapshot_id")
    publish.availability(tmp_path, ["A"], "2027-01-04T14:30:00Z", "t"); publish.availability(tmp_path, ["B"], "2027-01-04T21:31:00Z", "t"); a, b = read_jsonl(tmp_path / "ledgers/availability.jsonl")
    assert a["on_time"] is False and a["delay_seconds"] == 600 and b["on_time"] is None and b["deadline"] is None


# ---- compatibility with the interface the Futures Project was built on ----
def test_original_reader_and_schema_still_work(world, tmp_path):
    spec = importlib.util.spec_from_file_location("old_reader", OLD / "reader.py"); old = importlib.util.module_from_spec(spec); spec.loader.exec_module(old)
    assert world.go(PRE, initialize=True)[0] == 0 and world.go(POST, vendor=lambda c: Broken(c))[0] == 0; feed = world.public(); schema = json.loads((OLD / "schema.json").read_text())
    for s in snaps(world):
        jsonschema.Draft202012Validator(schema).validate(s)
        x = {k: v for k, v in s.items() if k not in ("computed_at", "run_id", "commentary", "numeric_hash", "public_numeric_hash", "view", "run_mode")}  # hash recipe as documented in 2.0.0
        assert util.sha(json.dumps(x, sort_keys=True, separators=(",", ":"), ensure_ascii=False)) == s["public_numeric_hash"]
    r = old.read_as_of(feed, "2027-01-04T14:29:00Z"); assert r["usability"] == "usable" and r["snapshot"]["session"] == "pre_us_open" 
    old.observe(feed, tmp_path / "seen.jsonl", parse_utc("2027-01-04T21:40:00Z")); r = old.read_as_of(feed, "2027-01-04T21:41:00Z", tmp_path / "seen.jsonl"); assert r["snapshot"]["session"] == "post_us_close" and r["availability_basis"] == "consumer_first_seen"
    assert (json.loads((job.ROOT.parent / "docs/v2/schema.json").read_text())) == schema and [x["forecast_id"] for x in read_jsonl(feed / "ledgers/forecasts.jsonl")][0] == "P1_v2-ES-5-2027-01-04-M0_mean"


# ---- public safety of the new ledgers ------------------------------------
def test_model_fits_publish_no_licensed_moments(tmp_path):
    import random
    from v2.lm2 import experiment as X
    R = random.Random(3); raw = ["raw_hy_oas_level", "raw_sofr_iorb_bp"]; rows = [dict({c: R.gauss(0, 1) for c in X.BASE + ["avg", "liquidity", "credit", "inflation", "volatility"] + raw}, y=R.gauss(-4, .3), idx=i, matured=i + 5, date=cal.shift("2027-01-04", i) if i else "2027-01-04") for i in range(140)]
    pub, prv = pilot.fit_rows("ES", pilot.spec(), X.walk_forward(rows, raw, pilot.spec())[-1]["fits"]); assert len(pub) == 6
    for a, b in zip(pub, prv):
        for c, m, s in zip(a["columns"], a["training_means"], a["training_sds"]):
            assert (m is None and s is None) == c.startswith(pilot.PRIVATE_FIT)
        assert all(x is not None for x in b["training_means"])
    (tmp_path / "ledgers").mkdir(); (tmp_path / "ledgers/model_fits.jsonl").write_text(json.dumps(prv[1]) + "\n")
    with pytest.raises(job.Unsafe):
        job.scan_public(tmp_path)
    (tmp_path / "ledgers/model_fits.jsonl").write_text(json.dumps({**pub[0], "x": [{"price": 1}]}) + "\n")
    with pytest.raises(job.Unsafe):
        job.scan_public(tmp_path)


# ---- a green run is not evidence ------------------------------------------
def test_feed_check_separates_a_green_run_from_good_data(world):
    from v2.lm2 import check
    assert world.go(PRE, initialize=True)[0] == 0; r = check.check(world.public(), True); assert all(x[1] for x in r), check.text(r)
    assert world.go(NEXT, vendor=lambda c: Broken(c, "down", ("ES", "NQ", "ZN", "GC", "CL"), ("MOVE",)))[0] == 0  # the job still succeeds
    bad = {x[0] for x in check.check(world.public(), True) if not x[1]}; assert {"input group futures_prices is available", "every source answered in this run", "09:30 prices collected after publication"} <= bad and "all four pillars have a score" not in bad


def test_expired_contract_is_not_a_fault_but_a_missing_opening_price_is(tmp_path, monkeypatch):
    from .simvendor import Clock
    c = Clock("2026-12-23T20:45:00Z"); monkeypatch.setattr(util, "CLOCK", c)
    r = job.collect_anchors(tmp_path / "a", Vendor(c)); assert r["ESZ26.CME"]["status"] == "expired" and r["ESH27.CME"]["status"] == "ok"
    r = job.collect_anchors(tmp_path / "b", Vendor(c, drop=(("ESH27", "2026-12-23"),))); assert r["ESH27.CME"]["status"] == "latest_opening_missing" and r["NQH27.CME"]["status"] == "ok"


def test_provider_audit_reports_no_prices(world):
    from v2.lm2 import provider_audit
    from .simvendor import Clock
    c = Clock("2027-01-04T20:45:00Z"); util.CLOCK, old = c, util.CLOCK
    try:
        r = provider_audit.audit(providers.Yahoo(), Vendor(c, drop=(("ESH27", "2026-12-30"),)), "2027-01-04")
    finally:
        util.CLOCK = old
    assert r["contracts"]["ESH27"]["opening_bar_offset_seconds"].get("none") == 1 and r["contracts"]["ESZ26"]["error"] and not job._private_key(r)


def test_step_summary_shows_failures(world, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "s.md")); assert world.go(PRE, initialize=True, vendor=lambda c: Broken(c))[0] == 0
    t = (tmp_path / "s.md").read_text(); assert "| futures_prices | missing |" in t and "| futures_price_collection | failed |" in t and "::warning::futures_prices is missing" in capsys.readouterr().out


def test_manual_run_that_misses_its_slot_is_red_and_says_when_to_retry(world, tmp_path, monkeypatch, capsys):
    """28 December 2026: a next_slot run started two minutes after the cutoff did nothing and was green."""
    assert world.go(PRE, initialize=True)[0] == 0; monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "s.md"))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule"); assert world.go("2027-01-05T14:22:00Z")[0] == 0 and "::error::" not in capsys.readouterr().out
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch"); n = len(snaps(world)); assert world.go("2027-01-05T14:22:00Z")[0] == 6 and len(snaps(world)) == n
    o = capsys.readouterr().out; assert "::error::Nothing was collected" in o and "Next cutoff: 2027-01-05T21:30:00Z" in o and "2027-01-05T16:35:00Z" in o and "no snapshot" in (tmp_path / "s.md").read_text()
    assert world.go("2027-01-05T20:45:00Z")[0] == 0


@pytest.mark.parametrize("lag_hours", [0, 0.8, 3.6, 4.4, 6.2, 7.5, 9.6])
def test_schedule_survives_githubs_start_delays(monkeypatch, lag_hours):
    """Whatever the delay, every 2027 cutoff is met by at least three starts, none waits longer than GitHub allows."""
    import yaml
    from datetime import timedelta
    from .simvendor import Clock
    w = yaml.safe_load((job.ROOT / "deploy/lm2-schedule.yml").read_text()); assert [c["cron"] for c in w.get("on", w.get(True))["schedule"]] == ["17 * * * 1-5"]
    limit = yaml.safe_load((job.ROOT / "deploy/lm2.yml").read_text())["jobs"]["run"]["timeout-minutes"]; assert job.WAIT_MINUTES + 30 <= limit <= 360
    found, d = {}, date(2027, 1, 1)
    while d <= date(2027, 11, 30):
        for h in range(24) if d.weekday() < 5 else ():
            t = parse_utc(f"{d}T{h:02d}:17:00Z") + timedelta(hours=lag_hours); monkeypatch.setattr(util, "CLOCK", Clock(util.iso(t))); q = job.next_slot(job.WAIT_MINUTES)
            if q:
                found.setdefault((q[0]["id"], util.iso(q[1])), []).append((q[1] - t).total_seconds() / 60)
        d += timedelta(1)
    want = {(s["id"], util.iso(cal.slot_cutoff(s, x))) for s in config("schedule.json")["slots"] if s["active"] for x in cal.sessions() if "2027-01-05" <= x <= "2027-11-29"}
    assert want <= set(found) and all(len(found[k]) >= 3 and max(found[k]) <= job.WAIT_MINUTES for k in want)


def test_v1_upload_starts_both_runs_and_only_listens(monkeypatch):
    """Upload at 15:13 Berlin time, as in December 2026: the first job gets the pre-open slot, the job after the hold gets the close."""
    import yaml
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from .simvendor import Clock
    w = yaml.safe_load((job.ROOT / "deploy/lm2-schedule.yml").read_text()); on = w.get("on", w.get(True)); assert on["push"] == {"branches": ["main"], "paths": ["docs/data/latest.json"]} and w["jobs"]["close"]["needs"] == "hold" and w["jobs"]["hold"]["needs"] == "next"
    missed = []
    for d in (x for x in cal.sessions() if "2027-01-04" <= x <= "2027-11-29"):
        t = datetime.fromisoformat(f"{d}T15:14:10").replace(tzinfo=ZoneInfo("Europe/Berlin")); monkeypatch.setattr(util, "CLOCK", Clock(util.iso(t))); q = job.next_slot(job.WAIT_MINUTES)
        if not (q and q[0]["id"] == "pre_us_open" and (q[1] - util.now()).total_seconds() > 240):
            missed.append(d)
        monkeypatch.setattr(util, "CLOCK", Clock(f"{d}T17:00:30Z")); q = job.next_slot(job.WAIT_MINUTES); assert q and q[0]["id"] == "post_us_close" and util.iso(q[1])[:10] == d
    assert missed and all("2027-03-15" <= d <= "2027-03-26" or "2027-11-01" <= d <= "2027-11-05" for d in missed)  # only the weeks when the clocks differ


def test_start_seconds_before_the_cutoff_is_a_missed_run(world):
    assert world.go(PRE, initialize=True)[0] == 0 and world.go("2027-01-05T14:19:40Z")[0] == 0 and len(snaps(world)) == 1
    assert world.go("2027-01-05T14:19:00Z")[0] == 0 and len(snaps(world)) == 2


def test_job_that_waits_five_hours_uses_data_from_just_before_the_cutoff(world):
    assert world.go("2027-01-04T09:25:00Z", initialize=True)[0] == 0; s, = snaps(world); a, = read_jsonl(world.public() / "ledgers/availability.jsonl")
    assert s["information_cutoff"] == "2027-01-04T14:20:00Z" and a["on_time"] and all(parse_utc(o["received_at"]) >= parse_utc("2027-01-04T14:15:00Z") for o in s["observations"])


def test_manual_run_after_the_slot_was_recorded_is_not_an_error(world, monkeypatch):
    assert world.go(PRE, initialize=True)[0] == 0; monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch"); assert world.go("2027-01-04T14:20:40Z")[0] == 0 and len(snaps(world)) == 1


def test_spare_scheduled_start_changes_nothing(world, monkeypatch):
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push"); assert world.go(PRE, initialize=True)[0] == 0; a, b = g(world.pub, "rev-parse", "v2-data"), g(world.vlt, "rev-parse", "main")
    assert world.go("2027-01-04T14:20:50Z")[0] == 0 and world.go("2027-01-04T14:25:00Z")[0] == 0 and (g(world.pub, "rev-parse", "v2-data"), g(world.vlt, "rev-parse", "main")) == (a, b)


# ---- reproducibility ------------------------------------------------------
def test_specification_matches_the_code():
    r = subprocess.run([sys.executable, "-m", "v2.spec.build", "--check"], cwd=job.ROOT.parent, capture_output=True, text=True); assert r.returncode == 0, r.stdout + r.stderr


def test_independent_implementation_gives_the_same_numbers(tmp_path):
    S = job.ROOT / "spec"; text = (S / "independent_check.py").read_text(); assert "lm2" not in "".join(x for x in text.splitlines() if x.startswith(("import", "from")))
    r = subprocess.run([sys.executable, str(S / "independent_check.py"), str(S / "model_spec.json"), str(S / "test_vectors.json"), str(tmp_path / "r.json")], capture_output=True, text=True); assert r.returncode == 0, r.stderr
    c = subprocess.run([sys.executable, str(S / "compare.py"), str(tmp_path / "r.json")], capture_output=True, text=True); assert c.returncode == 0, c.stdout
