"""Complete runs against local stand-ins for GitHub, the private repository and every source. Nothing here is a live run."""
import json, os, shutil, subprocess, sys
from pathlib import Path
import pytest, yaml
from v2.lm2 import cal, job, pilot, util, vault
from v2.lm2.store import Store
from v2.lm2.util import read_jsonl
from .simvendor import Clock, Vendor

ROOT = Path(__file__).resolve().parents[2]


def g(d, *x):
    return subprocess.run(["git", "-C", str(d), *x], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def world(tmp_path, monkeypatch):
    for k, v in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@t"), ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@t")):
        monkeypatch.setenv(k, v)

    class W:
        pub, vlt, n = tmp_path / "public.git", tmp_path / "vault.git", 0

        def runner(self):
            """A clean machine: a new checkout of the public branch and an empty work folder."""
            self.n += 1; r = tmp_path / f"runner{self.n}"; r.mkdir()
            subprocess.run(["git", "clone", "-q", "-b", "v2-data", str(self.pub), str(r / "lm2-data")], check=True, capture_output=True); (r / "lm2-data/feed").mkdir(exist_ok=True)
            return r / "lm2-data/feed", r / "work"

        def go(self, at, mode="forecast", vendor=None, runner=None, **k):
            c = Clock(at); monkeypatch.setattr(util, "CLOCK", c); f, w = runner or self.runner(); v = vendor(c) if vendor else Vendor(c)
            k.setdefault("vault_remote", str(self.vlt) if mode == "forecast" else None)
            return job.run(f, w, mode, transport=v, wait=0, **k), f, w

        def public(self):
            """What a consumer sees now."""
            d = tmp_path / f"view{self.n}-{len(list(tmp_path.glob('view*')))}"; subprocess.run(["git", "clone", "-q", "-b", "v2-data", str(self.pub), str(d)], check=True, capture_output=True); return d / "feed"
    w = W()
    for r, b in ((w.pub, "v2-data"), (w.vlt, "main")):
        subprocess.run(["git", "init", "-q", "--bare", "-b", b, str(r)], check=True)
    s = tmp_path / "s"; subprocess.run(["git", "clone", "-q", str(w.pub), str(s)], check=True, capture_output=True); g(s, "checkout", "-q", "-B", "v2-data"); (s / "README.md").write_text("x"); g(s, "add", "-A"); g(s, "commit", "-qm", "x"); g(s, "push", "-q", "origin", "v2-data")
    return w


PRE, POST = "2027-01-04T13:45:00Z", "2027-01-04T20:45:00Z"  # start times; the jobs wait for 14:20 and 21:30 UTC


def test_two_clean_runners_keep_everything(world):
    code, f1, w1 = world.go(PRE, initialize=True); assert code == 0
    P1 = w1 / "private"; obs1 = {p.name: read_jsonl(p) for p in (P1 / "observations").glob("*.jsonl")}; feat1 = read_jsonl(P1 / "features.jsonl"); anc1 = read_jsonl(P1 / "anchors.jsonl")
    assert len(feat1) == 2 and {a["contract"] for a in anc1} == {"ESH27", "NQH27"} and len(obs1) == 18
    code, f2, w2 = world.go(POST); assert code == 0
    P2 = w2 / "private"; assert read_jsonl(P2 / "features.jsonl") == feat1 and read_jsonl(P2 / "anchors.jsonl")[:len(anc1)] == anc1
    for n, r in obs1.items():
        assert read_jsonl(P2 / "observations" / n)[:len(r)] == r  # original receipt times and vintages survive
    new = [a for a in read_jsonl(P2 / "anchors.jsonl") if a["origin"] == "live"]; assert {(a["contract"], a["date"]) for a in new} == {("ESH27", "2027-01-04"), ("NQH27", "2027-01-04")}
    # a correction recorded on the second machine is visible, with its history, on a third
    code, f3, w3 = world.go("2027-01-05T13:45:00Z", vendor=lambda c: _revise(c)); assert code == 0
    code, f4, w4 = world.go("2027-01-05T20:45:00Z", vendor=lambda c: _revise(c)); assert code == 0
    h = [r for r in read_jsonl(w4 / "private/observations/HY_OAS.jsonl") if r["period"] == "2026-12-30"]; assert [r["vintage"] for r in h] == [1, 2] and h[1]["supersedes"] == h[0]["obs_id"]
    pub = world.public(); assert len(read_jsonl(pub / "ledgers/receipts.jsonl")) == 4 == len(read_jsonl(pub / "ledgers/availability.jsonl")) and job.scan_public(pub)
    for sid in ("SOFR", "VIX"):
        k = [(r["period"], r["vintage"]) for r in read_jsonl(pub / f"observations/{sid}.jsonl")]; assert len(k) == len(set(k))


