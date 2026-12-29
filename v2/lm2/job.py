"""One complete run, start to finish. The workflow calls only this, so tests exercise the same path.

Modes:  off               nothing runs
        collection_only   snapshots without forecasts; private inputs are not kept
        forecast          needs the private store. Any problem with it stops forecast publication"""
import argparse, json, os, re, shutil, subprocess, sys
from datetime import timedelta
from pathlib import Path
from . import cal, pilot, providers, publish, snapshot, sources, vault
from .store import Store, registry
from .util import ROOT, append_jsonl, atomic_write, config, iso, load_json, now, parse_utc, read_jsonl, sleep

ALLOWED = re.compile(r"^(feed\.json|schema\.json|latest\.json|history/\d{4}/\d\d/\d\d/[\w-]+\.json|ledgers/(receipts|availability|forecasts|outcomes|run_health|input_quality|model_fits)\.jsonl|observations/[A-Z0-9_]+\.jsonl)$")


WAIT_MINUTES = 300  # how early a job may arrive and still wait for its cutoff. GitHub ends a job after six hours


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
        elif rel.startswith("ledgers/") and any(_private_key(r) for r in read_jsonl(p)):
            raise Unsafe(f"private field in {rel}")
        if rel == "ledgers/model_fits.jsonl" and any(c.startswith(pilot.PRIVATE_FIT) and (r["training_means"][i] is not None or r["training_sds"][i] is not None) for r in read_jsonl(p) for i, c in enumerate(r["columns"])):
            raise Unsafe(f"licensed statistics in {rel}")
    return n


def _private_key(x):
    """True if a price, a raw input or log VIX appears as a field at any depth."""
    if isinstance(x, dict):
        return any(k in ("price", "log_vix") or k.startswith("raw_") or _private_key(v) for k, v in x.items())
    return isinstance(x, list) and any(_private_key(v) for v in x)


class Rewritten(Exception):
    code = "published_history_would_change"


def check_append_only(feed):
    """Compare with the last commit: snapshots are identical, ledgers and observations only grow, nothing disappears."""
    feed = Path(feed).resolve(); repo = Path(git(feed, "rev-parse", "--show-toplevel")).resolve(); base = feed.relative_to(repo).as_posix()
    if subprocess.run(["git", "-C", str(repo), "rev-parse", "-q", "--verify", "HEAD"], capture_output=True).returncode:
        return
    for line in git(repo, "diff", "--name-status", "--no-renames", "HEAD", "--", base).splitlines():
        st, name = line.split("\t", 1); rel = name[len(base) + 1:]
        if st == "A" or rel in ("latest.json", "schema.json", "feed.json") and st == "M":
            continue
        old = subprocess.run(["git", "-C", str(repo), "show", f"HEAD:{name}"], check=True, capture_output=True).stdout
        if st != "M" or rel.startswith("history/") or not (repo / name).read_bytes().startswith(old):
            raise Rewritten(rel)
    done = {r["snapshot_id"] for r in map(json.loads, _head(repo, f"{base}/ledgers/receipts.jsonl"))}; had = len(_head(repo, f"{base}/ledgers/forecasts.jsonl"))
    for r in read_jsonl(feed / "ledgers/forecasts.jsonl")[had:]:
        if r["snapshot_id"] in done:
            raise Rewritten(f"forecast {r['forecast_id']} added after its snapshot was confirmed")


def _head(repo, name):
    r = subprocess.run(["git", "-C", str(repo), "show", f"HEAD:{name}"], capture_output=True, text=True); return r.stdout.splitlines() if r.returncode == 0 else []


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
    scan_public(feed); check_append_only(feed); git(repo, "add", "-A", str(Path(feed).resolve()))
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


