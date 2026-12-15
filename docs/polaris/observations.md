# Observations

What the Polaris replay showed so far, newest first. **Observed** entries are backed by runs (links
may stop working when runs are deleted or expire); **suspected** entries are explanations still to
be confirmed. Smoke-campaign observations don't count towards the scored comparison.

## Incumbent: the Store Gradle Cache cleanup empties the dependency cache (observed, 2026-12-15)

In 9 warm events (`scored/main-16`, 18, 20, 22, 41, 56, 58, 60, 63) every incumbent producer job
started with an (almost) empty dependency cache (0–42 files in `modules-2/files-2.1` instead of
about 5,700) and downloaded all ~21,900 dependency files again. The Store Gradle Cache logs
(archived under `polaris/logs/store-cache/reference/` on the `data` branch) show the cause:

- The job runs setup-gradle with `cache-cleanup: on-success`. After `scored/main-15` its cleanup
  logged `[subdir: .../modules-2/files-2.1] cleanup deleted 11552 files/directories`: the job runs
  no build, so the dependencies it had restored counted as unused.
- setup-gradle then saved `gradle-dependencies-v1-e7f22baf…` with 12 KB, and the next event's
  jobs restored that entry.
- In the event after that the re-downloaded files were new and survived the cleanup; their entry
  had the key of the earlier full entry, which already existed, so it wasn't saved again but
  restored by the next event. Its Store job deleted the files again, and the cycle repeated
  (main-15 to main-22, main-55 to main-63).
- The cleanup deleted nothing in the other Store runs; the logs don't show why.

Mammoth didn't lose its dependency cache in any event. Effect on the comparison: in the 9 events
the incumbent's cache time was higher (median 504 s against 294 s), its job time hardly, because
re-downloading takes about as long as the revalidation it replaces.

## Mammoth: Quick Checks revalidates `apache-rat-core` in every event (observed, 2026-12-15)

All 4 of Mammoth's Quick Checks failures (`scored/main-42`, 59, 62, 69) were HTTP 429 from Maven
Central on `HEAD .../apache-rat-core-0.18.pom`. `:rat` runs only in Quick Checks, but the
prototype's configuration lets only `build-checks` write the `dependency-metadata` partition, so
rat's resolution entry is never saved, and every Quick Checks build checks the file against the
repository. The incumbent's failures were all on `kotlin-gradle-plugin-api` (see
[report.md](report.md)).

- The workers' logs confirm it: in warm runs Quick Checks captures about 50 changed
  `dependency-metadata` files, which the aggregator drops; the other non-writer jobs capture 2–3
  (index files that change in every run). So Quick Checks is the only job with this gap.
- The rat plugin resolves `apache-rat-core` through a detached configuration, which build logic
  can't reach. The fix is to let `build-checks` run `rat` too (its `-x rat` excludes it); see
  [adoption.md](adoption.md).
- The one 429 in Other Integration Tests (`main-46`, a Guice jar) is not explained: that job has
  no persistent gap.
- Upstream Nessie's configuration has the same shape (`code-checks` is the only writer). There,
  CI Test, CI intTest and CI intTest integrations each capture about 90–100 files per run that
  `code-checks` doesn't resolve, most likely test-runtime dependencies.
- A Mammoth question: whether non-writer workers could contribute resolution entries the writer
  lacks.

## Mammoth: needless `groovy-dsl`, `module-support` and `wrapper-dists` changes (observed, 2026-12-08)

