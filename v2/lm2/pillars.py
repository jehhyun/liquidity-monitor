"""Deterministic features, pillar scores, momentum, percentile and regime. No AI model is used here."""
import bisect, math
from datetime import date
from . import cal
from .store import counts, known_at
from .util import config, iso, parse_utc, rnd

BASIS = {"as_known": "same formula recomputed at the same New York clock time on earlier sessions, using only vintages known at each of those times. History collected at the first run uses modelled release times",
         "current_vintage": "recomputed with today's vintage for every past session. Diagnostic only; not valid for live evaluation"}
LEVELS = {"level": 0, "spread_bp": 0}


def ncdf(z):
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def timeline(rows):
    """Split one series into in-order first prints and later events (revisions, or old periods that arrive late)."""
    first, events, newest = {}, [], None
    for r in sorted((r for r in rows if r["value"] is not None), key=lambda r: (r["period"], r["vintage"])):
        if r["period"] not in first:
            first[r["period"]] = r
        else:
            events.append(r)
    lo = None  # going backwards in period, a first print known later than any newer period arrived out of order
    for p in sorted(first, reverse=True):
        k = known_at(first[p])
        if lo is not None and k > lo:
            events.append(first.pop(p))
        else:
            lo = k
    return first, sorted(events, key=known_at)


class Vintaged:
    """One feature, evaluated with the vintages that were known at each cutoff.

    basis 'as_known': an earlier cutoff sees only what was known then. 'current_vintage': today's values everywhere, diagnostic only."""

    def __init__(self, spec, rows, basis="as_known"):
        self.spec, self.freq = spec, spec.get("frequency", "daily")
        self.parts = [timeline(rows[s]) for s in spec["series"]]
        self.marks = sorted({known_at(e) for _, ev in self.parts for e in ev})
        self.basis, self.cache = basis, {}

    def path(self, cutoff):
        k = len(self.marks) if self.basis == "current_vintage" else bisect.bisect_right(self.marks, cutoff)
        if k not in self.cache:
            data = []
            for first, ev in self.parts:
                d = {p: (r["value"], known_at(r)) for p, r in first.items()}
                for e in ev:
                    if k and known_at(e) <= self.marks[k - 1]:
                        d[e["period"]] = (e["value"], d[e["period"]][1] if e["period"] in d else known_at(e))
                lo = None  # a filled gap is usable from the moment this vintage set applies, so it never delays newer periods
                for p in sorted(d, reverse=True):
                    lo = d[p][1] if lo is None or d[p][1] < lo else lo
                    d[p] = (d[p][0], lo)
                data.append(d)
            self.cache[k] = Path_(self.spec, data)
        return self.cache[k]

    def latest(self, cutoff):
        """(period, value) known at the cutoff, or (None, None)."""
        s = self.path(cutoff); i = s.at(cutoff)
        return (s.p[i], s.v[i]) if i >= 0 else (None, None)

    def period_at(self, cutoff):
        return self.latest(cutoff)[0]


class Path_:
    """Feature values for one fixed set of vintages: period, value and the time each became usable."""

    def __init__(self, spec, sets):
        t, n = spec["transform"], spec["periods"]
        if t.startswith("net_liquidity") and all(sets):
            # RRP prints nothing on holidays: use the latest operation within 7 days before the Wednesday level
            rr, rp = sets[2], sorted(sets[2])
            sets = [sets[0], sets[1], {}]
            for d in set(sets[0]) & set(sets[1]):
                k = bisect.bisect_right(rp, d) - 1
                if k >= 0 and (date.fromisoformat(d) - date.fromisoformat(rp[k])).days <= 7:
                    sets[2][d] = rr[rp[k]]
        common = sorted(set.intersection(*[set(x) for x in sets])) if all(sets) else []
        base, avail = [], []
        for p in common:
            v = [x[p][0] for x in sets]
            base.append((v[0] - v[1]) / 1000 - v[2] if t.startswith("net_liquidity") else (v[0] - v[1]) * 100 if t.startswith("spread") else v[0])
            avail.append(max(x[p][1] for x in sets))
        self.p, self.v, self.a = [], [], []
        for i in range(n if t not in LEVELS else 0, len(common)):
            if t in LEVELS:
                val = base[i]
            elif t == "pct_change":
                if base[i - n] <= 0:
                    continue
                val = (base[i] / base[i - n] - 1) * 100
            else:
                val = base[i] - base[i - n]
            self.p.append(common[i]); self.v.append(val); self.a.append(avail[i])

    def at(self, cutoff):
        return bisect.bisect_right(self.a, cutoff) - 1