def collect(private, store, transport, futures_deadline=None, report=None):
    """Returns the list of problems. Pass a dict as report to receive the full per-source report."""
    rep, aux = sources.collect(store, transport, futures_deadline=futures_deadline); t = now().strftime("%Y%m%dT%H%M%SZ")
    for k, v in aux.items():
        atomic_write(Path(private) / "aux" / f"{t}-{k}.json", json.dumps(v))
    if report is not None:
        report.update(rep)
    return sorted(f"{k}: {v['status']}" for k, v in rep.items() if v["status"] != "ok")


def stage_status(report):
    """Collection outcome per stage: ok, partial or failed."""
    out = {}
    for name, groups in (("macro_collection", ("macro", "credit_spreads")), ("market_indicator_collection", ("vix", "move")), ("futures_price_collection", ("futures_prices",))):
        r = {k: v for k, v in report.items() if v["group"] in groups and k != "FUTURES"}; bad = sorted(k for k, v in r.items() if v["status"] != "ok"); n = len(config("futures.json")["roots"]) if groups == ("futures_prices",) else len(r)
        out[name] = {"status": "ok" if not bad else "failed" if len(bad) >= n else "partial", "failed": bad}
    return out


def make_snapshot(feed, private, store, cutoff, session, run_id, run_mode, problems=(), scheduled=None, report=None):
    snap = snapshot.build(store, cutoff, session, load_aux(private, cutoff), run_id, issued_from=Path(private) / "snapshots", run_mode=run_mode)
    pub = snapshot.redact(snap); snapshot.validate(pub); rel, new = publish.write_snapshot(feed, pub)
    if new:
        atomic_write(Path(private) / "snapshots" / f"{snap['snapshot_id']}.json", json.dumps(snap, indent=1))
    st = stage_status(report or {}) if report else {}; null = pub["data_quality"]["pillars_null"]
    st["pillar_calculation"] = {"status": "ok" if not null else "failed" if len(null) == 4 else "partial", "failed": null}
    n = 0
    if run_mode == "forecast" and config("flags.json")["issue_forecasts"]:
        try:
            n = pilot.issue(feed, private, snap); st["forecast_generation"] = {"status": "ok"}
        except Exception as e:  # the snapshot does not depend on this stage
            st["forecast_generation"] = {"status": "failed", "failed": [type(e).__name__]}
    fc = pilot.forecast_summary(feed, snap["snapshot_id"]) if n else None
    if fc and any(k.startswith(("forecast_generation_failed", "input_unavailable", "futures_provider")) for k in fc["null_reasons"]):
        st["forecast_generation"]["status"] = "partial" if fc["with_prediction"] else "null_with_reasons"
    append_jsonl(Path(feed) / "ledgers/input_quality.jsonl", [snapshot.input_quality(pub, store, report, st, fc)], "snapshot_id")
    moved = publish.update_latest(feed, pub, rel); atomic_write(Path(feed) / "schema.json", (ROOT.parent / "docs/v2/schema.json").read_text())
    publish.health(feed, run_id, session, scheduled, "computed" if new else "duplicate_noop", {"run_mode": run_mode, "latest_moved": moved, "forecast_rows": n, "quality": pub["data_quality"]["level"], "source_problems": list(problems), "stages": {k: v["status"] for k, v in st.items()}}, snap["snapshot_id"])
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


