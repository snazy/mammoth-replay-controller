# Nessie CI: incumbent Gradle caching vs Mammoth

Results of replaying Nessie's history in two repositories that differ only in how CI caches
Gradle's state. Numbers are from the replay report of 2026-12-06; incidents and evidence are in
[observations.md](observations.md).

## Summary

- **Mammoth 0.6.0 (44 replayed CI runs per variant):** jobs took 0.84× the incumbent's runner time,
  but Mammoth spent more time on caching itself (1.14×), mostly in its aggregating job. The critical
  path came out even: 1081 s against 1092 s.
- **Mammoth 0.8.4 (8 replayed commits after that):** the aggregating job is about 3× faster, cache
  time per run is about a third lower than the incumbent's, and the critical path is about 27%
  shorter (810 s against 1104 s). Based on 6 warm events, so a strong indication, not a
  measurement.
- **Network:** warm incumbent jobs still fetch Gradle plugins and dependency metadata from the
  network; Mammoth's mostly don't (0.8.4: no new dependency files in 4 of 6 runs). During Maven
  Central and plugin-portal outages this shows up as fewer reruns for Mammoth (24 against 32 over
  the 0.6.0 campaign).
- **Storage:** both stayed in the same range of Actions cache (peak 13.3 GB Mammoth, 16.3 GB
  incumbent); Mammoth's time-based cleanup kept its build cache from growing with every event.

## Setup

- Upstream: 44 first-parent commits of `projectnessie/nessie` `main` (2026-10-01 to 2026-10-14),
  replayed 2026-11-27 to 2026-12-05 as a seed, 37 pushes to `main` and 6 PRs, after clearing all
  caches. Each commit went to both repositories at the same time, at least 4 hours apart, on
  GitHub-hosted `ubuntu-24.04` runners.
