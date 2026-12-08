# Observations

What the Polaris replay showed so far, newest first. **Observed** entries are backed by runs (links
may stop working when runs are deleted or expire); **suspected** entries are explanations still to
be confirmed. Smoke-campaign observations don't count towards the scored comparison.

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
- One build per variant. **To check with the scored data:** whether every warm event shows this.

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
- **To check with the scored data:** for every `main` and PR event, the outcome of both jcstress
  tasks in both variants. The scored seed starts cold in both variants, so `scored/main-01` shows
  whether the reference loses them again after a cold seed. If the reference executes them
  repeatedly while Mammoth takes them from its cache, that's another improvement from Mammoth.
  If it happens only after cold starts, it matters little in steady state.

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
