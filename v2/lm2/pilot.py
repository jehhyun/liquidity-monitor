"""Live experiment P1_v2 (spec 2.1.0): anchors, features, forecasts, grading and the cohort report.

Every input is filtered by its receipt time. Forecasts, features and outcomes are append-only."""
import math
from datetime import timedelta
from pathlib import Path
from . import CODE_VERSION, cal, experiment as X, futures
from .store import registry
from .util import append_jsonl, config, iso, load_json, local_to_utc, now, parse_utc, read_jsonl, rnd, sha

EXPERIMENT = "P1_v2"
ROOTS = ("ES", "NQ")


def spec():
    return config("experiment.json")["P1_primary"]


# ---- anchors --------------------------------------------------------------
def anchors_from(rows, cutoff, origins=("live", "reconstructed"), field="price"):
    """(contract, session) -> price for anchors received by the cutoff, from the provider this experiment is registered with only."""
    c = parse_utc(cutoff); prov = spec()["futures_provider"]
    return {(r["contract"], r["date"]): r[field] for r in rows if r.get("provider", "yahoo") == prov and r["price"] is not None and r["origin"] in origins and parse_utc(r["received_at"]) <= c}


def add_anchors(private, contract, bars, received_at, live_from=None, provider="yahoo"):
    """Store one 09:30 anchor per session. Anchors for sessions before the pilot started are 'reconstructed' and never graded."""
    out = []; rec = parse_utc(received_at)
    for d in sorted({b[0][:10] for b in bars}):
        if not cal.is_session(d) or futures.anchor_time(d) + timedelta(minutes=10) > rec:
            continue
        a = futures.pick_anchor([(t, o) for t, o, *_ in bars if t[:10] == d], d)
        if a:
            org = "live" if live_from and d >= live_from else "reconstructed"
            out.append({"key": f"{contract}:{d}", "contract": contract, "date": d, "at": a["at"], "intended_at": a["intended_at"], "offset_seconds": a["offset_seconds"], "price": a["price"], "provider": provider, "received_at": iso(rec), "origin": org})
    return append_jsonl(Path(private) / "anchors.jsonl", out, "key")


def wanted_contracts(root, today, have):
    """Contracts to fetch: today's active one, plus the previous one until its roll-day anchor is stored.

    The vendor serves about 50 sessions, so once a contract becomes active its earlier anchors arrive too."""
    sp = config("futures.json")["roots"][root]; k = cal.active_contract(root, sp, today); out = [k]
    for i in range(1, 11):
        p = cal.active_contract(root, sp, cal.shift(today, -i))
        if p["contract"] != k["contract"]:
            roll = cal.on_or_after(p["roll_date"])
            if roll <= today and (p["contract"], roll) not in have:
                out.append(p)
            break
    return out


def anchors_missing_before(private, d):
    """Roots whose previous session has no stored anchor, so a pre-open run should try once more before its cutoff."""
    A = anchors_from(read_jsonl(Path(private) / "anchors.jsonl"), now()); y = cal.shift(d, -1)
    return [r for r in ROOTS if (cal.active_contract(r, config("futures.json")["roots"][r], y)["contract"], y) not in A]


def linked_returns(root, session, n, A):
    """Log returns ending at the session before `session`, each measured inside one contract.

    A missing session is bridged by one longer return in the same contract and counted. Returns (steps, missing, reason);
    steps are (sessions_spanned, log_return). The contract active at the start of a step is preferred; before the pilot, the
    next contract may stand in if it has both ends."""
    sp = config("futures.json")["roots"][root]; days = [cal.shift(session, -i) for i in range(n + 1, 0, -1)]
    names = lambda d: [cal.active_contract(root, sp, d)["contract"], cal.active_contract(root, sp, cal.shift(d, 45))["contract"]]
    steps, i, missing = [], 0, 0
    if not any((k, days[0]) in A for k in names(days[0])):
        return None, None, "no_anchor_at_window_start"
    while i < len(days) - 1:
        hit = None
        for j in range(i + 1, len(days)):
            k = next((k for k in names(days[i]) if (k, days[i]) in A and (k, days[j]) in A), None)
            if k:
                hit = (j, math.log(A[(k, days[j])] / A[(k, days[i])])); break
        if not hit:
            return None, None, "no_matched_contract_to_window_end"
        steps.append((hit[0] - i, hit[1])); missing += hit[0] - i - 1; i = hit[0]
    if missing > n // 10:
        return None, missing, f"missing_{missing}_of_{n}_sessions"
    return steps, missing, None


