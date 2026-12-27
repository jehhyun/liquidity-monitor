# LM2 implementation report

27 December 2026. Code `2.0.0-pilot.3`, schema `2.0.0`, interface `2.1.0`, pillar calculation `1.1.0`. Covers the Futures Project integration. [CHANGELOG.md](CHANGELOG.md) lists each change, and [ARCHITECTURE.md](ARCHITECTURE.md) the design.

## 1. Status

| Part | Automated tests | Real captured data | Live on GitHub |
|---|---|---|---|
| Macro collection over HTTP | Yes | Yes | **Yes, once** (26 December, pilot.2) |
| VIX, MOVE and futures quotes from Yahoo | Yes | Yes | **Yes, once** (pilot.2) |
| Pillars, regime, Treasury flows | Yes | Yes | Yes, once (pilot.2) |
| Three-step publishing | Yes | Yes, on a stand-in | Yes, once, 3 seconds (pilot.2) |
| Pilot.3 code | Yes | Yes | **No** |
| Private store | Yes | Yes, with the real archive | No |
| 09:30 futures prices | Yes | Yes | No |
| Pre-open forecast before 09:30 New York | Yes | Yes, on a stand-in | No |
| Futures roll | Simulated | No | No. First on 15 March 2027 |
| Fitted forecasts and grading | Simulated, 138 sessions | No | No. Session 132 at the earliest |

**The pilot has not started, and no forecast has been issued.**

### Ready and not ready

- **Ready to deploy:** pilot.3, on the `lm2-test` branch.
- **Ready as a macro data source for testing:** the snapshot, receipts and input-quality records.
- **Not ready for the schedule:** tests B, C, D and E have not been run on GitHub.
- **Not ready as a forecast source:** fitted forecasts need about six months of outcomes.
- **Not shown:** any forecasting benefit from the pillars.

### Changes the Futures Project should make

Nothing is needed for it to keep working, as far as can be tested without its code. Recommended:

1. Accept any interface `2.x`. The feed now says `2.1.0`.
2. Read `ledgers/input_quality.jsonl` and use the scores when `sections.pillars` is `ok`, even if futures are missing.
3. Allow two `run_health` rows per run. The second has `slot: after_publication`.
4. Store `pillar_config_version`, and never compare scores from 1.0.0 with 1.1.0.
5. When outcomes differ, compare contract, then `observed_anchor_times`, then price.
6. Run its own model code against `v2/spec/test_vectors.json`.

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

- **Private store:** full values, model inputs and futures anchors, in a separate private Git repository.
- **Public feed:** licensed values withheld. Scores, z-values and points are kept.
- **Publishing takes three confirmed pushes:** the snapshot, its receipt, then the time the receipt was seen on the remote. Private rows are saved before any of them.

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
| Projected TGA change added to settlements | Shown as a reconciliation | Treasury publishes a quarter-end assumption, not a daily forecast |
| Full historical vintages | Parser only | FRED's vintage API needs a key. The public CSV returned the same values for every vintage date I tried |

**Recommendations I question**

- **Sixty sessions cannot settle the primary question.** Five-session targets overlap, so 60 sessions hold about 12 independent outcomes. Models M1 to M5 need 126 matured outcomes, so their first forecast comes at session 132 at the earliest. The pilot can check operations and data quality only.
- **Six runs a day add little to slow data.** Most inputs change once a day or once a week. Only `pre_us_open` and `post_us_close` are active. The others are configured but off.

## 5. Validation

**Tests**

| Check | Result |
|---|---|
| Full suite | 132 pass: the earlier 84, updated for new names, plus 48 new |
| New failure tests on pilot.2 before any fix | 7 of 11 failed; all pass now |
| Deliberate bugs planted in the code | 21 planted, 20 caught at first. The missed one was covered by a second safeguard; it now has its own test |
| Clean install from `requirements.txt` | 132 pass |
| Original 2.0.0 reader, schema and hash recipe on the new feed | Pass |
| Independent implementation, written from the specification alone by a separate AI agent | 378 values compared, 0 differ |
| R1 study and its supplement | Byte-identical |
| Rehearsal of tests A to E and a production restore, using the real test feed, real private store and real captured data | Pass. It found two false alarms, both fixed |

| Simulated failure | Result |
|---|---|
| All futures down, invalid, malformed or hanging | Macro published within one minute of the cutoff |
| One contract down, invalid or malformed | Only that contract is null |
| Yahoo down the day after a good run | Futures null. Yesterday's quote not shown |
| VIX, MOVE or credit spreads missing | Named separately. Other pillars unaffected |
| ES opening prices missing | ES trailing-price models null with the cause. NQ unaffected |
| Evening run missed | Opening price recovered before the next cutoff |
| Forecast or grading code fails | Snapshot still published |
| Published file, ledger row or observation edited or deleted | Push refused |
| Forecast added after confirmation | Refused |

**Effect of the trading-day correction.** On 26 December data, Credit goes from 36.32 to 34.23 and Volatility from 73.80 to 73.68. Liquidity and Inflation do not change. See [METHODOLOGY.md](METHODOLOGY.md).

**Simulated pilot.** 138 sessions across the March and June 2027 rolls, using the real collection and forecast code with a simulated vendor.

| Case | First M2 forecast, ES | First M2 forecast, NQ |
|---|---|---|
| Nothing missing | Session 132 | Session 132 |
| Collector down for three days over the March roll | Session 135 | Session 135 |
| No ES price from either contract on roll day | Not within 138 sessions | Session 132 |