def collect_anchors(private, transport, deadline=None):
    """Provider bars -> 09:30 anchors for ES and NQ. Anchors count as live only from the first recorded forecast session."""
    P = Path(private); d = now().date().isoformat(); start = min((r["date"] for r in read_jsonl(P / "features.jsonl")), default=None); rep = {}
    prov, why = providers.attempt(providers.active)
    due = cal.on_or_before(d); due = due if now() >= pilot.futures.anchor_time(due) + timedelta(minutes=30) else cal.shift(due, -1)  # newest session whose opening price the vendor should have by now
    for root in pilot.ROOTS:
        have = {(r["contract"], r["date"]) for r in read_jsonl(P / "anchors.jsonl")}
        for k in pilot.wanted_contracts(root, cal.on_or_before(d), have):
            sym = k["vendor_symbol"]
            if prov is None or deadline and now() >= deadline:
                rep[sym] = {"status": "unavailable", "error": why or "skipped_deadline"}; continue
            r, e = providers.attempt(prov.bars, transport, k)
            if e:
                rep[sym] = {"status": "expired" if k["expiry"] and d > k["expiry"] else "unavailable", "error": e}; continue  # the vendor drops expired contracts; that is not a fault
            n = pilot.add_anchors(P, k["contract"], *r, start, prov.id); last = max((a for a in read_jsonl(P / "anchors.jsonl") if a["contract"] == k["contract"]), key=lambda a: a["date"], default={})
            rep[sym] = {"status": "ok" if k["contract"] != cal.active_contract(root, config("futures.json")["roots"][root], due)["contract"] or (last.get("date") or "") >= due else "latest_opening_missing", "new": n, "latest_session": last.get("date"), "observed_at": last.get("at"), "offset_seconds": last.get("offset_seconds")}
    return rep


def nothing_to_do(window):
    """Explain a next_slot run that found no cutoff to wait for, and say when to start the next one."""
    t = now(); c = min((c for s in config("schedule.json")["slots"] if s["active"] for k in range(8) for c in [cal.slot_cutoff(s, (t + timedelta(days=k)).date().isoformat())] if c and c > t), default=None)
    w = {"next_cutoff": iso(c), "start_between": [iso(c - timedelta(minutes=window - 5)), iso(c - timedelta(minutes=10))]} if c else {}
    m = f"Nothing was collected. No scheduled cutoff falls within the next {window} minutes. Next cutoff: {iso(c)}. Start the run between {w['start_between'][0]} and {w['start_between'][1]} (UTC)." if c else "Nothing was collected and no future cutoff was found."
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        print(f"::error::{m}")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as h:
            h.write(f"## LM2: no snapshot\n\n{m}\n")
    return w


def step_summary(feed, sid):
    """A plain result table on the GitHub run page. A green run is not proof that data arrived; this table is."""
    p = os.environ.get("GITHUB_STEP_SUMMARY")
    if not p:
        return
    q = next(r for r in read_jsonl(Path(feed) / "ledgers/input_quality.jsonl") if r["snapshot_id"] == sid); g = q["groups"]; f = q["forecasts"]; L = [f"## LM2 snapshot `{sid}`", "", "| Input | Status |", "|---|---|"] + [f"| {k} | {v['status']} |" for k, v in g.items()]
    L += ["", "| Stage | Result | Problems |", "|---|---|---|"] + [f"| {k} | {v['status']} | {', '.join(v.get('failed', [])) or '-'} |" for k, v in q["stages"].items()] + ["", f"Forecast rows: {f['rows']}, with a real prediction: {f['with_prediction']}." if f else "No forecasts in this run."]
    with open(p, "a", encoding="utf-8") as h:
        h.write("\n".join(L) + "\n")
    for k, v in g.items():
        if v["status"] != "available":
            print(f"::warning::{k} is {v['status']}")


