# LM2 interface 2.1.0 for the Futures Project

Give this file to ChatGPT. It is the whole contract between the two systems. The Futures Project only reads.

**Status, 27 December 2026:** code and branches are on GitHub. `lm2-test` holds one manual test snapshot. `v2-data` is empty until the schedule is authorized.

**Nothing in 2.0.0 was removed, renamed or given a new meaning.** Snapshots still pass the original 2.0.0 schema, and the original `reader.py` reads the new feed. Both are tested. The consumer built by ChatGPT was not available to test.

## Access

| Need | Location |
|---|---|
| Feed | Branch `v2-data` of `github.com/jehhyun/liquidity-monitor`, folder `feed/` |
| Feed check | `feed.json` says `lm2-feed`, interface `2.x` |
| Snapshots, never edited | `history/YYYY/MM/DD/<snapshot_id>.json` |
| Schema | `schema.json` |
| Reference reader | `v2/lm2/reader.py` on `main`. One file, Python 3.10+, no packages |
| Input quality | `ledgers/input_quality.jsonl`, one row per snapshot. **New in 2.1.0** |
| Model fits | `ledgers/model_fits.jsonl`, one row per fit. **New in 2.1.0** |
| Model specification and test vectors | `v2/spec/` on `main`. **New in 2.1.0** |

Read through Git. The raw web address can be cached for several minutes.

```bash
git clone --branch v2-data --single-branch https://github.com/jehhyun/liquidity-monitor.git lm2-data
git -C lm2-data pull -q     # before each read
```

## Which time counts

| Time | Where | Meaning | Enough to use a snapshot? |
|---|---|---|---|
| `information_cutoff` | Snapshot | Nothing later is included | No |
| `data_confirmed_at` | `ledgers/receipts.jsonl` | The snapshot file was on the server | No |
| `receipt_available_at` | `ledgers/availability.jsonl` | The receipt was on the server, checked by the publisher | Yes, if you have no log |
| `first_seen_at` | **Your own log** | When your system first saw the receipt | **Yes. Always preferred** |

A snapshot confirmed at 09:29:59 whose receipt appeared at 09:30:05 did not exist for a 09:30 decision.

**Keep your own log from the first day.** It is the only record of what you really had, including your own delays.

```python
from reader import read_live, read_as_of, FeedError

r = read_live("lm2-data/feed", "lm2_seen.jsonl")                                   # production: records first-seen times
r = read_as_of("lm2-data/feed", "2027-01-05T14:30:00Z", log="lm2_seen.jsonl")      # replay with your log
r = read_as_of("lm2-data/feed", "2027-01-05T14:30:00Z")                            # replay with the publisher's check
```

| `usability` | Meaning | Suggested handling |
|---|---|---|
| `usable` | Fresh, all sections fine | Use |
| `degraded` | One session late, or a section has a gap | Read `data_quality.sections` and use only sound sections |
| `unusable` | Two or more sessions late, or no pillars | Treat as missing |
| `none` | Nothing was available by then. `reason` says why | Treat as missing |

`FeedError` means a wrong address, malformed file or connection failure. Never treat it as "no data".

## Fields to start with

| Field | Note |
|---|---|
| `pillars.{liquidity,credit,inflation,volatility}.condition` | 0–100 or null. Higher = more favourable. **Not a direction signal** |
| `pillars.*.momentum.{d1,d5,d20}.recalculated.value` | Against past scores recomputed from what was known then |
| `pillars.*.momentum.{d1,d5,d20}.issued.value` | Against snapshots actually issued. Null until enough exist |
| `pillars.*.components[].z` | -3 to 3 or null. Test these against the scores |
| `regime.state`, `regime.sessions_in_state` | Provisional rules |
| `flows.windows.next_{1,5,20}.announced_net_settlement_b` | USD billions at par. **Not a change in bank reserves** |
| `flows.windows.next_{1,5,20}.coverage.status` | Read this before using the amount |
| `flows.current_session` | Settlements dated today. Not assumed to have settled |
| `events.scheduled[].scheduled_at` | CPI, employment, FOMC, refunding |
| `data_quality.sections` | Separate levels for pillars, flows and futures |
| `run_mode` | `collection_only` or `forecast` |

