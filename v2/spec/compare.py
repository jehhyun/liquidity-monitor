"""Compare any implementation's results with the test vectors:  python v2/spec/compare.py results.json [test_vectors.json]

results.json layout: see README.md in this folder. Standard library only."""
import json, sys
from pathlib import Path


def walk(want, got, path, tol, bad, n):
    if isinstance(want, dict):
        for k, v in want.items():
            if v is None and (got is None or k not in got):
                n[0] += 1; continue
            if got is None or k not in got:
                bad.append((f"{path}.{k}", "missing", v)); continue
            walk(v, got[k], f"{path}.{k}", tol, bad, n)
    elif isinstance(want, list):
        if not isinstance(got, list) or len(got) != len(want):
            bad.append((path, got, want)); return
        for i, (a, b) in enumerate(zip(want, got)):
            walk(a, b, f"{path}[{i}]", tol, bad, n)
    else:
        n[0] += 1
        num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool)
        same = abs(want - got) <= tol * max(1, abs(want)) if num(want) and num(got) else want == got
        if not same:
            bad.append((path, got, want))


def compare(results, vectors):
    v, r, bad, n = vectors, results, [], [0]; W = v["walk_forward"]
    walk(v["pillars"]["expected"]["pillars"], r["pillars"]["pillars"], "pillars", 1e-4, bad, n)  # published scores carry 4 decimals
    walk({k: v["pillars"]["expected"][k] for k in ("four_pillar_average", "rows_not_counted")}, r["pillars"], "pillars", 1e-4, bad, n)
    walk(v["active_contract"]["expected"], r["active_contract"], "active_contract", 0, bad, n)
    walk(v["anchor"]["expected"], r["anchor"], "anchor", 0, bad, n)
    walk({k: c["expected"] for k, c in v["target"]["cases"].items()}, r["target"], "target", 1e-9, bad, n)
    walk({k: c["expected"] for k, c in v["trailing_features"]["cases"].items()}, r["trailing_features"], "trailing_features", 2e-8, bad, n)
    walk(W["expected_predictions"], r["walk_forward"]["predictions"], "predictions", 1e-8, bad, n)
    walk({i: sorted(m) for i, m in W["expected_predictions"].items()}, {i: sorted(m) for i, m in r["walk_forward"]["predictions"].items()}, "models_present", 0, bad, n)
    walk(W["expected_training_rows"], r["walk_forward"]["training_rows"], "training_rows", 0, bad, n)
    walk(W["expected_last_fit"], r["walk_forward"]["last_fit"], "last_fit", 1e-8, bad, n)
    walk({k: x for k, x in v["comparison"]["expected"].items() if k != "note"}, r["comparison"], "comparison", 1e-6, bad, n)
    return n[0], bad


if __name__ == "__main__":
    v = json.loads(Path(sys.argv[2] if len(sys.argv) > 2 else Path(__file__).with_name("test_vectors.json")).read_text(encoding="utf-8"))
    n, bad = compare(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")), v)
    for p, got, want in bad[:40]:
        print(f"{p}: got {got}, expected {want}")
    print(f"{n} values compared, {len(bad)} differ"); sys.exit(bool(bad))
