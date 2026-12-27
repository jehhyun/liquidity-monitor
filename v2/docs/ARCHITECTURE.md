# LM2 architecture (pilot.3)

## Who does what

| Function | System |
|---|---|
| Macro data, pillars, events, Treasury settlements | LM2 |
| Original Yahoo-based experiment, P1_v2 | LM2 |
| NinjaTrader futures data, independent validation | Futures Project |
| Strategy development and execution | Futures Project |

The only link is the public feed, and it runs one way. LM2 does not connect to NinjaTrader and never receives its prices or outcomes.

## Stages of one run

| # | Stage | If it fails |
|---|---|---|
| 1 | Official macro series and credit spreads, then Treasury data | Only that series becomes delayed, stale or missing |
| 2 | VIX and MOVE | Same. VIX has a named FRED fallback |
| 3 | Futures quotes, one contract at a time, with a time limit | Contract is null with a reason. Macro is unaffected |
| 4 | Pillars, regime, flows | A pillar without a required input is null |
| 5 | Forecasts | Null with a reason. The snapshot still goes out |
| 6 | Save private rows | **Run stops.** Nothing is published except the error code |
| 7 | Publish snapshot and forecasts together, then receipt, then availability | Retried without force. No receipt if unconfirmed |
| 8 | Collect 09:30 prices, grade matured forecasts | Recorded as `after_publication_degraded`. Published data stays |

**Stage 6 still stops everything.** In forecast mode, the private store holds the licensed VIX, MOVE and spread history. Without it, scores would come from a different history than the previous run. Yahoo cannot cause this.

## Futures providers

`v2/config/futures.json` names the active provider.

| ID | Use |
|---|---|
| `yahoo` | Default. Required for P1_v2 |
| `none` | No futures prices. Macro is published as normal, P1_v2 forecasts are null |

To add one:

1. In `v2/lm2/providers.py`, write a class with an `id`, `quote(transport, contract)` and `bars(transport, contract)`, and add it to `PROVIDERS`.
2. Describe it under `providers` in `futures.json` and set `provider`.
3. Register a new experiment ID with its own evaluation period. P1_v2 ignores prices from any other provider.

Every stored price carries its provider's ID.

## Where data lives

| Place | Content | Rule |
|---|---|---|
| `v2-data` branch | Production feed | Append-only, checked before every push |
| `lm2-test` branch | Test feed | Same |
| `lm2-private` repository | Licensed values, features, opening prices, full model fits | Private, append-only, never force-pushed |
| `main` branch | Code, configuration, specification, v1 | LM2 runs never write here |
