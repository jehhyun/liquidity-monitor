"""Writes model_spec.json and test_vectors.json from the live configuration and code.

    python -m v2.spec.build            write both files
    python -m v2.spec.build --check    fail if the committed files no longer match the code

All vector inputs are synthetic. Nothing here contains or is derived from market data."""
import json, math, random, sys, tempfile
from datetime import date, timedelta
from pathlib import Path
from v2.lm2 import CODE_VERSION, INTERFACE_VERSION, cal, experiment as X, futures, pilot
from v2.lm2.pillars import Engine
from v2.lm2.store import Store, registry
from v2.lm2.util import config, iso, local_to_utc, parse_utc, rnd

HERE = Path(__file__).parent
SPAN = ("2023-12-01", "2027-12-20")


def spec():
    P, E, F, reg = config("pillars.json"), config("experiment.json"), config("futures.json"), registry(); p1 = E["P1_primary"]
    wk = lambda: (date.fromisoformat(SPAN[0]) + timedelta(i) for i in range((date.fromisoformat(SPAN[1]) - date.fromisoformat(SPAN[0])).days) if (date.fromisoformat(SPAN[0]) + timedelta(i)).weekday() < 5)
    closed = lambda c: [d.isoformat() for d in wk() if not cal.is_session(d.isoformat(), c)]
    feats = [dict({k: f[k] for k in ("id", "series", "transform", "periods", "unit", "sign", "weight", "required", "group")}, pillar=n, frequency=f.get("frequency", "daily"), model_column="raw_" + f["id"]) for n, p in P["pillars"].items() for f in p["features"]]
    return {
        "format": "lm2-model-spec", "spec_format_version": "1.0.0", "interface_version": INTERFACE_VERSION, "code_version": CODE_VERSION, "experiment": "P1_v2", "experiment_spec_version": E["spec_version"], "pillar_calculation_version": P["calc_version"],
        "conventions": {"times": "UTC unless a zone is named. New York means America/New_York with daylight saving", "session": "NYSE trading day", "log": "natural logarithm", "sample_sd": "divide by n-1", "arithmetic": "IEEE double. Published values are rounded as stated under rounding; intermediate values are not rounded unless stated", "cutoff_date": "the UTC calendar date of the cutoff",
                        "null": "A missing value stays missing. Nothing is interpolated, carried forward or replaced by a default"},
        "calendars": {"meaning": {"XNYS": "NYSE sessions", "BOND": "US bond-market days: no Federal Reserve holidays, no Good Friday unless the jobs report falls on it, no Friday before a Saturday 4 July, 19 June, 11 November or 25 December", "FED": "Federal Reserve business days: Sunday holidays move to Monday, Saturday holidays are not observed", "CMES": "CME equity futures trading days, used for roll dates", "null": "every published date counts"},
                      "closed_weekdays": {"from": SPAN[0], "to_exclusive": SPAN[1], **{c: closed(c) for c in ("XNYS", "BOND", "FED", "CMES")}}, "weekends": "closed in every named calendar"},
        "series": [{"id": s["id"], "name": s["name"], "source": s["source"], "source_id": s["source_id"], "fallback": s.get("fallback"), "units": s["units"], "frequency": s["frequency"], "sample_calendar": s["calendar"], "input_group": s["input_group"], "redistribution": s["redistribution"], "publication_lag": s["release"]} for s in reg.values()],
        "publication_lag_rules": {"session_lag": "Released `lag` days of `calendar` after the period date, at `time` in `tz`. lag 0 is the period date itself", "day_lag": "Period date plus `lag` calendar days, moved forward to the next day of `calendar` if needed, at `time` in `tz`", "overrides": "Explicit release time for a named period, in the same tz",
                                  "note": "These are modelled times. A value collected live becomes usable at the later of its release time and the time LM2 received it. History collected in the first run uses the modelled time and is marked backfill"},
        "sampling": {"rule": P["sampling"]["rule"], "steps": ["Keep only observations known at the cutoff: release time and receipt time both at or before it, and period date not after the cutoff date", "Per period keep the newest vintage known at the cutoff", "For a daily series drop every period whose date is not in sample_calendar. The dropped rows are kept in storage and in the public observation files",
                     "For a feature with several series use only dates present in all of them, except net liquidity (see transforms)", "One remaining date is one step. Lookback periods and window lengths count steps, not calendar days"],
                     "reason": "FRED repeats the previous value of the ICE spread indices on holidays and adds genuine month-end values on weekends; the vendor shows VIX values on some NYSE holidays. Counting them shortens every change and adds copies to every window"},
        "transforms": {"level": "x[t]", "change": "x[t] - x[t-n]", "pct_change": "100 * (x[t] / x[t-n] - 1); undefined if x[t-n] <= 0", "spread_bp": "100 * (a[t] - b[t]) with the two series in listed order", "spread_bp_change": "s[t] - s[t-n], s = spread_bp",
                       "net_liquidity_change": "L[t] - L[t-n]; L = (WALCL - WTREGEN) / 1000 - RRP, in USD billions, on dates where WALCL and WTREGEN both exist. RRP is the latest RRPONTSYD value on or before that date and at most 7 calendar days old; without one the date is dropped", "n": "the feature's periods field, counted in steps"},
        "features": feats,
        "pillar_scoring": {"window": P["scaling"]["window"], "minimum_history": P["scaling"]["min_history"], "steps": ["v = newest feature value; h = up to `window` feature values immediately before v (v excluded). Fewer than minimum_history: the feature is unavailable", "z = (v - mean(h)) / sample_sd(h), then clipped to [-3, 3]. sample_sd below 1e-12: unavailable. The next step uses this z before any rounding", "subscore = 100 * Phi(sign * z), Phi = standard normal CDF",
                           "A feature is also unavailable if any of its series is stale or missing at the cutoff (see freshness)", "coverage = sum of weights of available features / sum of all weights", "The pillar is null if a required feature is unavailable or coverage < minimum_coverage", "contribution_points = (weight / available weight) * (subscore - 50), unrounded", "score = 50 + sum of contribution_points, rounded to 4 decimals"],
                           "minimum_coverage": {k: p["min_coverage"] for k, p in P["pillars"].items()}, "outliers": "Only the z clip at 3. Raw values are never trimmed or winsorized", "four_pillar_average": "Arithmetic mean of the four scores after each is rounded to 4 decimals; the mean is rounded to 4 decimals. Null if any pillar is null"},
        "freshness": {"rule": "Count the scheduled releases missed since the latest period, one step at a time, using publication_lag. A step is 7 days for a weekly series; otherwise one day of sample_calendar, or of the publication calendar if sample_calendar is null. Status is delayed when missed >= delayed_after_missed and stale when missed >= stale_after_missed", "limits": {s["id"]: s["freshness"] for s in reg.values()}, "stale_or_missing": "makes every feature that needs the series unavailable"},
        "futures": {"roots": {r: {k: v for k, v in F["roots"][r].items() if k in ("exchange", "months", "roll")} for r in pilot.ROOTS}, "roll_rule": "monday_before_third_friday: a contract stops being active on the Monday before the third Friday of its delivery month (next CMES day if closed). The active contract on day d is the nearest listed month with d < roll date", "contract_code": "root + month letter + two-digit year, for example ESH27", "month_letters": {"3": "H", "6": "M", "9": "U", "12": "Z"},
                    "roll_dates": {f"{y}-{m:02d}": cal.roll_date(F["roots"]["ES"], y, m) for y in (2026, 2027) for m in (3, 6, 9, 12)},
                    "anchor": {"intended_time": "09:30 New York", "lm2_rule": "Open of the first 5-minute bar whose start is in [09:30, 09:40], both ends included. The bar's start time is stored as the observed time and offset_seconds is that time minus 09:30", "provider": p1["futures_provider"], "none": "No such bar: no anchor. Never filled"},
                    "missing_price_fallback": "For a return, use the active contract at the start of the segment if it has both end prices, otherwise the next listed contract if it has both. Never mix contracts inside one return"},
        "target": {"name": "log_realized_vol_5_sessions", "definition": "y = log(max(RV, 1e-5)); RV = sqrt(sum of squared log returns r1..r5); r_i = log(P[d_i] / P[d_(i-1)]) between the anchors of consecutive NYSE sessions, d_0 = the forecast session", "annualized": False, "missing": "Any return without a usable contract makes the outcome null. The window is never extended", "matures": "at the anchor of the fifth session after the forecast session"},
        "model_columns": {
            "log_vix": "log of the newest VIX close known at the cutoff (raw_vix_level), not rounded",
            "log_rv5": "log(max(sqrt(S * 5 / 5), 1e-5)), S = sum of squared linked returns over the 5 sessions ending at the session before the forecast session (6 anchors)",
            "log_rv20": "log(max(sqrt(S * 5 / 20), 1e-5)), S over the 20 sessions ending at the session before the forecast session (21 anchors)",
            "drawdown_40s_v1": "exp(level_last - max(level)) - 1, level = cumulative linked log return over 40 sessions starting at 0 (41 anchors, the starting 0 included in the maximum)",
            "linked_returns": "Walk forward from the first anchor of the window. For each step use the active contract at the step's start if it has both prices; otherwise the contract that is active 45 NYSE sessions after the step's start, if it has both (this stand-in differs from the target's next-listed-contract rule and only matters near a roll). If neither reaches the next session, extend the step to the following session in the same way. Each skipped session counts as missing; a step over several sessions is one squared return, and the 5/n factor is not adjusted. Null if the first anchor is absent in both contracts, if the walk cannot reach the end, or if missing > floor(n / 10)",
            "rounding": "log_rv5, log_rv20 and drawdown_40s_v1 are rounded to 8 decimals before use", "avg": "four_pillar_average", "liquidity, credit, inflation, volatility": "pillar scores, rounded to 4 decimals (avg is the mean of these, rounded to 4)", "raw_<feature id>": "newest untransformed-by-scaling feature value (the transform applied, no z), rounded to 6 decimals"},
        "models": {m: {"definition": p1["models"][m], "columns": X.columns(m, sorted(f["model_column"] for f in feats))} for m in X.MODELS},
        "estimation": {"method": "Ridge regression on standardized columns with an unpenalized intercept", "formula": "m, s = column means and sample SDs of the training rows (s < 1e-12 is replaced by 1); Z = (X - m) / s; w = solve(Z'Z + alpha * I, Z'(y - mean(y))); prediction = mean(y) + ((x - m) / s) . w", "alpha": p1["fit"]["alpha"], "M0_mean": "prediction = mean(y) of the training rows",
                       "tuning": p1["fit"]["tuning"], "outliers": "none removed", "training_window": "Expanding: every eligible row since the first forecast session", "eligible_row": "Every column of that model is present, y is present, the row was recorded before its own 09:30 New York anchor, and its outcome matured at least one session before the refit session",
                       "minimum_training_rows": p1["fit"]["min_training"], "refit_every_sessions": p1["fit"]["refit_every_sessions"], "refit_clock": "Per model. Walk through all rows in date order. If the model has never been fitted, or at least refit_every_sessions sessions have passed since its last fit, count the eligible rows; if there are enough, refit and restart that model's clock; if not, count again at the next row. A refit may fall on a row that cannot itself be predicted. Between refits the last fit is used",
                       "note": "The walk is repeated each day from rows and outcomes received by that day's cutoff", "coefficients": "ledgers/model_fits.jsonl holds every fit used: standardized coefficients, intercept, training dates and row count. Training means and SDs of licensed inputs are withheld there"},
        "timing": {"slot": p1["issue_slot"], "information_cutoff": p1["cutoff"], "deadline": p1["publish_deadline"], "training_labels": p1["training_labels"]},
        "evaluation": {"loss": p1["loss"], "primary": p1["primary_comparison"], "secondary": p1["secondary_comparison"], "matching": "Only dates on which both compared models have a prediction and an outcome", "uncertainty": p1["uncertainty"],
                       "bootstrap_parameters": {"block": 10, "draws": 5000, "seed": 20261226, "minimum_dates": 20}, "bootstrap": "numpy default_rng(seed), restarted from the same seed for each comparison so both statistics use the same draws; k = ceil(n / 10); starts = integers(0, n - 9, size (5000, k)); each draw is the concatenated blocks cut to n. 2.5 and 97.5 percentiles with linear interpolation. In `primary` and `secondary` the first model is a and the second is b", "relative_loss_change_pct": "100 * (mean loss a / mean loss b - 1)", "absolute_loss_difference": "mean loss a - mean loss b"},
        "rounding": {"pillar score": 4, "z": 6, "raw feature value": 6, "prediction": 8},
        "reproducing_with_other_prices": "Replace the anchors with your own 09:30 prices and follow the same steps. Expect small differences because the prices, VIX source and missing sessions differ. Results from another price source are a separate experiment and must not be mixed with P1_v2 records"}


