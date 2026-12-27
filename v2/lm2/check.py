"""Checks a published feed from the outside, as a consumer would. A green GitHub run only says the script finished."""
import json
from pathlib import Path
from . import job, reader, snapshot
from .util import load_json, parse_utc, read_jsonl


def check(feed, expect_forecasts=False, snapshot_id=None):
    """[(name, passed, detail)] for the newest snapshot, or a named one."""
    feed = Path(feed); out = []; add = lambda n, ok, d="": out.append((n, bool(ok), str(d)))
    try:
        reader.check_feed(feed)
    except reader.FeedError as e:
        return [("feed is an LM2 feed", False, str(e))]
    add("feed is an LM2 feed", True); L = {n: read_jsonl(feed / f"ledgers/{n}.jsonl") for n in ("receipts", "availability", "forecasts", "run_health", "input_quality")}
    if not (feed / "latest.json").exists():
        return out + [("a snapshot exists", False, "nothing published yet; last run: " + (L["run_health"][-1]["status"] if L["run_health"] else "none"))]
    sid = snapshot_id or load_json(feed / "latest.json")["snapshot_id"]; row = lambda n: next((r for r in L[n] if r["snapshot_id"] == sid), None); rc = row("receipts"); s = load_json(feed / (rc["path"] if rc else load_json(feed / "latest.json")["path"]))
    add("a snapshot exists", True, sid); add("receipt recorded", rc)
    add("hash matches the content", snapshot.numeric_hash({k: v for k, v in s.items() if k != "numeric_hash"}) == s["public_numeric_hash"])
    try:
        snapshot.validate(s); add("snapshot satisfies the schema", True)
    except Exception as e:
        add("snapshot satisfies the schema", False, str(e)[:160])
    try:
        add("no licensed value is public", True, f"{job.scan_public(feed)} files scanned")
    except Exception as e:
        add("no licensed value is public", False, e)
    a = row("availability"); add("receipt availability confirmed", a, f"{a['delay_seconds']} s after the cutoff" if a else "")
    if s["session"] == "pre_us_open":
        add("available before 09:30 New York", a and a.get("on_time"), a["receipt_available_at"] if a else "")
    add("all four pillars have a score", all(p["condition"] is not None for p in s["pillars"].values()), {k: p["condition"] for k, p in s["pillars"].items()})
    add("Treasury ledger is current", s["data_quality"]["sections"]["flows"] == "ok", s["data_quality"]["sections"]["flows"]); q = row("input_quality")
    if q:
        for g, v in q["groups"].items():
            add(f"input group {g} is available", v["status"] in ("available", "delayed"), v["status"] + (": " + ", ".join(k for k, x in v.get("series", {}).items() if x["status"] == "delayed") + " one release behind, still used" if v["status"] == "delayed" else ""))
        bad = [k for g in q["groups"].values() for k, v in g.get("series", {}).items() if v["collected_this_run"] is False]; add("every source answered in this run", not bad and not any(v["error"] for v in q["groups"]["futures_prices"]["roots"].values()), ", ".join(bad))
    else:
        add("input quality recorded", False, "published before interface 2.1.0")
    if expect_forecasts and s["session"] == "pre_us_open":  # manual runs never issue forecasts
        f = [r for r in L["forecasts"] if r["snapshot_id"] == sid]; add("12 forecast rows recorded", len(f) == 12, len(f)); add("every null forecast has a reason", all(r["prediction"] is not None or r["null_reason"] for r in f))
        add("nulls are only due to short history", all(r["prediction"] is not None or r["null_reason"].startswith("insufficient_training_history") for r in f), sorted({r["null_reason"] for r in f if r["null_reason"]})[:3])
        add("trailing price inputs were available", all(not r.get("unavailable_inputs") for r in f if r["model"] == "M2_baseline"), {r["instrument"]: r.get("unavailable_inputs") for r in f if r["model"] == "M2_baseline"})
    h = [r for r in L["run_health"] if r["slot"] == "after_publication"]
    if h:
        add("09:30 prices collected after publication", h[-1]["status"] == "after_publication_ok", json.dumps(h[-1]["detail"].get("anchors", {}))[:300])
    return out


def text(rows):
    n = sum(not r[1] for r in rows)
    return "\n".join([f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{d}]" if d else "") for name, ok, d in rows] + ["", "All checks passed." if not n else f"{n} of {len(rows)} checks failed."])
