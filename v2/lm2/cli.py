"""Command line for LM2. Run from the repository root:  python -m v2.lm2.cli <command> --help"""
import argparse, json, os, subprocess, sys, time
from datetime import timedelta
from pathlib import Path
from . import cal, export, pilot, publish, snapshot, sources
from .store import Store
from .util import ROOT, append_jsonl, atomic_write, config, iso, load_json, now, parse_utc, read_jsonl, sha


def enabled():
    return os.environ.get("LM2_ENABLED", "1") not in ("0", "false") and config("flags.json")["enabled"]


def paths(a):
    feed = Path(a.feed); private = Path(a.private)
    store = Store(private / "observations", feed / "observations"); store.hydrate()
    return feed, private, store


def save_aux(private, aux, stamp):
    for k, v in aux.items():
        atomic_write(private / "aux" / f"{stamp}-{k}.json", json.dumps(v))


def load_aux(private, cutoff):
    """Newest auxiliary payload of each kind received by the cutoff."""
    best = {}
    for p in sorted((private / "aux").glob("*.json")) if (private / "aux").exists() else []:
        k = p.stem.split("-", 1)[1]; v = load_json(p)
        if parse_utc(v["received_at"]) <= parse_utc(cutoff) and (k not in best or v["received_at"] >= best[k]["received_at"]):
            best[k] = v
    return best


def do_collect(a, private, store):
    tr = sources.Bundle(a.bundle) if a.bundle else sources.Http()
    rep, aux = sources.collect(store, tr)
    save_aux(private, aux, now().strftime("%Y%m%dT%H%M%SZ"))
    bad = {k: v for k, v in rep.items() if v["status"] != "ok"}
    print(json.dumps({"sources_ok": len(rep) - len(bad), "problems": bad}, indent=1))
    return rep


def emit(a, feed, private, store, cutoff, session, run_id, scheduled=None):
    snap = snapshot.build(store, cutoff, session, load_aux(private, cutoff), run_id)
    pub = snapshot.redact(snap)
    snapshot.validate(pub)
    rel, new = publish.write_snapshot(feed, pub)
    atomic_write(private / "snapshots" / f"{snap['snapshot_id']}.json", json.dumps(snap, indent=1))
    n = pilot.issue(feed, private, snap) if config("flags.json")["issue_forecasts"] else 0
    moved = publish.update_latest(feed, pub, rel)
    atomic_write(feed / "schema.json", (ROOT.parent / "docs/v2/schema.json").read_text())
    publish.health(feed, run_id, session, scheduled, "computed" if new else "duplicate_noop", {"latest_moved": moved, "forecasts_issued": n, "quality": pub["data_quality"]["level"]}, snap["snapshot_id"])
    print(json.dumps({"snapshot_id": snap["snapshot_id"], "created": new, "latest_moved": moved, "forecasts_issued": n, "quality": pub["data_quality"], "scores": {k: v["condition"] for k, v in snap["pillars"].items()}, "regime": snap["regime"]["state"]}, indent=1))
    return snap


def cmd_collect(a):
    _, private, store = paths(a); do_collect(a, private, store)


def cmd_snapshot(a):
    feed, private, store = paths(a)
    if a.bundle or a.collect:
        do_collect(a, private, store)
    c = parse_utc(a.cutoff) if a.cutoff else now()
    if c > now():
        sys.exit("cutoff is in the future")
    emit(a, feed, private, store, c, a.session, a.run_id or f"manual-{iso(now())}")


def next_slot(within_minutes):
    t = now(); best = None
    for s in config("schedule.json")["slots"]:
        for k in (0, 1):
            d = (t + timedelta(days=k)).date().isoformat(); c = cal.slot_cutoff(s, d)
            if c and t - timedelta(minutes=1) <= c <= t + timedelta(minutes=within_minutes) and (best is None or c < best[1]):
                best = (s, c)
    return best


