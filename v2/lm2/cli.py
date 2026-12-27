"""Local tools for LM2. Scheduled runs use job.py. Run from the repository root:  python -m v2.lm2.cli <command> --help"""
import argparse, json, os, sys
from pathlib import Path
from . import check, export, job, pilot, provider_audit, providers, publish, snapshot, sources, vault
from .store import Store
from .util import config, iso, load_json, now, parse_utc


def enabled():
    return os.environ.get("LM2_ENABLED", "1") not in ("0", "false") and config("flags.json")["enabled"]


def paths(a):
    feed = Path(a.feed); private = Path(a.private)
    store = Store(private / "observations", feed / "observations"); store.hydrate()
    return feed, private, store


def transport(a):
    return sources.Bundle(a.bundle) if a.bundle else sources.Http()


def cmd_collect(a):
    """Collect every source into the private store."""
    _, private, store = paths(a); print(json.dumps({"problems": job.collect(private, store, transport(a))}, indent=1))


def cmd_snapshot(a):
    """Build and validate one snapshot locally. Never issues forecasts."""
    feed, private, store = paths(a); publish.feed_marker(feed)
    rep = {}; bad = job.collect(private, store, transport(a), report=rep) if a.bundle or a.collect else []
    c = parse_utc(a.cutoff) if a.cutoff else now()
    if c > now():
        sys.exit("cutoff is in the future")
    s, _ = job.make_snapshot(feed, private, store, c, a.session, a.run_id or f"local-{iso(now())}", "collection_only", bad, report=rep)
    print(json.dumps({"snapshot_id": s["snapshot_id"], "problems": bad, "quality": s["data_quality"], "scores": {k: v["condition"] for k, v in s["pillars"].items()}, "regime": s["regime"]["state"]}, indent=1))


def cmd_publish(a):
    """Publish the feed in three confirmed steps: snapshot, receipt, availability."""
    if not config("flags.json")["publish"]:
        print("publishing disabled"); return
    try:
        publish.feed_marker(a.feed); job.confirm_older(a.feed); print(json.dumps(job.publish_feed(a.feed, a.branch, a.retry_wait)))
    except job.PublishFailed as e:
        publish.health(a.feed, f"publish-failed-{iso(now())}", "publish", None, "publish_failed", {"message": str(e)}); sys.exit(f"publish failed; no new receipt was confirmed: {e}")


def cmd_replay(a):
    """Rebuild a stored private snapshot and compare every number."""
    _, private, store = paths(a); old = load_json(private / "snapshots" / f"{a.snapshot_id}.json")
    new = snapshot.build(store, old["information_cutoff"], old["session"], job.load_aux(private, old["information_cutoff"]), old["run_id"], old["mode"], old["computed_at"], private / "snapshots", old["run_mode"])
    ok = new["snapshot_id"] == old["snapshot_id"] and new["numeric_hash"] == old["numeric_hash"]
    print(json.dumps({"snapshot_id": a.snapshot_id, "reproduced": ok, "stored_hash": old["numeric_hash"], "replayed_hash": new["numeric_hash"]}, indent=1)); sys.exit(0 if ok else 1)


def cmd_validate(a):
    """Check schema, hashes and the public-safety rules for every published file."""
    feed = Path(a.feed); n = 0
    for p in sorted(feed.glob("history/*/*/*/*.json")):
        s = load_json(p); snapshot.validate(s); n += 1
        if snapshot.numeric_hash({k: v for k, v in s.items() if k != "numeric_hash"}) != s["public_numeric_hash"]:
            sys.exit(f"hash mismatch: {p}")
    print(f"{n} snapshots valid; {job.scan_public(feed)} public files contain no licensed values")


