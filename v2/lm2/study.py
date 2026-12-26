"""R1: reconstructed study defined in config/experiment.json. Exploratory and separate from the live pilot.

    python -m v2.lm2.study --private DIR --prices index_closes.json --cutoff 2026-12-26T09:57:45Z --out result.json"""
import argparse, json, math
from . import cal, frozen_r1 as X
from .pillars import Engine
from .store import Store
from .util import config, local_to_utc


def dataset(store, closes, cutoff):
    e = Engine(store, cutoff); days = [d for d in cal.sessions() if d in closes]; px = [closes[d] for d in days]; ret = [None] + [math.log(b / a) for a, b in zip(px, px[1:])]
    vix = e.series["vix_level"]; feats = sorted(e.series); rows = []
    for i, d in enumerate(days):
        c = local_to_utc(d, "09:20", "America/New_York"); s = {k: v["score"] for k, v in e.scores_at(c).items()}
        r = {"idx": i, "date": d, **s, "avg": sum(s.values()) / 4 if all(v is not None for v in s.values()) else None}
        x = vix.latest(c)[1]; r["log_vix"] = math.log(x) if x is not None else None
        for f in feats:
            r["raw_" + f] = e.series[f].latest(c)[1]
        rv = lambda n: math.log(max(math.sqrt(sum(x * x for x in ret[i - n:i]) * 5 / n), 1e-5)) if i > n else None  # closes through t-1
        r["log_rv5"], r["log_rv20"] = rv(5), rv(20); r["drawdown"] = px[i - 1] / max(px[max(0, i - 252):i]) - 1 if i else None
        r["y"] = math.log(max(math.sqrt(sum(x * x for x in ret[i + 1:i + 6])), 1e-5)) if i + 5 < len(px) else None; r["matured"] = i + 5
        rows.append(r)
    return rows, ["raw_" + f for f in feats]


def main():
    p = argparse.ArgumentParser(); [p.add_argument(x, required=True) for x in ("--private", "--prices", "--cutoff", "--out")]; a = p.parse_args()
    spec = X.FROZEN_SPEC; assert config("pillars.json")["calc_version"] == spec["pillar_calc_version"], "R1 needs the original pillar rules"; prices = json.load(open(a.prices)); out = {"experiment": "R1_reconstructed", "spec_version": spec["spec_version"], "cutoff": a.cutoff, "instruments": {}}
    for name, key in (("SPX", "^GSPC"), ("NDX", "^NDX")):
        rows, raw = dataset(Store(a.private + "/observations"), dict(prices[key]), a.cutoff); pr = X.walk_forward(rows, raw, spec); full = [q for q in pr if q["y"] is not None and len(q["pred"]) == 6]
        drop = lambda lo, hi: [q for q in full if not lo <= q["date"] <= hi]
        out["instruments"][name] = {"all_dates": X.compare(pr), "every_fifth": X.compare(full[::5]), "first_half": X.compare(full[:len(full) // 2]), "second_half": X.compare(full[len(full) // 2:]),
                                    "drop_2025_04": X.compare(drop("2025-04-02", "2025-05-02")), "drop_2026_11": X.compare(drop("2026-11-05", "2026-12-11"))}
    json.dump(out, open(a.out, "w"), indent=1); return out


if __name__ == "__main__":
    o = main()
    for n, r in o["instruments"].items():
        for k, c in r.items():
            print(n, k, c["common_dates"], c.get("first"), c.get("last"), {m: round(v, 4) for m, v in c.get("mse", {}).items()})
            if "vs_M2_baseline" in c:
                print("    vs M2:", {m: (round(v["relative_change_pct"], 1), v["ci95"] and [round(x, 4) for x in v["ci95"]]) for m, v in c["vs_M2_baseline"].items()}, " M3 vs M5:", round(c["vs_M5_raw"]["M3_average"]["relative_change_pct"], 1), c["vs_M5_raw"]["M3_average"]["ci95"])
