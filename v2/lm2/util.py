"""Time, canonical JSON, hashing and file helpers."""
import hashlib, json, os, tempfile, time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
UTC = timezone.utc


def parse_utc(s):
    if isinstance(s, datetime):
        d = s
    else:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if d.tzinfo is None:
        raise ValueError(f"timestamp needs a time zone: {s}")
    return d.astimezone(UTC)


def iso(d):
    return None if d is None else parse_utc(d).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_to_utc(date_iso, hhmm, tz):
    return datetime.fromisoformat(f"{date_iso}T{hhmm}").replace(tzinfo=ZoneInfo(tz)).astimezone(UTC)


CLOCK = None  # tests may replace this with an object that has now() and sleep()


def now():
    return CLOCK.now() if CLOCK else datetime.now(UTC).replace(microsecond=0)


def sleep(seconds):
    if seconds > 0:
        CLOCK.sleep(seconds) if CLOCK else time.sleep(seconds)


def canonical(o):
    return json.dumps(o, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def sha(o, n=64):
    b = o if isinstance(o, bytes) else (o if isinstance(o, str) else canonical(o)).encode()
    return hashlib.sha256(b).hexdigest()[:n]


def rnd(x, n=6):
    if x is None:
        return None
    r = round(float(x), n)
    return 0.0 if r == 0 else r


def load_json(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def config(name):
    return load_json(ROOT / "config" / name)


def config_hash():
    """One hash over every config file, so any parameter change is visible in each snapshot."""
    return sha({p.name: load_json(p) for p in sorted((ROOT / "config").glob("*.json")) if p.name != "flags.json"})


def atomic_write(path, text):
    """Write a temporary file in the same folder, then replace. Readers never see a partial file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def read_jsonl(path):
    p = Path(path)
    if not p.exists():
        return []
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def append_jsonl(path, rows, key):
    """Append rows whose key is not already present. Existing lines are never changed."""
    have = {r[key] for r in read_jsonl(path)}
    new = []
    for r in rows:
        if r[key] not in have:
            have.add(r[key])
            new.append(r)
    if new:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write("".join(canonical(r) + "\n" for r in new))
            f.flush()
            os.fsync(f.fileno())
    return len(new)
