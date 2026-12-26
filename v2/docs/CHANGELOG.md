# LM2 change log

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
