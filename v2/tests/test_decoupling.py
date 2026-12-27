"""A failure in the futures feed must never stop, delay or quietly alter the macro publication."""
import json
import pytest
from v2.lm2 import cal, job, pilot, sources, util
from v2.lm2.util import parse_utc, read_jsonl
from .simvendor import Vendor
from .test_persistence_and_job import POST, PRE, world  # noqa: F401

NEXT = "2027-01-05T13:45:00Z"


class Broken(Vendor):
    """mode: down | nan | malformed | hang. roots: which futures roots are affected."""

    def __init__(self, c, mode="down", roots=("ES", "NQ", "ZN", "GC", "CL"), also=()):
        super().__init__(c); self.mode, self.roots, self.also = mode, roots, also

    def get(self, key, url):
        if key in self.also:
            raise sources.Unavailable(f"{key}: simulated outage")
        if key.startswith(("FUT_", "BARS_")) and key.split("_")[1][:2] in self.roots:
            if self.mode == "hang":
                self.c.sleep(45); raise sources.Unavailable(f"{key}: TimeoutError")
            if self.mode == "down":
                raise sources.Unavailable(f"{key}: HTTP 429")
            at = self.c.now().strftime("%Y-%m-%dT%H:%M:%SZ")
            if self.mode == "malformed":
                return json.dumps({"chart": {"result": [{"meta": {}}]}}), at
            return '{"chart": {"result": [{"meta": {"regularMarketPrice": NaN, "regularMarketTime": %d}}]}}' % int(self.c.now().timestamp()), at
        return super().get(key, url)


def snaps(world):
    return [json.loads(p.read_text()) for p in sorted(world.public().glob("history/*/*/*/*.json"))]


def ok_macro(s):
    return all(p["condition"] is not None for p in s["pillars"].values()) and s["flows"]["status"] == "current"


@pytest.mark.parametrize("mode", ["down", "nan", "malformed", "hang"])
def test_complete_futures_outage_still_publishes_macro_on_time(world, mode):
    assert world.go(PRE, initialize=True, vendor=lambda c: Broken(c, mode))[0] == 0
    s, = snaps(world); assert ok_macro(s) and s["data_quality"]["sections"] == {"pillars": "ok", "flows": "ok", "futures": "unusable"}
    assert all(f["null_reason"] for f in s["futures"])
    a, = read_jsonl(world.public() / "ledgers/availability.jsonl"); assert parse_utc(a["receipt_available_at"]) < parse_utc("2027-01-04T14:21:00Z")


@pytest.mark.parametrize("mode", ["down", "nan", "malformed"])
def test_partial_futures_outage_affects_only_that_contract(world, mode):
    assert world.go(PRE, initialize=True, vendor=lambda c: Broken(c, mode, ("NQ",)))[0] == 0
    s, = snaps(world); bad = {f["root"]: f["null_reason"] for f in s["futures"]}
    assert ok_macro(s) and bad["NQ"] and not any(v for k, v in bad.items() if k != "NQ") and s["data_quality"]["sections"]["futures"] == "degraded"


def test_yesterdays_quote_is_not_presented_as_todays(world):
    assert world.go(PRE, initialize=True)[0] == 0 and world.go(NEXT, vendor=lambda c: Broken(c))[0] == 0
    s = snaps(world)[-1]; assert s["information_cutoff"].startswith("2027-01-05") and all(f["null_reason"] for f in s["futures"]) and s["data_quality"]["sections"]["futures"] == "unusable"


def test_forecast_error_does_not_stop_the_snapshot(world, monkeypatch):
    monkeypatch.setattr(pilot.X, "walk_forward", lambda *a, **k: (_ for _ in ()).throw(ValueError("singular matrix")))
    assert world.go(PRE, initialize=True)[0] == 0
    s, = snaps(world); f = read_jsonl(world.public() / "ledgers/forecasts.jsonl")
    assert ok_macro(s) and len(f) == 12 and all(x["prediction"] is None and "forecast_generation_failed" in x["null_reason"] for x in f)


def test_grading_error_after_publication_is_not_a_failed_run(world, monkeypatch):
    monkeypatch.setattr(pilot, "grade", lambda *a, **k: (_ for _ in ()).throw(ValueError("x")))
    assert world.go(PRE, initialize=True)[0] == 0
    H = read_jsonl(world.public() / "ledgers/run_health.jsonl"); assert not any(h["status"] == "run_failed" for h in H)
    assert len(snaps(world)) == 1 and len(read_jsonl(world.public() / "ledgers/availability.jsonl")) == 1


def test_fallback_source_is_named(world):
    code, f, w = world.go(PRE, initialize=True); code, f, w = world.go(NEXT, vendor=lambda c: Broken(c, "down", (), ("VIX",))); assert code == 0
    r = read_jsonl(w / "private/observations/VIX.jsonl")[-1]; assert r["period"] == "2027-01-04" and (r["source"], r["source_id"]) == ("fred", "VIXCLS")
