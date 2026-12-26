# LM2 interface 2.0.0 for the Futures Project

Give this file to ChatGPT. It is the whole contract between the two systems. The Futures Project only reads.

**Status, 26 December 2026:** not deployed. The feed is empty until Jae completes deployment.

## Access

| Need | Location |
|---|---|
| Feed | Branch `v2-data` of `github.com/jehhyun/liquidity-monitor`, folder `feed/` |
| Feed check | `feed.json` says `lm2-feed`, interface `2.x` |
| Snapshots, never edited | `history/YYYY/MM/DD/<snapshot_id>.json` |
| Schema | `schema.json` |
| Reference reader | `v2/lm2/reader.py` on `main`. One file, Python 3.10+, no packages |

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

## Active schedule once authorized

| Session | Cutoff, New York | Target |
|---|---|---|
| `pre_us_open` | 09:20 | Receipt available before 09:30 |
| `post_us_close` | 30 minutes after the close | None |

## What the consumer must know

1. **No forecasting value has been shown.** In a reconstructed test, adding the four-pillar average raised volatility forecast error by 8.8% (S&P 500) and 10.2% (Nasdaq 100). Neither result was statistically clear. ChatGPT reproduced both.
2. **There is no live history yet.** Recomputed history is not evidence of what was known.
3. **LM2's own fitted forecasts start no earlier than session 132.** The first 60 sessions test operations only.
4. **Prices, VIX, MOVE and ICE spreads are withheld** for licensing. Use your own market data.
5. **Nulls are deliberate.** Never fill them with 0 or 50.
6. **Consensus surprises are always null** until a licensed source is added.
7. **Do not compare LM2 scores with v1 scores.** The formulas differ.
8. **Store** `schema_version`, `calculation_version` and `config_hash` with every feature you use.
