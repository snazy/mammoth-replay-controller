# Polaris CI: incumbent Gradle caching vs Mammoth

Results of replaying Polaris's history in two repositories that differ only in how CI caches
Gradle's state. Numbers are from the replay report of 2026-12-15; incidents and evidence are in
[observations.md](observations.md), the setup in [launch-plan.md](launch-plan.md). What
Polaris would change to adopt Mammoth is in [adoption.md](adoption.md).

## Summary

- **Mammoth 0.8.6 (58 warm `main` events per variant):** jobs took 0.87× the incumbent's runner
  time (464 job pairs), and Mammoth was faster in 48 of the 58 events. The critical path was a
  median of 127 s shorter (1589 s against 1716 s). Mammoth spent more time on caching itself
  (1.23×; 1.36× without the 9 events in which the incumbent lost its dependency cache, see
  below), but 371 s against 301 s per run is small next to the 930 s of job time it saved.
- **Network:** warm incumbent jobs revalidate their dependencies over the network in every event:
  each of their Gradle builds needs about 31 s until its first task, Mammoth's about 12 s. During
  Maven Central throttling (HTTP 429) this shows up as reruns: 13 for the incumbent, 5 for
  Mammoth, 4 of them in one job whose dependency metadata Mammoth's configuration doesn't save.
- **The incumbent lost its dependency cache 9 times.** Its cache cleanup in the Store Gradle Cache
  job deleted the dependencies the job had restored but not used, and saved a nearly empty
  dependency entry; the next event's jobs then downloaded all ~21,900 files again. Mammoth never
  did (0 new dependency files in 49 of 58 events).
- **Build-cache hits are equal**, including the expensive jcstress tasks, so the difference isn't
  in task outputs.

## Setup

- Upstream: first-parent commits of `apache/polaris` `main` from the seed `dc60aa6606`
  (2026-11-30) to `68d4d06173` (2026-12-06), replayed 2026-12-06 to 2026-12-15 as a seed, 60 pushes
  to `main` and 6 PRs, after clearing all caches. 6 commits that don't compile and 9 that change
  only `.github/` were left out. Each commit went to both repositories at the same time, 3 hours
  apart, on GitHub-hosted `ubuntu-24.04` runners.
