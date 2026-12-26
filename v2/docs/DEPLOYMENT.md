# LM2 deployment

Nothing runs until step 5. Run the commands in PowerShell. Steps 1 to 4 need no Python on your computer.

## 1. Push the code and two empty data branches

```powershell
cd "$HOME\OneDrive\Documents\Liquidity Monitor\v2_local"
git clone https://github.com/jehhyun/liquidity-monitor.git repo
cd repo
git fetch ..\lm2.bundle lm2:lm2 v2-data:v2-data lm2-test:lm2-test
git merge lm2 -m "Add LM2 beside v1"
mkdir .github\workflows
copy v2\deploy\lm2.yml .github\workflows\
git add .github
git commit -m "Add LM2 workflow, manual only"
git push origin main v2-data lm2-test
```

This workflow has no schedule. Check that the v1 dashboard still loads.

## 2. Create the private repository

Forecast mode refuses to run without this.

1. On GitHub, create a **private** repository named `lm2-private`. Leave it completely empty, with no README.
2. Load the prepared history. It contains licensed data, so it must never go into a public repository.

```powershell
cd "$HOME\OneDrive\Documents\Liquidity Monitor\v2_local"
git clone lm2-private.bundle lm2-private
cd lm2-private
git remote set-url origin https://github.com/jehhyun/lm2-private.git
git push origin main
```

## 3. Give the workflow access

1. Create a fine-grained token limited to `lm2-private`, with **Contents: Read and write** and nothing else.
2. In `liquidity-monitor`, go to Settings, then Secrets and variables, then Actions.
3. Add a **secret** `LM2_VAULT_TOKEN` with the token.
4. Add a **variable** `LM2_VAULT_REPO` with the value `jehhyun/lm2-private`.
5. Do not add `LM2_MODE` yet. Without it, scheduled runs do nothing.

Every run first checks, without logging in, that the private repository cannot be seen by the public. If it can, or the check fails, the run stops.

## 4. Test on the separate test branch

In Actions, open **LM2 run** and choose Run workflow. Keep `feed_branch` as `lm2-test` each time. Test runs use their own private branch, so they cannot affect production history.

| Test | Session | Mode | Initialize | What must be true |
|---|---|---|---|---|
| A. Sources | manual | collection_only | no | Green. `source_problems` in `feed/ledgers/run_health.jsonl` is empty or short |
| B. First private save | manual | forecast | **yes** | Green. The log says `vault_ready` and `initialized: true` |
| C. Second clean machine | manual | forecast | no | Green. `initialized: false`, and the version is higher than after B |
| D. Refusal | manual | forecast | **yes** | **Red**, with `vault_already_initialized`. Nothing new is published except the error record |
| E. Real timing | next_slot | forecast | no | Start at 14:40 Berlin time on a weekday. `receipt_available_at` is before 15:30 Berlin time |

For about two weeks in March and one week around 1 November, start test E one hour earlier, because US and European clocks change on different dates.

Do not go on if Yahoo is listed under `source_problems` in test A. Without it there are no futures anchors, and the pilot cannot be graded.

## 5. Authorize the schedule

Only after A to E pass:

```powershell
cd "$HOME\OneDrive\Documents\Liquidity Monitor\v2_local\repo"
git pull
copy v2\deploy\lm2-schedule.yml .github\workflows\
git add .github
git commit -m "Start LM2 schedule"
git push origin main
```

Then add the variable `LM2_MODE` with the value `forecast`. The 60-session cohort starts with the first pre-open snapshot available before 09:30 ET.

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