def baseline_features(root, session, A, vix):
    """Baseline inputs known before the session. Each window must be nearly complete: at most one missing session in ten."""
    out = {"log_vix": math.log(vix) if vix else None}; meta = {}
    for name, n in (("log_rv5", 5), ("log_rv20", 20)):
        s, miss, why = linked_returns(root, session, n, A)
        out[name] = rnd(math.log(max(math.sqrt(sum(r * r for _, r in s) * 5 / n), 1e-5)), 8) if s else None; meta[name] = {"missing_sessions": miss, "reason": why}
    s, miss, why = linked_returns(root, session, 40, A)
    if s:
        lvl = peak = 0.0
        for _, r in s:
            lvl += r; peak = max(peak, lvl)
        out[X.DRAWDOWN] = rnd(math.exp(lvl - peak) - 1, 8)
    else:
        out[X.DRAWDOWN] = None
    meta[X.DRAWDOWN] = {"missing_sessions": miss, "reason": why}
    out["window_reasons"] = meta
    return out


# ---- forecasts ------------------------------------------------------------
def on_time(row):
    """A feature row counts only if it was recorded before its own 09:30 anchor."""
    return parse_utc(row["recorded_at"]) < futures.anchor_time(row["date"])


def training_table(private, root, d, cutoff, current=None):
    """Feature rows recorded by the cutoff, with outcomes built only from live anchors received by the cutoff."""
    P = Path(private); c = parse_utc(cutoff); A = anchors_from(read_jsonl(P / "anchors.jsonl"), c, ("live",)); S = cal.sessions(); i0 = S.index(d); out = []
    for r in read_jsonl(P / "features.jsonl"):
        if r["experiment"] != EXPERIMENT or r["root"] != root or r["date"] >= d or not on_time(r) or parse_utc(r["recorded_at"]) > c:
            continue
        i = S.index(r["date"]); v = futures.realized_vol(root, r["date"], A)[0] if i + 5 < i0 else None
        out.append(dict(r, idx=i, matured=i + 5, y=math.log(max(v, 1e-5)) if v is not None else None))
    return out + ([dict(current, idx=i0, matured=i0 + 5, y=None)] if current else [])


PRIVATE_FIT = ("log_vix", "raw_vix", "raw_move", "raw_hy_oas", "raw_ig_oas")  # training means and SDs of licensed inputs are never published


def fit_id(root, m, f):
    """The digest keeps two fits apart if a late anchor changes a refit that is still in force."""
    return f"{EXPERIMENT}-{root}-{m}-{f['fit_session']}-{sha([[rnd(x, 8) for x in f['coefficients']], rnd(f['intercept'], 8)], 8)}"


def fit_rows(root, sp, fits):
    """(public, private) records of the fits in force. Standardized coefficients are public; moments of licensed inputs are not."""
    pub, prv = [], []
    for m, f in fits.items():
        k = {"fit_id": fit_id(root, m, f), "experiment": EXPERIMENT, "experiment_spec_version": config("experiment.json")["spec_version"], "instrument": root, "model": m, "model_version": CODE_VERSION, "fit_session": f["fit_session"],
             "training_first_session": f["training_first_session"], "training_last_session": f["training_last_session"], "training_rows": f["rows"], "alpha": sp["fit"]["alpha"], "columns": f["columns"], "intercept": rnd(f["intercept"], 10), "standardized_coefficients": [rnd(x, 10) for x in f["coefficients"]]}
        mean, sd = ([rnd(x, 10) for x in f[z]] if f[z] is not None else [] for z in ("means", "sds")); lock = [c.startswith(PRIVATE_FIT) for c in f["columns"]]
        prv.append(dict(k, training_means=mean, training_sds=sd))
        pub.append(dict(k, training_means=[None if x else v for x, v in zip(lock, mean)], training_sds=[None if x else v for x, v in zip(lock, sd)], withheld_columns=[c for x, c in zip(lock, f["columns"]) if x]))
    return pub, prv