def _revise(c):
    v = Vendor(c); base = v.get
    v.get = lambda k, u: (lambda b, t: ("\n".join("2026-12-30,9.99" if x.startswith("2026-12-30,") else x for x in b.split("\n")), t) if k == "HY_OAS" else (b, t))(*base(k, u))
    return v


def _tip(world):
    return g(world.vlt, "rev-parse", "main")


def _stopped(world, code_expected, before_vault):
    pub = world.public(); h = read_jsonl(pub / "ledgers/run_health.jsonl")[-1]
    assert h["status"] == code_expected and _tip(world) == before_vault
    return pub


def test_failed_restore_stops_forecasts_and_keeps_the_archive(world, tmp_path, monkeypatch):
    assert world.go(PRE, initialize=True)[0] == 0; tip = _tip(world); n = len(read_jsonl(world.public() / "ledgers/forecasts.jsonl"))
    T = "2027-01-05T13:45:00Z"
    # 1 unreachable or bad credentials
    assert world.go(T, vault_remote=str(tmp_path / "nowhere.git"))[0] == 3; p = _stopped(world, "vault_unreachable_or_bad_credentials", tip); assert len(read_jsonl(p / "ledgers/forecasts.jsonl")) == n
    # 2 credentials missing
    assert world.go(T, vault_remote=None)[0] == 3; _stopped(world, "vault_unreachable_or_bad_credentials", tip)
    # 3 initialization requested over a good archive
    assert world.go(T, initialize=True)[0] == 3; _stopped(world, "vault_already_initialized", tip)
    # 4 archive damaged on the remote
    c = tmp_path / "vandal"; subprocess.run(["git", "clone", "-q", str(world.vlt), str(c)], check=True, capture_output=True); (c / "features.jsonl").write_text("{broken\n"); g(c, "commit", "-qam", "damage"); g(c, "push", "-q", "origin", "main"); bad = _tip(world)
    assert world.go(T)[0] == 3; p = _stopped(world, "vault_invalid_or_corrupt", bad); assert len(read_jsonl(p / "ledgers/forecasts.jsonl")) == n
    # the last good version is still in the history and restores cleanly
    g(world.vlt, "update-ref", "refs/heads/main", tip); assert vault.restore(str(world.vlt), tmp_path / "again")["version"] >= 1
    assert world.go(T)[0] == 0 and len(read_jsonl(world.public() / "ledgers/forecasts.jsonl")) == n + 12


def test_uninitialized_store_is_not_created_silently(world):
    assert world.go(PRE)[0] == 3 and read_jsonl(world.public() / "ledgers/run_health.jsonl")[-1]["status"] == "vault_empty_needs_explicit_initialization"
    assert g(world.vlt, "for-each-ref") == ""


