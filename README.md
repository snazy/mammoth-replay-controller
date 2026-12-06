# Mammoth replay controller

Replays a stretch of a project's upstream history into two public repositories and compares their
CI. One project (profile) at a time:

- Nessie (finished): `snazy/nessie-mammoth-reference` keeps Nessie's incumbent distributed Gradle
  caching; `snazy/nessie-mammoth-prototype` replaces it with the Mammoth cache action (v0.6.0;
  v0.8.4 in the `probe-084` campaign). Launch steps in
  [docs/nessie/launch-plan.md](docs/nessie/launch-plan.md), results in
  [docs/nessie/observations.md](docs/nessie/observations.md).
- Polaris: `snazy/polaris-mammoth-reference` and `snazy/polaris-mammoth-prototype` (Mammoth
  v0.8.4 in the smoke campaign, v0.8.5 in the scored one), with a workflow frozen in its current
  state. Launch steps in
  [docs/polaris/launch-plan.md](docs/polaris/launch-plan.md).

Both variants get identical telemetry. A scheduled workflow in this repository is the only driver;
no local machine is needed once the experiment runs.

## How it works

- `python3 -m replay build-plan` builds every replay commit locally and writes the frozen plan
  `plans/<profile>.json`: upstream tree plus the variant's frozen `.github/`, fixed identity and dates,
  so SHAs are deterministic. Commit messages carry no upstream body, issue references or mentions.
  All commits are pushed once under `replay-staging/*` tags, which trigger no CI.
  Source patches (`overlay.source_patches` in the profile, outside `.github/`) are applied to every
  replayed upstream tree in both variants alike, e.g. a backported test-resilience fix.
  Each replay history starts at a shared root commit without workflows; `main` starts there, and
  the controller fast-forwards it to the seed (GitHub starts no push run when `main` is force-pushed
  to an unrelated root commit).
  The frozen `.github/` starts from the seed's `overlay.keep` paths, or from those of a fixed upstream
  commit (`overlay.keep_from`), for a workflow in its current state on older commits.
  A range can `skip` upstream commits, e.g. ones that don't build; their changes arrive with the next
  replayed commit.
  A campaign can add overlay layers for a variant (`overlay_layers` in the campaign); its commits
  then use that `.github/`, e.g. `probe-084` switches Mammoth to v0.8.4. Earlier commits stay the same.
- [`.github/workflows/replay.yml`](.github/workflows/replay.yml) runs `python3 -m replay tick` every
  15 minutes. A tick reads both repos, collects evidence of finished CI attempts, decides, makes at
  most a few changes (move `main`, create a branch, open/close a PR, rerun failed jobs) and commits
  evidence, `status.md` and the report to the `data` branch.
- The controller holds no state of its own: progress is derived from `main`, the replay PRs and the
  CI runs. Each change is logged as an intent first; lost responses are reconciled on the next tick.
- Each event goes to both repos together. The next event starts only when both variants finished
  the current one, at least `min_event_spacing_minutes` after the current one started (4 h in
  Nessie's scored campaign, 3 h in Polaris's, 15 min in the smoke campaigns; a campaign's
  `settings` override the default), and at least `min_event_gap_minutes` (15 min) after it finished. So a pause or rerun delays the
  campaign only by its own length.

## Operating it

Repository settings of this controller repo:

| Setting | Meaning |
| --- | --- |
| secret `REPLAY_TOKEN` | Fine-grained token for the two replay repos: Contents, Workflows, Pull requests, Actions read/write. |
| variable `REPLAY_PAUSED` | `true` stops all mutations; evidence collection continues. |
| variable `REPLAY_RELEASED_GATES` | Comma-separated gates to release, e.g. `scored/clear-caches`. |
| variable `REPLAY_PROFILE` | The replayed project: plan `plans/<profile>.json`, evidence under `<profile>/` on the `data` branch. Default `nessie`. |

Current state: `status.md` on the `data` branch, or the job summary of the latest "Replay tick" run.
It includes an estimated end: the remaining events at their spacing, plus the last event's CI
(`expected_event_minutes`, default 30), without further reruns or pauses.
A failed tick run means the controller stopped mutations because of an exception; its summary
names the run and what to do.