def issue(feed, private, snap, recorded_at=None):
    """Append one row per instrument and model. A model without enough history, or without its inputs, is null with a reason.

    Rows are written before the snapshot is first pushed. A snapshot that already has a receipt can never gain a forecast."""
    sp = spec(); d = snap["information_cutoff"][:10]; t = parse_utc(recorded_at) if recorded_at else now(); cut = parse_utc(snap["information_cutoff"]); xs = config("experiment.json")["spec_version"]
    if snap["session"] != sp["issue_slot"] or snap["mode"] != "live":
        return 0
    if t >= futures.anchor_time(d):
        return 0  # too late to be a forecast; the grader and report show the session as missed
    if any(r["snapshot_id"] == snap["snapshot_id"] for r in read_jsonl(Path(feed) / "ledgers/receipts.jsonl")):
        return 0  # already confirmed without this forecast; adding one now would be retrospective
    P = snap["pillars"]; raw = {f"raw_{c['feature']}": c["raw_value"] for p in P.values() for c in p["components"]}; out = []; need = sp["fit"]["min_training"]; prov = config("futures.json")["provider"]
    for root in ROOTS:
        k = cal.active_contract(root, config("futures.json")["roots"][root], d); w, row, blocked = None, {}, None
        if prov != sp["futures_provider"]:
            blocked = f"futures_provider_not_registered_for_{EXPERIMENT}:{prov}"
        else:
            try:
                A = anchors_from(read_jsonl(Path(private) / "anchors.jsonl"), cut)
                row = {"key": f"{EXPERIMENT}:{root}:{d}", "experiment": EXPERIMENT, "root": root, "date": d, "information_cutoff": snap["information_cutoff"], "recorded_at": iso(t), "snapshot_id": snap["snapshot_id"],
                       **baseline_features(root, d, A, raw.get("raw_vix_level")), "avg": snap["composites"]["four_pillar_average"], **{x: p["condition"] for x, p in P.items()}, **raw}
                append_jsonl(Path(private) / "features.jsonl", [row], "key")
                w = X.walk_forward(training_table(private, root, d, cut, row), sorted(raw), sp)[-1]
                pub, prv = fit_rows(root, sp, w["fits"]); append_jsonl(Path(private) / "model_fits.jsonl", prv, "fit_id"); append_jsonl(Path(feed) / "ledgers/model_fits.jsonl", pub, "fit_id")
            except Exception as e:  # a modelling fault is recorded as a null forecast; the macro snapshot still goes out
                w, blocked = None, f"forecast_generation_failed:{type(e).__name__}"
        for m in X.MODELS:
            q = w["pred"].get(m) if w else None; n = w["training_rows"][m] if w else None; lim = need.get(m, need["others"]); f = w["fits"].get(m) if w else None
            if q is not None and not math.isfinite(q):
                q, blocked = None, "forecast_generation_failed:non_finite_prediction"
            gaps = [c for c in X.columns(m, sorted(raw)) if row.get(c) is None] if w else []; why = row.get("window_reasons", {})
            out.append({"forecast_id": f"{EXPERIMENT}-{root}-5-{d}-{m}", "experiment": EXPERIMENT, "snapshot_id": snap["snapshot_id"], "issued_at": iso(t), "information_cutoff": snap["information_cutoff"], "instrument": root, "contract": k["contract"], "horizon_sessions": 5,
                        "target": "log_realized_vol_5_sessions", "model": m, "model_version": CODE_VERSION, "prediction": rnd(q, 8), "eligible_training_rows": n, "training_rows_needed": lim,
                        "null_reason": None if q is not None else blocked or (f"insufficient_training_history:{n}_of_{lim}" if n < lim else "input_unavailable:" + ",".join(gaps)), "first_anchor_session": d, "matures_session": cal.shift(d, 5),
                        # added in interface 2.1.0
                        "experiment_spec_version": xs, "config_hash": snap["config_hash"], "pillar_config_version": snap["pillar_config_version"], "futures_provider": prov, "fit_id": fit_id(root, m, f) if f and q is not None else None,
                        "training_first_session": f["training_first_session"] if f and q is not None else None, "training_last_session": f["training_last_session"] if f and q is not None else None, "unavailable_inputs": gaps, "unavailable_input_reasons": {c: why[c]["reason"] for c in gaps if c in why and why[c]["reason"]}})
    return append_jsonl(Path(feed) / "ledgers/forecasts.jsonl", out, "forecast_id")


