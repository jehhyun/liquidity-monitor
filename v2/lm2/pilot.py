"""Live forecast ledger, outcomes and grading for experiment P1. Forecasts are never rewritten."""
import math
from pathlib import Path
from . import CODE_VERSION, cal, experiment as X, futures
from .util import append_jsonl, config, iso, local_to_utc, now, parse_utc, read_jsonl, rnd, sha


def anchors_from(rows):
    return {(r["contract"], r["date"]): r["price"] for r in rows if r["price"] is not None}


def add_anchors(private, contract, bars, received_at, origin="live"):
    """Store one 09:30 anchor per session. Prices stay in the private store."""
    out = []
    for d in sorted({b[0][:10] for b in bars}):
        if not cal.is_session(d) or futures.anchor_time(d) + __import__("datetime").timedelta(minutes=10) > parse_utc(received_at):
            continue
        a = futures.pick_anchor([(t, o) for t, o, *_ in bars if t[:10] == d], d)
        if a:
            out.append({"key": f"{contract}:{d}", "contract": contract, "date": d, "at": a["at"], "price": a["price"], "received_at": iso(received_at), "origin": origin})
    return append_jsonl(Path(private) / "anchors.jsonl", out, "key")


def baseline_features(root, session, anchors, vix, any_contract=None):
    """Trailing volatility and drawdown from anchors strictly before the forecast session."""
    spec = config("futures.json")["roots"][root]; k = any_contract or cal.active_contract(root, spec, session)["contract"]
    px = []
    for i in range(252, 0, -1):
        p = anchors.get((k, cal.shift(session, -i)))
        px.append(p)
    r = [math.log(b / a) if a and b else None for a, b in zip(px, px[1:])]
    f = lambda n: rnd(math.log(max(math.sqrt(sum(x * x for x in r[-n:]) * 5 / n), 1e-5)), 8) if len(r) >= n and all(x is not None for x in r[-n:]) else None
    have = [p for p in px if p]
    return {"log_vix": math.log(vix) if vix else None, "log_rv5": f(5), "log_rv20": f(20), "drawdown": rnd(have[-1] / max(have) - 1, 8) if have and px[-1] else None, "drawdown_window_sessions": len(have)}


def issue(feed, private, snap, issued_at=None):
    """One forecast row per instrument, horizon and model. Models without enough history are null with a reason."""
    spec = config("experiment.json")["P1_primary"]; d = snap["information_cutoff"][:10]
    if snap["session"] != spec["issue_slot"]:
        return 0
    anc = read_jsonl(Path(private) / "anchors.jsonl"); A = anchors_from(anc); led = Path(feed) / "ledgers/forecasts.jsonl"; out = []
    for root in ("ES", "NQ"):
        k = cal.active_contract(root, config("futures.json")["roots"][root], d)
        # expanding mean of matured targets; reconstructed anchors may train, never grade
        ys = []
        for s in sorted({x["date"] for x in anc if x["contract"].startswith(root)}):
            if cal.shift(s, 5) < d:
                v, _ = futures.realized_vol(root, s, A)
                if v is None:
                    v = _single_contract(k["contract"], s, A)
                if v is not None:
                    ys.append(math.log(max(v, 1e-5)))
        fitted, matured = _model_predictions(private, root, d, snap, A, spec)
        for m in X.MODELS:
            need = spec["fit"]["min_training"].get(m, spec["fit"]["min_training"]["others"])
            pred = rnd(sum(ys) / len(ys), 8) if m == "M0_mean" and len(ys) >= need else fitted.get(m) if m != "M0_mean" else None
            out.append({"forecast_id": f"P1-{root}-5-{d}-{m}", "experiment": "P1_primary", "snapshot_id": snap["snapshot_id"], "issued_at": iso(issued_at or now()), "information_cutoff": snap["information_cutoff"], "instrument": root, "contract": k["contract"],
                        "horizon_sessions": 5, "target": "log_realized_vol_5_sessions", "model": m, "model_version": CODE_VERSION, "prediction": pred, "training_count": len(ys) if m == "M0_mean" else matured,
                        "training_origin": "includes_reconstructed_anchors" if m == "M0_mean" else None, "null_reason": None if pred is not None else (f"insufficient_training_history_needs_{need}" if (len(ys) if m == "M0_mean" else matured) < need else "input_unavailable"),
                        "first_anchor_session": d, "matures_session": cal.shift(d, 5)})
    return append_jsonl(led, out, "forecast_id")


def _model_predictions(private, root, d, snap, A, spec):
    """M1 to M5. The feature row is stored when the forecast is issued, so training uses what was known then.

    Uses the same walk-forward code as the reconstructed study."""
    P = snap["pillars"]; raw = {f"raw_{c['feature']}": c["raw_value"] for p in P.values() for c in p["components"]}
    row = {"key": f"{root}:{d}", "root": root, "date": d, **baseline_features(root, d, A, raw.get("raw_vix_level")), "avg": snap["composites"]["four_pillar_average"], **{k: p["condition"] for k, p in P.items()}, **raw}
    led = Path(private) / "features.jsonl"; append_jsonl(led, [row], "key")
    S = cal.sessions(); i0 = S.index(d); rows = []
    for r in read_jsonl(led):
        if r["root"] == root and r["date"] <= d:
            i = S.index(r["date"]); v = futures.realized_vol(root, r["date"], A)[0] if i + 5 < i0 else None
            rows.append(dict(r, idx=i, matured=i + 5, y=math.log(max(v, 1e-5)) if v is not None else None))
    pr = X.walk_forward(rows, sorted(raw), spec)
    return {m: rnd(v, 8) for m, v in pr[-1]["pred"].items() if m != "M0_mean"}, sum(r["y"] is not None for r in rows)


