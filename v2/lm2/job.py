"""One complete run, start to finish. The workflow calls only this, so tests exercise the same path.

Modes:  off               nothing runs
        collection_only   snapshots without forecasts; private inputs are not kept
        forecast          needs the private store. Any problem with it stops forecast publication"""
import argparse, json, os, re, shutil, subprocess, sys
from datetime import timedelta
from pathlib import Path
from . import cal, pilot, publish, snapshot, sources, vault
from .store import Store, registry
from .util import ROOT, atomic_write, config, iso, load_json, now, parse_utc, read_jsonl, sleep

ALLOWED = re.compile(r"^(feed\.json|schema\.json|latest\.json|history/\d{4}/\d\d/\d\d/[\w-]+\.json|ledgers/(receipts|availability|forecasts|outcomes|run_health)\.jsonl|observations/[A-Z0-9_]+\.jsonl)$")


class Unsafe(Exception):
    code = "public_safety_check_failed"


def scan_public(feed):
    """Refuse to publish if any file is unexpected or any licensed value is present."""
    feed = Path(feed); reg = registry(); n = 0
    for p in sorted(x for x in feed.rglob("*") if x.is_file()):
        rel = p.relative_to(feed).as_posix(); n += 1
        if not ALLOWED.match(rel):
            raise Unsafe(f"unexpected file {rel}")
        if rel.startswith("observations/"):
            s = reg.get(p.stem)
            if not s or (s["redistribution"] == "restricted" and any(r["value"] is not None for r in read_jsonl(p))):
                raise Unsafe(f"licensed values in {rel}")
        elif rel.startswith("history/"):
            s = load_json(p); lock = {k for k, v in reg.items() if v["redistribution"] == "restricted"}
            if s.get("view") != "public" or any(o["value"] is not None for o in s["observations"] if o["series_id"] in lock) or any(q["price"] is not None for q in s["futures"]) or \
               any(c[f] is not None for v in s["pillars"].values() for c in v["components"] if lock & set(c["series"]) for f in ("raw_value", "trailing_mean", "trailing_sd")):
                raise Unsafe(f"licensed values in {rel}")
        elif rel.startswith("ledgers/") and any(k == "price" or k.startswith("raw_") or k == "log_vix" for r in read_jsonl(p) for k in r):
            raise Unsafe(f"private field in {rel}")
    return n


# ---- public Git -----------------------------------------------------------
def git(repo, *x):
    return subprocess.run(["git", "-C", str(repo), *x], check=True, capture_output=True, text=True).stdout.strip()


class PublishFailed(Exception):
    code = "publish_failed"


def push(feed, branch, msg, wait=1.0):
    """Commit everything under feed, push without force and confirm the remote head. Returns (commit, confirmed_at)."""
    repo = git(feed, "rev-parse", "--show-toplevel"); br = git(feed, "branch", "--show-current")
    if br != branch:
        raise PublishFailed(f"feed is on branch {br!r}, expected {branch!r}")
    scan_public(feed); git(repo, "add", "-A", str(Path(feed).resolve()))
    if git(repo, "status", "--porcelain"):
        git(repo, "commit", "-q", "-m", msg)
    err = ""
    for i in range(4):
        try:
            git(repo, "push", "-q", "origin", f"HEAD:{br}")
            h = git(repo, "rev-parse", "HEAD")
            if git(repo, "ls-remote", "origin", f"refs/heads/{br}").split()[0] == h:
                return h, now()
            err = "remote head differs"
        except (subprocess.CalledProcessError, IndexError) as e:
            err = (getattr(e, "stderr", "") or "").strip()[-300:]
        sleep(wait * 2 ** i)
        try:
            git(repo, "pull", "-q", "--rebase", "origin", br)
        except subprocess.CalledProcessError:
            subprocess.run(["git", "-C", repo, "rebase", "--abort"], capture_output=True)
    raise PublishFailed(err)


def confirm_older(feed):
    """Receipts already on the remote when this run started, but never confirmed. The time used is now, which can only be too late, never too early."""
    have = {r["snapshot_id"] for r in read_jsonl(Path(feed) / "ledgers/availability.jsonl")}
    ids = [r["snapshot_id"] for r in read_jsonl(Path(feed) / "ledgers/receipts.jsonl") if r["snapshot_id"] not in have]
    return publish.availability(feed, ids, now(), "seen_on_remote_at_start_of_later_run")


