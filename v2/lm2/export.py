"""Flat point-in-time feature table. Contains features only, never outcomes.

Uses the same eligibility rule as reader.py: a row appears only if a consumer could have had the snapshot."""
import csv
from pathlib import Path
from . import reader
from .util import iso, load_json, parse_utc


def rows(feed, log=None, as_of=None):
    reader.check_feed(feed); feed = Path(feed); av = reader.availability(feed, log); out = []
    for r in sorted((r for r in reader.receipts(feed) if r["snapshot_id"] in av), key=lambda x: (x["information_cutoff"], av[x["snapshot_id"]][0])):
        at, basis = av[r["snapshot_id"]]
        if as_of and at > parse_utc(as_of):
            continue
        s = load_json(feed / r["path"])
        d = {"snapshot_id": s["snapshot_id"], "session": s["session"], "information_cutoff": s["information_cutoff"], "available_at": at.strftime("%Y-%m-%dT%H:%M:%S.%fZ"), "availability_basis": basis, "data_confirmed_at": r["data_confirmed_at"], "usable_until": s["usable_until"], "schema_version": s["schema_version"],
             "calculation_version": s["calculation_version"], "config_hash": s["config_hash"], "quality": s["data_quality"]["level"], **{f"quality_{k}": v for k, v in s["data_quality"]["sections"].items()}, "four_pillar_average": s["composites"]["four_pillar_average"], "regime": s["regime"]["state"], "regime_sessions": s["regime"]["sessions_in_state"]}
        for k, p in s["pillars"].items():
            d[k] = p["condition"]; d[f"{k}_percentile"] = p["percentile"]["value"]; d[f"{k}_coverage"] = p["data_quality"]["coverage"]
            for m, v in p["momentum"].items():
                d[f"{k}_{m}_recalculated"] = v["recalculated"]["value"]; d[f"{k}_{m}_issued"] = v["issued"]["value"]
            for c in p["components"]:
                d[f"z_{c['feature']}"] = c["z"]; d[f"pts_{c['feature']}"] = c["contribution_points"]
        for k, v in s["separate_indicators"].items():
            d[f"ind_{k}"] = v["value"]
        for k, v in s["net_liquidity"].items():
            d[k + "_b"] = v["value_b"]
        for k, w in s["flows"]["windows"].items():
            d[f"flow_{k}_announced_net_b"] = w["announced_net_settlement_b"]; d[f"flow_{k}_coverage"] = w["coverage"]["status"]
        out.append(d)
    return out


def write(feed, fh, log=None, as_of=None):
    rs = rows(feed, log, as_of); cols = []
    for r in rs:
        cols += [c for c in r if c not in cols]
    w = csv.DictWriter(fh, cols, lineterminator="\n"); w.writeheader(); w.writerows(rs)
    return len(rs)