def _walk(seed, n, start, sd):
    g = random.Random(seed); x = start; out = []
    for _ in range(n):
        x *= math.exp(g.gauss(0, sd)); out.append(x)
    return out


def vectors():
    reg = registry(); V = {"format": "lm2-test-vectors", "note": "Synthetic numbers. Tolerance: 1e-6 absolute unless stated. Values are for checking an implementation and have no market meaning"}
    # 1. pillars
    base = {"WALCL": 6.7e6, "WTREGEN": 8e5, "WRESBAL": 3e6, "RRPONTSYD": 5.0, "SOFR": 4.17, "IORB": 4.15, "T5YIE": 2.2, "T10YIE": 2.3, "DFII5": 2.6, "DGS5": 4.8, "DCOILWTICO": 80, "NFCICREDIT": 0.5, "HY_OAS": 3.5, "IG_OAS": 1.0, "VIX": 17, "MOVE": 85, "TGA_DAILY": 8e5, "SRF_USAGE": 1.0}
    end = "2026-12-23"; cut = "2026-12-24T14:20:00Z"; ins = {}
    for sid, s in reg.items():
        if s["frequency"] == "weekly":
            d = date(2026, 12, 18 if sid == "NFCICREDIT" else 16); days = [(d - timedelta(7 * i)).isoformat() for i in range(120)][::-1]
        else:
            q = cal.sessions(s["calendar"] or "FED"); i = q.index(cal.on_or_before(end, s["calendar"] or "FED")); days = q[i - 329:i + 1]
        g = random.Random("v" + sid); x, r = 0.0, []
        for d in days:
            x = 0.95 * x + g.gauss(0, 0.02); r.append([d, round(base[sid] * (1 + x), 5)])
        ins[sid] = [p for p in r if cal.release_time(p[0], s["release"]) <= parse_utc(cut)]
    look = {s: dict(v) for s, v in ins.items()}
    ins["HY_OAS"] += [["2026-05-31", 3.9], ["2026-11-26", look["HY_OAS"]["2026-11-25"]], ["2026-11-11", look["HY_OAS"]["2026-11-10"]]]; ins["VIX"] += [["2026-11-26", 25.0], ["2026-09-07", 30.0]]; ins["IG_OAS"] += [["2026-05-31", 1.2]]
    for v in ins.values():
        v.sort()
    st = Store(tempfile.mkdtemp())
    for sid, v in ins.items():
        st.add(sid, [tuple(p) for p in v], cut, "backfill", "synthetic")
    e = Engine(st, cut); r = e.run()
    V["pillars"] = {"cutoff": cut, "assume": "Every row was released and received by the cutoff, with one vintage. Some rows are deliberately outside their series' calendar and must not count", "inputs": ins,
                    "expected": {"rows_not_counted": {k: v for k, v in e.not_counted.items() if v}, "four_pillar_average": r["composites"]["four_pillar_average"],
                                 "pillars": {k: {"condition": p["condition"], "features": {c["feature"]: {"period": c["period"], "raw_value": c["raw_value"], "trailing_mean": c["trailing_mean"], "trailing_sd": c["trailing_sd"], "history_count": c["history_count"], "z": c["z"], "subscore": c["subscore"], "contribution_points": c["contribution_points"]} for c in p["components"]}} for k, p in r["pillars"].items()}}}
    # 2. contracts and anchors
    F = config("futures.json")["roots"]; ds = ["2026-12-11", "2026-12-14", "2027-03-12", "2027-03-15", "2027-06-11", "2027-06-14", "2027-09-10", "2027-09-13"]
    V["active_contract"] = {"root": "ES", "dates": ds, "expected": {d: cal.active_contract("ES", F["ES"], d)["contract"] for d in ds}}
    bars = {"on_time": [["2026-12-23T14:25:00Z", 99.0], ["2026-12-23T14:30:00Z", 100.0], ["2026-12-23T14:35:00Z", 101.0]], "late_but_allowed": [["2026-12-23T14:25:00Z", 99.0], ["2026-12-23T14:40:00Z", 102.0]], "too_late": [["2026-12-23T14:25:00Z", 99.0], ["2026-12-23T14:45:00Z", 103.0]]}
    V["anchor"] = {"session": "2026-12-23", "bars_start_and_open": bars, "expected": {k: (lambda a: a and {"observed_at": a["at"], "price": a["price"], "offset_seconds": a["offset_seconds"]})(futures.pick_anchor([tuple(b) for b in v], "2026-12-23")) for k, v in bars.items()}}
    # 3. target and trailing features across the March 2027 roll
    s0 = "2027-01-04"; days = [s0] + [cal.shift(s0, i) for i in range(1, 60)]; H = dict(zip(days, _walk(11, 60, 7000, 0.01))); A = {("ESH27", d): round(p, 2) for d, p in H.items() if d <= "2027-03-15"}; A.update({("ESM27", d): round(p * 1.01, 2) for d, p in H.items() if d >= "2027-02-10"})
    cases = {"plain": (dict(A), "2027-02-16"), "across_roll": (dict(A), "2027-03-11"), "fallback_contract": ({k: v for k, v in A.items() if k != ("ESH27", "2027-03-15")}, "2027-03-11"), "one_missing_session": ({k: v for k, v in A.items() if k[1] != "2027-02-25"}, "2027-02-22")}
    V["target"] = {"anchors": [[c, d, p] for (c, d), p in sorted(A.items())], "cases": {}}
    for n, (a, d) in cases.items():
        v, why = futures.realized_vol("ES", d, a); V["target"]["cases"][n] = {"forecast_session": d, "remove": [list(k) for k in A if k not in a], "expected": {"rv": rnd(v, 10), "log_rv": rnd(math.log(max(v, 1e-5)), 10) if v is not None else None, "null": v is None}}
    V["trailing_features"] = {"anchors": "same as target.anchors", "cases": {}}
    miss1 = {k: v for k, v in A.items() if k[1] != "2027-02-25"}; miss5 = {k: v for k, v in A.items() if k[1] != "2027-03-16"}
    for n, (a, d) in {"before_roll": (A, "2027-03-09"), "after_roll": (A, "2027-03-22"), "one_missing_inside_20_and_40": (miss1, "2027-03-09"), "one_missing_inside_5": (miss5, "2027-03-19"), "too_little_history": (A, "2027-02-05")}.items():
        b = pilot.baseline_features("ES", d, a, 17.0); V["trailing_features"]["cases"][n] = {"forecast_session": d, "vix": 17.0, "remove": [list(k) for k in A if k not in a], "expected": {c: b[c] for c in X.BASE}}
    # 4. walk-forward
    raw = sorted("raw_" + f["id"] for p in config("pillars.json")["pillars"].values() for f in p["features"]); g = random.Random(5); rows, lv = [], -3.9
    for i in range(160):
        d = cal.shift(s0, i) if i else s0; lv = -3.9 + 0.9 * (lv + 3.9) + g.gauss(0, .1); c = {"log_vix": 2.8 + .4 * (lv + 3.9) + g.gauss(0, .05), "log_rv5": lv + g.gauss(0, .2), "log_rv20": lv + g.gauss(0, .1), X.DRAWDOWN: -abs(g.gauss(0, .03))}
        p = {k: round(50 + g.gauss(0, 12), 4) for k in ("liquidity", "credit", "inflation", "volatility")}; r = {**{k: round(v, 8) for k, v in c.items()}, **p, "avg": round(sum(p.values()) / 4, 4), **{k: round(g.gauss(0, 1), 6) for k in raw}}
        rows.append(dict(r, date=d, idx=i, matured=i + 5, y=round(lv + g.gauss(0, .25), 8) if i + 5 < 160 else None))
    for i in (40, 41, 42):
        rows[i]["log_rv5"] = None
    rows[70]["raw_vix_level"] = None; rows[90]["y"] = None
    W = X.walk_forward(rows, raw, pilot.spec()); pick = [19, 24, 25, 131, 132, 134, 135, 136, 137, 159]; last = W[-1]["fits"]
    V["walk_forward"] = {"report_idx": pick, "rows": [{k: v for k, v in r.items()} for r in rows], "raw_columns": raw, "note": "idx is the session number, matured the session at which y is known. Tolerance 1e-8", "expected_predictions": {str(i): {m: rnd(v, 10) for m, v in W[i]["pred"].items()} for i in pick}, "expected_training_rows": {str(i): W[i]["training_rows"] for i in pick},
                         "expected_last_fit": {m: {"fit_session": f["fit_session"], "training_first_session": f["training_first_session"], "training_last_session": f["training_last_session"], "rows": f["rows"], "intercept": rnd(f["intercept"], 10), "standardized_coefficients": [rnd(x, 10) for x in f["coefficients"]]} for m, f in last.items()}}
    # 5. comparison
    y = [r["y"] for r in rows[:60]]; g = random.Random(9); a = [round(v + g.gauss(0, .30), 8) for v in y]; b = [round(v + g.gauss(0, .28), 8) for v in y]; c = X.paired(y, a, b)
    V["comparison"] = {"y": y, "prediction_a": a, "prediction_b": b, "expected": {k: ([rnd(x, 8) for x in v] if isinstance(v, list) else rnd(v, 8) if isinstance(v, float) else v) for k, v in c.items()}, "note": "Intervals need numpy's default_rng. Another random generator should agree to about 10% of the interval width"}
    return V


def main():
    ok = True
    for name, o in (("model_spec.json", spec()), ("test_vectors.json", vectors())):
        t = json.dumps(o, indent=1 if name == "model_spec.json" else None, ensure_ascii=False) + "\n"; p = HERE / name
        if "--check" in sys.argv:
            same = p.exists() and p.read_text(encoding="utf-8") == t; ok &= same; print(name, "matches the code" if same else "DOES NOT MATCH")
        else:
            p.write_text(t, encoding="utf-8"); print(name, len(t))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