def publish_feed(feed, branch, wait=1.0):
    """Three pushes: the snapshot, then its receipt, then the confirmed time at which the receipt was visible."""
    feed = Path(feed); have = {r["snapshot_id"] for r in read_jsonl(feed / "ledgers/receipts.jsonl")}
    todo = [load_json(p) for p in sorted(feed.glob("history/*/*/*/*.json")) if p.stem not in have]
    h, t = push(feed, branch, "feed: " + (", ".join(s["snapshot_id"] for s in todo) or "ledger update"), wait)
    if not todo:
        return {"published": [], "commit": h}
    for s in todo:
        publish.receipt(feed, s, t, {"type": "git_remote_head_confirmed", "commit": h, "branch": branch})
    h2, t2 = push(feed, branch, "feed: receipts", wait)
    publish.availability(feed, [s["snapshot_id"] for s in todo], t2, "receipt_commit_confirmed_on_remote:" + h2[:12])
    push(feed, branch, "feed: availability", wait)
    return {"published": [s["snapshot_id"] for s in todo], "commit": h, "data_confirmed_at": iso(t), "receipt_available_at": iso(t2)}


# ---- collection and snapshot ----------------------------------------------
def load_aux(private, cutoff):
    """Newest auxiliary payload of each kind received by the cutoff. Its age is judged later by flows.evidence."""
    best = {}
    for p in sorted((Path(private) / "aux").glob("*.json")) if (Path(private) / "aux").exists() else []:
        k = p.stem.split("-", 1)[1]; v = load_json(p)
        if parse_utc(v["received_at"]) <= parse_utc(cutoff) and (k not in best or v["received_at"] >= best[k]["received_at"]):
            best[k] = v
    return best


def collect(private, store, transport):
    rep, aux = sources.collect(store, transport); t = now().strftime("%Y%m%dT%H%M%SZ")
    for k, v in aux.items():
        atomic_write(Path(private) / "aux" / f"{t}-{k}.json", json.dumps(v))
    return sorted(f"{k}: {v['status']}" for k, v in rep.items() if v["status"] != "ok")


def make_snapshot(feed, private, store, cutoff, session, run_id, run_mode, problems=(), scheduled=None):
    snap = snapshot.build(store, cutoff, session, load_aux(private, cutoff), run_id, issued_from=Path(private) / "snapshots", run_mode=run_mode)
    pub = snapshot.redact(snap); snapshot.validate(pub); rel, new = publish.write_snapshot(feed, pub)
    if new:
        atomic_write(Path(private) / "snapshots" / f"{snap['snapshot_id']}.json", json.dumps(snap, indent=1))
    n = pilot.issue(feed, private, snap) if run_mode == "forecast" and config("flags.json")["issue_forecasts"] else 0
    moved = publish.update_latest(feed, pub, rel); atomic_write(Path(feed) / "schema.json", (ROOT.parent / "docs/v2/schema.json").read_text())
    publish.health(feed, run_id, session, scheduled, "computed" if new else "duplicate_noop", {"run_mode": run_mode, "latest_moved": moved, "forecast_rows": n, "quality": pub["data_quality"]["level"], "source_problems": list(problems)}, snap["snapshot_id"])
    return snap, n


def next_slot(within_minutes):
    t = now(); best = None
    for s in (x for x in config("schedule.json")["slots"] if x["active"]):
        for k in (0, 1):
            c = cal.slot_cutoff(s, (t + timedelta(days=k)).date().isoformat())
            if c and t - timedelta(minutes=1) <= c <= t + timedelta(minutes=within_minutes) and (best is None or c < best[1]):
                best = (s, c)
    return best


def mark_missed(feed):
    """Record scheduled slots in the past 48 hours that produced no snapshot."""
    t = now(); H = read_jsonl(Path(feed) / "ledgers/run_health.jsonl"); have = {r["run_id"] for r in H}; n = 0
    first = min((r["scheduled_at"] for r in H if r["scheduled_at"]), default=None)
    for s in (x for x in config("schedule.json")["slots"] if x["active"]):
        for k in range(3):
            c = cal.slot_cutoff(s, (t - timedelta(days=k)).date().isoformat())
            if first and c and parse_utc(first) < c < t - timedelta(minutes=45) and f"{s['id']}-{iso(c)}" not in have:
                n += publish.health(feed, f"{s['id']}-{iso(c)}-missed", s["id"], c, "missed")
    return n


