"""Immutable snapshots, atomic latest pointer, publication receipts and run health."""
import json, os
from pathlib import Path
from .util import append_jsonl, atomic_write, canonical, iso, load_json, now, parse_utc, read_jsonl


def snap_path(sid):
    return f"history/{sid[:4]}/{sid[4:6]}/{sid[6:8]}/{sid}.json"


def write_snapshot(feed, snap, validator=None):
    """Returns (relative path, created). An identical retry is a no-op. A different payload under one ID is refused."""
    feed = Path(feed)
    if validator:
        validator(snap)
    rel = snap_path(snap["snapshot_id"]); p = feed / rel
    if p.exists():
        old = load_json(p)
        if old.get("public_numeric_hash") != snap.get("public_numeric_hash"):
            raise ValueError("snapshot id exists with different numbers")
        return rel, False
    atomic_write(p, json.dumps(snap, indent=1, ensure_ascii=False, allow_nan=False) + "\n")
    os.chmod(p, 0o644)
    return rel, True


def update_latest(feed, snap, rel):
    """Move the pointer only forward in information cutoff."""
    feed = Path(feed); p = feed / "latest.json"
    if p.exists():
        cur = load_json(p)
        if parse_utc(cur["information_cutoff"]) >= parse_utc(snap["information_cutoff"]):
            return False
    atomic_write(p, json.dumps({"schema_version": snap["schema_version"], "snapshot_id": snap["snapshot_id"], "path": rel, "session": snap["session"], "information_cutoff": snap["information_cutoff"], "computed_at": snap["computed_at"],
                                "usable_until": snap["usable_until"], "degraded_until": snap["degraded_until"], "data_quality_level": snap["data_quality"]["level"], "public_numeric_hash": snap["public_numeric_hash"]}, indent=1) + "\n")
    return True


def feed_marker(feed):
    """Identifies a valid feed, so an empty new feed can be told apart from a wrong address."""
    from . import INTERFACE_VERSION
    p = Path(feed) / "feed.json"
    if not p.exists() or load_json(p).get("interface_version") != INTERFACE_VERSION:
        atomic_write(p, json.dumps({"format": "lm2-feed", "interface_version": INTERFACE_VERSION}) + "\n")


def receipt(feed, snap, data_confirmed_at, evidence):
    """Written after the snapshot itself is confirmed on the remote. Consumers cannot see this line until a second push lands."""
    return append_jsonl(Path(feed) / "ledgers/receipts.jsonl", [{"snapshot_id": snap["snapshot_id"], "session": snap["session"], "information_cutoff": snap["information_cutoff"], "computed_at": snap["computed_at"], "data_confirmed_at": iso(data_confirmed_at),
                                                                "path": snap_path(snap["snapshot_id"]), "evidence": evidence}], "snapshot_id")


def availability(feed, ids, receipt_available_at, method):
    """When the receipt itself was confirmed on the remote: the earliest time a consumer could have used the snapshot.

    This line is published later still. It exists for replay and grading, not for live reads."""
    rec = {r["snapshot_id"]: r for r in read_jsonl(Path(feed) / "ledgers/receipts.jsonl")}
    from .futures import anchor_time

    def due(i):
        """Only the pre-open slot has a deadline: 09:30 New York on the day of its cutoff."""
        dl = anchor_time(rec[i]["information_cutoff"][:10]) if rec[i]["session"] == "pre_us_open" else None
        return {"deadline": iso(dl), "on_time": None if dl is None else parse_utc(receipt_available_at) < dl}
    return append_jsonl(Path(feed) / "ledgers/availability.jsonl", [{"snapshot_id": i, "receipt_available_at": iso(receipt_available_at), "delay_seconds": int((parse_utc(receipt_available_at) - parse_utc(rec[i]["information_cutoff"])).total_seconds()), "method": method, **due(i)} for i in ids if i in rec], "snapshot_id")


def health(feed, run_id, slot, scheduled_at, status, detail=None, snapshot_id=None):
    return append_jsonl(Path(feed) / "ledgers/run_health.jsonl", [{"run_id": run_id, "slot": slot, "scheduled_at": scheduled_at and iso(scheduled_at), "completed_at": iso(now()), "status": status, "snapshot_id": snapshot_id, "detail": detail}], "run_id")