def score_feature(fs, cutoff, scaling):
    freq, sign, fs = fs.freq, fs.spec["sign"], fs.path(cutoff)
    i = fs.at(cutoff)
    w, mn = scaling["window"][freq], scaling["min_history"][freq]
    if i < 0:
        return None, "no_observation"
    hist = fs.v[max(0, i - w):i]
    if len(hist) < mn:
        return None, "insufficient_history"
    m = math.fsum(hist) / len(hist)
    sd = math.sqrt(math.fsum((x - m) ** 2 for x in hist) / (len(hist) - 1))
    if sd < 1e-12:
        return None, "zero_variance"
    z = max(-scaling["z_clip"], min(scaling["z_clip"], (fs.v[i] - m) / sd))
    return {"period": fs.p[i], "value": fs.v[i], "mean": m, "sd": sd, "n": len(hist), "z": z,
            "subscore": 100 * ncdf(sign * z)}, None


def pillar_at(pcfg, series, cutoff, scaling, stale=None):
    """Score one pillar. stale maps series id to freshness status; it is only known for the live cutoff."""
    comps, avail_w, total_w, missing_req, why = [], 0.0, 0.0, [], []
    for f in pcfg["features"]:
        total_w += f["weight"]
        bad = [s for s in f["series"] if stale and stale[s]["status"] in ("stale", "missing")]
        r, reason = (None, "stale_or_missing_input:" + ",".join(bad)) if bad else score_feature(series[f["id"]], cutoff, scaling)
        if r is None:
            why.append({"feature": f["id"], "reason": reason, "required": f["required"]})
            if f["required"]:
                missing_req.append(f["id"])
        else:
            avail_w += f["weight"]
        comps.append((f, r, reason))
    cov = avail_w / total_w
    ok = not missing_req and cov + 1e-9 >= pcfg["min_coverage"]
    score = 50 + math.fsum(f["weight"] / avail_w * (r["subscore"] - 50) for f, r, _ in comps if r) if ok else None
    return {"score": score, "coverage": cov, "missing_required": missing_req, "unavailable": why, "components": comps, "available_weight": avail_w,
            "reason": None if ok else ("missing_required:" + ",".join(missing_req) if missing_req else "coverage_below_minimum")}


def midrank_pct(x, hist):
    below = sum(h < x for h in hist)
    ties = sum(h == x for h in hist)
    return 100 * (below + 0.5 * ties) / len(hist)


def raw_regime(s, rules=None):
    if any(v is None for v in s.values()):
        return "UNCLASSIFIED"
    avg = sum(s.values()) / 4
    if s["volatility"] < 25 and s["credit"] < 35:
        return "STRESS"
    if avg < 42:
        return "RESTRICTIVE"
    if avg >= 58 and min(s.values()) >= 40:
        return "SUPPORTIVE"
    return "MIXED"


def regime_path(dates, raws, persistence):
    """A new state must hold for its persistence count before it replaces the current one."""
    cur, since, cand, n, log = None, None, None, 0, []
    out = []
    for d, r in zip(dates, raws):
        if r == "UNCLASSIFIED":
            cand, n = None, 0
        elif r == cur:
            cand, n = None, 0
        else:
            n = n + 1 if r == cand else 1
            cand = r
            if n >= persistence[r]:
                log.append({"date": d, "from": cur, "to": r})
                cur, since, cand, n = r, d, None, 0
        out.append({"date": d, "state": cur, "raw": r, "candidate": cand, "candidate_sessions": n, "since": since})
    return out, log


