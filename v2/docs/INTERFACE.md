# LM2 interface for the Futures Project

Give this file to ChatGPT. It is the whole contract between the two systems. The Futures Project only reads. It never writes to this repository.

## Access

| Need | Location |
|---|---|
| Feed root | Branch `v2-data` of `github.com/jehhyun/liquidity-monitor`, folder `feed/` |
| Web root | `https://raw.githubusercontent.com/jehhyun/liquidity-monitor/v2-data/feed` |
| Newest pointer | `latest.json` |
| Snapshots, never edited | `history/YYYY/MM/DD/<snapshot_id>.json` |
| Publication times | `ledgers/receipts.jsonl` |
| Schema | `schema.json` |
| Reference reader | `v2/lm2/reader.py` on `main`. One file, Python 3.10+, no packages |

**Use Git for live reads.** The raw web address can be cached for several minutes. This avoids that:

```bash
git clone --branch v2-data --single-branch https://github.com/jehhyun/liquidity-monitor.git lm2-data
git -C lm2-data pull -q     # before each read
python reader.py --feed lm2-data/feed --as-of 2026-12-28T14:30:00Z
```

## The one rule that matters

A snapshot may be used at time `T` only if its **receipt** has `published_at <= T`. Do not use `information_cutoff`, `computed_at` or the file date for this. `latest.json` is for display only. Historical tests must use the receipts.

```python
from reader import read_as_of
r = read_as_of("lm2-data/feed", "2026-12-28T14:30:00Z")
if r["usability"] == "usable":
    s = r["snapshot"]
    credit = s["pillars"]["credit"]["condition"]   # may be None
```

| `usability` | Meaning | Suggested handling |
|---|---|---|
| `usable` | Fresh, all pillars available | Use |
| `degraded` | One session late, or a pillar or input is unavailable | Use only non-null fields and log it |
| `unusable` | Two or more sessions late, or no pillars | Treat as missing |
| `none` | Nothing had been published by then | Treat as missing |

## Fields to start with

| Field | Type | Note |
|---|---|---|
| `pillars.{liquidity,credit,inflation,volatility}.condition` | 0–100 or null | Higher = more favourable. **Not a direction signal** |
| `pillars.*.momentum.{d1,d5,d20}.value` | points or null | |
| `pillars.*.components[].z` | -3 to 3 or null | Test these against the scores |
| `regime.state`, `regime.sessions_in_state` | text, integer | Provisional rules |
| `flows.windows.next_{1,5,20}.known_net_private_liquidity_b` | USD billions | Check `complete` as well |
| `events.scheduled[].scheduled_at` | UTC time | CPI, employment, FOMC, refunding |
| `data_quality.level` | ok, degraded, unusable | |

For testing, build one table from the published history: `python -m v2.lm2.cli export --out features.csv`. It contains features and publication times, and no outcomes. It lists only snapshots with a receipt, so it is empty until the first publish.

## Schedule once installed

| Session | Cutoff | Time zone |
|---|---|---|
| `asia_open` | 08:45 | Tokyo |
| `europe_open` | 07:45 | London |
| `pre_us_data` | 08:25 | New York |
| `pre_us_open` | 09:20, published before 09:30 | New York |
| `post_us_close` | 30 minutes after the close | New York |

## What the consumer must know

1. **No forecasting value has been shown.** In a reconstructed test, adding the four-pillar average raised volatility forecast error by 8.8% (S&P 500) and 10.2% (Nasdaq 100) against VIX plus recent volatility. Neither difference was statistically clear. Test the features yourself against simple baselines.
2. **History starts on 26 December 2026.** Earlier months can be recomputed only from today's data, which is not the same as what was known then. Do not backtest on them as if they were live.
3. **Prices, VIX, MOVE and ICE spreads are withheld** for licensing. Use your own market data for ES, NQ and VIX.
4. **Nulls are deliberate.** Never fill them with 0 or 50.
5. **Consensus surprises are always null** until a licensed source is added.
6. **Do not compare LM2 scores with v1 scores.** The formulas differ.
7. **LM2 may change after the pilot.** Store `schema_version`, `calculation_version` and `config_hash` with every feature you use.
