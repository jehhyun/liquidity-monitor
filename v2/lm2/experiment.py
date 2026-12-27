"""Models shared by the live pilot and the reconstructed study. All preprocessing is fitted on training rows only."""
import math
import numpy as np
from .util import config

MODELS = ["M0_mean", "M1_vix", "M2_baseline", "M3_average", "M4_pillars", "M5_raw"]
DRAWDOWN = "drawdown_40s_v1"
BASE = ["log_vix", "log_rv5", "log_rv20", DRAWDOWN]


def columns(model, raw):
    return {"M0_mean": [], "M1_vix": ["log_vix"], "M2_baseline": BASE, "M3_average": BASE + ["avg"], "M4_pillars": BASE + ["liquidity", "credit", "inflation", "volatility"], "M5_raw": BASE + raw}[model]


def fit(X, y, alpha):
    if X.shape[1] == 0:
        return None, None, np.zeros(0), float(y.mean())
    m, s = X.mean(0), X.std(0, ddof=1); s = np.where(s < 1e-12, 1.0, s); Z = (X - m) / s
    w = np.linalg.solve(Z.T @ Z + alpha * np.eye(Z.shape[1]), Z.T @ (y - y.mean()))
    return m, s, w, float(y.mean())


def predict(p, X):
    m, s, w, b = p
    return np.full(len(X), b) if m is None else b + ((X - m) / s) @ w


def eligible(row, cols):
    return all(row.get(c) is not None for c in cols)


def walk_forward(rows, raw, spec, models=MODELS):
    """Each model trains and predicts on its own inputs. A gap in one model's data never silences another.

    rows: dicts with features, y (log target or None), idx (session index), matured (session index when y is known).
    A label is used only if it matured strictly before the refit session. Each model keeps its own refit clock.
    Output rows carry pred, training_rows (the eligible count behind each model's current fit) and fits, which describes that fit."""
    rows = sorted(rows, key=lambda r: r["idx"]); f = spec["fit"]; mt = f["min_training"]; par, since, cnt, info = {}, {}, {}, {}; out = []
    for r in rows:
        ready = {}
        for m in models:
            c = columns(m, raw)
            if m not in since or r["idx"] - since[m] >= f["refit_every_sessions"]:
                tr = [t for t in rows if t["y"] is not None and t["matured"] < r["idx"] and eligible(t, c)]
                cnt[m] = len(tr)
                if len(tr) >= mt.get(m, mt["others"]):
                    par[m] = (c, fit(np.array([[t[k] for k in c] for t in tr], float).reshape(len(tr), len(c)), np.array([t["y"] for t in tr], float), f["alpha"])); since[m] = r["idx"]
                    info[m] = {"fit_session": r["date"], "training_first_session": tr[0]["date"], "training_last_session": tr[-1]["date"], "rows": len(tr), "columns": c, "means": par[m][1][0], "sds": par[m][1][1], "coefficients": par[m][1][2], "intercept": par[m][1][3]}
            ready[m] = cnt[m]
        out.append(dict(idx=r["idx"], date=r["date"], y=r["y"], training_rows=ready, fits=dict(info),
                        pred={m: float(predict(p, np.array([[r[k] for k in c]], float).reshape(1, len(c)))[0]) for m, (c, p) in par.items() if eligible(r, c)}))
    return out


def block_boot(d, block=10, draws=5000, seed=20261226):
    d = np.asarray(d, float); n = len(d)
    if n < 2 * block:
        return None
    rng = np.random.default_rng(seed); k = math.ceil(n / block)
    st = rng.integers(0, n - block + 1, (draws, k)); ix = (st[:, :, None] + np.arange(block)).reshape(draws, -1)[:, :n]
    return [float(x) for x in np.percentile(d[ix].mean(1), [2.5, 97.5])]


def paired(y, a, b, block=10, draws=5000, seed=20261226):
    """Squared-error comparison of prediction a against b on the same dates. Two separately labelled quantities:

    absolute_loss_difference: mean loss(a) - mean loss(b), with its own interval.
    relative_loss_change_pct: 100 * (mean loss(a) / mean loss(b) - 1), recomputed inside every bootstrap draw."""
    y, a, b = (np.asarray(x, float) for x in (y, a, b)); la, lb = (a - y) ** 2, (b - y) ** 2; n = len(y)
    r = {"n": n, "loss_a": float(la.mean()) if n else None, "loss_b": float(lb.mean()) if n else None, "absolute_loss_difference": None, "absolute_ci95": None, "relative_loss_change_pct": None, "relative_ci95_pct": None, "note": None}
    if not n:
        return dict(r, note="no_matched_dates")
    r["absolute_loss_difference"] = float((la - lb).mean()); r["relative_loss_change_pct"] = float(100 * (la.mean() / lb.mean() - 1))
    if n < 2 * block:
        return dict(r, note=f"interval_needs_{2 * block}_dates")
    rng = np.random.default_rng(seed); k = math.ceil(n / block); st = rng.integers(0, n - block + 1, (draws, k)); ix = (st[:, :, None] + np.arange(block)).reshape(draws, -1)[:, :n]
    A, C = la[ix].mean(1), lb[ix].mean(1)
    r["absolute_ci95"] = [float(x) for x in np.percentile(A - C, [2.5, 97.5])]; r["relative_ci95_pct"] = [float(x) for x in np.percentile(100 * (A / C - 1), [2.5, 97.5])]
    return r


def compare(preds, a="M3_average", b="M2_baseline"):
    """Match dates first, then compare. Only the two models being compared must exist on a date."""
    ok = [p for p in preds if p["y"] is not None and a in p["pred"] and b in p["pred"]]
    return dict(paired([p["y"] for p in ok], [p["pred"][a] for p in ok], [p["pred"][b] for p in ok]), model=a, reference=b, first=ok[0]["date"] if ok else None, last=ok[-1]["date"] if ok else None)


def regime_transition_metrics(predicted, actual, horizon=5):
    """predicted/actual: sets of session indices. A warning is correct if an entry follows within `horizon` sessions."""
    tp = [p for p in predicted if any(p < a <= p + horizon for a in actual)]
    hit = {a: min(p for p in predicted if p < a <= p + horizon) for a in actual if any(p < a <= p + horizon for p in predicted)}
    return {"precision": len(tp) / len(predicted) if predicted else None, "recall": len(hit) / len(actual) if actual else None,
            "median_warning_sessions": float(np.median([a - p for a, p in hit.items()])) if hit else None, "warnings": len(predicted), "events": len(actual)}


def interval_score(lo, hi, x, alpha=0.2):
    return (hi - lo) + (2 / alpha) * max(lo - x, 0) + (2 / alpha) * max(x - hi, 0)