It assumes that an expiring contract still has a 09:30 price on roll day. That could not be observed. The real next contract (ESH27, NQH27) had a price in all 41 sessions checked before it became active, so the fallback should cover a gap.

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

- **Primary comparison:** M3's error was 8.8% higher than M2's for the S&P 500 and 10.2% higher for the Nasdaq 100. **No lift was demonstrated.** The ranges below include zero, so harm is not proven either.
- **Compression:** M3 beat raw inputs by 25% (S&P 500, range excludes zero) and 23% (Nasdaq 100, range includes zero). The scores are a more stable summary than 16 raw inputs. That is an operational benefit, not a predictive one.
- **Checks:** results had the same sign on every fifth date, in both halves, and without November to December 2026. The planned check without April 2025 had no effect, because the first forecast came later.
- **Limits:** current-vintage data, modelled release times, cash indices rounded to whole points, and one major stress period. This is not the live experiment.

**R1 supplement, exploratory.** ChatGPT's figures were reproduced exactly. The first report scaled an interval for the absolute difference and presented it as a percentage range. The two are now separate:

| M3 against M2 | S&P 500 | Nasdaq 100 |
|---|---|---|
| Relative change in error | +8.76% (-5.49% to +28.44%) | +10.18% (-3.38% to +24.60%) |
| Absolute change in error | +0.0152 (-0.0102 to +0.0442) | +0.0210 (-0.0070 to +0.0526) |
| Every fifth date, all five starting points | +4.8% to +13.3% | +5.4% to +13.0% |

| One pillar added to M2 | S&P 500 | Nasdaq 100 |
|---|---|---|
| Liquidity | +5.30% (+0.33% to +12.84%) | +4.64% (+0.91% to +9.66%) |
| Credit | -0.84% (-9.61% to +10.49%) | +0.36% (-5.82% to +6.41%) |
| Inflation | +3.83% (-4.31% to +12.51%) | +6.78% (-1.45% to +15.29%) |
| Volatility | -0.23% (-9.67% to +15.32%) | -0.05% (-8.08% to +10.29%) |

No pillar helped reliably. Liquidity alone made forecasts slightly worse on both indices, with ranges that exclude zero. That is one of many comparisons on one short period, so it is not a reason to change weights, and none were changed.

This differs from the December study, where v1's scores seemed to add to VIX. That study used v1's judged scores over six months.

## 6. Remaining limits

| Type | Limit |
|---|---|
| Operational | Yahoo is unofficial and can stop working. Macro continues; P1_v2 forecasts become null. See [YAHOO_LIMITATIONS.md](YAHOO_LIMITATIONS.md) |
| Operational | GitHub may start jobs late. Jobs start about 45 minutes early. A later start is recorded as missed |
| Operational | A private-store failure stops the whole run, by design |
| Operational | The access token expires. Runs then stop with a named error |
| Licensing | VIX, MOVE, ICE spreads and futures prices are withheld, so LM2's own fitted predictions cannot be recomputed exactly by others. **v1 already publishes VIX, MOVE and ICE spreads**, which Jae may want to review |
| Method | R1 used index closes and calculation 1.0.0. It says nothing about calculation 1.1.0 or futures |
| Method | Most release times are modelled. FRED gives no intraday release time |
| Method | Five-session targets overlap. Sixty sessions hold about 12 independent outcomes |
| Not built | Range calibration, 3% downside study, consensus surprises, when-issued yields, Fed operations |

## 7. Real values from the sample snapshot

Cutoff 26 December 2026, 10:00:49 UTC, rebuilt from the browser capture. Full file: [`snapshot_valid.json`](../samples/snapshot_valid.json).

```json
{
  "schema_version": "2.0.0",
  "run_mode": "collection_only",
  "pillars": {"liquidity": {"condition": 47.6056}, "credit": {"condition": 34.2284},
              "inflation": {"condition": 49.9513}, "volatility": {"condition": 73.675}},
  "regime": {"state": "MIXED", "since": "2026-12-01", "sessions_in_state": 19},
  "flows": {"windows": {
    "next_5":  {"offering_amounts_b": 775.0, "private_maturities_b": 705.183,
                "announced_net_settlement_b": -69.817, "coverage": {"status": "complete"}},
    "next_20": {"announced_net_settlement_b": -69.817, "coverage": {"status": "partial"}}}},
  "data_quality": {"level": "ok", "sections": {"pillars": "ok", "flows": "ok", "futures": "ok"}}
}
```

This excerpt omits most fields. [`snapshot_degraded_fixture.json`](../samples/snapshot_degraded_fixture.json) shows a simulated failure of two sources, and [`snapshot_futures_outage.json`](../samples/snapshot_futures_outage.json) a full futures outage with identical scores. Each has an `_input_quality.json` beside it. [`synthetic_ledgers/`](../samples/synthetic_ledgers) holds invented forecast, outcome and fit records that show the format.

## 8. Files changed

- **New:** everything under `v2/` and `docs/v2/`.
- **Edited:** `.gitignore`, two added lines.
- **Installed on GitHub:** `.github/workflows/lm2.yml`, manual only.
- **Unchanged:** `docs/index.html`, `docs/data/`, `docs/memos/`, `docs/METHODOLOGY.md`, the scheduled task and both trading skills.