def run(feed, work, mode, branch="v2-data", vault_remote=None, vault_repo=None, initialize=False, seed=None, session=None, window=WAIT_MINUTES, transport=None, wait=1.0):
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
    published = False
    try:
        made = None; report = {}
        if session:
            bad = collect(private, store, transport, now() + timedelta(seconds=60), report); made = make_snapshot(feed, private, store, now(), session, rid, mode, bad, report=report)
        else:
            q = next_slot(window)
            if q and q[1] - now() < timedelta(seconds=40) and not any(r["run_id"] == f"{q[0]['id']}-{iso(q[1])}" for r in read_jsonl(feed / "ledgers/run_health.jsonl")):
                q = None  # too little time to collect before the cutoff: a missed run, not a snapshot of old data
            slot_id = q and f"{q[0]['id']}-{iso(q[1])}"
            if q and not any(r["run_id"] == slot_id for r in read_jsonl(feed / "ledgers/run_health.jsonl")):
                s, c = q; sleep((c - timedelta(seconds=config("schedule.json")["collection_lead_seconds"]) - now()).total_seconds()); stop_at = c - timedelta(seconds=20)
                bad = collect(private, store, transport, stop_at, report)
                if mode == "forecast" and s["id"] == pilot.spec()["issue_slot"] and pilot.anchors_missing_before(private, c.date().isoformat()):
                    collect_anchors(private, transport, stop_at)  # second chance for yesterday's opening price; received before the cutoff or not used
                sleep((c - now()).total_seconds() + 1)
                made = make_snapshot(feed, private, store, c, s["id"], slot_id, mode, bad, c, report)
        if made:
            save("snapshot")  # private rows are safe before anything that depends on them becomes public
            res = publish_feed(feed, branch, wait); published = True
            say(status="published", scores={k: v["condition"] for k, v in made[0]["pillars"].items()}, forecast_rows=made[1], **res); step_summary(feed, made[0]["snapshot_id"])
        else:
            idle = not q  # q without a snapshot means another run already recorded this slot
            say(status="already_recorded", slot=slot_id) if q else say(status="no_slot_due", **nothing_to_do(window))
        after, failed = {}, {}
        if mode == "forecast" and (made or os.environ.get("GITHUB_EVENT_NAME") not in ("schedule", "push")):  # a spare scheduled start has nothing to add. Nothing below can undo or relabel what has been published
            for name, fn in (("anchors", lambda: collect_anchors(private, transport)), ("graded", lambda: pilot.grade(feed, private))):
                try:
                    after[name] = fn()
                except Exception as e:
                    failed[name] = type(e).__name__
                if name == "anchors":
                    save("anchors")
            ok = not failed and all(v["status"] in ("ok", "expired") for v in after.get("anchors", {}).values())
            publish.health(feed, f"{rid}-after", "after_publication", None, "after_publication_ok" if ok else "after_publication_degraded", {**after, "failed": failed}, made[0]["snapshot_id"] if made else None)
        after["missed"] = mark_missed(feed); push(feed, branch, "feed: anchors, grades and health", wait); say(status="done", **after, failed=failed)
        return 6 if not made and idle and os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch" else 0  # a person asked for a snapshot and did not get one. Scheduled pairs normally include one idle run
    except vault.VaultError as e:
        return stop(e.code, e, reset=True)
    except PublishFailed as e:
        say(status="error", code=e.code, detail=str(e)); return 4
    except (Unsafe, Rewritten) as e:
        discard(); say(status="error", code=e.code, detail=str(e)); return 5
    except Exception as e:
        return stop("run_failed_after_publication" if published else "run_failed", f"{type(e).__name__}: {e}", reset=True)


def main(argv=None):
    p = argparse.ArgumentParser(prog="lm2-job"); E = os.environ.get
    p.add_argument("--feed", required=True); p.add_argument("--work", required=True); p.add_argument("--mode", default=E("LM2_MODE") or "off"); p.add_argument("--branch", default=E("LM2_FEED_BRANCH") or "v2-data")
    p.add_argument("--session", choices=["manual", "event"]); p.add_argument("--initialize-vault", action="store_true"); p.add_argument("--seed"); p.add_argument("--window", type=int, default=WAIT_MINUTES)
    a = p.parse_args(argv); repo, tok, rem = E("LM2_VAULT_REPO"), E("LM2_VAULT_TOKEN"), E("LM2_VAULT_REMOTE")
    if repo and tok and not rem:
        rem = f"https://x-access-token:{tok}@github.com/{repo}.git"
    return run(a.feed, a.work, a.mode, a.branch, rem, repo, a.initialize_vault, a.seed, a.session, a.window)


if __name__ == "__main__":
    sys.exit(main())
