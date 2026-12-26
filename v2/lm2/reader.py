#!/usr/bin/env python3
"""Reference reader for downstream systems. Standard library only; copy this one file.

    python reader.py --feed PATH_OR_URL --as-of 2027-01-05T14:30:00Z

A snapshot is eligible only if its publication receipt is at or before the requested time."""
import argparse, json, sys, urllib.request
from datetime import datetime, timezone
from pathlib import Path

DEFAULT = "https://raw.githubusercontent.com/jehhyun/liquidity-monitor/v2-data/feed"


def _utc(s):
    d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if d.tzinfo is None:
        raise ValueError("as-of time needs a UTC offset")
    return d.astimezone(timezone.utc)


def _get(feed, rel):
    if str(feed).startswith("http"):
        return urllib.request.urlopen(f"{feed}/{rel}", timeout=30).read().decode("utf-8")
    return (Path(feed) / rel).read_text(encoding="utf-8")


def read_as_of(feed, as_of, max_status="degraded"):
    """Returns {snapshot, usability, age_seconds, published_at, reason}. usability: usable | degraded | unusable | none."""
    t = _utc(as_of) if isinstance(as_of, str) else as_of.astimezone(timezone.utc)
    rec = [json.loads(x) for x in _get(feed, "ledgers/receipts.jsonl").splitlines() if x.strip()]
    ok = [r for r in rec if _utc(r["published_at"]) <= t and _utc(r["information_cutoff"]) <= t]
    if not ok:
        return {"snapshot": None, "usability": "none", "age_seconds": None, "published_at": None, "reason": "no_snapshot_published_by_then"}
    r = max(ok, key=lambda x: (x["information_cutoff"], x["published_at"]))
    s = json.loads(_get(feed, r["path"]))
    u = "usable" if t <= _utc(s["usable_until"]) else "degraded" if t <= _utc(s["degraded_until"]) else "unusable"
    why = None if u == "usable" else "snapshot_older_than_policy"
    q = s["data_quality"]["level"]
    if q == "unusable":
        u, why = "unusable", "all_pillars_unavailable"
    elif q == "degraded" and u == "usable":
        u, why = "degraded", "some_inputs_or_pillars_unavailable"
    return {"snapshot": s, "usability": u, "age_seconds": int((t - _utc(s["information_cutoff"])).total_seconds()), "published_at": r["published_at"], "reason": why}


if __name__ == "__main__":
    a = argparse.ArgumentParser(); a.add_argument("--feed", default=DEFAULT); a.add_argument("--as-of", required=True); a.add_argument("--full", action="store_true")
    x = a.parse_args(); r = read_as_of(x.feed, x.as_of)
    if not x.full and r["snapshot"]:
        s = r["snapshot"]
        r["snapshot"] = {"snapshot_id": s["snapshot_id"], "information_cutoff": s["information_cutoff"], "scores": {k: v["condition"] for k, v in s["pillars"].items()}, "regime": s["regime"]["state"], "data_quality": s["data_quality"]}
    json.dump(r, sys.stdout, indent=1); print()