def cmd_run_due(a):
    """Find the next slot within the window, collect just before its cutoff, then compute. Missed slots are never backdated."""
    feed, private, store = paths(a); q = next_slot(a.window)
    if not q:
        print("no slot due"); return
    s, c = q; rid = f"{s['id']}-{iso(c)}"
    if any(r["run_id"] == rid and r["status"] == "computed" for r in read_jsonl(feed / "ledgers/run_health.jsonl")):
        print("already done"); return
    lead = config("schedule.json")["collection_lead_seconds"]
    time.sleep(max(0, (c - timedelta(seconds=lead) - now()).total_seconds()))
    try:
        do_collect(a, private, store)
        time.sleep(max(0, (c - now()).total_seconds() + 1))
        emit(a, feed, private, store, c, s["id"], rid, c)
    except Exception as e:
        publish.health(feed, rid + "-failed-" + iso(now()), s["id"], c, "failed", f"{type(e).__name__}: {str(e)[:300]}")
        raise


def cmd_mark_missed(a):
    """Record scheduled slots in the past 48 hours that produced no snapshot."""
    feed, *_ = paths(a); t = now(); have = {r["run_id"] for r in read_jsonl(feed / "ledgers/run_health.jsonl")}; n = 0
    first = min((r["scheduled_at"] for r in read_jsonl(feed / "ledgers/run_health.jsonl") if r["scheduled_at"]), default=None)
    for s in config("schedule.json")["slots"]:
        for k in range(3):
            c = cal.slot_cutoff(s, (t - timedelta(days=k)).date().isoformat())
            if first and c and parse_utc(first) < c < t - timedelta(minutes=45) and f"{s['id']}-{iso(c)}" not in have:
                n += publish.health(feed, f"{s['id']}-{iso(c)}-missed", s["id"], c, "missed")
    print("missed slots recorded:", n)


def git(repo, *x):
    return subprocess.run(["git", "-C", str(repo), *x], check=True, capture_output=True, text=True).stdout.strip()


def cmd_publish(a):
    """Commit and push the feed, confirm it on the remote, then append receipts with the confirmed time."""
    feed = Path(a.feed)
    if not config("flags.json")["publish"]:
        print("publishing disabled"); return
    repo = git(feed, "rev-parse", "--show-toplevel"); br = git(feed, "branch", "--show-current")
    if br != a.branch:
        sys.exit(f"refusing to publish: feed is on branch {br!r}, expected {a.branch!r}")
    have = {r["snapshot_id"] for r in read_jsonl(feed / "ledgers/receipts.jsonl")}
    todo = [load_json(p) for p in sorted(feed.glob("history/*/*/*/*.json")) if p.stem not in have]

    def push(msg):
        git(repo, "add", "-A", str(feed.resolve()))
        if git(repo, "status", "--porcelain"):
            git(repo, "commit", "-q", "-m", msg)
        err = ""
        for i in range(4):
            try:
                git(repo, "push", "-q", "origin", f"HEAD:{br}"); break
            except subprocess.CalledProcessError as e:
                err = (e.stderr or "").strip()[-300:]
                time.sleep(a.retry_wait * 2 ** i)
                try:
                    git(repo, "pull", "-q", "--rebase", "origin", br)
                except subprocess.CalledProcessError:
                    pass
        else:
            publish.health(feed, f"publish-failed-{iso(now())}", "publish", None, "publish_failed", err)
            sys.exit(f"publish failed; the public feed is unchanged and no receipt was written: {err}")
        head = git(repo, "rev-parse", "HEAD"); remote = git(repo, "ls-remote", "origin", f"refs/heads/{br}").split()[0]
        if head != remote:
            raise RuntimeError("remote does not show the pushed commit")
        return head
    h = push("feed: " + (", ".join(s["snapshot_id"] for s in todo) or "ledger update"))
    t = now()
    for s in todo:
        publish.receipt(feed, s, t, {"type": "git_remote_head_confirmed", "commit": h, "branch": br})
    if todo:
        push("feed: publication receipts")
    print(json.dumps({"published": [s["snapshot_id"] for s in todo], "commit": h, "confirmed_at": iso(t)}))


