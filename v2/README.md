# Liquidity Monitor v2 (LM2): operating guide

LM2 is a deterministic, point-in-time data feed that runs beside the v1 dashboard. v1 stays authoritative. LM2 is experimental until Jae approves otherwise.

> The JSON block called `v2` inside `docs/data/latest.json` is part of the **v1** dashboard. It is unrelated to LM2.

## Where things are

| Path | What it is |
|---|---|
| `v2/lm2/` | Code |
| `v2/config/` | Series registry, formulas, thresholds, schedules, events, experiment spec |
| `v2/spec/` | Machine-readable model specification, test vectors, independent implementation |
| `v2/frozen/` | Original pillar rules, used only to reproduce R1 |
| `v2/tests/` | Tests |
| `v2/deploy/` | Manual workflow and separate schedule. Installed copies are in `.github/workflows/` |
| `v2/docs/` | Deployment, architecture, report, methodology, data dictionary, interface, Yahoo limitations, change log |
| `docs/v2/` | Research page and JSON Schema (GitHub Pages) |
| `v2-data` branch, `feed/` | Published data |
| `lm2-private` repository | Full values, forecasts' inputs and futures anchors. Must stay private |

## Modes

| `LM2_MODE` | What happens |
|---|---|
| `off`, or not set | Nothing |
| `collection_only` | Snapshots without forecasts. Private inputs are not kept |
| `forecast` | Snapshots and forecasts. Requires the private repository |

Start with [DEPLOYMENT.md](docs/DEPLOYMENT.md).

## Local commands

Run from the repository root after `pip install -r v2/requirements.txt`. Set `LM2_FEED` to a checkout of the feed and `LM2_PRIVATE` to a clone of the private repository.

| Task | Command |
|---|---|
| Build a snapshot now, no forecasts | `python -m v2.lm2.cli snapshot --collect` |
| Validate and check for licensed values | `python -m v2.lm2.cli validate` |
| Rebuild one snapshot and compare every number | `python -m v2.lm2.cli replay SNAPSHOT_ID` |
| Check a published feed, PASS or FAIL per item | `python -m v2.lm2.cli check-feed --forecasts` |
| Measure the futures vendor | `python -m v2.lm2.cli provider-audit` |
| Check the specification still matches the code | `python -m v2.spec.build --check` |
| Pilot report | `python -m v2.lm2.cli report` |
| Export the flat feature table | `python -m v2.lm2.cli export --out features.csv` |
| Compare vintage bases, diagnostic only | `python -m v2.lm2.cli history --basis current_vintage` |
| Check the private store | `python -m v2.lm2.cli vault verify` |
| Run the tests | `python -m pytest v2/tests -q` |
| Simulate 138 sessions | `python -m v2.tests.sim_pilot` |

## When something fails

- **A source is down:** its series becomes `delayed`, then `stale`. A stale required input makes that pillar null.
- **Yahoo futures are down:** macro is published as normal. Futures and any affected forecasts are null with a reason.
- **Treasury evidence is missing or old:** coverage falls to `unknown` or `unavailable`. It never rises.
- **The private store fails:** no snapshot or forecast is published. The error code is.
- **A run starts late:** the slot is recorded as missed. It is never backdated.
- **A value is corrected:** a new record names the old one. Earlier cutoffs keep using the old one.
