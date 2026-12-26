# LM2 calculation methodology (calculation version 2.0.0-pilot.1)

All rules are in `v2/config/`. They are **provisional** and frozen for the pilot. A change needs a new version.

## Pillar scores

1. Take the value of each feature that was released and received by the cutoff.
2. Compare it with its own trailing window: 504 daily or 104 weekly values, excluding the current one. The minimum is 252 daily or 52 weekly.
3. `z = (value - mean) / sample standard deviation`, limited to ±3.
4. `subscore = 100 × Φ(sign × z)`, where Φ is the normal cumulative distribution.
5. `points = effective weight × (subscore - 50)`.
6. `condition = 50 + sum of points`.

| Pillar | Feature | Weight | Better when | Required |
|---|---|---|---|---|
| Liquidity | Net liquidity (WALCL - WTREGEN - RRP), 4-week change | 0.30 | Higher | Yes |
| | Reserve balances, 4-week change | 0.20 | Higher | Yes |
| | SOFR minus IORB | 0.30 | Lower | Yes |
| | SOFR minus IORB, 5-day change | 0.20 | Lower | Yes |
| Credit | High-yield spread | 0.30 | Lower | Yes |
| | High-yield spread, 20-day change | 0.30 | Lower | Yes |
| | Investment-grade spread, 20-day change | 0.15 | Lower | No |
| | Chicago Fed NFCI credit index | 0.25 | Lower | No |
| Inflation | 5Y breakeven | 0.25 | Lower | Yes |
| | 5Y breakeven, 20-day change | 0.30 | Lower | Yes |
| | 10Y breakeven, 20-day change | 0.15 | Lower | No |
| | WTI spot, 20-day change | 0.30 | Lower | No |
| Volatility | VIX | 0.35 | Lower | Yes |
| | VIX, 5-day change | 0.20 | Lower | Yes |
| | MOVE | 0.30 | Lower | No |
| | MOVE, 5-day change | 0.15 | Lower | No |

- **Nulls:** a pillar is null if a required input is stale or missing, or if coverage is below 0.70 (0.50 for Volatility).
- **Missing optional input:** its weight is shared across the rest, and the snapshot says so.
- **Close relatives are grouped:** balance-sheet and funding inputs each hold half of Liquidity; the ICE spreads together hold 0.75 of Credit.

**What came from v1.** v1 documents which inputs matter, that direction matters more than level, and thresholds such as 10bp, 3.5% and 80. It does not document numeric weights, because an AI judged the scores. These weights are therefore new.

## Other fields

- **Momentum:** today's score minus the score recomputed for the same New York clock time 1, 5 and 20 sessions earlier. Recomputing means one missed run does not break the measure.
- **Percentile:** mid-rank of today's score among the previous 252 sessions, minimum 126.
- **Freshness:** counts missed scheduled releases, not hours. A weekly series is current all week.
- **Surprise:** actual minus the last expectation recorded strictly before release. Standardized only after 8 comparable surprises. No consensus source is connected, so every surprise is null with a reason.
- **Four-pillar average:** simple mean, null unless all four exist. A research benchmark only.

## Regime

Checked in this order: STRESS (volatility < 25 and credit < 35), RESTRICTIVE (average < 42), SUPPORTIVE (average ≥ 58 and no pillar below 40), otherwise MIXED. A new state must hold for 3 sessions, or 2 for STRESS.

## Treasury cash flows

- **New issues** use the official offering amount, which excludes Federal Reserve add-ons.
- **Maturities** use the official privately held amount. Several announcements repeat it, so it is counted once per date and security class.
- **Known net** = private maturities - new issues. Negative means cash leaves the private sector.
- Later maturities without an announced refinancing are listed as unresolved. They are not netted.
- Treasury's quarter-end cash assumption is shown for reconciliation only, because it already contains the settlements.
- Nothing here claims a one-for-one effect on bank reserves.

## Futures

- **Roll dates come from the calendar.** ES and NQ roll on the Monday before the third Friday. ZN and GC roll five sessions before the delivery month. CL rolls five sessions before expiry.
- **Realized volatility** is the square root of the sum of five squared log returns between 09:30 ET anchors, not annualized. Each return uses one contract at both ends. A missing anchor makes the outcome unscorable.

## Release times

FRED does not give an intraday release time, so most release times are **modelled** from published schedules and marked `modelled`. A value received earlier than its modelled time uses the receipt time. History collected in the first run is marked `backfill`: it was public, but LM2 did not observe it at the time.