def cmd_history(a):
    """Diagnostic: recalculated scores for past sessions under a named vintage basis."""
    from .pillars import BASIS, Engine
    _, _, store = paths(a); h, _ = Engine(store, a.cutoff or now(), basis=a.basis).history(a.sessions)
    print(json.dumps({"basis": a.basis, "meaning": BASIS[a.basis], "valid_for_live_evaluation": False, "sessions": [{"date": d, **s} for d, s in h]}, indent=1))


def cmd_grade(a):
    """Grade matured forecasts."""
    print("outcomes appended:", pilot.grade(a.feed, a.private))


def cmd_export(a):
    """Flat table of snapshots that were available, features only."""
    if a.out == "-":
        export.write(a.feed, sys.stdout, a.log, a.as_of)
    else:
        with open(a.out, "w", newline="") as f:
            print("rows", export.write(a.feed, f, a.log, a.as_of))


def cmd_report(a):
    """Cohort, readiness and matched-date evaluation."""
    print(pilot.report(a.feed, a.private if Path(a.private).exists() else None))


def cmd_check(a):
    """Check a published feed from the outside: PASS or FAIL per item. Exit code 1 if anything fails."""
    r = check.check(a.feed, a.forecasts, a.snapshot_id); print(check.text(r)); sys.exit(0 if all(x[1] for x in r) else 1)


def cmd_provider_audit(a):
    """Measure the futures vendor: coverage, opening bars, delay and retention. Prints no prices."""
    print(json.dumps(provider_audit.audit(providers.active(), transport(a), now().date().isoformat()), indent=1))


def cmd_vault(a):
    """Create, restore, check or save the private store."""
    try:
        r = {"init": lambda: vault.initialize(a.remote, a.private, seed=a.seed), "restore": lambda: vault.restore(a.remote, a.private), "verify": lambda: vault.verify(a.private), "save": lambda: vault.save(a.private, f"local-{iso(now())}")}[a.action]()
        print(json.dumps(r))
    except vault.VaultError as e:
        print(json.dumps({"error": e.code, "detail": str(e)})); sys.exit(3)


def main(argv=None):
    p = argparse.ArgumentParser(prog="lm2"); p.add_argument("--feed", default=os.environ.get("LM2_FEED", "feed")); p.add_argument("--private", default=os.environ.get("LM2_PRIVATE", "v2_private"))
    s = p.add_subparsers(dest="cmd", required=True)
    def add(n, fn, *args):
        q = s.add_parser(n, help=fn.__doc__); q.set_defaults(fn=fn)
        for x, kw in args:
            q.add_argument(x, **kw)
    B = ("--bundle", {"help": "recorded source responses (JSON) instead of live HTTP"})
    add("collect", cmd_collect, B)
    add("snapshot", cmd_snapshot, B, ("--collect", {"action": "store_true"}), ("--cutoff", {}), ("--session", {"default": "manual"}), ("--run-id", {}))
    add("publish", cmd_publish, ("--branch", {"default": "v2-data"}), ("--retry-wait", {"type": float, "default": 1.0}))
    add("replay", cmd_replay, ("snapshot_id", {})); add("validate", cmd_validate)
    add("history", cmd_history, ("--basis", {"default": "as_known", "choices": ["as_known", "current_vintage"]}), ("--sessions", {"type": int, "default": 60}), ("--cutoff", {}))
    add("grade", cmd_grade); add("export", cmd_export, ("--out", {"default": "-"}), ("--log", {"help": "your first-seen log"}), ("--as-of", {})); add("report", cmd_report)
    add("check-feed", cmd_check, ("--forecasts", {"action": "store_true", "help": "the run was in forecast mode"}), ("--snapshot-id", {})); add("provider-audit", cmd_provider_audit, B)
    add("vault", cmd_vault, ("action", {"choices": ["init", "restore", "verify", "save"]}), ("--remote", {}), ("--seed", {}))
    a = p.parse_args(argv)
    if not enabled():
        print("LM2 is disabled; nothing was done"); return 0
    a.fn(a); return 0


if __name__ == "__main__":
    sys.exit(main())
