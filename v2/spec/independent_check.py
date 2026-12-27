"""Independent reimplementation of the forecasting process in model_spec.json.

    python v2/spec/independent_check.py v2/spec/model_spec.json v2/spec/test_vectors.json results.json
    python v2/spec/compare.py results.json

Written on 27 December 2026 by a separate AI agent that had only the specification and the inputs, not the LM2 code or the
expected answers. It imports nothing from LM2. Lines marked ASSUMPTION were gaps in the first draft of the specification;
each assumption was right and is now stated there.
"""
import json
import math
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

DAY = timedelta(days=1)
NEW_YORK = ZoneInfo("America/New_York")
MONTH_CODE = {3: "H", 6: "M", 9: "U", 12: "Z"}  # ASSUMPTION: standard CME letters; not in the spec


# ---------------------------------------------------------------- calendars
class Calendar:
    """Weekdays minus the spec's closed weekdays. closed=None means every date is open."""

    def __init__(self, spec, name):
        self.name = name
        c = spec["calendars"]["closed_weekdays"]
        self.first, self.end = date.fromisoformat(c["from"]), date.fromisoformat(c["to_exclusive"])
        self.closed = None if name is None else {date.fromisoformat(d) for d in c[name]}

    def is_open(self, d):
        if self.closed is None:
            return True
        if not self.first <= d < self.end:
            raise ValueError(f"{d} is outside the calendar range in the spec")
        return d.weekday() < 5 and d not in self.closed

    def on_or_after(self, d):
        while not self.is_open(d):
            d += DAY
        return d

    def shift(self, d, n):
        """The n-th open day after d (n > 0) or before d (n < 0)."""
        step = DAY if n > 0 else -DAY
        for _ in range(abs(n)):
            d += step
            while not self.is_open(d):
                d += step
        return d


# ---------------------------------------------------------------- pillars
def release_time(spec, series, period):
    lag = series["publication_lag"]
    zone = ZoneInfo(lag["tz"])
    override = lag.get("overrides", {}).get(period.isoformat())
    if override:
        return datetime.fromisoformat(override).replace(tzinfo=zone)
    cal = Calendar(spec, lag["calendar"])
    if lag["rule"] == "session_lag":
        day = cal.shift(period, lag["lag"])
    else:
        day = cal.on_or_after(period + timedelta(days=lag["lag"]))
    return datetime.combine(day, time.fromisoformat(lag["time"]), zone)


def is_stale(spec, series, latest, cutoff):
    limit = spec["freshness"]["limits"][series["id"]]["stale_after_missed"]
    # ASSUMPTION: "weekly: 7 days" wins over "null sample_calendar steps in the publication calendar"
    cal = Calendar(spec, series["sample_calendar"] or series["publication_lag"]["calendar"])
    missed, period = 0, latest
    while missed < limit:
        period = period + 7 * DAY if series["frequency"] == "weekly" else cal.shift(period, 1)
        if release_time(spec, series, period) > cutoff:
            return False
        missed += 1
    return True  # ASSUMPTION: stale when missed >= stale_after_missed


def sample(spec, series, rows, cutoff):
    """{period: value} on the sample calendar, and how many rows were off that calendar."""
    last_day = cutoff.astimezone(timezone.utc).date()
    cal = Calendar(spec, series["sample_calendar"] if series["frequency"] == "daily" else None)
    known = [(date.fromisoformat(d), v) for d, v in rows]
    known = [(d, v) for d, v in known if v is not None and d <= last_day]
    kept = {d: v for d, v in sorted(known) if cal.is_open(d)}
    return kept, len(known) - len(kept)


def feature_values(feature, data):
    """[(period, unrounded raw value)] in date order."""
    xs = [data[s] for s in feature["series"]]
    n, kind = feature["periods"], feature["transform"]
    if kind == "net_liquidity_change":
        walcl, tga, rrp = xs
        base = {}
        for d in sorted(walcl.keys() & tga.keys()):
            recent = [r for r in rrp if d - 7 * DAY <= r <= d]
            if recent:
                base[d] = (walcl[d] - tga[d]) / 1000 - rrp[max(recent)]
    elif kind.startswith("spread_bp"):
        a, b = xs
        base = {d: 100 * (a[d] - b[d]) for d in sorted(a.keys() & b.keys())}
    else:
        base = xs[0]
    dates, v = list(base), list(base.values())
    if kind in ("level", "spread_bp"):
        return list(zip(dates, v))
    if kind == "pct_change":
        return [(dates[t], 100 * (v[t] / v[t - n] - 1)) for t in range(n, len(v)) if v[t - n] > 0]
    return [(dates[t], v[t] - v[t - n]) for t in range(n, len(v))]


