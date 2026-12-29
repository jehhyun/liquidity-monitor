# LM2 change log

## The daily v1 upload now starts LM2 (29 December 2026). No number changes

GitHub ran two of the eight jobs due on 28 December, at 00:43 and 02:33 UTC on the 29th. By 14:36 UTC it had run none of the four due that day. Hourly starts alone are therefore not dependable. Uploads start jobs within seconds.

- The upload of `docs/data/latest.json` starts the pre-open run. A second job waits for the close. v1 itself is not changed.
- On the 23 sessions from 25 November to 29 December, that upload was in time on 20. On the 62 sessions since 1 October, on 35.
- The hourly starts remain as a backup.
- When v1 is late or does not run, the pre-open run is probably missed and is recorded as missed. The same applies while US and European clocks differ (15 to 26 March, 1 to 5 November 2027).
- A start less than 40 seconds before a cutoff no longer publishes. It could not collect new data in time.

## Schedule rebuilt for GitHub's delays (28 December 2026, evening). No number changes

The first schedule was installed at 16:04 Berlin time. By 22:43 GitHub had started none of its eight jobs due that day, so the first after-close snapshot was missed. The earlier v1 workflow shows the likely reason: in June 2026, jobs set for 12:00 UTC began between 18:13 and 21:34, and jobs set for 20:00 between 23:38 and 00:22. The first design allowed for about one hour.

- One start every hour on weekdays. The first to arrive within five hours of a cutoff waits for it. Others exit at once.
- Data is still collected in the last four minutes before the cutoff, however long the job waited.
- Tested for delays from 0 to 9.6 hours against 2027 sessions. Not yet proven on GitHub.

## Schedule installed (28 December 2026). No number changes

Authorized by Jae before test E had passed: its first attempt started after the cutoff. The first scheduled pre-open run therefore also serves as the timing test. The 60-session count starts only with a snapshot available before 09:30 New York.

- Two starts per slot instead of one, because GitHub can start jobs late. A spare start changes nothing.
- Tested against every 2027 session to 30 November: daylight saving, holidays and early closes.

## A manual run that collects nothing is now red (28 December 2026). No number changes

A `next_slot` run started at 15:22 Berlin time, after the 15:20 cutoff. It correctly collected nothing, but finished green. It now fails with the next cutoff and the times to start. Scheduled runs are unaffected.

## Storage login fix (27 December 2026). No version change; no number changes

The first live run in forecast mode stopped with `vault_unreachable_or_bad_credentials`. It ran Git from inside GitHub's checkout, which holds the workflow's own login, and Git sent that instead of the vault token. The owner's token was correct.

- Private-store commands now run outside any checkout and ignore inherited logins.
- The privacy check no longer depends only on GitHub's anonymous API, which is rate limited. If neither check can answer, the run still stops.
- New tests use a real Git server with logins. Earlier rehearsals used local folders, which have none.

## 2.0.0-pilot.3, schema 2.0.0, interface 2.1.0, pillar calculation 1.1.0 (27 December 2026)

Futures Project integration. No forecast had been issued, so no published forecast changes. The 26 December test snapshot on `lm2-test` stays as published.

**Defects confirmed by failing tests before any fix**

| Defect in pilot.2 | Fix |
|---|---|
| One invalid Yahoo futures price stopped the whole macro snapshot | Invalid prices are refused inside the futures stage |
| After a Yahoo outage, the previous run's futures quote was shown as current | Each run records its own result, even when empty. Old quotes are never carried forward |
| One malformed contract response removed all five contracts | Each contract is handled separately |
| A fault in the forecast models stopped the macro snapshot | Forecasts become null with a reason. The snapshot is published |
| A grading fault after publication marked the run as failed | Steps after publication have their own status |
| VIX values from the FRED fallback were labelled as Yahoo's | The true source is recorded. A fallback fills gaps and never revises history |
| Holiday copies and weekend values counted as trading days | Each series has its own calendar. See METHODOLOGY |

**Added**

- Futures provider layer: `yahoo`, `none`, and a documented way to add others. P1_v2 is locked to Yahoo.
- `input_quality` and `model_fits` ledgers, and extra descriptive fields in existing ledgers.
- Append-only check before every push. A published snapshot, ledger row or observation cannot be edited, and a forecast cannot be added after its snapshot was confirmed.
- Machine-readable model specification, synthetic test vectors, and a second implementation written from the specification alone.
- `check-feed`, `provider-audit`, and a result table on each GitHub run page.
- Futures requests stop 20 seconds before the cutoff, so a slow vendor cannot delay publication.

**Unchanged:** pillar weights, transforms, windows, the six models, ridge penalty, training rules, target, roll rule, all IDs, the snapshot schema, the hash recipe, both workflow files, v1, and the R1 results (byte-identical).

## 2.0.0-pilot.2, schema 2.0.0, interface 2.0.0 (26 December 2026)

Corrections after ChatGPT's independent review of commit `ddab336`. LM2 had not been deployed, so no published data changes meaning. Pillar formulas and weights are unchanged. For the 26 December sample, every score, percentile and recalculated change is identical.

| Finding | Verified | Fix |
|---|---|---|
| Private history could be lost or overwritten | Yes, by reading the workflow | Separate private Git repository. Explicit first use, typed failures, append-only checks, no forced push. Forecasts stop on any failure |
| Snapshot accepted before its receipt was visible | Yes | Three separate times. Reader, export and grader use receipt availability or the consumer's own first-seen log |
| Missing receipt ledger crashed the reader | Yes | A valid new feed returns `none`. Malformed files and transport failures raise errors |
| Late anchors or features could enter training | Yes | Filtered by receipt time. Feature rows must be recorded before their own 09:30 anchor |
| Missing MSPD or an empty payload raised completeness | Yes | Evidence status per source. Missing evidence can only lower completeness, and lowers overall quality |
| No settlement-day view | Yes | `current_session`, separate from the next 1, 5 and 20 sessions |
| "Net private liquidity" overstated what was measured | Yes | Renamed to announced net settlement, at par, with a list of what it excludes |
| One missing input silenced every model | Yes | Each model trains and predicts on its own inputs. Comparisons match dates |
| Drawdown returned 0.0 from one price | Yes | `drawdown_40s_v1`, linked across rolls. Null with a reason when incomplete |
| A late revision postponed newer data | Yes | Earlier cutoffs use the vintage known then |
| Momentum basis unclear | Yes | `recalculated` and `issued` are separate fields |
| Report counted the wrong things | Yes | Fixed 60-session cohort, readiness, delays, source failures. Null rows are not predictions |
| Interval on the wrong quantity | Yes | Absolute and relative changes are bootstrapped and labelled separately |

**Also changed, beyond the review**

- **Roll fallback.** If the expiring contract has no roll-day price, a return may use the next contract at both ends. Set before any live session.
- **Two active run times, not five.** Pre-open and post-close. The others are configured but inactive, so they are not counted as missed.
- **R1 has its own frozen settings.** It had been reading them from the live configuration, so changing the pilot altered a label in its output. No result was affected.
- **Schedule file is separate** from the workflow, so testing cannot start the schedule.

**Where I differ from the review**

- **252-session drawdown.** The vendor keeps about 50 sessions of 5-minute bars, so a true 252-session value could not exist for about ten months. I used the named 40-session window the review allowed. R1 keeps its original 252-session definition.
- **Live single-pillar models** are not added. The review calls those tests exploratory, and more live models would weaken the main comparison.
- **Encrypted archive in the public repository** was removed rather than repaired. A private repository is simpler and keeps licensed data off public servers.

## 2.0.0-pilot.1 (26 December 2026)

First version. Not deployed.
