"""Persistent private store kept in a separate PRIVATE Git repository.

Git supplies history, integrity and conflict detection. This module adds the rules:
first use must be requested explicitly, every failure is typed, files only grow, and a push never overwrites."""
import json, os, subprocess, urllib.error, urllib.request
from pathlib import Path
from .util import atomic_write, iso, load_json, now, sha

MARK, MANIFEST = "LM2_VAULT.json", "manifest.json"


class VaultError(Exception):
    code = "vault_error"


class VaultUnreachable(VaultError):
    code = "vault_unreachable_or_bad_credentials"


class VaultUninitialized(VaultError):
    code = "vault_empty_needs_explicit_initialization"


class VaultAlreadyInitialized(VaultError):
    code = "vault_already_initialized"


class VaultInvalid(VaultError):
    code = "vault_invalid_or_corrupt"


class VaultViolation(VaultError):
    code = "vault_append_only_violation"


class VaultConflict(VaultError):
    code = "vault_conflicting_update"


class VaultNotPrivate(VaultError):
    code = "vault_repository_is_not_private"


def _git(*a, cwd=None, err=VaultError, raw=False):
    r = subprocess.run(["git", *(["-C", str(cwd)] if cwd else []), *a], capture_output=True, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if r.returncode:
        import re
        raise err(re.sub(r"//[^/@\s]+@", "//***@", r.stderr.decode("utf-8", "replace")).strip()[-300:])
    return r.stdout if raw else r.stdout.decode("utf-8").strip()


def assert_private(repo):
    """An anonymous request must NOT be able to see the repository. Any doubt is a refusal."""
    try:
        urllib.request.urlopen(urllib.request.Request(f"https://api.github.com/repos/{repo}", headers={"User-Agent": "lm2"}), timeout=30)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return
        raise VaultNotPrivate(f"could not verify privacy: HTTP {e.code}") from e
    except OSError as e:
        raise VaultNotPrivate(f"could not verify privacy: {e}") from e
    raise VaultNotPrivate(f"{repo} is visible to the public")


def _files(d):
    d = Path(d)
    return sorted(p.relative_to(d).as_posix() for p in d.rglob("*") if p.is_file() and ".git" not in p.relative_to(d).parts and p.name not in (MARK, MANIFEST) and not p.name.startswith(".tmp-"))


def _manifest(d):
    out = {}
    for f in _files(d):
        b = (Path(d) / f).read_bytes(); out[f] = {"bytes": len(b), "sha256": sha(b)}
        if f.endswith(".jsonl"):
            out[f]["rows"] = b.count(b"\n")
    return out


def verify(d):
    d = Path(d)
    try:
        m = load_json(d / MARK); man = load_json(d / MANIFEST)
        assert m["format"] == "lm2-vault-1"
    except (OSError, ValueError, KeyError, AssertionError) as e:
        raise VaultInvalid(f"marker or manifest unreadable: {type(e).__name__}") from e
    cur = _manifest(d)
    bad = [f for f in set(man["files"]) | set(cur) if man["files"].get(f) != cur.get(f)]
    if bad:
        raise VaultInvalid("content does not match the manifest: " + ", ".join(sorted(bad)[:5]))
    for f in cur:
        try:
            for x in (d / f).read_text(encoding="utf-8").splitlines() if f.endswith(".jsonl") else [(d / f).read_text(encoding="utf-8")]:
                json.loads(x)
        except ValueError as e:
            raise VaultInvalid(f"{f}: malformed") from e
    return {"version": man["version"], "lineage": m["lineage"], "files": len(cur)}


def _exists(remote, branch):
    return bool(_git("ls-remote", remote, f"refs/heads/{branch}", err=VaultUnreachable))


def initialize(remote, dest, branch="main", seed=None):
    """Create the store. Refuses if the branch already exists, so it can never replace a good archive."""
    if _exists(remote, branch):
        raise VaultAlreadyInitialized(f"{branch} already exists; use restore")
    dest = Path(dest); dest.mkdir(parents=True, exist_ok=True)
    if any(dest.iterdir()):
        raise VaultError("destination folder is not empty")
    _git("init", "-q", "-b", branch, str(dest)); _git("remote", "add", "origin", remote, cwd=dest)
    if seed:
        import shutil
        for f in _files(seed):
            (dest / f).parent.mkdir(parents=True, exist_ok=True); shutil.copyfile(Path(seed) / f, dest / f)
    t = iso(now()); atomic_write(dest / MARK, json.dumps({"format": "lm2-vault-1", "created_at": t, "lineage": sha([t, os.urandom(8).hex()], 12)}) + "\n")
    return _commit(dest, 1, "initialize", branch)


def restore(remote, dest, branch="main"):
    if not _exists(remote, branch):
        raise VaultUninitialized(f"no {branch} branch in the private repository")
    dest = Path(dest)
    if dest.exists() and any(dest.iterdir()):
        raise VaultError("destination folder is not empty")
    _git("clone", "-q", "--branch", branch, "--single-branch", remote, str(dest), err=VaultUnreachable)
    return verify(dest)


def _commit(dest, version, run_id, branch):
    atomic_write(Path(dest) / MANIFEST, json.dumps({"version": version, "saved_at": iso(now()), "run_id": run_id, "files": _manifest(dest)}, indent=0, sort_keys=True) + "\n")
    _git("add", "-A", cwd=dest); _git("-c", "user.name=lm2-bot", "-c", "user.email=lm2-bot@users.noreply.github.com", "commit", "-q", "-m", f"v{version} {run_id}", cwd=dest)
    r = subprocess.run(["git", "-C", str(dest), "push", "-q", "origin", f"HEAD:{branch}"], capture_output=True, text=True, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if r.returncode:
        k = VaultConflict if any(w in r.stderr for w in ("rejected", "fetch first", "non-fast-forward")) else VaultUnreachable
        raise k("the saved archive on the remote is unchanged")
    head = _git("rev-parse", "HEAD", cwd=dest)
    if _git("ls-remote", "origin", f"refs/heads/{branch}", cwd=dest, err=VaultUnreachable).split()[0] != head:
        raise VaultConflict("remote does not show the saved version")
    return {"version": version, "commit": head}


def save(dest, run_id, branch="main"):
    """Commit new rows on top of the restored version. Rewriting or deleting saved data is refused; so is a stale base."""
    dest = Path(dest); man = load_json(dest / MANIFEST); cur = set(_files(dest))
    for f in man["files"]:
        if f not in cur:
            raise VaultViolation(f"{f} was deleted")
        old = _git("show", f"HEAD:{f}", cwd=dest, raw=True); new = (dest / f).read_bytes()
        if not (new.startswith(old) if f.endswith(".jsonl") else new == old):
            raise VaultViolation(f"{f} was changed, not appended to")
    if _manifest(dest) == man["files"]:
        return {"version": man["version"], "commit": _git("rev-parse", "HEAD", cwd=dest), "unchanged": True}
    return _commit(dest, man["version"] + 1, run_id, branch)
