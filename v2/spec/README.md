# Reproducing the LM2 forecasts

| File | Purpose |
|---|---|
| `model_spec.json` | Every rule: series, calendars, publication lags, transforms, scaling, targets, contracts, models, estimation, evaluation |
| `test_vectors.json` | Synthetic inputs with expected outputs. No market data |
| `independent_check.py` | A second implementation, written from the specification alone. Needs only numpy |
| `compare.py` | Compares any implementation's results with the vectors |
| `build.py` | Regenerates the first two files from the live code. `--check` fails if they no longer match |

```bash
python v2/spec/independent_check.py v2/spec/model_spec.json v2/spec/test_vectors.json results.json
python v2/spec/compare.py results.json
```

To check your own implementation, write a `results.json` with the same layout and run `compare.py` on it.

**What cannot be reproduced exactly:** LM2's own live predictions use licensed VIX, MOVE and ICE spread values and Yahoo opening prices, which are not published. You can reproduce the method on your own data and compare. Every fit is described in `ledgers/model_fits.jsonl`, with the averages and standard deviations of licensed inputs withheld.