- Both variants ran the same frozen `ci.yml` (upstream's at `68d4d06173`), with jobs unrelated to
  Gradle caching removed: 6 producer jobs and the Store Gradle Cache job, which runs on pushes to
  `main` only. Only the cache steps differ.
  - **Incumbent** (`snazy/polaris-mammoth-reference`): Polaris's `ci-incr-build-cache-prepare`
    and `-save` actions. Jobs restore the Gradle user home through `gradle/actions/setup-gradle`;
    on `main`, each job uploads the files it added as an artifact, and the Store Gradle Cache job
    unpacks them over one Gradle home and saves it.
  - **Mammoth** (`snazy/polaris-mammoth-prototype`):
    [buildish-mammoth-cache](https://github.com/buildish-tooling/buildish-mammoth-cache) 0.8.6 in
    distributed mode, read-only in PR runs, with `build-checks` writing Gradle's dependency
    metadata. Time-based cleanup was shortened (entries unused for 2 days).
- Known failures (dependency downloads, Mammoth's unmount error) were rerun automatically, up to
  5 times per run.

Definitions as in the [Nessie report](../nessie/report.md#setup): **job time** without queueing and
telemetry steps, **critical path** along the workflow's `needs`, **cache time** is the cache steps
plus the whole Store Gradle Cache job. Medians are over warm `main` events (the seed and the first
2 events are warm-up) and take each job's successful attempt. The report's medians of only runs
that needed no rerun compare different sets of events (47 incumbent, 50 Mammoth runs), so they
aren't used here.

## Results

| `main` events, medians | Incumbent | Mammoth 0.8.6 |
| --- | --- | --- |
| Events | 58 | 58 |
| Job time per run | 5358 s | 4425 s |
| Critical path | 1716 s | 1589 s |
| Cache time per run | 301 s | 371 s |
| Store Gradle Cache job | 77 s | 87 s |
| Events without new dependency files | 39 | 49 |

The same job of the same event, successful in both variants (464 pairs), Mammoth ÷ incumbent:
job time 0.87, cache time 1.23. Per event, the median ratio of job time is 0.82.

| Job, median job time | Incumbent | Mammoth |
| --- | --- | --- |
| Gradle Build Checks | 497 s | 377 s |
| Other Integration Tests | 1145 s | 787 s |
| Runtime Service Tests | 1568 s | 1405 s |
| Runtime Service Integration Tests | 1416 s | 1325 s |
| Admin Tool Tests | 224 s | 136 s |
| Quick Checks | 173 s | 133 s |

Reruns over the scored campaign (67 runs per variant):

| | Incumbent | Mammoth 0.8.6 |
| --- | --- | --- |
| Runs that needed reruns | 13 | 8 |
| Reruns for HTTP 429 from Maven Central | 13 | 5 |
| Reruns for other causes | 0 | 3 |
| Runner time of failed jobs | 0.3 h | 0.7 h |

Mammoth's other causes: twice its worker post step failed to unmount the Gradle home after a
successful upload (fixed in 0.8.7), once a test failed (`NoSqlCassandraBootstrapCommandTest`, it
passed on rerun). All incumbent failures stopped at the first plugin dependency check
(`kotlin-gradle-plugin-api`), within two minutes of the job's start.

PR runs (6 per variant) point the same way: job time 0.90×, cache time 1.50×, critical path
1687 s against 1724 s (medians).

## Why

- **The incumbent's warm builds revalidate their dependencies.** The build scans of one warm
  event showed 6,280 HEAD requests against 3 GETs for Mammoth (see
  [observations.md](observations.md)). The replay telemetry shows it for every event: the time
  from a build's start to its first task, which includes configuration and plugin resolution, was
  a median of about 31 s in the incumbent's producer jobs and about 12 s in Mammoth's, and longer
  in the incumbent in each of the 337 job pairs (at least 22.7 s against at most 18.3 s).
  Resolution during task execution adds more: the remaining job-time difference is spread over
  many tasks, most of all the compile tasks of the Spark modules with their large classpaths.
  The cause is the one found in the Nessie replay: the incumbent's restored Gradle home has
  dependency files without Gradle's resolution entries.
- **The incumbent's cleanup empties its dependency cache.** The Store Gradle Cache job runs
  setup-gradle with `cache-cleanup: on-success`. In 10 of its runs, the cleanup deleted about
  11,500 files from `modules-2/files-2.1`: the dependencies the job had restored but not used, as
  it runs no build itself. setup-gradle then saved a dependency entry of 12 KB, and the next
  event's jobs restored it and downloaded all dependencies again (9 events; the 10th was the last
  event). In the event after that the downloads were new files, which the cleanup keeps, and the
  key of the full entry still existed, so the jobs got the full entry back; then the cycle
  repeated. It's not clear from the logs why the cleanup deleted nothing in the other Store runs.
  This costs the incumbent cache time (504 s per run in those events, 294 s in the others) but
  little job time: Mammoth's
  job-time ratio is 0.85 in those events and 0.87 in the others, because the re-download from
  Maven Central takes about as long as the revalidation it replaces.
- **Mammoth's extra cache time is mostly in restoring and aggregating.** Medians over the 49
  events without the incumbent's dependency-cache loss, which makes its restore cheap (a nearly
  empty entry, 15.5 s) and its upload and aggregation expensive (29 s, 93 s) in the other 9:
  - Restore step per job: 40 s against 33 s. Mammoth's 9 partition restores add up to 36 s
    (`dependency-artifacts` 21 s), so they run one after the other.
  - Upload per job: 4 s against 2 s.
  - Store Gradle Cache job: aggregating 55 s against the incumbent's 34 s for unpacking the
    deltas, saving 22 s against 25 s.
- **4 of Mammoth's 5 429 reruns come from a configuration gap.** Only `build-checks` saves
  dependency metadata, but `:rat` runs only in Quick Checks, so `apache-rat-core`'s resolution
  entry is never saved and every Quick Checks build revalidates it: all 4 of Mammoth's Quick Checks
  reruns failed on that file. The fifth (Other Integration Tests, a Guice jar) is not explained;
  that job has no such gap.
- **Build-cache hits are about equal.** Both variants took about 110 tasks from Gradle's build
  cache per build (85,849 against 83,521 over all first attempts). The two jcstress tasks of
  `build-checks` (about 6 minutes together) executed 14 times in 9 Mammoth events and 13 times in
  8 incumbent events, the seed included; the loss after the cold seed seen in the smoke campaign
  didn't repeat. The events in which one variant missed
  the build cache for a long test task and the other didn't account for most of the events where
  Mammoth was slower (`scored/main-38`: Runtime Service Integration Tests 1662 s against 199 s).

## Limits

- One project, 60 commits over a week of history, replayed in one 9-day window. The long test
  jobs dominate the job time and vary from run to run (the same tasks took 1652 s and 1953 s in
  `scored/main-27`'s Runtime Service Tests); the paired comparisons are more robust than the
  medians.
- A critical path composed of attempts is the one of a run where every job succeeded the first
  time; a rerun Mammoth job can be slightly warmer because its Store job also aggregates failed
  runs' deltas.
- Mammoth 0.8.6 had two known overheads that 0.8.7 fixes: the per-job init script made Gradle
  recompile it in every job and the `groovy-dsl` partition grow by about 240 files per event
  (15,032 files at the end), and every wrapper run captured a changed lock file. A small bias
  against Mammoth.
- Both variants ended at about 11–12 GB of Actions cache, above GitHub's default 10 GB. Mammoth's
  restores hit in every warm event; the incumbent's cache losses above came from its cleanup, not
  from evictions.