def forecast_summary(feed, sid):
    """What was recorded for one snapshot: how many rows, how many real predictions, and every reason for a null."""
    r = [f for f in read_jsonl(Path(feed) / "ledgers/forecasts.jsonl") if f["snapshot_id"] == sid]; why = {}
    for f in r:
        if f["null_reason"]:
            why[f["null_reason"]] = why.get(f["null_reason"], 0) + 1
    return {"rows": len(r), "with_prediction": sum(f["prediction"] is not None for f in r), "null_reasons": why}


# ---- grading --------------------------------------------------------------
def available_times(feed):
    return {r["snapshot_id"]: parse_utc(r["receipt_available_at"]) for r in read_jsonl(Path(feed) / "ledgers/availability.jsonl")}


def grade(feed, private, at=None):
    """Append outcomes for matured forecasts. Eligible only if the receipt was available before 09:30 ET, not merely pushed."""
    t = parse_utc(at) if at else now(); feed = Path(feed); av = available_times(feed); AR = read_jsonl(Path(private) / "anchors.jsonl"); A = anchors_from(AR, t, ("live",)); at_ = anchors_from([r for r in AR if r.get("at")], t, ("live",), "at"); out = []
    done = {o["forecast_id"] for o in read_jsonl(feed / "ledgers/outcomes.jsonl")}
    for f in read_jsonl(feed / "ledgers/forecasts.jsonl"):
        m = f["matures_session"]
        if f["forecast_id"] in done or t < futures.anchor_time(m) + timedelta(minutes=10):
            continue
        dl = futures.anchor_time(f["first_anchor_session"]); a = av.get(f["snapshot_id"])
        base = {"forecast_id": f["forecast_id"], "graded_at": iso(t), "matures_session": m, "outcome": None, "squared_error": None}
        if a is None or a >= dl:
            out.append(dict(base, status="missed_run", reason="receipt_availability_never_confirmed" if a is None else "available_at_or_after_0930_et")); continue
        v, why, used = futures.realized_vol(f["instrument"], f["first_anchor_session"], A, detail=True)
        if v is None:
            if t < futures.anchor_time(cal.shift(m, 3)):
                continue  # give anchor collection three sessions to arrive before declaring it unscorable
            out.append(dict(base, status="unscorable", reason=why)); continue
        y = math.log(max(v, 1e-5)); p = f["prediction"]; days = [f["first_anchor_session"]] + [cal.shift(f["first_anchor_session"], i) for i in range(1, 6)]
        seg = [{"contract": c, "from": at_.get((c, x)), "to": at_.get((c, z))} for c, x, z in zip(used, days, days[1:])]  # the times actually observed, so a late opening trade is visible
        out.append(dict(base, status="graded" if p is not None else "no_prediction", reason=f["null_reason"], outcome=rnd(y, 8), contracts=used, provider=spec()["futures_provider"], observed_anchor_times=seg, squared_error=rnd((p - y) ** 2, 8) if p is not None else None))
    return append_jsonl(feed / "ledgers/outcomes.jsonl", out, "forecast_id")


