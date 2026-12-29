# LM2 deployment

Run commands in PowerShell. Nothing runs on a schedule until step 4.

| Already done | Checked |
|---|---|
| Git installed, code and branches pushed, manual workflow installed | 26 December |
| `lm2-private` created, private, history uploaded | 26 December |
| Test A with pilot.2 | 26 December, passed |

## 1. Install the pilot.3 update

```powershell
cd "$HOME\OneDrive\Documents\Liquidity Monitor\v2_local\repo"
git pull
git fetch ..\lm2-pilot3.bundle lm2-pilot3:lm2-pilot3
git merge lm2-pilot3 -m "LM2 pilot.3"
git push origin main
```

The workflow file does not change. v1 is not touched.

## 2. Check the token

In `liquidity-monitor`, under Settings, Secrets and variables, Actions, there must be:

- a **secret** `LM2_VAULT_TOKEN`: a fine-grained token for `lm2-private` only, with **Contents: Read and write**
- a **variable** `LM2_VAULT_REPO` with the value `jehhyun/lm2-private`

Do not add `LM2_MODE` yet.

## 3. Test on the separate test branch

In Actions, open **LM2 run** and choose Run workflow. Keep `feed_branch` as `lm2-test`. Wait for each run to finish.

| Test | Session | Mode | Initialize | Expected |
|---|---|---|---|---|
| A. Sources, again with pilot.3 | manual | collection_only | no | Green. The run page shows a table with every input `available` or `delayed` |
| B. First private save | manual | forecast | **yes** | Green. The log says `initialized: true` |
| C. Second clean machine | manual | forecast | no | Green. `initialized: false` and a higher version than B |
| D. Refusal | manual | forecast | **yes** | **Red**, with `vault_already_initialized` |
| E. Real timing | next_slot | forecast | no | Start at 14:40 Berlin time on a US trading day, and no later than 15:10. Finishes just after 15:20 |

**Green is not proof.** After each test, check the published data:

```powershell
python -m v2.lm2.cli --feed PATH_TO_LM2_TEST_CHECKOUT\feed check-feed --forecasts
```

This needs Python and the packages in `v2/requirements.txt`. Claude can run it instead.

Between 14 March and 28 March 2027, and in the week around 1 November, start test E one hour earlier. US and European clocks change on different dates.

## 4. The schedule

Authorized by Jae on 28 December 2026. It needs `.github/workflows/lm2-schedule.yml` on `main` and the variable `LM2_MODE` set to `forecast`. It publishes to `v2-data`. The daily v1 upload starts both runs, so v1 must upload before 15:18 Berlin time. If it will be late, start **LM2 run** by hand with `next_slot`, `forecast` and `v2-data`.

| Run | Berlin time, normally | Contents |
|---|---|---|
| Before the open | 15:20 | Snapshot and forecasts |
| After the close | 22:30 (19:30 on early closes) | Snapshot, opening prices, grading |

GitHub shows about 24 short runs per weekday. Most exit at once, some are marked cancelled, and two a day wait up to five hours for their cutoff. That is normal.

In the weeks when US and European clocks differ (14 to 27 March and 31 October to 6 November 2027), both are one hour earlier. The 60-session count starts with the first pre-open snapshot available before 09:30 New York.

## Stop or roll back

| Action | Effect |
|---|---|
| Set `LM2_MODE` to `off` | Scheduled runs do nothing |
| Delete `.github/workflows/lm2-schedule.yml` | No more scheduled runs |
| Delete both LM2 workflow files, `v2/`, `docs/v2/`, and branches `v2-data` and `lm2-test` | Removes LM2. v1 is unaffected |

## If the private store fails

The run stops, publishes the error code in `run_health.jsonl` and leaves the saved archive as it was. Each save is a normal Git commit, so any earlier version can be restored.

| Code | Meaning | What to do |
|---|---|---|
| `vault_unreachable_or_bad_credentials` | Token expired or missing, or GitHub is down | Renew the token |
| `vault_empty_needs_explicit_initialization` | The repository has no history | Repeat step 2 |
| `vault_repository_is_not_private` | It is public, or privacy could not be checked | Make it private |
| `vault_invalid_or_corrupt` | Contents do not match the saved manifest | Revert `lm2-private` to the previous commit |
| `vault_conflicting_update` | Another run saved first | Run again |
| `vault_append_only_violation` | A run tried to change saved rows | Stop and investigate |