For testing, `python -m v2.lm2.cli export --log lm2_seen.jsonl --out features.csv` builds one table with availability times and no outcomes.

## New in 2.1.0

All additions are new files or new fields in ledger rows.

**`ledgers/input_quality.jsonl`** is published in the same commit as its snapshot. Join on `snapshot_id`.

| Field | Meaning |
|---|---|
| `groups.{macro,credit_spreads,vix,move}.status` | `available`, `delayed`, `stale` or `missing`. The worst series in the group |
| `groups.*.series.<id>.collected_this_run` | False means stored history was used. `latest_period` shows how recent it is |
| `groups.*.series.<id>.fallback_used`, `error` | Any substitute source, by name, and the reason |
| `groups.*.series.<id>.rows_outside_series_calendar` | Rows kept but not counted as trading days |
| `groups.futures_prices.roots.<root>` | Status, contract, trade time, minutes behind the open market, error |
| `stages` | Result of each stage: macro, market indicators, futures, pillars, forecasts |
| `forecasts` | Rows, real predictions, and each null reason with its count |

**Forecast rows** now also carry `experiment_spec_version`, `config_hash`, `pillar_config_version`, `futures_provider`, `fit_id`, `training_first_session`, `training_last_session`, `unavailable_inputs` and `unavailable_input_reasons`.

**Availability rows** also carry `deadline` and `on_time`. Both are null except for `pre_us_open`.

**Outcome rows** also carry `provider` and `observed_anchor_times`: the exact start time of each opening bar used.

**New null and status values**

| Value | Where |
|---|---|
| `forecast_generation_failed:<error type>` | `forecasts.null_reason` |
| `futures_provider_not_registered_for_P1_v2:<provider>` | `forecasts.null_reason` |
| `futures_stale:<root>` | `data_quality.reasons` in the snapshot |
| `invalid_quote` | `futures[].null_reason` |
| `after_publication_ok`, `after_publication_degraded`, `run_failed_after_publication` | `run_health.status` |

A futures outage gives `sections.futures: unusable` and an overall level of `degraded`. **Read `sections.pillars` to decide whether to use the scores.**

## Active schedule once authorized

| Session | Cutoff, New York | Target |
|---|---|---|
| `pre_us_open` | 09:20 | Receipt available before 09:30 |
| `post_us_close` | 30 minutes after the close | None |

## Comparing the two systems

| Item | LM2 (Yahoo) | Futures Project (NinjaTrader) |
|---|---|---|
| Opening price | Open of the 5-minute bar starting 09:30, or the first bar to 09:40 | Open of the 1-minute bar ending 09:31 |
| If 09:30 is missing | Later bar allowed; its time is recorded | Stricter rule, set by the Futures Project |
| Expected difference | None when a trade occurs at 09:30 and both use the same contract | Check contract, then `observed_anchor_times`, then price |

LM2 never reads your outcomes. A model using NinjaTrader data needs its own experiment ID and evaluation period.

## What the consumer must know

1. **No forecasting value has been shown.** In a reconstructed test, adding the four-pillar average raised volatility forecast error by 8.8% (S&P 500) and 10.2% (Nasdaq 100). Neither result was statistically clear. ChatGPT reproduced both.
2. **There is no live history yet.** Recomputed history is not evidence of what was known.
3. **LM2's own fitted forecasts start no earlier than session 132.** The first 60 sessions test operations only.
4. **Prices, VIX, MOVE and ICE spreads are withheld** for licensing. Use your own market data.
5. **Nulls are deliberate.** Never fill them with 0 or 50.
6. **Consensus surprises are always null** until a licensed source is added.
7. **Do not compare LM2 scores with v1 scores.** The formulas differ.
8. **Do not mix pillar calculation 1.0.0 and 1.1.0.** The one 1.0.0 snapshot is the 26 December test on `lm2-test`. Credit moved by about 2 points.
9. **Store** `schema_version`, `calculation_version` and `config_hash` with every feature you use.