def cmd_replay(a):
    """Rebuild a stored private snapshot from the store and compare every number."""
    _, private, store = paths(a); p = private / "snapshots" / f"{a.snapshot_id}.json"; old = load_json(p)
    new = snapshot.build(store, old["information_cutoff"], old["session"], load_aux(private, old["information_cutoff"]), old["run_id"], old["mode"], old["computed_at"])
    ok = new["snapshot_id"] == old["snapshot_id"] and new["numeric_hash"] == old["numeric_hash"]
    print(json.dumps({"snapshot_id": a.snapshot_id, "reproduced": ok, "stored_hash": old["numeric_hash"], "replayed_hash": new["numeric_hash"]}, indent=1)); sys.exit(0 if ok else 1)


def cmd_validate(a):
    feed = Path(a.feed); n = 0
    for p in sorted(feed.glob("history/*/*/*/*.json")):
        s = load_json(p); snapshot.validate(s)
        if snapshot.numeric_hash({k: v for k, v in s.items() if k != "numeric_hash"}) != s["public_numeric_hash"]:
            sys.exit(f"hash mismatch: {p}")
        n += 1
    l = load_json(feed / "latest.json"); assert (feed / l["path"]).exists()
    print(f"{n} snapshots valid; latest -> {l['snapshot_id']}")


def cmd_anchors(a):
    """Collect 09:30 ET anchors for ES and NQ: the active contract and the next one, so rolls can be matched."""
    _, private, _ = paths(a); tr = sources.Bundle(a.bundle) if a.bundle else sources.Http(); d = now().date().isoformat(); n = 0
    for root in ("ES", "NQ"):
        sp = config("futures.json")["roots"][root]
        for k in {cal.active_contract(root, sp, cal.shift(d, -7))["contract"], cal.active_contract(root, sp, d)["contract"]}:
            sym = f"{k}.{sp['suffix']}"
            try:
                b, t = tr.get("BARS_" + sym, f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range={a.range}&interval=5m")
                n += pilot.add_anchors(private, k, sources.parse_yahoo_bars(b), t, a.origin)
            except sources.Unavailable as e:
                print("unavailable", e)
    print("anchors added", n)


def cmd_grade(a):
    print("outcomes appended:", pilot.grade(a.feed, a.private))


def cmd_export(a):
    if a.out == "-":
        export.write(a.feed, sys.stdout)
    else:
        with open(a.out, "w", newline="") as f:
            print("rows", export.write(a.feed, f))


def cmd_report(a):
    print(pilot.report(a.feed))


def main(argv=None):
    p = argparse.ArgumentParser(prog="lm2"); p.add_argument("--feed", default=os.environ.get("LM2_FEED", "feed")); p.add_argument("--private", default=os.environ.get("LM2_PRIVATE", "v2_private"))
    s = p.add_subparsers(dest="cmd", required=True)
    def add(n, fn, *args):
        q = s.add_parser(n, help=(fn.__doc__ or "").split("\n")[0]); q.set_defaults(fn=fn)
        for x, kw in args:
            q.add_argument(x, **kw)
    B = ("--bundle", {"help": "recorded source responses (JSON) instead of live HTTP"})
    add("collect", cmd_collect, B)
    add("snapshot", cmd_snapshot, B, ("--collect", {"action": "store_true"}), ("--cutoff", {}), ("--session", {"default": "manual"}), ("--run-id", {}))
    add("run-due", cmd_run_due, B, ("--window", {"type": int, "default": 45}))
    add("mark-missed", cmd_mark_missed)
    add("publish", cmd_publish, ("--branch", {"default": "v2-data"}), ("--retry-wait", {"type": float, "default": 1.0}))
    add("replay", cmd_replay, ("snapshot_id", {}))
    add("validate", cmd_validate)
    add("anchors", cmd_anchors, B, ("--range", {"default": "5d"}), ("--origin", {"default": "live", "choices": ["live", "reconstructed"]}))
    add("grade", cmd_grade); add("export", cmd_export, ("--out", {"default": "-"})); add("report", cmd_report)
    a = p.parse_args(argv)
    if not enabled():
        print("LM2 is disabled; nothing was done"); return 0
    a.fn(a); return 0


if __name__ == "__main__":
    sys.exit(main())
