#!/usr/bin/env python3
"""Reference reader for downstream systems. Standard library only; copy this one file.

Live:    python reader.py --feed DIR --live --log seen.jsonl
Replay:  python reader.py --feed DIR --as-of 2027-01-05T14:30:00Z [--log seen.jsonl]

A snapshot counts at time T only if a consumer could have used it by T:
  first_seen_at          recorded by YOUR system in the log. Always preferred.
  receipt_available_at   the publisher's own check that the receipt was on the remote. Used when you have no log.
data_confirmed_at, computed_at and information_cutoff are never enough."""
import argparse, json, os, sys, urllib.error, urllib.request
from datetime import datetime, timezone
from pathlib import Path

DEFAULT = "https://raw.githubusercontent.com/jehhyun/liquidity-monitor/v2-data/feed"


class FeedError(Exception):
    """Transport failure, wrong address or malformed file. Never treated as 'no data'."""


def _utc(s):
    d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if d.tzinfo is None:
        raise ValueError("as-of time needs a UTC offset")
    return d.astimezone(timezone.utc)


def _iso(d):
    return d.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _get(feed, rel):
    """File text, or None if the file does not exist. Any other failure raises."""
    if str(feed).startswith("http"):
        try:
            return urllib.request.urlopen(f"{feed}/{rel}", timeout=30).read().decode("utf-8")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise FeedError(f"{rel}: HTTP {e.code}") from e
        except OSError as e:
            raise FeedError(f"{rel}: {e}") from e
    p = Path(feed) / rel
    try:
        return p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as e:
        raise FeedError(f"{rel}: {e}") from e


def _json(text, rel):
    try:
        return json.loads(text)
    except ValueError as e:
        raise FeedError(f"{rel}: malformed JSON: {e}") from e


def _rows(feed, rel, need):
    t = _get(feed, rel); out = []
    for i, line in enumerate((t or "").splitlines(), 1):
        if line.strip():
            r = _json(line, f"{rel} line {i}")
            if not isinstance(r, dict) or any(k not in r for k in need):
                raise FeedError(f"{rel} line {i}: missing {need}")
            out.append(r)
    return out


def check_feed(feed):
    t = _get(feed, "feed.json")
    if t is None:
        raise FeedError("feed.json not found: wrong address, or not an LM2 feed")
    m = _json(t, "feed.json")
    if m.get("format") != "lm2-feed" or not str(m.get("interface_version", "")).startswith("2."):
        raise FeedError(f"unsupported feed: {m}")
    return m


def receipts(feed):
    return _rows(feed, "ledgers/receipts.jsonl", ("snapshot_id", "information_cutoff", "path"))


def observe(feed, log, now=None):
    """Append first_seen_at for every receipt visible right now and not logged before. Returns the new rows."""
    check_feed(feed); t = now or datetime.now(timezone.utc); p = Path(log); have = {r["snapshot_id"] for r in _rows(p.parent, p.name, ("snapshot_id", "first_seen_at"))}
    new = [{"snapshot_id": r["snapshot_id"], "first_seen_at": _iso(t), "feed": str(feed)} for r in receipts(feed) if r["snapshot_id"] not in have]
    if new:
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write("".join(json.dumps(r) + "\n" for r in new)); f.flush(); os.fsync(f.fileno())
    return new


def availability(feed, log=None):
    """snapshot_id -> (time, basis). The consumer's own log wins; without a log the publisher's check is used."""
    if log:
        p = Path(log)
        return {r["snapshot_id"]: (_utc(r["first_seen_at"]), "consumer_first_seen") for r in _rows(p.parent, p.name, ("snapshot_id", "first_seen_at"))}
    return {r["snapshot_id"]: (_utc(r["receipt_available_at"]), "publisher_receipt_check") for r in _rows(feed, "ledgers/availability.jsonl", ("snapshot_id", "receipt_available_at"))}


def _none(why, basis=None):
    return {"snapshot": None, "usability": "none", "reason": why, "age_seconds": None, "available_at": None, "availability_basis": basis}


def read_as_of(feed, as_of, log=None):
    """Newest snapshot that was usable at as_of. usability: usable | degraded | unusable | none."""
    t = _utc(as_of) if isinstance(as_of, str) else as_of.astimezone(timezone.utc)
    check_feed(feed); rec = receipts(feed)
    if not rec:
        return _none("no_snapshot_published_yet")
    av = availability(feed, log)
    ok = [r for r in rec if r["snapshot_id"] in av and av[r["snapshot_id"]][0] <= t and _utc(r["information_cutoff"]) <= t]
    if not ok:
        unk = [r for r in rec if r["snapshot_id"] not in av and _utc(r["information_cutoff"]) <= t]
        return _none("availability_not_confirmed" if unk else "no_snapshot_available_by_then", "consumer_first_seen" if log else "publisher_receipt_check")
    r = max(ok, key=lambda x: (x["information_cutoff"], av[x["snapshot_id"]][0]))
    text = _get(feed, r["path"])
    if text is None:
        raise FeedError(f"{r['path']}: listed in receipts but not found")
    s = _json(text, r["path"]); at, basis = av[r["snapshot_id"]]
    u = "usable" if t <= _utc(s["usable_until"]) else "degraded" if t <= _utc(s["degraded_until"]) else "unusable"
    why = None if u == "usable" else "snapshot_older_than_policy"; q = s["data_quality"]["level"]
    if q == "unusable":
        u, why = "unusable", "all_pillars_unavailable"
    elif q == "degraded" and u == "usable":
        u, why = "degraded", "see data_quality.reasons"
    return {"snapshot": s, "usability": u, "reason": why, "age_seconds": int((t - _utc(s["information_cutoff"])).total_seconds()), "available_at": _iso(at), "availability_basis": basis}


def read_live(feed, log):
    """Read now, recording first-seen times first. Use this in production so later replays match what you really had."""
    now = datetime.now(timezone.utc); observe(feed, log, now)
    return read_as_of(feed, now, log)


if __name__ == "__main__":
    a = argparse.ArgumentParser(); a.add_argument("--feed", default=DEFAULT); a.add_argument("--as-of"); a.add_argument("--live", action="store_true"); a.add_argument("--log"); a.add_argument("--full", action="store_true")
    x = a.parse_args()
    if x.live == bool(x.as_of) or (x.live and not x.log):
        a.error("use --live with --log, or --as-of")
    try:
        r = read_live(x.feed, x.log) if x.live else read_as_of(x.feed, x.as_of, x.log)
    except FeedError as e:
        print(json.dumps({"error": str(e)})); sys.exit(2)
    if not x.full and r["snapshot"]:
        s = r["snapshot"]
        r["snapshot"] = {"snapshot_id": s["snapshot_id"], "information_cutoff": s["information_cutoff"], "scores": {k: v["condition"] for k, v in s["pillars"].items()}, "regime": s["regime"]["state"], "data_quality": s["data_quality"]}
    json.dump(r, sys.stdout, indent=1); print()