# ---- cohort and report ----------------------------------------------------
def cohort(feed, at=None, size=60):
    """The operational cohort: `size` consecutive NYSE sessions from the first on-time pre-open publication in forecast mode."""
    t = parse_utc(at) if at else now(); feed = Path(feed); av = available_times(feed); fc = {f["snapshot_id"] for f in read_jsonl(feed / "ledgers/forecasts.jsonl")}; by = {}
    for r in read_jsonl(feed / "ledgers/receipts.jsonl"):
        if r["session"] == "pre_us_open":
            by.setdefault(r["information_cutoff"][:10], []).append((r, av.get(r["snapshot_id"])))
    good = lambda d: next(((r, a) for r, a in by.get(d, []) if a and a < futures.anchor_time(d)), None)
    start = next((d for d in sorted(by) if good(d) and good(d)[0]["snapshot_id"] in fc), None)
    if not start:
        return None
    days = [start] + [cal.shift(start, i) for i in range(1, size)]; out = []
    for d in days:
        if t < futures.anchor_time(d):
            out.append({"date": d, "status": "upcoming"}); continue
        g = good(d); late = [a for _, a in by.get(d, []) if a]
        r = g[0] if g else None; a = g[1] if g else min(late) if late else None
        out.append({"date": d, "status": "on_time" if g else "late" if late else "availability_unconfirmed" if by.get(d) else "missed", "snapshot_id": r and r["snapshot_id"], "forecast_recorded": bool(r and r["snapshot_id"] in fc),
                    "delay_seconds": int((a - local_to_utc(d, "09:20", "America/New_York")).total_seconds()) if a else None})
    return {"start": start, "end": days[-1], "sessions": out}


def readiness(private, at=None):
    """What the anchor store can support today, per instrument."""
    t = parse_utc(at) if at else now(); d = cal.on_or_after(t.date().isoformat()); rows = read_jsonl(Path(private) / "anchors.jsonl"); A = anchors_from(rows, t); out = {}
    for root in ROOTS:
        sp = config("futures.json")["roots"][root]; back = 0; have = lambda x: any(c.startswith(root) and s == x for c, s in A)
        while back < 400 and have(cal.shift(d, -(back + 1))):
            back += 1
        live = sorted({r["date"] for r in rows if r["origin"] == "live" and r["contract"].startswith(root) and parse_utc(r["received_at"]) <= t})
        gaps = [x for x in cal.sessions() if live and live[0] <= x < d and x not in live]
        f = baseline_features(root, d, A, None); tr = training_table(private, root, d, t)
        ok = lambda cols: sum(r["y"] is not None and X.eligible(r, cols) for r in tr); raw = sorted({k for r in tr for k in r if k.startswith("raw_")})
        out[root] = {"as_of_session": d, "unbroken_lookback_sessions": back, "live_anchor_sessions": len(live), "missing_live_anchors": gaps, "windows": f["window_reasons"], "feature_rows": len(tr),
                     "eligible_training_rows": {m: ok(X.columns(m, raw)) for m in X.MODELS}, "needed": spec()["fit"]["min_training"]}
    return out


def evaluation(feed):
    """Matched-date comparison. Starts by itself on the first date where both models made real, graded forecasts."""
    feed = Path(feed); oc = {o["forecast_id"]: o for o in read_jsonl(feed / "ledgers/outcomes.jsonl") if o["status"] == "graded"}; out = {}
    for root in ROOTS:
        by = {}
        for f in read_jsonl(feed / "ledgers/forecasts.jsonl"):
            o = oc.get(f["forecast_id"])
            if f["instrument"] == root and f["experiment"] == EXPERIMENT and f["prediction"] is not None and o:
                by.setdefault(f["first_anchor_session"], {"date": f["first_anchor_session"], "y": o["outcome"], "pred": {}})["pred"][f["model"]] = f["prediction"]
        rows = [by[d] for d in sorted(by)]
        out[root] = {"primary": X.compare(rows), "secondary": X.compare(rows, "M3_average", "M5_raw")}
    return out


