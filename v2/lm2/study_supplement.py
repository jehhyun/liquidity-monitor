"""Exploratory additions to R1, requested by the independent review. R1 itself is not changed.

    python -m v2.lm2.study_supplement --private DIR --prices index_closes.json --cutoff 2026-12-26T09:57:45Z --out result.json"""
import argparse, json
import numpy as np
from . import experiment as X, frozen_r1 as R
from .store import Store
from .study import dataset

EXTRA = {f"{p}_alone": R.BASE + [p] for p in ("liquidity", "credit", "inflation", "volatility")}


def fixed_schedule(rows, raw, spec, models):
    """R1's refit schedule and common date set, for any extra set of columns."""
    allc = sorted({c for m in R.MODELS for c in R.columns(m, raw)}); good = lambda r: all(r.get(c) is not None for c in allc); par, since, out = {}, None, []
    for r in rows:
        if since is None or r["idx"] - since >= spec["fit"]["refit_every_sessions"]:
            tr = [t for t in rows if t["y"] is not None and t["matured"] < r["idx"] and good(t)]
            if len(tr) >= spec["fit"]["min_training"]["others"]:
                par = {m: (c, R.fit(np.array([[t[k] for k in c] for t in tr], float), np.array([t["y"] for t in tr], float), spec["fit"]["alpha"])) for m, c in models.items()}; since = r["idx"]
        if par and good(r) and r["y"] is not None:
            out.append({"date": r["date"], "y": r["y"], "pred": {m: float(R.predict(p, np.array([[r[k] for k in c]], float))[0]) for m, (c, p) in par.items()}})
    return out


def main():
    p = argparse.ArgumentParser(); [p.add_argument(x, required=True) for x in ("--private", "--prices", "--cutoff", "--out")]; a = p.parse_args()
    spec = R.FROZEN_SPEC; prices = json.load(open(a.prices)); out = {"study": "R1 supplement", "status": "exploratory; do not select weights from this", "reference": "M2_baseline", "instruments": {}}
    for name, key in (("SPX", "^GSPC"), ("NDX", "^NDX")):
        rows, raw = dataset(Store(a.private + "/observations"), dict(prices[key]), a.cutoff)
        full = [q for q in R.walk_forward(rows, raw, spec) if q["y"] is not None and len(q["pred"]) == 6]; ex = fixed_schedule(rows, raw, spec, {"M2_baseline": R.BASE, **EXTRA}); assert [q["date"] for q in ex] == [q["date"] for q in full]
        out["instruments"][name] = {"dates": len(full), "models": {m: X.compare(full, m) for m in ("M3_average", "M4_pillars", "M5_raw")}, "single_pillars": {m: X.compare(ex, m) for m in EXTRA},
                                    "M3_every_fifth_by_offset_pct": [X.compare(full[k::5])["relative_loss_change_pct"] for k in range(5)]}
    json.dump(out, open(a.out, "w"), indent=1); return out


if __name__ == "__main__":
    for n, r in main()["instruments"].items():
        for m, c in {**r["models"], **r["single_pillars"]}.items():
            print(n, m, f"{c['relative_loss_change_pct']:+.2f}%", "relative CI", [round(x, 2) for x in c["relative_ci95_pct"]], "absolute", round(c["absolute_loss_difference"], 4), [round(x, 4) for x in c["absolute_ci95"]])
        print(n, "offsets", [round(x, 1) for x in r["M3_every_fifth_by_offset_pct"]])