- Both variants ran the same frozen `ci.yml` (the seed's), with the same jobs and steps; only the
  cache steps differ. NesQuEIT was removed from both.
  - **Incumbent** (`snazy/nessie-mammoth-reference`): Nessie's `ci-incr-build-cache-prepare` and
    `-save` actions. Jobs restore the Gradle user home through `gradle/actions/setup-gradle`; on
    `main`, each job uploads the files it added as an artifact, and the Store Cache job unpacks
    them over one Gradle home and saves it.
  - **Mammoth** (`snazy/nessie-mammoth-prototype`):
    [buildish-mammoth-cache](https://github.com/buildish-tooling/buildish-mammoth-cache) 0.6.0 in
    distributed mode: jobs restore partitioned cache entries and upload their deltas; the Store
    Cache job aggregates them into the next generation. Time-based cleanup was shortened (entries
    unused for 2 days) so that the campaign saw several sweeps.
- Then a second, smaller campaign: the next 8 upstream commits (main-01 to main-09, one dropped
  for changing only `.github/`), with Mammoth 0.8.4 in the prototype and the incumbent unchanged.
  0.8 changed Mammoth's cache format, so it started cold; the first 2 events are warm-up.
- Known failures (dependency downloads, tool downloads, a flaky test) were rerun automatically,
  up to 5 times per run.

Definitions: **job time** is a job's execution time without queueing and without the replay's
telemetry steps. **Critical path** is the longest chain of job times along the workflow's `needs`
(no queueing). **Cache time** is the time of the cache steps plus the whole aggregating job.
Medians are over warm `main` events (the first 3 of the campaign are warm-up) and take each job's
successful attempt, also when it needed a rerun; medians of only runs that needed no rerun are
in the report too and point the same way.

## Results

| `main` events, medians | Incumbent | Mammoth 0.6.0 | Incumbent (probe) | Mammoth 0.8.4 |
| --- | --- | --- | --- | --- |
| Events | 35 | 35 | 6 | 6 |
| Job time per run | 5586 s | 4810 s | 5212 s | 3879 s |
| Critical path | 1092 s | 1081 s | 1104 s | 810 s |
| Cache time per run | 899 s | 981 s | 973 s | 624 s |
| Store Cache job | 141 s | 248 s | 127 s | 77 s |
| New dependency files per run | 21 | 15 | 117 | 0 |

The same job of the same event, successful in both variants:

| | Mammoth 0.6.0 ÷ incumbent (455 pairs) | Mammoth 0.8.4 ÷ incumbent (78 pairs) |
| --- | --- | --- |
| Job time | 0.84 | 0.70 |
| Cache time | 1.14 | 0.65 |

Reruns over the 0.6.0 campaign (44 runs per variant):

| | Incumbent | Mammoth 0.6.0 |
| --- | --- | --- |
| Runs that needed reruns | 29 | 29 |
| Reruns for dependency downloads | 32 | 24 |
| Reruns for other causes | 7 | 14 |
| Runner time of failed jobs | 3.5 h | 4.2 h |

The other causes are unrelated to caching:

- **Website job, GitHub API rate limit.** Its Iceberg version lookup hit the limit: 9 Mammoth
  reruns against 5 for the incumbent.
- **Website job, external assets.** In one Mammoth rerun, the job timed out fetching an external
  asset (mermaid, a badge).
- **Docker and Helm checks, tool downloads.** Downloads of chart-testing and helm-unittest from
  GitHub failed their signature or checksum verification: 4 Mammoth reruns against 2.

One Mammoth rerun also covered a flaky test (`TestH2CachingPersist`), next to a website failure.

PR runs (6 per variant) point the same way: job time 0.88×, cache time 1.04×, critical path 829 s
against 875 s (medians).

## Why

- **The incumbent's warm jobs still go to the network.** Its per-job deltas contain changed files
  under `jars-*`, `modules-*/files-*`, `kotlin-dsl` and `build-cache-*`, but not Gradle's
  resolution metadata (`modules-*/metadata-*`); merging that metadata by unpacking several jobs'
  copies over each other wouldn't be consistent either. So a later job finds a dependency's file
  without its resolution entry and checks it against the repository (a HEAD request), which can
  fail during throttling: the incumbent's failing jobs typically stopped at the first plugin's
  check. Mammoth restores metadata per directory, together with the files, so it hit such checks
  less often.
- **The build scans confirm it.** In the warm event `probe-084/main-02`, the first build of the
  Code Checks job (`spotlessCheck compileAll`) made 6,257 requests in the incumbent
  ([scan](https://scans.gradle.com/s/ewlwlxdxbnh2e/performance/network-activity)): 6,192 HEAD
  requests for `.pom`, `.jar` and `.module` files plus GETs of their `.sha1` files, no
  `maven-metadata.xml`. That is Gradle verifying files it already has locally but has no
  resolution entry for. Mammoth's build
  ([scan](https://scans.gradle.com/s/n6suhbdxjmnmg/performance/network-activity)) made 3 GET
  requests, for the dependency the commit had updated (`agrona` 2.7.0). That build took
  2m 13s against 4m 37s, configuration 41 s against 2m 53s. The Polaris replay shows the same
  pattern (6,347 against 3 requests).
- **Mammoth keeps what failed runs downloaded.** Its Store Cache job also runs after failed builds
  and aggregates their deltas, so a rerun or the next event doesn't download the same things again.
  The incumbent saves only after all jobs succeeded.
- **0.6.0's cost was its aggregation.** Its Store Cache job took a median of 248 s (preparation
  163 s, base discovery 65 s, finalization 66 s). That job is the last on the critical path, which
  is why the critical path came out even despite lower job time.
- **0.8.4 makes the aggregation cheap and completes the metadata.** The Store Cache job took 77 s
  (preparation 47 s, base discovery 37 s, finalization 21 s). 0.8.4 also restores
  `modules-2/resources-*`, which 0.6.0 missed, so restored metadata no longer points to missing
  files: in 4 of 6 warm runs no new dependency file was downloaded at all (0.6.0: 11 of 41).
- **Cleanup keeps the cache bounded.** With Mammoth's time-based sweeps, its `build-cache`
  partition stayed at about 1.6–3.0 GB; between sweeps it grew by about 0.3 GB per event.
- **Build-cache hits are about equal.** Both variants took a median of about 2,000 tasks from
  Gradle's build cache per run (first attempts), so the difference isn't in task outputs.

## Limits

- One project, 44 commits over two weeks of history, replayed in one 9-day window that included
  several Maven Central and plugin-portal outages. Absolute times depend on runner and network
  variance; the paired comparisons are more robust than the medians.
- The 0.8.4 numbers rest on 6 warm events and 8 commits, run on the same days as their incumbent
  counterparts. Each warm incumbent run of that campaign needed a rerun, so its medians rely on
  successful attempts after reruns.
- A critical path composed of attempts is the one of a run where every job succeeded the first
  time; a rerun Mammoth job can be slightly warmer because of the partial saves above.
- Reruns for other causes are unrelated to caching and differ by luck.
- Mammoth 0.6.0 didn't cache Gradle 9's version-catalog accessors (fixed in 0.7.0), a small bias
  against it in the 0.6.0 numbers.
- Both variants used more than GitHub's default 10 GB Actions cache; the incumbent also kept up to
  7.9 GB of delta artifacts (1 day retention). In one event (main-10) the incumbent re-downloaded
  its whole dependency cache, most likely because GitHub evicted its single Gradle-home entry
  (see [observations.md](observations.md)); that event is part of the incumbent's medians.
