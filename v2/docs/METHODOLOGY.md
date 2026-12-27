# LM2 calculation methodology (code 2.0.0-pilot.3, pillar calculation 1.1.0)

All rules are in `v2/config/`. They are **provisional** and frozen for the pilot. A change needs a new version.

The exact, machine-readable version of everything here is [`v2/spec/model_spec.json`](../spec/model_spec.json).

## Which dates count

A daily series counts only the dates in its own calendar. Other rows are kept and published, but they are not a step in any window or change.

| Calendar | Series |
|---|---|
| NYSE sessions | VIX, WTI |
| US bond-market days | SOFR, breakevens, real and nominal yields, HY and IG spreads, MOVE |
| Federal Reserve business days | Reverse repo, daily Treasury cash, repo facility |
| Every published date | Interest on reserves (seven days a week), all weekly series |

**Why:** FRED repeats the previous day's spread on bond holidays and adds genuine month-end values on weekends. Yahoo shows VIX values on some NYSE holidays. Counting them shortened every 20-day change and added copies to every window. SOFR and Treasury yields do have real values on days the NYSE is closed, so one NYSE rule for everything would have deleted good data.

**Effect on real data, 26 December 2026**

| Pillar | Before | After | Average change over 252 sessions | Largest |
|---|---|---|---|---|
| Liquidity | 47.61 | 47.61 | 0 | 0 |
| Credit | 36.32 | 34.23 | 1.42 | 11.31 |
| Inflation | 49.95 | 49.95 | 0 | 0 |
| Volatility | 73.80 | 73.68 | 0.49 | 12.24 |

The confirmed regime is MIXED under both. The unconfirmed daily state differs on two past sessions: 15 April and 27 November 2026. "Before" uses the full FRED history, including weekend rows. Weights, transforms and windows are unchanged. R1 still uses 1.0.0, kept in `v2/frozen/`.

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

- **Momentum has two separate measures.** `recalculated` compares with past scores recomputed for the same New York clock time from the data vintages known then. `issued` compares with the snapshot actually issued in the same slot, under the same rules, and is null if there was none.
- **Revisions:** an earlier cutoff always uses the vintage known at that time. A diagnostic command can recompute history with today's vintage. That output is marked as not valid for live evaluation.
- **Percentile:** mid-rank of today's score among the previous 252 sessions, minimum 126.
- **Freshness:** counts missed scheduled releases, not hours. A weekly series is current all week.
- **Surprise:** actual minus the last expectation recorded strictly before release. Standardized only after 8 comparable surprises. No consensus source is connected, so every surprise is null with a reason.
- **Four-pillar average:** simple mean, null unless all four exist. A research benchmark only.

## Regime

Checked in this order: STRESS (volatility < 25 and credit < 35), RESTRICTIVE (average < 42), SUPPORTIVE (average ≥ 58 and no pillar below 40), otherwise MIXED. A new state must hold for 3 sessions, or 2 for STRESS.

## Announced Treasury settlements

- **New issues** use the official offering amount, which excludes Federal Reserve add-ons.
- **Maturities** use the official privately held amount. Several announcements repeat it, so it is counted once per date and security class.
- **Announced net settlement** = private maturities - new issues, at par.
- **It leaves out** spending, taxes, coupon interest, the difference between par and cash price, Fed operations, how buyers pay, and any effect on bank reserves.

| Coverage | Meaning |
|---|---|
| `complete` | All sources are current, and every known maturity in the window has an announced refinancing |
| `partial` | Sources are current, but some maturities have no announced refinancing yet |
| `unknown` | A source is missing or old. The total covers only what is known |
| `unavailable` | The announcements are missing or empty. No total is shown |

`current_session` lists settlements dated today. LM2 does not claim they have settled. The next 1, 5 and 20 sessions start tomorrow.

## Futures and the live experiment

- **Roll dates come from the calendar.** ES and NQ roll on the Monday before the third Friday. ZN and GC roll five sessions before the delivery month. CL rolls five sessions before expiry.
- **Target:** square root of the sum of five squared log returns between 09:30 ET anchors, not annualized.
- **Each return uses one contract at both ends:** the active one, or the next one if the active one lacks a price. If neither works, the outcome is unscorable. The window is never extended.
- **Trailing volatility and `drawdown_40s_v1`** link returns across rolls in the same way. At most one session in ten may be missing.
- **Each model trains on its own complete rows.** A row counts only if it was recorded before its own 09:30 anchor. An outcome counts only if its last anchor had been received by the forecast cutoff.
- **Provider lock:** P1_v2 is registered with Yahoo prices. Under any other provider its forecasts are null.
- **Second chance:** if the previous session's opening price is missing, the pre-open run asks once more before its cutoff.
- **Models M1 to M5 need 126 matured outcomes.** From a cold start without gaps, the first fitted forecast is session 132.

## Release times

FRED does not give an intraday release time, so most release times are **modelled** from published schedules and marked `modelled`. A value received earlier than its modelled time uses the receipt time. History collected in the first run is marked `backfill`: it was public, but LM2 did not observe it at the time.
