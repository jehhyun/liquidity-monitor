"""Long simulation, run by hand:  python -m v2.tests.sim_pilot

138 sessions from a cold start across the March and June 2027 rolls. It uses the real anchor collection, parsing, contract
selection, feature, forecast and grading code against the simulated vendor. Pillar scores are synthetic. Not a live result."""
import json, random, tempfile
from pathlib import Path
from v2.lm2 import cal, experiment as X, job, pilot, publish, util
from v2.lm2.util import read_jsonl
from .simvendor import FULL, Clock, Vendor

START, N = "2027-01-04", 138


def main(drop=(), outage=()):
    T = Path(tempfile.mkdtemp()); feed, priv = T / "feed", T / "p"; g = random.Random(1); first = {}; days = [START] + [cal.shift(START, i) for i in range(1, N)]
    c = Clock("2027-01-03T12:00:00Z"); util.CLOCK = c; v = Vendor(c, drop=drop); job.collect_anchors(priv, v)
    feats = [f["id"] for p in util.config("pillars.json")["pillars"].values() for f in p["features"]]
    for n, d in enumerate(days, 1):
        cut = pilot.local_to_utc(d, "09:20", "America/New_York"); c.t = cut; at = lambda s: (cut + pilot.timedelta(seconds=s))
        P = {k: {"condition": 50 + g.gauss(0, 10), "components": []} for k in ("liquidity", "credit", "inflation", "volatility")}
        P["liquidity"]["components"] = [{"feature": f, "raw_value": FULL["VIX"][cal.shift(d, -1)] if f == "vix_level" else g.gauss(0, 1)} for f in feats]
        s = {"snapshot_id": f"SIM-{d}", "session": "pre_us_open", "mode": "live", "information_cutoff": util.iso(cut), "computed_at": util.iso(cut), "config_hash": "sim", "pillar_config_version": "sim", "pillars": P, "composites": {"four_pillar_average": sum(p["condition"] for p in P.values()) / 4}}
        pilot.issue(feed, priv, s, at(5)); publish.receipt(feed, s, at(20), {}); publish.availability(feed, [s["snapshot_id"]], at(25), "simulated")
        for f in read_jsonl(feed / "ledgers/forecasts.jsonl")[-12:]:
            if f["prediction"] is not None:
                first.setdefault(f"{f['instrument']} {f['model']}", n)
        c.t = cal.session_close(d) + pilot.timedelta(minutes=30)
        if d not in outage:
            job.collect_anchors(priv, v)
        pilot.grade(feed, priv, c.now())
    r = pilot.readiness(priv, c.now()); o = read_jsonl(feed / "ledgers/outcomes.jsonl")
    res = {"sessions": N, "first_real_forecast_session": first, "contracts_stored": sorted({a["contract"] for a in read_jsonl(priv / "anchors.jsonl")}), "outcome_status": {k: sum(x["status"] == k for x in o) for k in sorted({x["status"] for x in o})},
           "readiness": {k: {x: y[x] for x in ("unbroken_lookback_sessions", "live_anchor_sessions", "missing_live_anchors", "eligible_training_rows")} for k, y in r.items()}}
    util.CLOCK = None; return res, feed, priv


if __name__ == "__main__":
    roll = "2027-03-15"
    for name, kw in (("clean", {}), ("collector down 3 days over the March roll", {"outage": (roll, cal.shift(roll, 1), cal.shift(roll, 2))}), ("vendor lacks both contracts for ES on roll day", {"drop": (("ESH27", roll), ("ESM27", roll))})):
        print(name); print(json.dumps(main(**kw)[0], indent=1))
