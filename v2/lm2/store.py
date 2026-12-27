"""Append-only observation store with point-in-time selection.

Private store: full values. Public store: the same records with restricted values withheld.
A corrected value is a new record that names the one it supersedes. Nothing is edited in place."""
from pathlib import Path
from . import cal
from .util import append_jsonl, config, iso, now, parse_utc, read_jsonl, sha


def registry():
    return {s["id"]: s for s in config("registry.json")["series"]}


def counts(series, period):
    """Does this date count as one step in the series' daily sample? Other rows are kept in the store but never enter a window."""
    c = series.get("calendar")
    return c is None or cal.is_session(period, c)


class Store:
    def __init__(self, root, public_root=None):
        self.root = Path(root)
        self.public_root = Path(public_root) if public_root else None
        self.reg = registry()
        self._cache = {}
        self.last_revised = 0

    def rows(self, sid):
        if sid not in self._cache:
            self._cache[sid] = read_jsonl(self.root / f"{sid}.jsonl")
        return self._cache[sid]

    def hydrate(self):
        """On a fresh runner, restore public series from the published feed so receipt times and vintages survive."""
        n = 0
        for sid, s in self.reg.items():
            pub = self.public_root and self.public_root / f"{sid}.jsonl"
            if s["redistribution"] == "public" and pub and pub.exists() and not (self.root / f"{sid}.jsonl").exists():
                n += append_jsonl(self.root / f"{sid}.jsonl", [{k: v for k, v in r.items() if k != "withheld"} for r in read_jsonl(pub)], "obs_id")
        self._cache.clear()
        return n

    def add(self, sid, points, received_at, origin="live", transport="http", source=None, release_actual=None, source_id=None):
        """points: iterable of (period, value or None). Adds first prints and revisions only.

        origin: live | backfill | reconstructed. A backfill point is history that was already public
        when it was first collected, so its release time is modelled, not observed."""
        s = self.reg[sid]
        rec = parse_utc(received_at)
        last = {}
        for r in self.rows(sid):
            last[r["period"]] = r
        out = []
        for period, value in points:
            prev = last.get(period)
            if prev and prev["value"] == value:
                continue
            if release_actual and period in release_actual:
                rel, basis = parse_utc(release_actual[period]), "source_timestamp"
            else:
                try:
                    rel, basis = cal.release_time(period, s["release"]), "modelled"
                except (IndexError, ValueError):
                    rel, basis = rec, "unknown_used_receipt"
            if origin != "reconstructed" and rel > rec:
                rel, basis = rec, "received_before_modelled_time"
            if prev:  # a changed value became known only when we received it
                rel, basis = rec, "revision_first_seen"
            r = {"series_id": sid, "period": period, "value": value, "units": s["units"], "frequency": s["frequency"],
                 "source": source or s["source"], "source_id": source_id or s["source_id"], "release_ts": iso(rel), "release_ts_basis": basis,
                 "received_at": iso(rec), "vintage": (prev["vintage"] + 1) if prev else 1, "supersedes": prev["obs_id"] if prev else None,
                 "origin": origin, "transport": transport, "status": "revised" if prev else ("ok" if value is not None else "missing")}
            r["obs_id"] = f"{sid}:{period}:{r['vintage']}:{sha([value, r['received_at']], 8)}"
            last[period] = r
            out.append(r)
        self.last_revised = sum(r["status"] == "revised" for r in out)
        if out:
            append_jsonl(self.root / f"{sid}.jsonl", out, "obs_id")
            self._cache.pop(sid, None)
            if self.public_root:
                pub = self.public_root / f"{sid}.jsonl"
                have = {(r["period"], r["vintage"]) for r in read_jsonl(pub)}
                append_jsonl(pub, [public_view(r, s) for r in out if (r["period"], r["vintage"]) not in have], "obs_id")
        return len(out)

    def vintages(self, sid, cutoff):
        """Every record received by the cutoff, all vintages, oldest first."""
        c = parse_utc(cutoff)
        return [r for r in self.rows(sid) if parse_utc(r["received_at"]) <= c and parse_utc(r["release_ts"]) <= c and r["period"] <= c.date().isoformat()]

    def sync_public(self):
        """Write the public view of any private record the public feed does not have yet."""
        n = 0
        for sid, s in self.reg.items():
            if self.public_root and self.rows(sid):
                pub = self.public_root / f"{sid}.jsonl"
                have = {(r["period"], r["vintage"]) for r in read_jsonl(pub)}
                n += append_jsonl(pub, [public_view(r, s) for r in self.rows(sid) if (r["period"], r["vintage"]) not in have], "obs_id")
        return n

    def as_of(self, sid, cutoff):
        """Latest eligible vintage per period at the cutoff. Eligible means released AND received by then.

        Backfilled history keeps its true receipt time, so a cutoff before collection returns nothing from it."""
        c = parse_utc(cutoff)
        best = {}
        for r in self.rows(sid):
            if parse_utc(r["received_at"]) <= c and parse_utc(r["release_ts"]) <= c and r["period"] <= c.date().isoformat():
                if r["period"] not in best or r["vintage"] > best[r["period"]]["vintage"]:
                    best[r["period"]] = r
        return [best[p] for p in sorted(best)]

    def freshness(self, sid, cutoff, rows=None):
        """current | delayed | stale | missing, judged against the release schedule rather than wall-clock age."""
        s = self.reg[sid]
        rows = [r for r in (self.as_of(sid, cutoff) if rows is None else rows) if r["value"] is not None]
        if not rows:
            return {"status": "missing", "missed_releases": None, "latest_period": None, "expected_period": None}
        c = parse_utc(cutoff)
        latest = rows[-1]["period"]
        missed, expected = 0, latest
        p = latest
        for _ in range(60):
            if s["frequency"] == "weekly":
                from datetime import date, timedelta
                p = (date.fromisoformat(p) + timedelta(days=7)).isoformat()
            else:
                p = cal.shift(p, 1, s.get("calendar") or s["release"].get("calendar", "XNYS"))
            if cal.release_time(p, s["release"]) > c:
                break
            missed, expected = missed + 1, p
        f = s["freshness"]
        st = "stale" if missed >= f["stale_after_missed"] else "delayed" if missed >= f["delayed_after_missed"] else "current"
        return {"status": st, "missed_releases": missed, "latest_period": latest, "expected_period": expected}


def public_view(r, s):
    if s["redistribution"] == "public":
        return dict(r, withheld=False)
    return dict(r, value=None, withheld=True, withheld_reason="restricted_redistribution")


def known_at(r):
    """When LM2 could first have used this record. Backfilled history uses its modelled release time and is always labelled as such."""
    return parse_utc(r["release_ts"]) if r["origin"] in ("backfill", "reconstructed") and r["vintage"] == 1 else max(parse_utc(r["release_ts"]), parse_utc(r["received_at"]))
