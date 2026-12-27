# Yahoo Finance limitations

**Measured on 27 December 2026** through Jae's browser, unless stated. GitHub's servers may see different delays or limits. `python -m v2.lm2.cli provider-audit` repeats the coverage measurements. Every live run records quote delay and opening-bar times.

| Topic | Finding | What LM2 does |
|---|---|---|
| Status | Unofficial, no contract or guarantee. Can change or block at any time | Futures failures never stop macro publication |
| Access from GitHub | One manual run on 26 December worked: VIX, MOVE and all five quotes | Not yet proven on a schedule |
| Quote delay | Assumed to be about 10 minutes for CME. Not measured, because the market was closed | Records minutes behind the open market. More than 30 is `stale` |
| 5-minute history | About 50 sessions per contract: 16 October to 24 December | Stores each opening price permanently |
| 1-minute history | 6 sessions available from a 7-day request | Not used |
| Expired contracts | ESZ26 and NQZ26 returned "not found" nine days after expiry | Collects before expiry. Marks later requests `expired`, not failed |
| Empty bars | About 38% of ESH27 5-minute rows had no trade, mostly outside US hours | Dropped, never filled |
| 09:30 bar, active contract | ESH27 had it on 48 of 49 sessions, and NQH27 on 49 of 49. ESH27 started at 09:35 on 28 October, before it was active | Uses the first bar to 09:40 and records its time |
| 09:30 bar, contract after | ESM27 had it on 16 sessions, NQM27 on 23 | Only a problem if collection starts right at a roll |
| Timestamps | A bar is stamped with its **start**. Daily bars have inconsistent times: midnight for past days, 09:30 for the latest | Uses intraday bars for prices. Daily bars only for VIX and MOVE dates |
| 1-minute against 5-minute 09:30 open | Identical on 5 of 5 sessions, ES and NQ | The NinjaTrader 09:31 bar's open should match when both see the same first trade |
| Daily close against last regular-hours trade | Differs from the 15:55 bar's close by 1.8 basis points at the median and 12.1 at most (ES, 47 days). Not clearly labelled as settlement | Never uses daily futures closes |
| Continuous contract (ES=F) | Not adjusted. It ran about 105 basis points below ESH27 and jumped to it on 14 December | Never used. All returns stay inside one contract |
| Roll date | ES=F switched on LM2's roll date, 14 December. NQ=F appeared to switch a day later | Rolls by calendar rule, not by Yahoo |
| VIX on holidays | The 3-year history had values for some NYSE holidays. The set changed between captures | Not counted as trading days |
| Changed values | Past VIX or MOVE values may differ slightly between requests. A volatility gap of about 0.03 points between two runs is still unexplained | Each change becomes a new dated version, counted in `values_revised_this_run` |

## Not measured yet

- Quote delay while the market is open.
- Behaviour during a real roll. The first is 15 March 2027.
- Request limits for GitHub's shared addresses.
- Official settlement prices. Yahoo does not provide them separately.

## Licensing

Yahoo and exchange data are not licensed for redistribution. The feed publishes contract names, times, status and derived scores, and never prices. `v2/lm2/job.py` scans every file before each push and stops if it finds a price.
