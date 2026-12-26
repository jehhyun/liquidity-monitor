"""Models shared by the live pilot and the reconstructed study. All preprocessing is fitted on training rows only."""
import math
import numpy as np
from .util import config

MODELS = ["M0_mean", "M1_vix", "M2_baseline", "M3_average", "M4_pillars", "M5_raw"]
BASE = ["log_vix", "log_rv5", "log_rv20", "drawdown"]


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


def walk_forward(rows, raw, spec):
    """rows: dicts with features, y (log target or None), idx (session index), matured (session index when y is known).

    At each refit only rows matured strictly before the refit session are used."""
    rows = sorted(rows, key=lambda r: r["idx"]); f = spec["fit"]; mt = f["min_training"]; out = []; par = {}; since = None
    allc = sorted({c for m in MODELS for c in columns(m, raw)})
    good = lambda r: all(r.get(c) is not None for c in allc)
    for r in rows:
        if since is None or r["idx"] - since >= f["refit_every_sessions"]:
            tr = [t for t in rows if t["y"] is not None and t["matured"] < r["idx"] and good(t)]
            par = {}
            for m in MODELS:
                if len(tr) >= mt.get(m, mt["others"]):
                    c = columns(m, raw)
                    par[m] = (c, fit(np.array([[t[k] for k in c] for t in tr], float).reshape(len(tr), len(c)), np.array([t["y"] for t in tr], float), f["alpha"]))
            if len(par) == len(MODELS):
                since = r["idx"]
        out.append(dict(idx=r["idx"], date=r["date"], y=r["y"], pred={m: float(predict(p, np.array([[r[k] for k in c]], float).reshape(1, len(c)))[0]) for m, (c, p) in par.items()} if good(r) else {}))
    return out


def block_boot(d, block=10, draws=5000, seed=20261226):
    d = np.asarray(d, float); n = len(d)
    if n < 2 * block:
        return None
    rng = np.random.default_rng(seed); k = math.ceil(n / block)
    st = rng.integers(0, n - block + 1, (draws, k)); ix = (st[:, :, None] + np.arange(block)).reshape(draws, -1)[:, :n]
    return [float(x) for x in np.percentile(d[ix].mean(1), [2.5, 97.5])]


def compare(preds, seed=20261226):
    """Matched-date losses. Only dates with every model and a matured target count."""
    ok = [p for p in preds if p["y"] is not None and len(p["pred"]) == len(MODELS)]
    if not ok:
        return {"common_dates": 0, "excluded_dates": len(preds)}
    L = {m: np.array([(p["pred"][m] - p["y"]) ** 2 for p in ok]) for m in MODELS}
    diff = lambda a, b: {"mean_loss_difference": float((L[a] - L[b]).mean()), "relative_change_pct": float(100 * (L[a].mean() / L[b].mean() - 1)), "ci95": block_boot(L[a] - L[b], seed=seed)}
    return {"common_dates": len(ok), "excluded_dates": len(preds) - len(ok), "first": ok[0]["date"], "last": ok[-1]["date"], "mse": {m: float(v.mean()) for m, v in L.items()},
            "vs_M2_baseline": {m: diff(m, "M2_baseline") for m in MODELS if m != "M2_baseline"}, "vs_M5_raw": {m: diff(m, "M5_raw") for m in ("M3_average", "M4_pillars")}}


def regime_transition_metrics(predicted, actual, horizon=5):
    """predicted/actual: sets of session indices. A warning is correct if an entry follows within `horizon` sessions."""
    tp = [p for p in predicted if any(p < a <= p + horizon for a in actual)]
    hit = {a: min(p for p in predicted if p < a <= p + horizon) for a in actual if any(p < a <= p + horizon for p in predicted)}
    return {"precision": len(tp) / len(predicted) if predicted else None, "recall": len(hit) / len(actual) if actual else None,
            "median_warning_sessions": float(np.median([a - p for a, p in hit.items()])) if hit else None, "warnings": len(predicted), "events": len(actual)}


def interval_score(lo, hi, x, alpha=0.2):
    return (hi - lo) + (2 / alpha) * max(lo - x, 0) + (2 / alpha) * max(x - hi, 0)
