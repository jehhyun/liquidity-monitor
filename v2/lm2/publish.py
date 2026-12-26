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


def receipt(feed, snap, published_at, evidence):
    """published_at is when the public copy was confirmed, not when the job was scheduled or computed."""
    return append_jsonl(Path(feed) / "ledgers/receipts.jsonl", [{"snapshot_id": snap["snapshot_id"], "session": snap["session"], "information_cutoff": snap["information_cutoff"], "computed_at": snap["computed_at"], "published_at": iso(published_at),
                                                                "path": snap_path(snap["snapshot_id"]), "latency_seconds": int((parse_utc(published_at) - parse_utc(snap["information_cutoff"])).total_seconds()), "evidence": evidence}], "snapshot_id")


def health(feed, run_id, slot, scheduled_at, status, detail=None, snapshot_id=None):
    return append_jsonl(Path(feed) / "ledgers/run_health.jsonl", [{"run_id": run_id, "slot": slot, "scheduled_at": scheduled_at and iso(scheduled_at), "completed_at": iso(now()), "status": status, "snapshot_id": snapshot_id, "detail": detail}], "run_id")
