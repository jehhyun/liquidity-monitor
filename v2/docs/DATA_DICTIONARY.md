# LM2 data dictionary (schema 2.0.0, interface 2.1.0)

The authority is [`docs/v2/schema.json`](../../docs/v2/schema.json). Times are UTC. Scores are 0–100. Money is in USD billions where the name ends in `_b`.

## Snapshot

| Field | Meaning |
|---|---|
| `snapshot_id` | Cutoff, session and a hash of inputs, code and config. Same inputs give the same ID |
| `information_cutoff` | Nothing released or received after this time is included |
| `computed_at` | When the calculation ran. This is not when it became available |
| `usable_until`, `degraded_until` | End of each stage of the stale-data policy |
| `config_hash`, `inputs_hash` | Identify the exact rules and inputs |
| `numeric_hash` | Hash of the full private payload |
| `public_numeric_hash` | Hash of this public file. Recompute it to check integrity |
| `pillars.<name>.condition` | Score. Higher = more favourable by definition, not a bullish signal |
| `run_mode` | `collection_only` or `forecast` |
| `pillars.<name>.momentum.d1/d5/d20.recalculated` | Change against a past score recomputed from what was known then |
| `pillars.<name>.momentum.d1/d5/d20.issued` | Change against the snapshot actually issued in that slot |
| `pillars.<name>.percentile` | Value, window, count and tie rule |
| `pillars.<name>.components[]` | Inputs, transform, weight, z, subscore and points |
| `pillars.<name>.data_quality` | Coverage, redistribution, missing and non-current inputs |
| `composites.four_pillar_average` | Research benchmark |
| `regime` | Confirmed state, raw state, candidate, start date, recent changes, watch flags |
| `separate_indicators` | RRP, reserves, SOFR, IORB, repo facility use, daily TGA, 5Y real and nominal yields |
| `net_liquidity` | Three named definitions |
| `flows.events[]` | One row per dated flow, with a unique ID and direction |
| `flows.evidence` | Status, age and row count of each Treasury source |
| `flows.current_session` | Settlements dated today, not assumed to have settled |
| `flows.windows.next_1/5/20` | Offering amounts, private maturities, announced net at par, coverage, exclusions |
| `flows.treasury_plan` | Quarter-end cash assumption against the latest balance |
| `events.scheduled[]`, `events.auctions[]` | Upcoming releases; auctions with results once complete |
| `futures[]` | Contract, expiry, roll date, trade time and quote age. Prices are withheld |
| `observations[]` | The exact input records used |
| `data_quality.level` | Worst of the sections |
| `data_quality.sections` | Separate levels for `pillars`, `flows` and `futures` |
| `data_quality.reasons` | Every cause, by name |
| `commentary` | Always null today. Never an input to a number |

## Enums and null reasons

- **Freshness:** `current`, `delayed`, `stale`, `missing`.
- **Origin:** `live`, `backfill` (history collected at first run), `reconstructed`.
- **Release basis:** `source_timestamp`, `modelled`, `received_before_modelled_time`, `revision_first_seen`, `unknown_used_receipt`.
- **Null reasons include:** `missing_required:<feature>`, `coverage_below_minimum`, `insufficient_history`, `not_collected`, `received_after_cutoff`, `no_licensed_consensus_source`, `no_when_issued_yield_source`, `insufficient_training_history:<have>_of_<need>`, `input_unavailable:<columns>`, `forecast_generation_failed:<type>`, `futures_provider_not_registered_for_P1_v2:<provider>`, `invalid_quote`.
- **Withheld:** `withheld: true` means the value exists but its licence does not allow republication. It is not missing.

## Series

| ID | Content | Source | Public value |
|---|---|---|---|
| WALCL, WTREGEN, WRESBAL | Fed assets, Treasury account, reserves | FRED | Yes |
| RRPONTSYD, SOFR, IORB | Money-market rates and RRP | FRED | Yes |
| T5YIE, T10YIE, DFII5, DGS5 | Breakevens, real and nominal yields | FRED | Yes |
| DCOILWTICO, NFCICREDIT | WTI spot, Chicago Fed credit index | FRED | Yes |
| TGA_DAILY | Daily Treasury cash balance | Fiscal Data | Yes |
| SRF_USAGE | Standing Repo Facility use | New York Fed | Yes |
| HY_OAS, IG_OAS | ICE BofA spreads | FRED | **Withheld** |
| VIX, MOVE | Cboe and ICE volatility indices | Yahoo; FRED fallback for VIX | **Withheld** |
| ES, NQ, ZN, GC, CL | Futures | Yahoo | **Withheld** |

## Ledgers (`feed/ledgers/*.jsonl`, append-only)

| File | One row per | Key fields |
|---|---|---|
| `receipts` | Published snapshot | `data_confirmed_at`, path, commit |
| `availability` | Receipt seen on the remote | `receipt_available_at`, `delay_seconds`, method |
| `forecasts` | Instrument and model | `prediction` (log volatility) or `null_reason`, `eligible_training_rows`, `matures_session` |
| `outcomes` | Matured forecast | `status`: graded, no_prediction, missed_run, unscorable |
| `input_quality` | Published snapshot | Status per input group, stage results, forecast summary |
| `model_fits` | Fit in use | Columns, standardized coefficients, intercept, training dates and rows. Means and SDs of licensed inputs are withheld |
| `run_health` | Run, missed slot, or the steps after publication | `status`, `scheduled_at`, `completed_at` |

## Compatibility

Minor versions only add optional fields. Removing a field, or changing its meaning or unit, raises the major version. Ignore unknown fields and check that `schema_version` starts with `2.`.