def score_feature(feature, values, rules):
    """Published fields for one feature, or None if history is too short or flat."""
    frequency = feature["frequency"]
    if len(values) < 1 + rules["minimum_history"][frequency]:
        return None
    period, newest = values[-1]
    history = np.array([v for _, v in values[:-1]][-rules["window"][frequency]:])
    mean, sd = history.mean(), history.std(ddof=1)
    if sd < 1e-12:
        return None
    z = min(3.0, max(-3.0, (newest - mean) / sd))
    # ASSUMPTION: the subscore uses the unrounded z
    subscore = 100 * 0.5 * math.erfc(-feature["sign"] * z / math.sqrt(2))
    return {"period": period.isoformat(), "raw_value": round(newest, 6), "trailing_mean": float(mean),
            "trailing_sd": float(sd), "history_count": len(history), "z": round(float(z), 6),
            "subscore": subscore}


def run_pillars(spec, inp):
    cutoff = datetime.fromisoformat(inp["cutoff"].replace("Z", "+00:00"))
    rules = spec["pillar_scoring"]
    data, dropped, unusable = {}, {}, set()
    for series in spec["series"]:
        sid = series["id"]
        data[sid], n = sample(spec, series, inp["inputs"].get(sid, []), cutoff)
        if n:
            dropped[sid] = n
        if not data[sid] or is_stale(spec, series, max(data[sid]), cutoff):
            unusable.add(sid)

    pillars = {}
    for pillar, minimum in rules["minimum_coverage"].items():
        members = [f for f in spec["features"] if f["pillar"] == pillar]
        scored = {}
        for f in members:
            ok = not unusable & set(f["series"])
            scored[f["id"]] = score_feature(f, feature_values(f, data), rules) if ok else None
        available = [f for f in members if scored[f["id"]]]
        weight = sum(f["weight"] for f in available)
        required_ok = all(scored[f["id"]] for f in members if f["required"])
        coverage = weight / sum(f["weight"] for f in members)
        condition = None
        for f in available:
            r = scored[f["id"]]
            r["contribution_points"] = f["weight"] / weight * (r["subscore"] - 50)
        if required_ok and coverage >= minimum:
            condition = round(50 + sum(scored[f["id"]]["contribution_points"] for f in available), 4)
        pillars[pillar] = {"condition": condition, "features": scored}
    scores = [p["condition"] for p in pillars.values()]
    average = None if None in scores else round(sum(scores) / len(scores), 4)
    return {"four_pillar_average": average, "rows_not_counted": dropped, "pillars": pillars}


# ---------------------------------------------------------------- futures
class Futures:
    def __init__(self, spec, root):
        self.root, self.months = root, spec["futures"]["roots"][root]["months"]
        self.cme, self.nyse = Calendar(spec, "CMES"), Calendar(spec, "XNYS")

    def before_roll(self, d, year, month):
        first = date(year, month, 1)
        third_friday = first + timedelta(days=(4 - first.weekday()) % 7 + 14)
        monday = third_friday - timedelta(days=4)
        # The roll can only move later than this Monday, so the calendar is needed only from then on.
        return d < monday or d < self.cme.on_or_after(monday)

    def active(self, d, later=0):
        """Contract active on d; later=1 gives the next listed one."""
        live = [f"{self.root}{MONTH_CODE[m]}{y % 100:02d}"
                for y in (d.year, d.year + 1) for m in self.months if self.before_roll(d, y, m)]
        return live[later]