- **Unrecognised CI failure**: the controller pauses and links the run. Inspect it; rerun the failed
  jobs in the GitHub UI (or `gh run rerun <id> --failed --repo <repo>`) to continue. Known
  patterns (Maven Central HTTP 429, infrastructure errors, configured flaky tests in
  `failure_patterns`) are rerun automatically: in the smoke campaign at most twice per run, at the
  next tick; in the scored campaign at most 5 times, waiting 15, 30, 60 and 120 min before reruns
  2–5 (`max_reruns`, `rerun_backoff_minutes` in the campaign's `settings`), so throttling or a short
  outage doesn't stop the multi-day run. After the last rerun the controller pauses.
  A `store-cache` failure next to a failed producer job is a follow-on failure (Mammoth's aggregator
  runs after failed builds, too, and fails when a worker's delta is missing); the producers' failures
  decide.
- **Smoke run → scored run**: after the smoke campaign the controller waits at gate
  `scored/clear-caches`. Release it to delete all Actions caches and artifacts in both replay
  repos (after every smoke attempt is collected); the scored campaign then starts cold.
- **Stop**: set `REPLAY_PAUSED=true`, or disable the "Replay tick" workflow. Running CI is never
  cancelled.
- **Tick trigger**: GitHub's schedule barely fires for this repository, so an always-on machine
  starts the ticks with `workflow_dispatch`; see [tools/dispatch](tools/dispatch/README.md). The cron
  in `replay.yml` stays as a backup.
- **Manual tick or read-only checks**: run the "Replay tick" workflow manually, with `command`
  `tick` or `preflight`.

Offline, against a checkout of the `data` branch:

```shell
python3 -m replay status --data ../data/nessie
python3 -m replay report --plan plans/nessie.json --data ../data/nessie --out /tmp/report
python3 -m replay show-plan --plan plans/nessie.json
```

The report compares job timings in two ways:
- from clean first attempts only (`total_exec_s`, `critical_path_s`, `cache_s`);
- from each job's successful execution, taken from a later attempt if the job needed a rerun
  (`success_*` medians, and job pairs: the same job of the same event, successful in both
  variants). These keep runs that needed reruns, which during outages can be most of them.

It also adds up the extra work per variant, over all scored runs:
- reruns, split into those the controller started and manual ones;
- runner time of rerun and of failed jobs;
- the wait before each rerun and the delay until the run succeeded;
- reruns and failed-job time split by cause, dependency download or other (see
  `dependency_failure_patterns` and `failure_cause_overrides` in the profile).

Mammoth's own phase timings (`Mammoth: Finished …` log lines) go into the evidence from collector
version 2 on. For attempts collected earlier, each tick backfills up to 2 attempts into
`phases/` while the job logs still exist. The report lists them in `phases.csv` and as medians
per phase.

## Changing things during the experiment

Controller fixes are fine; collected evidence is immutable. Don't change the active plan,
the overlays or the profile while a campaign runs: the replay commits are already pushed and the
two variants must stay comparable. Regenerating the overlay patches:
`python3 -m tools.generate_nessie_overlays <nessie-checkout>` and
`python3 -m tools.generate_polaris_overlays <polaris-checkout>`.

## The `probe-084` campaign

After the scored campaign, `probe-084` replays the next 8 upstream commits with Mammoth v0.8.4 in the
prototype and unchanged caching in the reference. It measures what the scored campaign can't:
Mammoth 0.8.4's phase timings and cache-step time on the same project, workflow and runners, paired
with the incumbent in the same time window. Mammoth 0.8 changed its cache schema, so the prototype
starts cold; the first 2 events are warm-up (`warmup_events` in the campaign's settings). The report
shows its medians as `probe-084 …`, apart from the scored ones, and leaves it out of the rerun totals.

It starts only after its gate is released. In this order, after the scored campaign has finished:

1. Right after a tick, move each replay repo's `replay-staging/main` tag to the plan's
   `staging_refs` (a fast-forward; tags start no CI), then push the controller's `main` with the
   new plan. A tick in between fails, because tags and plan differ, and changes nothing.
2. Release the gate: add `probe-084/start` to `REPLAY_RELEASED_GATES`.

## Tests

```shell
python3 -m unittest discover -s tests -t .
```

The structural overlay tests need PyYAML and a Nessie checkout (`NESSIE_CHECKOUT`, default
`../../nessie`) or a Polaris checkout (`POLARIS_CHECKOUT`, default `/home/snazy/devel/polaris/polaris`);
they are skipped otherwise.
