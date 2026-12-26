# LM2 implementation report

26 December 2026. Calculation version `2.0.0-pilot.1`, schema `1.0.0`.

## 1. Status

| Part | Implemented | Tested with fixtures | Checked on live data | Scheduled | Deployed |
|---|---|---|---|---|---|
| Point-in-time store, revisions, freshness | Yes | Yes | Yes | No | No |
| Four pillars, momentum, percentile, regime | Yes | Yes | Yes | No | No |
| Treasury flows and daily cash balance | Yes | Yes | Yes | No | No |
| Fed operations schedule | Null with reason | Yes | No source verified | No | No |
| Event calendar and auctions | Yes | Yes | Yes | No | No |
| Consensus surprises | Formula and nulls | Yes | No source | No | No |
| Futures contracts and quotes | Yes | Yes | Yes | No | No |
| Futures roll handling | Yes | Yes | No roll observed live | No | No |
| Snapshots, reader, export, replay | Yes | Yes | Yes | No | No |
| Publishing and receipts | Yes | Yes, local Git remote | **Not on GitHub** | No | No |
| Forecast ledger and grading | Yes | Yes | No live forecast yet | No | No |
| 5- and 20-session intervals, 3% downside test | Spec and scoring formula only | No | No | No | No |
| Research page | Yes | Yes | Yes, local copy | n/a | No |
| Direct collection over HTTP | Yes | Failure path only | **No** | No | No |

"Checked on live data" means real responses fetched on 26 December through Jae's browser and passed to the pipeline as a recorded bundle. A few large responses were trimmed to the needed fields, and MOVE history was rounded to 0.1. The built-in HTTP collector uses the same parsers but has not yet reached a live source, because this environment blocks those sites.

**The 60-session pilot has not started.** It starts with the first `pre_us_open` snapshot confirmed as published before 09:30 ET.

## 2. Audit of v1

**How a reading is made.** A scheduled Claude session at about 15:00 Berlin time opens FRED, TradingView, Yahoo and TreasuryDirect in Chrome. Claude reads the values, judges the scores, writes a one-off Python script for that day, and uploads `latest.json`, a dated copy, the date index and the auction ledger. `docs/index.html` shows `latest.json`.

| Finding | Effect | LM2 response |
|---|---|---|
| Scores are judged by an AI with no numeric formula | Cannot be reproduced | Fixed formulas |
| One upload time for all inputs. No receipt or vintage per value | Cannot say what was known when | Each value has release, receipt and vintage |
| The file dated 2026-10-25 holds 4 November data | Look-ahead in any test that uses it | Left unchanged. Exclude it |
| The 2026-06-30 file was written on 1 July | One-day look-ahead | Left unchanged. Exclude it |
| About one trading day in six has no reading | Gaps look like holidays | Missed slots are recorded |
| Net liquidity mixes dates: Wednesday balance sheet, latest RRP | $5.899T shown. Matched dates give $5.890T | Three named definitions |
| Treasury cash is weekly | v1 showed $849.7B when the 23 December balance was $872.5B | Daily Treasury Statement added |
| Standing Repo Facility use is not tracked | Missed $34.0B on 1 December | Added as a separate indicator |
| No forecasts were stored | Nothing could be graded | Append-only forecast ledger |

**What depends on v1:** `docs/index.html`, the `tactical-memo` skill and the `position-review` skill. All read `docs/data/latest.json`. LM2 does not touch it.

**Name clash.** `latest.json` already has a block called `v2`, which is part of the v1 page. The new system is called LM2 and uses its own folder.

**Earlier automation.** The repository ran GitHub Actions until 1 July 2026. It was removed because it overwrote `index.html`. The LM2 workflow writes only to its own branch.

## 3. Architecture

```
sources -> observation store -> features -> pillars -> regime
              |                                |
              +-> flows, events, futures ------+-> snapshot -> validate -> redact
                                                                 |
       v2-data branch:  history/  latest.json  ledgers/  <- publish -> receipt
                                                                 |
                              reader.py, export, research page <-+
```

- **Private store:** full values. Kept on the runner or in an encrypted archive.
- **Public feed:** licensed values withheld. Scores, z-values and points are kept.
- **Publishing takes two commits.** The first adds the snapshot and pointer together. The second adds the receipt, after the remote confirms the first.

## 4. Where I departed from the specification

| Specification | What I did | Why |
|---|---|---|
| Feed files on the site | Separate `v2-data` branch | Every commit to `main` rebuilds the v1 site. A branch isolates v1 and makes removal simple |
| Momentum from comparable snapshots | Recomputed at the same clock time | One missed run would otherwise break 1-, 5- and 20-session changes |
| Percentile history | Recomputed with today's formula | There are no earlier LM2 snapshots |
| `/v2/latest.json` holds a snapshot | Holds a pointer | Smaller, and cannot disagree with the snapshot |
| Real yields with inflation | Kept outside the pillars | Real yields measure rates, not inflation. Exploratory only |
| Auction quality in Liquidity | Kept in the event ledger | v1's score was judgement. No tested formula exists |
| Publish futures prices | Contract details only | Exchange data licensing. The Futures Project has its own prices |
| Projected TGA change added to flows | Shown as a reconciliation | Treasury publishes a quarter-end assumption, not a daily forecast |
| Full historical vintages | Parser only | FRED's vintage API needs a key. The public CSV returned the same values for every vintage date I tried |