def test_conflicting_save_is_rejected_and_nothing_is_published(world, tmp_path, monkeypatch):
    assert world.go(PRE, initialize=True)[0] == 0; n = len(read_jsonl(world.public() / "ledgers/receipts.jsonl")); real = vault.save

    def race(dest, run_id, branch="main"):  # another machine saves first
        o = tmp_path / "other"
        if not o.exists():
            vault.restore(str(world.vlt), o); (o / "aux/99999999T000000Z-x.json").write_text('{"received_at": "2027-01-05T00:00:00Z"}'); real(o, "other")
        return real(dest, run_id, branch)
    monkeypatch.setattr(vault, "save", race)
    assert world.go("2027-01-05T13:45:00Z")[0] == 3; pub = world.public()
    assert read_jsonl(pub / "ledgers/run_health.jsonl")[-1]["status"] == "vault_conflicting_update" and len(read_jsonl(pub / "ledgers/receipts.jsonl")) == n and len(list(pub.glob("history/*/*/*/*.json"))) == n
    vault.restore(str(world.vlt), tmp_path / "check")  # still restorable
    assert "other" in g(world.vlt, "log", "-1", "--format=%s", "main")  # the first writer's version stands


def test_rewriting_saved_rows_is_refused(world, tmp_path):
    assert world.go(PRE, initialize=True)[0] == 0; d = tmp_path / "r"; vault.restore(str(world.vlt), d); p = d / "features.jsonl"; p.write_text(p.read_text().replace("ESH27", "ESM27").replace('"date":"2027-01-04"', '"date":"2027-01-03"'))
    with pytest.raises(vault.VaultViolation):
        vault.save(d, "x")
    shutil.rmtree(d); vault.restore(str(world.vlt), d); (d / "anchors.jsonl").unlink()
    with pytest.raises(vault.VaultViolation):
        vault.save(d, "x")


def test_plausible_tampering_is_detected(world, tmp_path):
    """Still valid JSON, but not what was saved."""
    assert world.go(PRE, initialize=True)[0] == 0; c = tmp_path / "c"; subprocess.run(["git", "clone", "-q", str(world.vlt), str(c)], check=True, capture_output=True); r = read_jsonl(c / "anchors.jsonl"); r[0]["price"] += 1
    (c / "anchors.jsonl").write_text("".join(json.dumps(x, sort_keys=True, separators=(",", ":")) + "\n" for x in r)); g(c, "commit", "-qam", "edit"); g(c, "push", "-q", "origin", "main")
    with pytest.raises(vault.VaultInvalid):
        vault.restore(str(world.vlt), tmp_path / "r")


def test_public_or_unverifiable_repository_is_refused(monkeypatch):
    import io, urllib.error, urllib.request
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: io.BytesIO(b"{}"))
    with pytest.raises(vault.VaultNotPrivate):
        vault.assert_private("a/b")
    def err(code):
        def f(*a, **k): raise urllib.error.HTTPError("u", code, "x", {}, None)
        return f
    monkeypatch.setattr(urllib.request, "urlopen", err(403))
    with pytest.raises(vault.VaultNotPrivate):
        vault.assert_private("a/b")
    monkeypatch.setattr(urllib.request, "urlopen", err(404)); vault.assert_private("a/b")


def test_token_never_appears_in_errors(tmp_path):
    with pytest.raises(vault.VaultUnreachable) as e:
        vault._git("ls-remote", "https://x-access-token:SECRET123@127.0.0.1:9/x.git", err=vault.VaultUnreachable)
    assert "SECRET123" not in str(e.value)


def test_collection_only_is_labelled_and_issues_no_forecasts(world):
    code, f, w = world.go(PRE, mode="collection_only"); assert code == 0; pub = world.public()
    s = json.loads(next(pub.glob("history/*/*/*/*.json")).read_text()); assert s["run_mode"] == "collection_only" and not (pub / "ledgers/forecasts.jsonl").exists() and pilot.cohort(pub) is None


def test_mode_off_does_nothing(world):
    assert world.go(PRE, mode="off")[0] == 0 and not (world.public()).exists()