class Engine:
    """Everything is computed from store.as_of(cutoff); later data cannot enter."""

    def __init__(self, store, cutoff, cfg=None, basis="as_known", issued=()):
        """issued: earlier snapshots actually produced, newest state as stored (see issued_index)."""
        self.basis, self.issued = basis, list(issued)
        self.cfg = cfg or config("pillars.json")
        self.rcfg = config("regimes.json")
        self.cutoff = parse_utc(cutoff)
        self.store = store
        need = sorted({s for p in self.cfg["pillars"].values() for f in p["features"] for s in f["series"]} | set(self.cfg["separate_indicators"]))
        # calc 1.1.0: each series counts only the dates in its own calendar. 1.0.0 (R1) counted every row
        keep = (lambda s, rows: [r for r in rows if counts(store.reg[s], r["period"])]) if self.cfg.get("sampling") else (lambda s, rows: rows)
        every = {s: store.as_of(s, self.cutoff) for s in need}
        self.data = {s: keep(s, every[s]) for s in need}
        self.not_counted = {s: len(every[s]) - len(self.data[s]) for s in need}
        self.fresh = {s: store.freshness(s, self.cutoff, self.data[s]) for s in need}
        rows = {s: keep(s, store.vintages(s, self.cutoff)) for s in need}
        self.series = {f["id"]: Vintaged(f, rows, basis) for p in self.cfg["pillars"].values() for f in p["features"]}

    def issued_score(self, pillar, today, m):
        """The score actually issued m sessions ago in the same slot. Never filled from a recalculation."""
        if not self.issued:
            return None, "no_issued_snapshots"
        want = cal.shift(today, -m)
        for s in self.issued:
            if s["ny_date"] == want:
                v = s["scores"].get(pillar)
                return v, None if v is not None else "issued_score_was_null"
        return None, "no_comparable_snapshot_issued_that_session"

    def scores_at(self, cutoff, live=False):
        return {k: pillar_at(p, self.series, cutoff, self.cfg["scaling"], self.fresh if live else None) for k, p in self.cfg["pillars"].items()}

    def session_cutoffs(self, n):
        """The same New York clock time on the current and previous n sessions, following daylight saving."""
        from zoneinfo import ZoneInfo
        ny = self.cutoff.astimezone(ZoneInfo("America/New_York"))
        d, hm = ny.date().isoformat(), ny.strftime("%H:%M")
        cur = cal.on_or_before(d)
        s = cal.sessions(); i = s.index(cur)
        days = s[max(0, i - n):i] + ([cur] if cur != d else [])
        from .util import local_to_utc
        return [(x, local_to_utc(x, hm, "America/New_York")) for x in days], d

    def history(self, n):
        cuts, today = self.session_cutoffs(n)
        return [(d, {k: v["score"] for k, v in self.scores_at(c).items()}) for d, c in cuts], today

    def run(self):
        cur = self.scores_at(self.cutoff, live=True)
        pc = self.cfg["percentile"]
        hist, today = self.history(pc["window_sessions"] + 21)
        out = {}
        for k, p in self.cfg["pillars"].items():
            c = cur[k]; sc = c["score"]
            path = [h[k] for _, h in hist]
            prior = [x for x in path[-pc["window_sessions"]:] if x is not None]
            mom = {}
            for m in self.cfg["momentum_sessions"]:
                then = path[-m] if len(path) >= m else None
                ok = sc is not None and then is not None
                prev, why = self.issued_score(k, today, m)
                mom[f"d{m}"] = {"recalculated": {"value": rnd(sc - then, 4) if ok else None, "reason": None if ok else "current_or_prior_score_unavailable"},
                                "issued": {"value": rnd(sc - prev, 4) if sc is not None and prev is not None else None, "reason": why if prev is None else None if sc is not None else "current_score_unavailable"}}
            pct = rnd(midrank_pct(sc, prior), 2) if sc is not None and len(prior) >= pc["min_sessions"] else None
            comps = []
            for f, r, reason in c["components"]:
                w = f["weight"] / c["available_weight"] if r and c["available_weight"] else None
                comps.append({"feature": f["id"], "group": f["group"], "series": f["series"], "transform": f["transform"], "periods": f["periods"], "sign": f["sign"],
                              "unit": f["unit"], "required": f["required"], "weight_configured": f["weight"], "weight_effective": rnd(w),
                              "period": r and r["period"], "raw_value": rnd(r["value"]) if r else None, "trailing_mean": rnd(r["mean"]) if r else None,
                              "trailing_sd": rnd(r["sd"]) if r else None, "history_count": r and r["n"], "z": rnd(r["z"]) if r else None,
                              "subscore": rnd(r["subscore"], 4) if r else None, "contribution_points": rnd(w * (r["subscore"] - 50), 4) if r else None, "null_reason": reason})
            st = sorted({s for f in p["features"] for s in f["series"] if self.fresh[s]["status"] != "current"})
            out[k] = {"definition": p["definition"], "condition": rnd(sc, 4), "null_reason": c["reason"], "momentum": mom,
                      "momentum_basis": {"recalculated": BASIS[self.basis], "issued": "score minus the score in the snapshot actually issued for the same session slot n sessions earlier, same calculation version and config"},
                      "percentile": {"value": pct, "window_sessions": pc["window_sessions"], "count": len(prior), "basis": self.basis, "ties": pc["ties"], "min_sessions": pc["min_sessions"],
                                     "null_reason": None if pct is not None else ("score_unavailable" if sc is None else "insufficient_history")},
                      "data_quality": {"coverage": rnd(c["coverage"], 4), "min_coverage": p["min_coverage"], "weights_redistributed": bool(sc is not None and c["coverage"] < 1 - 1e-9),
                                       "not_current": [dict(self.fresh[s], series=s) for s in st], "missing_required": c["missing_required"], "unavailable": c["unavailable"]},
                      "components": comps}
        now_s = {k: out[k]["condition"] for k in out}
        pers = {r["state"]: r["persistence_sessions"] for r in self.rcfg["rules_in_priority_order"]}
        dates = [d for d, _ in hist] + [today]
        raws = [raw_regime(h) for _, h in hist] + [raw_regime(now_s)]
        path, log = regime_path(dates, raws, pers)
        last = path[-1]
        nxt = [h for h in log if h["date"] == last["since"]]
        drivers = None
        if nxt:
            h = dict(hist).get(last["since"]) or now_s
            drivers = {k: rnd(v, 2) for k, v in h.items()}
        sofr = self.series["sofr_iorb_bp"]; hy = self.series["hy_oas_level"]; mv = self.series["move_level"]
        lev = self.rcfg["watch_levels"]
        val = lambda s: s.latest(self.cutoff)[1]
        flag = lambda v, t: None if v is None else bool(v > t)
        avg = sum(now_s.values()) / 4 if all(v is not None for v in now_s.values()) else None
        return {"pillars": out, "composites": {"four_pillar_average": rnd(avg, 4), "null_reason": None if avg is not None else "one_or_more_pillars_unavailable"},
                "regime": {"state": last["state"], "since": last["since"], "sessions_in_state": sum(1 for x in path if x["state"] == last["state"] and x["date"] >= (last["since"] or "9")) if last["since"] else None,
                           "raw_state": last["raw"], "candidate": last["candidate"], "candidate_sessions": last["candidate_sessions"], "scores_at_entry": drivers,
                           "recent_changes": log[-5:], "basis": self.basis, "basis_note": BASIS[self.basis], "status": "provisional", "truncated_history": bool(log and log[0]["date"] == last["since"]),
                           "watch_flags": {"sofr_iorb_above_10bp": flag(val(sofr), lev["sofr_iorb_bp"]), "hy_oas_above_3_5": flag(val(hy), lev["hy_oas_percent"]), "move_above_80": flag(val(mv), lev["move"])}},
                "history": hist}