def _single_contract(contract, s, A):
    p = [A.get((contract, cal.shift(s, i) if i else s)) for i in range(6)]
    return math.sqrt(sum(math.log(b / a) ** 2 for a, b in zip(p, p[1:]))) if all(p) else None


def grade(feed, private, at=None):
    """Append outcomes for matured forecasts. Late or unpublished snapshots are missed runs, not predictions."""
    t = parse_utc(at) if at else now(); feed = Path(feed)
    rec = {r["snapshot_id"]: r for r in read_jsonl(feed / "ledgers/receipts.jsonl")}
    A = anchors_from([a for a in read_jsonl(Path(private) / "anchors.jsonl") if a["origin"] == "live"]); out = []
    done = {o["forecast_id"] for o in read_jsonl(feed / "ledgers/outcomes.jsonl")}
    for f in read_jsonl(feed / "ledgers/forecasts.jsonl"):
        m = f["matures_session"]
        if f["forecast_id"] in done or t < futures.anchor_time(m) + __import__("datetime").timedelta(minutes=10):
            continue
        dl = local_to_utc(f["first_anchor_session"], "09:30", "America/New_York"); r = rec.get(f["snapshot_id"])
        base = {"forecast_id": f["forecast_id"], "graded_at": iso(t), "matures_session": m, "outcome": None, "squared_error": None}
        if not r or parse_utc(r["published_at"]) >= dl:
            out.append(dict(base, status="missed_run", reason="no_publication_receipt" if not r else "published_at_or_after_0930_et")); continue
        v, why = futures.realized_vol(f["instrument"], f["first_anchor_session"], A)
        if v is None:
            if t < futures.anchor_time(cal.shift(m, 3)):
                continue  # give anchor collection three sessions to arrive before declaring it unscorable
            out.append(dict(base, status="unscorable", reason=why)); continue
        y = math.log(max(v, 1e-5))
        out.append(dict(base, status="graded" if f["prediction"] is not None else "no_prediction", reason=f["null_reason"], outcome=rnd(y, 8), squared_error=rnd((f["prediction"] - y) ** 2, 8) if f["prediction"] is not None else None))
    return append_jsonl(feed / "ledgers/outcomes.jsonl", out, "forecast_id")


def report(feed):
    """60-session report. Counts expected sessions from the calendar, not from what happened to run."""
    feed = Path(feed); rec = read_jsonl(feed / "ledgers/receipts.jsonl"); fc = read_jsonl(feed / "ledgers/forecasts.jsonl"); oc = {o["forecast_id"]: o for o in read_jsonl(feed / "ledgers/outcomes.jsonl")}
    pre = sorted(r["information_cutoff"][:10] for r in rec if r["session"] == "pre_us_open")
    L = ["# LM2 pilot report", ""]
    if not pre:
        L += ["No `pre_us_open` snapshot has been published yet. The 60-session pilot has **not started**.", ""]
        return "\n".join(L + TEMPLATE)
    s = [d for d in cal.sessions() if pre[0] <= d <= now().date().isoformat()][:60]
    ot = [r for r in rec if r["session"] == "pre_us_open" and parse_utc(r["published_at"]) < local_to_utc(r["information_cutoff"][:10], "09:30", "America/New_York")]
    L += [f"Sessions expected so far: {len(s)} of 60. Published on time: {len({r['information_cutoff'][:10] for r in ot})}. Missed or late: {len(s) - len({r['information_cutoff'][:10] for r in ot})}.", "", "| Instrument | Model | Forecasts | Graded | Mean squared error |", "|---|---|---|---|---|"]
    for root in ("ES", "NQ"):
        for m in X.MODELS:
            q = [f for f in fc if f["instrument"] == root and f["model"] == m]; g = [oc[f["forecast_id"]] for f in q if oc.get(f["forecast_id"], {}).get("status") == "graded"]
            L.append(f"| {root} | {m} | {sum(f['prediction'] is not None for f in q)} | {len(g)} | {('%.4f' % (sum(x['squared_error'] for x in g) / len(g))) if g else 'n/a'} |")
    return "\n".join(L + [""] + TEMPLATE)


TEMPLATE = """## To complete at 60 sessions

1. **Operations:** on-time rate, median publication delay, failed sources, stale or null pillars, corrections.
2. **Common dates:** number of dates on which every model was graded, and every excluded date with its reason.
3. **Primary comparison:** M3 against M2 for ES and NQ. Mean loss difference and block-bootstrap interval.
4. **Compression:** M3 against M5. If similar, report the operational value separately from predictive value.
5. **Range calibration:** coverage, width and interval score for 5 and 20 sessions.
6. **Checks:** every fifth date only; each stress episode removed.
7. **Decision:** continue, change (new version, new pilot) or stop. Sixty sessions cannot support a predictive claim.""".split("\n")