def report(feed, private=None, at=None):
    feed = Path(feed); co = cohort(feed, at); fc = read_jsonl(feed / "ledgers/forecasts.jsonl"); oc = {o["forecast_id"]: o for o in read_jsonl(feed / "ledgers/outcomes.jsonl")}; L = ["# LM2 pilot report", "", "## Operations: first 60 sessions", ""]
    if not co:
        L += ["**Not started.** No pre-open snapshot with forecasts has been available before 09:30 ET yet.", ""]
    else:
        S = co["sessions"]; past = [s for s in S if s["status"] != "upcoming"]; n = lambda k: sum(s["status"] == k for s in past); dl = sorted(s["delay_seconds"] for s in past if s["status"] == "on_time"); dates = {s["date"] for s in S}
        L += [f"Cohort: {co['start']} to {co['end']}. Sessions so far: {len(past)} of 60.", "", "| Result | Sessions |", "|---|---|", f"| Available on time | {n('on_time')} |", f"| Late | {n('late')} |", f"| Published, availability never confirmed | {n('availability_unconfirmed')} |", f"| Missed | {n('missed')} |",
              f"| Forecast rows recorded | {sum(s['forecast_recorded'] for s in past)} |", "", f"Median delay from cutoff to availability: {dl[len(dl) // 2] if dl else 'n/a'} seconds. Longest on-time delay: {dl[-1] if dl else 'n/a'} seconds.", "",
              "| Instrument | Model | Sessions with a real prediction | Null | Graded | Unscorable or missed | Latest training rows |", "|---|---|---|---|---|---|---|"]
        for root in ROOTS:
            for m in X.MODELS:
                q = [f for f in fc if f["instrument"] == root and f["model"] == m and f["first_anchor_session"] in dates and f["experiment"] == EXPERIMENT]; st = [oc.get(f["forecast_id"], {}).get("status") for f in q]
                L.append(f"| {root} | {m} | {sum(f['prediction'] is not None for f in q)} | {sum(f['prediction'] is None for f in q)} | {st.count('graded')} | {st.count('unscorable') + st.count('missed_run')} | {str(q[-1]['eligible_training_rows']) + ' of ' + str(q[-1]['training_rows_needed']) if q else 'n/a'} |")
        fail = {}
        for h in read_jsonl(feed / "ledgers/run_health.jsonl"):
            for k in (h.get("detail") or {}).get("source_problems", []) if isinstance(h.get("detail"), dict) else []:
                fail[k] = fail.get(k, 0) + 1
        L += ["", "Source failures: " + (", ".join(f"{k} ({v})" for k, v in sorted(fail.items(), key=lambda x: -x[1])) or "none recorded") + ".", ""]
    if private:
        L += ["## Readiness", "", "| Instrument | Unbroken anchor sessions | Missing live anchors | M2 training rows | M3 training rows | Needed |", "|---|---|---|---|---|---|"]
        for root, r in readiness(private, at).items():
            e = r["eligible_training_rows"]; L.append(f"| {root} | {r['unbroken_lookback_sessions']} | {len(r['missing_live_anchors'])} | {e['M2_baseline']} | {e['M3_average']} | {r['needed']['others']} |")
        L.append("")
    L += ["## Model evaluation: separate from the 60 sessions", ""]
    for root, r in evaluation(feed).items():
        p = r["primary"]
        L.append(f"- **{root}:** no matched M2 and M3 forecasts yet." if not p["n"] else f"- **{root}:** {p['n']} matched dates from {p['first']}. M3 against M2: relative loss change {p['relative_loss_change_pct']:+.1f}% (95% {p['relative_ci95_pct'] and [round(x, 1) for x in p['relative_ci95_pct']]}); absolute loss difference {p['absolute_loss_difference']:+.4f} (95% {p['absolute_ci95'] and [round(x, 4) for x in p['absolute_ci95']]}). {p['note'] or ''}")
    L += ["", "A null row is a record that no forecast was possible. It is not a prediction.", "", "## Not implemented", "", "- Terminal range calibration for 5 and 20 sessions.", "- The 3% intraperiod downside study.", "- Live single-pillar models. Those tests are exploratory and exist only in the R1 supplement."]
    return "\n".join(L)