def pick_anchor(session, bars):
    """First 5-minute bar starting in [09:30, 09:40] New York."""
    day = date.fromisoformat(session)
    intended = datetime.combine(day, time(9, 30), NEW_YORK).astimezone(timezone.utc)
    for start, price in sorted(bars):
        offset = (datetime.fromisoformat(start.replace("Z", "+00:00")) - intended).total_seconds()
        if 0 <= offset <= 600:
            return {"observed_at": start, "price": price, "offset_seconds": int(offset)}
    return None


def price_table(anchors, remove):
    gone = {tuple(r) for r in remove}
    return {(c, date.fromisoformat(d)): p for c, d, p in anchors
            if p is not None and (c, d) not in gone}


def log_return(prices, contracts, start, end):
    """Return of the first contract that has both end prices, else None."""
    for c in contracts:
        if (c, start) in prices and (c, end) in prices:
            return math.log(prices[c, end] / prices[c, start])
    return None


def target(futures, prices, d0):
    total = 0.0
    start = d0
    for _ in range(5):
        end = futures.nyse.shift(start, 1)
        r = log_return(prices, (futures.active(start), futures.active(start, 1)), start, end)
        if r is None:
            return {"rv": None, "log_rv": None, "null": True}
        total += r * r
        start = end
    rv = math.sqrt(total)
    return {"rv": rv, "log_rv": math.log(max(rv, 1e-5)), "null": False}


def linked_returns(futures, prices, forecast_session, n):
    """Linked log returns over the n sessions ending the session before the forecast session."""
    last = futures.nyse.shift(forecast_session, -1)
    days = [last]
    for _ in range(n):
        days.insert(0, futures.nyse.shift(days[0], -1))
    returns, missing, i = [], 0, 0
    while i < n:
        start = days[i]
        # ASSUMPTION: "45 sessions later" is measured from the step's start, in NYSE sessions
        contracts = (futures.active(start), futures.active(futures.nyse.shift(start, 45)))
        for j in range(i + 1, n + 1):
            r = log_return(prices, contracts, start, days[j])
            if r is not None:
                break
        else:
            return None  # covers an absent first anchor and a walk that cannot reach the end
        returns.append(r)
        missing += j - i - 1
        i = j
    return returns if missing <= n // 10 else None


def trailing_features(futures, prices, forecast_session, vix):
    out = {"log_vix": math.log(vix)}
    for n in (5, 20):
        rs = linked_returns(futures, prices, forecast_session, n)
        # ASSUMPTION: the 5/n scale is not adjusted for skipped sessions
        out[f"log_rv{n}"] = None if rs is None else round(
            math.log(max(math.sqrt(sum(r * r for r in rs) * 5 / n), 1e-5)), 8)
    rs = linked_returns(futures, prices, forecast_session, 40)
    if rs is None:
        out["drawdown_40s_v1"] = None
    else:
        level = np.concatenate([[0.0], np.cumsum(rs)])
        out["drawdown_40s_v1"] = round(math.exp(level[-1] - level.max()) - 1, 8)
    return out


# ---------------------------------------------------------------- walk-forward models
def fit(rows, columns, alpha):
    y = np.array([r["y"] for r in rows])
    model = {"intercept": float(y.mean()), "columns": columns, "rows": rows}
    if columns:
        X = np.array([[r[c] for c in columns] for r in rows])
        m, s = X.mean(axis=0), X.std(axis=0, ddof=1)
        s[s < 1e-12] = 1.0
        Z = (X - m) / s
        w = np.linalg.solve(Z.T @ Z + alpha * np.eye(len(columns)), Z.T @ (y - y.mean()))
        model.update(m=m, s=s, w=w)
    return model


def predict(model, row):
    if not model["columns"]:
        return round(model["intercept"], 8)
    if any(row[c] is None for c in model["columns"]):
        return None
    x = np.array([row[c] for c in model["columns"]])
    return round(float(model["intercept"] + ((x - model["m"]) / model["s"]) @ model["w"]), 8)