Two Mammoth issues make every Gradle job report changes that aren't real; both are fixed after
0.8.6 (see the "Unreleased" section of Mammoth's `CHANGELOG.md`):

- **Init script differs per job.** The init script Mammoth installs contained the job's
  invocation id and registration directory, so Gradle compiled it again in every job, and each
  worker uploaded the new compiled classes. The aggregator published new `groovy-dsl` and
  `module-support` partitions on every scored `main` event, and both grow by the same amount
  each time (about 240 and 108 files per event, i.e. 40 and 18 per producer job):

  | aggregator | `groovy-dsl` | `module-support` |
  | --- | --- | --- |
  | `scored/main-01` | 512 files, 1.8 MB | 235 files, 1.1 MB |
  | `scored/main-11` | 2912 files, 10.1 MB | 1315 files, 6.4 MB |
  | `scored/main-69` | 15032 files, 52.5 MB | 1819 files, 8.8 MB |

  `module-support` grew much less after `main-11`; not investigated.

- **Wrapper download lock.** Every wrapper run touched `<distribution>.zip.lck`, so each worker
  captured it as a changed `wrapper-dists` file (`captured=1 files/0 logical bytes`). The
  aggregator still reused the partition.

The cost is small: about 0.8 s per partition save in the aggregator, a few hundred KB per worker
upload (about 230 KB in a quick-checks worker), and the two partitions growing by about 1.4 MB
per event; the old compiled scripts are never used again, so presumably time-based cleanup
removes them eventually. It biases the comparison slightly against Mammoth. The first run after upgrading saves
`wrapper-dists` again because its partition definition changes.

## Mammoth worker post step fails to unmount the Gradle home (observed, 2026-12-08)

In `scored/main-11`'s first attempt (prototype
[run 47959837256](https://github.com/snazy/polaris-mammoth-prototype/actions/runs/47959837256)),
`Quick Checks` and `Admin Tool Tests` failed in Mammoth's worker post step:
`Command failed: /usr/bin/sudo -n -- /usr/bin/umount -- /home/runner/.gradle` (`target is busy`).
Both had already uploaded their deltas (`outgoing worker SDK save ... (confirmed)`), and the Store
Gradle Cache job aggregated them; only the jobs' conclusions were failures. Likely a race with a
process still using the mount; the next Mammoth release retries the unmount.

- The controller paused (unknown failure); the failed jobs were rerun manually. The umount error
  is now an infrastructure pattern, so the controller reruns such jobs itself.
- **Bias:** the report takes a job's successful attempt. A rerun restores the generation the first
  attempt's aggregator published, which already contains the event's deltas, so the rerun is a
  little warmer than the first attempt was. Small for these jobs, in Mammoth's favour.
- A job that fails for another reason and then also fails to unmount is rerun too instead of
  pausing the controller, up to the rerun limit.

## Incumbent: warm builds revalidate their dependencies over the network (observed, 2026-12-07)

The build scans of `build-checks` in `scored/main-06` (reference
[run 47789770411](https://github.com/snazy/polaris-mammoth-reference/actions/runs/47789770411),
prototype [run 47789774892](https://github.com/snazy/polaris-mammoth-prototype/actions/runs/47789774892)),
both warm:

| `build-checks` | reference (incumbent) | prototype (Mammoth) |
| --- | --- | --- |
| Scan | [nww2wtdhxupda](https://scans.gradle.com/s/nww2wtdhxupda/performance/network-activity) | [dmml25cl3j4yo](https://scans.gradle.com/s/dmml25cl3j4yo/performance/network-activity) |
| Network requests | 67 GET, 6280 HEAD | 3 GET (the updated `smallrye-common-annotation`) |
| Dependency resolution | 94.5 s | 17.7 s |
| Configuration | 136.5 s | 48.9 s |
| Task execution | 363.1 s | 246.3 s |

- HEAD requests download nothing; Gradle sends them to check files it already has against the
  repository. The incumbent's restored Gradle home doesn't let Gradle trust its cached
  dependencies; Mammoth's does, and fetched only what the commit changed.
- Plugin and buildscript resolution happens during configuration, which explains part of the
  configuration difference. Part of the task-execution difference is likely resolution during task
  execution (compare `generateMetadataFileForMavenPublication`, 121–149 s in the reference's
  `smoke/main-01`); task outcomes in the scans would show whether build-cache hits differ too.
- **Why:** the HEAD requests go to `.pom`, `.jar` and `.module` files (the GETs are mostly their
  `.sha1` files), none to `maven-metadata.xml`. So Gradle isn't checking for newer versions; it
  verifies files it has locally but has no resolution entry (`modules-*/metadata-*`) for. A warm
  Nessie incumbent build shows the same (6,192 HEAD requests, see the Nessie
  [report](../nessie/report.md)).
- One build per variant. **Checked with the scored data:** in each of the 337 paired first builds
  of warm events, the incumbent took longer until its first task (median 31 s against 12 s, see
  [report.md](report.md)).

## Mammoth 0.8.5 workers skip their uploads (observed, 2026-12-06)

In the first `scored/seed` (prototype
[run 47650151262](https://github.com/snazy/polaris-mammoth-prototype/actions/runs/47650151262)),
3 of 6 workers logged `Warning: Worker upload skipped: Ambiguous Java main-class arguments.`:
`Gradle Build Checks`, `Admin Tool Tests` and `Other Integration Tests`. The daemon-stop logic
new in 0.8.5 (see the post-step hang below) couldn't identify the Gradle daemons, and since 0.8.5
a worker whose daemons can't be stopped skips its upload. So the seed's cache missed half of the
workers' additions, including the dependency metadata that `build-checks` writes. The 0.8.4 smoke
runs don't show the warning.

The controller was paused after the seed. The scored campaign restarts with Mammoth 0.8.6
(62bcb8f3a5), which waits for unclassified Java processes to exit instead of skipping at once; both variants get new scored commits (the overlay layer `polaris/scored-restart` adds a
marker comment), and the gate clears both caches again.

## Incumbent: jcstress results missing from the build cache after the seed (observed, 2026-12-06)

`build-checks` runs two expensive, cacheable jcstress tasks. Their outcomes in the smoke campaign:

| event | prototype (Mammoth) | reference (incumbent) |
| --- | --- | --- |
| `smoke/seed` | from cache (warm, see below) | executed: 105 s and 340 s (cold) |
| `smoke/main-01` | from cache | executed: 112 s and 267 s |
| `smoke/pr-02` | from cache | from cache |

(`:polaris-idgen-impl:jcstress` and `:polaris-persistence-nosql-impl:jcstress`.) The prototype's
seed was warm from the aborted first seed, whose aggregator saved despite the failed run.

- The reference executed both tasks again in `main-01`, although its seed had produced them and
  its Store Gradle Cache job succeeded. The prototype took them from its cache, which was built
  from the same tree, so `main-01` doesn't change their inputs. After `main-01` the reference had
  them (`pr-02` from cache). So the incumbent lost them only in the cache saved after the cold
  seed, which makes up about 380 s of `build-checks`' 550 s against 223 s in `main-01`.
- **Not explained yet.** Candidates: the incumbent's delta handling for a cold start (one big
  delta per job, merged in one Gradle home), or cache cleanup when setup-gradle saves.
- **Checked with the scored data:** the reference took both tasks from its cache in
  `scored/main-01` after the cold seed. Over the scored campaign the tasks executed 13 times in 8
  reference events and 14 times in 9 Mammoth events, the seed included, so neither variant loses
  them systematically. Not explained: the events where one variant executed them and the other
  didn't (e.g. `main-06` reference, `main-07` Mammoth).

## Mammoth's worker post step hangs after a job timeout (observed, 2026-12-06)

In the aborted first smoke seed, the prototype's `Runtime Service Integration Tests`
([run 47631848763, job 146025996389](https://github.com/snazy/polaris-mammoth-prototype/actions/runs/47631848763/job/146025996389))
hit the producers' former 45-minute timeout while `:polaris-runtime-service:intTest` was still
running. The task wasn't hung: it takes 20+ minutes and was shortly before finishing.

- 09:57:39Z: GitHub cancelled `Run Quarkus runtime tests`; `Replay telemetry / end` ran.
- 09:57:50Z: `Post Mammoth Gradle cache (distributed worker)` started and never completed.
- 10:07:26Z: the job ended as cancelled; the post steps of `Set up JDK 21` and `Checkout` didn't
  run. The job log is no longer downloadable through the API.

**Suspected:** Mammoth's distributed workers don't stop the Gradle daemons before saving. After the
cancellation, the daemon of the interrupted build may still run, hold locks or keep writing to the
Gradle user home, and so block the worker's post step.

The producers' timeout is now 120 minutes, so regular runs shouldn't be cancelled this way again.
Being investigated in the Mammoth repository.