**Recommendations I question**

- **Sixty sessions cannot settle the primary question.** Five-session targets overlap, so 60 sessions hold about 12 independent outcomes. Models M1 to M5 also need 126 matured outcomes before their first forecast. The pilot can check operations and data quality only.
- **Six runs a day add little to slow data.** Most inputs change once a day or once a week. `pre_us_open` and `post_us_close` carry nearly all the value. The others are supported and can be removed from the workflow.

## 5. Validation

**Tests:** 43 pass on Python 3.13. An earlier set of 42 also passed on a second machine with Python 3.10. Six deliberate faults were introduced, and the tests caught each one. The page and v1 were rendered in Chromium without errors.

**Replay:** the real snapshot was rebuilt on two machines with an identical hash.

**Reconstructed study R1.** The specification was committed (`1de98c6`) before the code (`920c268`), and both before the run. It ran once and nothing was tuned afterwards.

Error is mean squared error on log 5-session volatility. Lower is better. 343 matched dates, 8 August 2025 to 17 December 2026.

| Model | S&P 500 | Nasdaq 100 |
|---|---|---|
| M0 Historical mean | 0.251 | 0.261 |
| M1 VIX only | **0.166** | 0.213 |
| M2 VIX, recent volatility, drawdown | 0.174 | **0.207** |
| M3 M2 plus four-pillar average | 0.189 | 0.228 |
| M4 M2 plus four pillars | 0.198 | 0.239 |
| M5 M2 plus raw inputs | 0.251 | 0.295 |

- **Primary comparison:** M3 was worse than M2 by 8.8% (95% range -5.9% to +25.5%) for the S&P 500 and 10.2% (-3.4% to +25.4%) for the Nasdaq 100. **No lift was demonstrated.** The ranges include zero, so harm is not proven either.
- **Compression:** M3 beat raw inputs by 25% (S&P 500, range excludes zero) and 23% (Nasdaq 100, range includes zero). The scores are a more stable summary than 16 raw inputs. That is an operational benefit, not a predictive one.
- **Checks:** results had the same sign on every fifth date, in both halves, and without November to December 2026. The planned check without April 2025 had no effect, because the first forecast came later.
- **Limits:** current-vintage data, modelled release times, cash indices rounded to whole points, and one major stress period. This is not the live experiment.

This differs from the December study, where v1's scores seemed to add to VIX. That study used v1's judged scores over six months.

## 6. Remaining gaps

| Gap | What is needed |
|---|---|
| Nothing is on GitHub | Push from Jae's computer. This environment blocks uploads |
| No schedule | Install the workflow file. The stored token lacks the Workflows permission |
| Yahoo may block GitHub's servers | Unknown until the first run. Futures and MOVE would become unavailable, VIX would use FRED |
| GitHub may start jobs late | Jobs start about 45 minutes early and wait. A later start is recorded as missed |
| No consensus source | A licensed calendar. Surprises stay null |
| No when-issued yields | A licensed source. Auction tails stay null |
| No true historical vintages | A free FRED API key |
| Fed operations schedule | A verified source for planned purchases or run-off |
| Licensed data | Withheld in LM2. **v1 already publishes VIX, MOVE and ICE spreads**, which Jae may want to review |
| Intervals and 3% downside test | Specified, not built. They need live outcomes first |
| Six-session delay in first grades | Normal: outcomes need five sessions |

## 7. Real values from the first snapshot

Cutoff 26 December 2026, 10:00:49 UTC. The full file is [`v2/samples/snapshot_valid.json`](../samples/snapshot_valid.json).

```json
{
  "snapshot_id": "20261226T100049Z-manual-4234049c8e",
  "information_cutoff": "2026-12-26T10:00:49Z",
  "pillars": {
    "liquidity":  {"condition": 47.6056},
    "credit":     {"condition": 36.3087},
    "inflation":  {"condition": 49.9513},
    "volatility": {"condition": 73.8013}
  },
  "regime": {"state": "MIXED", "since": "2026-12-01", "sessions_in_state": 19},
  "flows": {"windows": {"next_5": {"gross_issuance_b": 775.0, "gross_private_maturities_b": 705.183,
                                   "known_net_private_liquidity_b": -69.817, "complete": true}}},
  "data_quality": {"level": "ok", "pillars_available": 4}
}
```

This excerpt omits most fields. A failure example is in [`snapshot_degraded_fixture.json`](../samples/snapshot_degraded_fixture.json), which uses real data with the high-yield series removed.

## 8. Files changed

- **New:** everything under `v2/` and `docs/v2/`.
- **Edited:** `.gitignore`, two added lines.
- **Unchanged:** `docs/index.html`, `docs/data/`, `docs/memos/`, `docs/METHODOLOGY.md`, the scheduled task and both trading skills.