def test_source_outage_and_unsafe_file(world):
    code, f, w = world.go(PRE, mode="collection_only", vendor=lambda c: Vendor(c, down={"TREASURY_ANNOUNCED", "MSPD", "VIX", "VIX_FALLBACK"})); assert code == 0
    s = json.loads(next(world.public().glob("history/*/*/*/*.json")).read_text()); assert s["pillars"]["volatility"]["condition"] is None and s["flows"]["windows"]["next_5"]["coverage"]["status"] == "unavailable" and s["data_quality"]["sections"]["flows"] == "unusable"
    r = world.runner(); r[0].mkdir(exist_ok=True); (r[0] / "leak.json").write_text("{}")
    assert world.go(POST, mode="collection_only", runner=r)[0] in (3, 4, 5) and not (world.public() / "leak.json").exists()


def test_late_job_start_is_missed_not_backdated(world):
    assert world.go(PRE, initialize=True)[0] == 0
    code, f, w = world.go("2027-01-05T14:25:00Z"); assert code == 0  # five minutes after the cutoff
    assert not [r for r in read_jsonl(world.public() / "ledgers/receipts.jsonl") if r["information_cutoff"].startswith("2027-01-05")]
    world.go("2027-01-05T20:45:00Z"); H = read_jsonl(world.public() / "ledgers/run_health.jsonl"); assert any(h["slot"] == "pre_us_open" and h["status"] == "missed" and h["scheduled_at"] == "2027-01-05T14:20:00Z" for h in H)


def test_workflow_file_is_manual_only_and_its_command_runs(world, tmp_path):
    w = yaml.safe_load((ROOT / "v2/deploy/lm2.yml").read_text()); on = w.get("on", w.get(True)); assert "schedule" not in on and set(on) == {"workflow_dispatch", "workflow_call"}
    s = yaml.safe_load((ROOT / "v2/deploy/lm2-schedule.yml").read_text()); assert "schedule" in s.get("on", s.get(True))
    step = next(x for x in w["jobs"]["run"]["steps"] if x.get("id") == "job"); f, wk = world.runner()
    env = {**os.environ, "HTTPS_PROXY": "http://127.0.0.1:9", "https_proxy": "http://127.0.0.1:9", "GITHUB_WORKSPACE": str(f.parents[1]), "RUNNER_TEMP": str(tmp_path / "rt"), "LM2_MODE": "collection_only", "SESSION": "manual", "INITIALIZE": "false", "LM2_FEED_BRANCH": "v2-data", "PATH": f"{Path(sys.executable).parent}:{os.environ['PATH']}"}
    r = subprocess.run(["bash", "-ec", step["run"]], cwd=ROOT, env=env, capture_output=True, text=True); assert r.returncode == 0, r.stdout + r.stderr
    x = json.loads(next(world.public().glob("history/*/*/*/*.json")).read_text()); assert x["data_quality"]["level"] == "unusable"  # no network: everything null, nothing invented


def test_first_ever_run_that_fails_leaves_a_clean_feed(world, monkeypatch):
    monkeypatch.setattr(job.snapshot, "validate", lambda s: (_ for _ in ()).throw(ValueError("bad payload")))
    assert world.go(PRE, initialize=True)[0] == 3; pub = world.public()
    assert read_jsonl(pub / "ledgers/run_health.jsonl")[-1]["status"] == "run_failed" and not (pub / "history").exists() and not (pub / "ledgers/receipts.jsonl").exists()


def test_test_branch_has_its_own_private_history(world, tmp_path):
    assert world.go(PRE, initialize=True)[0] == 0; tip = _tip(world); s = tmp_path / "s"; g(s, "push", "-q", "origin", "v2-data:lm2-test")
    r = tmp_path / "rt"; subprocess.run(["git", "clone", "-q", "-b", "lm2-test", str(world.pub), str(r / "d")], check=True, capture_output=True); (r / "d/feed").mkdir()
    assert world.go("2027-01-05T13:45:00Z", runner=(r / "d/feed", r / "w"), branch="lm2-test", initialize=True)[0] == 0
    assert _tip(world) == tip and "test-lm2-test" in g(world.vlt, "branch", "--list", "test-*") and len(read_jsonl(world.public() / "ledgers/receipts.jsonl")) == 1