def walk_forward(spec, inp):
    est = spec["estimation"]
    rows = sorted(inp["rows"], key=lambda r: r["idx"])
    predictions = {str(i): {} for i in inp["report_idx"]}
    counts = {str(i): {} for i in inp["report_idx"]}
    last_fit = {}
    for name, definition in spec["models"].items():
        columns = definition["columns"]
        minimum = est["minimum_training_rows"].get(name, est["minimum_training_rows"]["others"])
        model = fitted_at = count = None
        for row in rows:
            now = row["idx"]
            if model is None or now - fitted_at >= est["refit_every_sessions"]:
                # "matured at least one session before the refit session"
                eligible = [r for r in rows if r["y"] is not None and r["matured"] <= now - 1
                            and all(r[c] is not None for c in columns)]
                count = len(eligible)
                if count >= minimum:
                    model, fitted_at = fit(eligible, columns, est["alpha"]), now
                    last_fit[name] = {
                        "fit_session": row["date"],  # ASSUMPTION: dates, not idx
                        "training_first_session": eligible[0]["date"],
                        "training_last_session": eligible[-1]["date"],
                        "rows": count, "intercept": model["intercept"],
                        "standardized_coefficients":
                            [float(w) for w in model["w"]] if columns else []}
            key = str(now)
            if key in counts:
                counts[key][name] = count
                p = predict(model, row) if model else None
                if p is not None:
                    predictions[key][name] = p
    return {"predictions": predictions, "training_rows": counts, "last_fit": last_fit}


# ---------------------------------------------------------------- comparison
def comparison(inp):
    triples = [t for t in zip(inp["y"], inp["prediction_a"], inp["prediction_b"]) if None not in t]
    y, a, b = np.array(triples, dtype=float).T
    loss_a, loss_b, n = (y - a) ** 2, (y - b) ** 2, len(y)
    out = {"n": n, "loss_a": float(loss_a.mean()), "loss_b": float(loss_b.mean()),
           "absolute_loss_difference": float(loss_a.mean() - loss_b.mean()), "absolute_ci95": None,
           "relative_loss_change_pct": float(100 * (loss_a.mean() / loss_b.mean() - 1)),
           "relative_ci95_pct": None}
    if n >= 20:
        # ASSUMPTION: both statistics use a generator started from the same seed, hence the same draws
        # The three constants below are prose in evaluation.uncertainty / evaluation.bootstrap.
        block, draws, seed = 10, 5000, 20261226
        k = math.ceil(n / block)
        starts = np.random.default_rng(seed).integers(0, n - block + 1, size=(draws, k))
        index = (starts[:, :, None] + np.arange(block)).reshape(draws, -1)[:, :n]
        mean_a, mean_b = loss_a[index].mean(axis=1), loss_b[index].mean(axis=1)
        out["absolute_ci95"] = np.percentile(mean_a - mean_b, [2.5, 97.5]).tolist()
        out["relative_ci95_pct"] = np.percentile(100 * (mean_a / mean_b - 1), [2.5, 97.5]).tolist()
    return out


def main(spec_path, inputs_path, out="results.json"):
    spec = json.loads(Path(spec_path).read_text())
    inp = json.loads(Path(inputs_path).read_text())
    futures = Futures(spec, inp["active_contract"]["root"])
    anchors = inp["target"]["anchors"]
    results = {
        "pillars": run_pillars(spec, inp["pillars"]),
        "active_contract": {d: futures.active(date.fromisoformat(d))
                            for d in inp["active_contract"]["dates"]},
        "anchor": {case: pick_anchor(inp["anchor"]["session"], bars)
                   for case, bars in inp["anchor"]["bars_start_and_open"].items()},
        "target": {name: target(futures, price_table(anchors, c["remove"]),
                                date.fromisoformat(c["forecast_session"]))
                   for name, c in inp["target"]["cases"].items()},
        "trailing_features": {name: trailing_features(futures, price_table(anchors, c["remove"]),
                                                      date.fromisoformat(c["forecast_session"]), c["vix"])
                              for name, c in inp["trailing_features"]["cases"].items()},
        "walk_forward": walk_forward(spec, inp["walk_forward"]),
        "comparison": comparison(inp["comparison"]),
    }
    out = Path(out)
    out.write_text(json.dumps(results, indent=1, allow_nan=False))
    print("wrote", out)


if __name__ == "__main__":
    if len(sys.argv) not in (3, 4):
        sys.exit(__doc__)
    main(*sys.argv[1:])