def collect_anchors(private, transport):
    """Vendor bars -> 09:30 anchors for ES and NQ. Anchors count as live only from the first recorded forecast session."""
    P = Path(private); d = now().date().isoformat(); start = min((r["date"] for r in read_jsonl(P / "features.jsonl")), default=None); rep = {}
    for root in pilot.ROOTS:
        have = {(r["contract"], r["date"]) for r in read_jsonl(P / "anchors.jsonl")}
        for k in pilot.wanted_contracts(root, cal.on_or_before(d), have):
            sym = k["vendor_symbol"]
            try:
                b, t = transport.get("BARS_" + sym, f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=60d&interval=5m")
                rep[sym] = pilot.add_anchors(P, k["contract"], sources.parse_yahoo_bars(b), t, start)
            except (sources.Unavailable, KeyError, TypeError, ValueError) as e:
                rep[sym] = f"unavailable: {str(e)[:80]}"
    return rep


def run(feed, work, mode, branch="v2-data", vault_remote=None, vault_repo=None, initialize=False, seed=None, session=None, window=60, transport=None, wait=1.0):
    """Returns an exit code. feed must be a checkout of the public data branch; work is an empty folder for private files."""
    vb = "main" if branch == "v2-data" else f"test-{branch}"  # a test feed never touches production history
    feed, work = Path(feed), Path(work); private = work / "private"; rid = f"job-{iso(now())}"; say = lambda **k: print(json.dumps(k))
    if mode == "off" or os.environ.get("LM2_ENABLED", "1") in ("0", "false") or not config("flags.json")["enabled"]:
        say(status="off"); return 0
    if mode not in ("collection_only", "forecast"):
        say(status="error", code="unknown_mode"); return 2
    transport = transport or sources.Http(); publish.feed_marker(feed); confirm_older(feed)

    def discard():
        for c in (["checkout", "-q", "HEAD", "--", "."], ["clean", "-fdq", "."]):
            subprocess.run(["git", "-C", str(feed), *c], capture_output=True)  # an empty feed has nothing to restore

    def stop(code, detail, reset=False):
        """Drop this run's unpublished files, keep the last good archive, record the failure publicly."""
        if reset:
            discard()
        publish.feed_marker(feed); publish.health(feed, f"{rid}-{code}", session or "scheduled", None, code, {"message": str(detail)[:200], "run_mode": mode})
        try:
            push(feed, branch, f"feed: {code}", wait)
        except PublishFailed as e:
            say(status="error", code="publish_failed", detail=str(e))
        say(status="stopped", code=code, detail=str(detail)[:200]); return 3
    if mode == "forecast":
        try:
            if not vault_remote:
                raise vault.VaultUnreachable("no private repository configured")
            if vault_repo:
                vault.assert_private(vault_repo)
            info = vault.initialize(vault_remote, private, vb, seed) if initialize else vault.restore(vault_remote, private, vb)
            say(status="vault_ready", branch=vb, initialized=initialize, **{k: info[k] for k in ("version",)})
        except vault.VaultError as e:
            return stop(e.code, e)
    else:
        private.mkdir(parents=True, exist_ok=True)
    store = Store(private / "observations", feed / "observations"); store.hydrate(); store.sync_public()

    def save(tag):
        if mode == "forecast":
            vault.save(private, f"{rid}-{tag}", vb)
    try:
        made = None
        if session:
            bad = collect(private, store, transport); made = make_snapshot(feed, private, store, now(), session, rid, mode, bad)
        else:
            q = next_slot(window); slot_id = q and f"{q[0]['id']}-{iso(q[1])}"
            if q and not any(r["run_id"] == slot_id for r in read_jsonl(feed / "ledgers/run_health.jsonl")):
                s, c = q; sleep((c - timedelta(seconds=config("schedule.json")["collection_lead_seconds"]) - now()).total_seconds())
                bad = collect(private, store, transport); sleep((c - now()).total_seconds() + 1)
                made = make_snapshot(feed, private, store, c, s["id"], slot_id, mode, bad, c)
        if made:
            save("snapshot")  # private rows are safe before anything that depends on them becomes public
            say(status="published", scores={k: v["condition"] for k, v in made[0]["pillars"].items()}, forecast_rows=made[1], **publish_feed(feed, branch, wait))
        else:
            say(status="no_slot_due")
        after = {}
        if mode == "forecast":
            after["anchors"] = collect_anchors(private, transport); save("anchors"); after["graded"] = pilot.grade(feed, private)
        after["missed"] = mark_missed(feed); push(feed, branch, "feed: anchors, grades and health", wait); say(status="done", **after); return 0
    except vault.VaultError as e:
        return stop(e.code, e, reset=True)
    except PublishFailed as e:
        say(status="error", code=e.code, detail=str(e)); return 4
    except Unsafe as e:
        discard(); say(status="error", code=e.code, detail=str(e)); return 5
    except Exception as e:
        return stop("run_failed", f"{type(e).__name__}: {e}", reset=True)


def main(argv=None):
    p = argparse.ArgumentParser(prog="lm2-job"); E = os.environ.get
    p.add_argument("--feed", required=True); p.add_argument("--work", required=True); p.add_argument("--mode", default=E("LM2_MODE") or "off"); p.add_argument("--branch", default=E("LM2_FEED_BRANCH") or "v2-data")
    p.add_argument("--session", choices=["manual", "event"]); p.add_argument("--initialize-vault", action="store_true"); p.add_argument("--seed"); p.add_argument("--window", type=int, default=60)
    a = p.parse_args(argv); repo, tok, rem = E("LM2_VAULT_REPO"), E("LM2_VAULT_TOKEN"), E("LM2_VAULT_REMOTE")
    if repo and tok and not rem:
        rem = f"https://x-access-token:{tok}@github.com/{repo}.git"
    return run(a.feed, a.work, a.mode, a.branch, rem, repo, a.initialize_vault, a.seed, a.session, a.window)


if __name__ == "__main__":
    sys.exit(main())
