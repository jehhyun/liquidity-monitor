# Liquidity Monitor v2 (LM2): operating guide

LM2 is a deterministic, point-in-time data feed that runs beside the v1 dashboard. v1 stays authoritative. LM2 is experimental until Jae approves otherwise.

> The JSON block called `v2` inside `docs/data/latest.json` is part of the **v1** dashboard. It is unrelated to LM2.

## Where things are

| Path | What it is |
|---|---|
| `v2/lm2/` | Code |
| `v2/config/` | Series registry, formulas, thresholds, schedules, events, experiment spec |
| `v2/tests/` | Acceptance tests |
| `v2/deploy/lm2.yml` | GitHub Actions workflow, **not installed** |
| `v2/docs/` | Report, methodology, data dictionary, interface |
| `docs/v2/` | Research page and JSON Schema (GitHub Pages) |
| `v2-data` branch, `feed/` | Published data |
| `v2_private/` | Full values and raw payloads. Never commit this |

## Commands

Run from the repository root after `pip install -r v2/requirements.txt`. Set the two folders first:

```bash
git worktree add ../lm2-data v2-data
export LM2_FEED=../lm2-data/feed LM2_PRIVATE=v2_private
```

| Task | Command |
|---|---|
| Collect sources and build a snapshot now | `python -m v2.lm2.cli snapshot --collect` |
| Same, from recorded responses | `python -m v2.lm2.cli snapshot --bundle FILE.json` |
| Run the next scheduled slot (waits for its cutoff) | `python -m v2.lm2.cli run-due --window 60` |
| Validate every published snapshot | `python -m v2.lm2.cli validate` |
| Publish and confirm receipts | `python -m v2.lm2.cli publish` |
| Rebuild one snapshot and compare every number | `python -m v2.lm2.cli replay SNAPSHOT_ID` |
| Collect 09:30 ET futures anchors | `python -m v2.lm2.cli anchors --range 1mo` |
| Grade matured forecasts | `python -m v2.lm2.cli grade` |
| Export the flat feature table | `python -m v2.lm2.cli export --out features.csv` |
| 60-session report | `python -m v2.lm2.cli report` |
| Read as of a time | `python v2/lm2/reader.py --feed ../lm2-data/feed --as-of 2026-12-28T14:30:00Z` |
| Run the tests | `python -m pytest v2/tests -q` |

## Start the schedule

1. Copy `v2/deploy/lm2.yml` to `.github/workflows/lm2.yml` on `main`, using the GitHub website or a token with the **Workflows** permission.
2. Optional but recommended: add a repository secret `LM2_ARCHIVE_KEY` (a long random password). Without it, licensed inputs such as VIX and credit spreads are not kept between runs, so those snapshots cannot be replayed.
3. In Actions, run **LM2 shadow feed** once by hand. Check that it is green and that `feed/ledgers/receipts.jsonl` gained a line.
4. The pilot starts with the first `pre_us_open` snapshot published before 09:30 ET.

## Roll back

| Action | Effect |
|---|---|
| Set repository variable `LM2_ENABLED` to `0` | Stops scheduled runs |
| Set `"enabled": false` in `v2/config/flags.json` | Every command does nothing |
| Delete `.github/workflows/lm2.yml` | Removes the schedule |
| Delete `v2/`, `docs/v2/` and the `v2-data` branch | Removes LM2 completely |

v1 reads none of these files, so each option leaves it as it was.

## When something fails

- **A source is down:** its series becomes `delayed`, then `stale`. A stale required input makes that pillar null. No value is invented.
- **A run fails:** the last snapshot stays in place and `feed/ledgers/run_health.jsonl` records the failure.
- **A run is late:** the slot is recorded as missed. It is never backdated.
- **A value is corrected:** a new record is added that names the old one. Published snapshots never change.
