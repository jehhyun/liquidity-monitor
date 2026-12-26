"""Flat point-in-time feature table. Contains features only, never outcomes."""
import csv, sys
from pathlib import Path
from .util import load_json, read_jsonl


def rows(feed):
    feed = Path(feed); out = []
    for r in sorted(read_jsonl(feed / "ledgers/receipts.jsonl"), key=lambda x: (x["information_cutoff"], x["published_at"])):
        s = load_json(feed / r["path"])
        d = {"snapshot_id": s["snapshot_id"], "session": s["session"], "information_cutoff": s["information_cutoff"], "published_at": r["published_at"], "usable_until": s["usable_until"], "schema_version": s["schema_version"], "calculation_version": s["calculation_version"], "config_hash": s["config_hash"],
             "quality": s["data_quality"]["level"], "four_pillar_average": s["composites"]["four_pillar_average"], "regime": s["regime"]["state"], "regime_sessions": s["regime"]["sessions_in_state"]}
        for k, p in s["pillars"].items():
            d[k] = p["condition"]; d[f"{k}_percentile"] = p["percentile"]["value"]; d[f"{k}_coverage"] = p["data_quality"]["coverage"]
            for m, v in p["momentum"].items():
                d[f"{k}_{m}"] = v["value"]
            for c in p["components"]:
                d[f"z_{c['feature']}"] = c["z"]; d[f"pts_{c['feature']}"] = c["contribution_points"]
        for k, v in s["separate_indicators"].items():
            d[f"ind_{k}"] = v["value"]
        for k, v in s["net_liquidity"].items():
            d[k + "_b"] = v["value_b"]
        for k, w in s["flows"]["windows"].items():
            d[f"flow_{k}_known_net_b"] = w["known_net_private_liquidity_b"]; d[f"flow_{k}_complete"] = w["complete"]
        out.append(d)
    return out


def write(feed, fh):
    rs = rows(feed); cols = []
    for r in rs:
        cols += [c for c in r if c not in cols]
    w = csv.DictWriter(fh, cols, lineterminator="\n"); w.writeheader(); w.writerows(rs)
    return len(rs)
