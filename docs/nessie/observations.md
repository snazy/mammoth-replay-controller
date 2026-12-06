# Observations

What the experiment showed so far, newest first. **Observed** entries are backed by runs (links
may stop working when runs are deleted or expire); **expected** entries are design properties still
to be confirmed by evidence. Smoke-campaign observations don't count towards the scored comparison.

## Incumbent: full re-download in scored main-10, likely after a cache eviction (observed, 2026-11-29)

In `scored/main-10` (reference run started 2026-11-29T21:52Z), the reference added 41,176 files
to the dependency cache, about as many as its cold seed (39,336): its restored Gradle home was
effectively empty. Mammoth added 73 files in the same event; its cleanup sweeps (main-04, -09,
-14, -18) caused no such spike either.

- From 2026-11-29T07:40Z the reference's Actions cache was above GitHub's 10 GB limit
  (10.3–13.0 GB), and it shrank twice: 12.21 → 9.62 GB at 07:52Z, and 12.37 → 10.56 GB at 18:07Z,
  right when `main-09` saved.
- Likely cause: GitHub evicted the incumbent's Gradle-home entry, which holds the whole cache.
  Mammoth stores many partition entries, so an eviction costs it one partition, not everything.
  Not confirmed: the usage snapshots have totals only, no list of entries.
- Effect: one cold-like event for the incumbent in the middle of the campaign. Nessie's own CI
  runs against the same limit.

## Mammoth 0.8.4 caches faster and restores dependency metadata (observed, 2026-12-05/06)

The `probe-084` campaign replayed the 8 Nessie commits after the scored range (`4acc20c1d8`..
`75cabe5817`, without f8a1152c4a, which changes only `.github/`), on top of the scored branches.
Only the prototype changed: its overlay layer `nessie/mammoth-0.8.4` pins all Mammoth actions to
v0.8.4 (5c0dee59a9). 0.8.0 raised the cache schema, so main-01 started cold for Mammoth; main-01
and main-02 are warm-up. Over main-03 to main-09, compared with the scored campaign's warm main
events on 0.6.0:

| | 0.6.0 (scored) | 0.8.4 (probe) |
| --- | --- | --- |
| `Store Cache`, median job time | 252 s (n=34) | 78 s (n=6) |
| – preparation | 163 s | 47 s |
| – base discovery and admission | 64 s | 37 s |
| – finalization | 66 s | 21 s |
| critical path, median, Mammoth / incumbent | 1081 s / 1092 s (n=35) | 810 s / 1104 s (n=6) |
| cache time per run, median, Mammoth / incumbent | 981 s / 899 s | 624 s / 972.5 s |
| cache steps, Mammoth ÷ incumbent (job pairs) | 1.14 (455 pairs) | 0.65 (78 pairs) |
| job time, Mammoth ÷ incumbent (job pairs) | 0.84 | 0.70 |
| dependency files added per run, median, Mammoth / incumbent | 15 / 21 | 0 / 116.5 |

- Critical path and cache time are the report's `success_*` medians: each job's successful
  execution, from a later attempt if it needed a rerun. The job pairs are the same job of the
  same event, successful in both variants. Both include runs that needed reruns; the first-attempt
  medians are below. The phases are the report's `probe-084 aggregator` medians, including the
  two warm-up events.
- Mammoth's warm runs added no dependency files in 4 of 6 events (main-03: 340, main-09: 2).
  According to the 0.8.4 release notes, its `module-support` partition includes
  `caches/modules-2/resources-*/**`; in 0.6.0 that include matched nothing, so restored metadata pointed to missing files and Gradle fetched them
  again. Consistent with that, not proven by it: the incumbent's numbers vary with the night's
  throttling, too.
- With 0.8.4, Mammoth's critical path is about 27% shorter than the incumbent's; with 0.6.0 they
  were at par. The first-attempt medians can't show this: every warm incumbent run of the probe
  needed a rerun (7, all dependency downloads; Mammoth 6, 5 of them dependency downloads), so
  `probe-084 main` has no first-attempt incumbent values. In the scored campaign the
  first-attempt medians (n=11) were 1071 s Mammoth against 1035 s incumbent.
- A critical path composed of jobs from different attempts is the one of a run in which every
  job succeeded the first time. A rerun job restores the same cache as the failed one, but
  Mammoth's partial saves can make a rerun slightly warmer (see below).
- Small sample: 6 warm events on one stretch of commits, during a night with many Maven Central
  and plugin-portal failures.

### `TestPublishedPoms` hangs on Maven Central errors

Prototype run 47588759044 (probe main-09), attempt 1: in `CI Code Checks et al`, the build tools
integration tests resolved the published poms against Maven Central. From 00:42Z, each of 21
resolutions failed with `HttpResponseException at TestPublishedPoms.java:132` after 1 to 8
minutes, until the job's 60-minute timeout cancelled it at 01:38Z. The step usually takes about
3 minutes. The log has no URL or status code, so no pattern matched and the controller stopped.
The reference's run of that event failed on the Develocity plugin in `CI intTest` at the same
time. Attempt 2 (manual, 07:45Z) passed code checks and failed `CI intTest integrations` on a
known pattern; attempt 3 succeeded.

Since this entry's commit, `HttpResponseException at TestPublishedPoms.java:<line>` is an
infrastructure pattern that counts as a dependency download, and `failure_cause_overrides` sets
the cause of attempt 1. Such a rerun still costs the hour until the timeout.

## Mammoth's timestamp GC keeps the build cache bounded (observed, 2026-11-29 to 12-02)

The prototype runs Mammoth 0.6.0 with shortened GC settings in `.github/mammoth-gradle.yml`, so
that the replay sees several sweeps: `cache-gc-mode: timestamp`, `cache-gc-older-than-days: 2`,
`dependency-gc-interval-days: 1`.

Sweeps ran in the `Store Cache` aggregators of main-09 (11-29 18:11Z, 21 s), main-14 (11-30, 4 s)
and main-18 (12-01, 2.5 s). In all other aggregators the GC phase took about 2 ms, skipped by the
interval. The `build-cache` partition, as captured by the aggregators, grows by about 0.3 GB per
event and drops after each sweep:

| Sweep in | `build-cache` before | after |
| --- | --- | --- |
| main-09 | 2.14 GB | 1.81 GB |
| main-14 | 2.97 GB | 2.14 GB |
| main-18 | 2.52 GB | 1.59 GB |

- The partition stays at about 1.6–3.0 GB instead of growing with every event.
- The main-09 sweep also cut `dependency-artifacts` from about 7,770 to 3,725 files, but only
  from 2.22 to 2.15 GB. The other partitions barely changed (`transforms-metadata` 0.5 GB,
  `kotlin-dsl` 0.2 GB, `dependency-metadata` 0.1 GB).
- The reports' `purged=` counts stay 0; they cover explicit purge rules, not timestamp GC.
- The next sweep is due at main-22; worth rechecking then.

Storage on 2026-12-02, both above GitHub's default 10 GB cache limit:

- Prototype: 12.4 GB Actions cache, three base generations of about 4 GB each; 1.4 GB worker
  delta artifacts (retained 1 day).
- Reference: 16.2 GB Actions cache, three `gradle-home` entries of 3.7–4.1 GB plus 1.8 GB
  `gradle-dependencies` entries; 7.9 GB `ci-gradle` delta artifacts.

## Flaky tests and site asset timeouts, unrelated to caching (observed, 2026-12-02)

These failures paused the controller and passed on rerun:

- `Website`, prototype run 46922653398 (main-21), attempt 2: mkdocs couldn't retrieve
  external assets (`unpkg.com` mermaid, `img.shields.io` badge, `Read timed out`) and aborted
  in strict mode. Attempt 3 hit the GitHub API rate limit of the site's Iceberg version lookup
  (`Cannot index string with string "tag_name"`, see below).
- `CI Test`, reference run 46922652300 (main-21): `TestCleanup > mustRestartWithBiggerFilterThrown()`
  expected a filter sized for one object to overflow and require a restart, which didn't happen.
- `CI Test`, prototype run 46877973681 (main-20): 1118 of 1121 tests in
  `nessie-versioned-storage-jdbc` failed with `IllegalStateException at JdbcBackend.java:277`,
  `The database table refs is missing mandatory columns … Found columns : boo,meep,ref_name,repo`.
  `AbstractTestJdbcBackendFactory.incompatibleTableSchema()` leaves that deliberately broken
  table in the shared in-memory database `jdbc:h2:mem:nessie`. Tests that run while another
  connection keeps the database open fail. This is a test isolation bug in Nessie.

Since this entry's commit, `Couldn't retrieve https://…` and
`IllegalStateException at JdbcBackend.java:<line>` are infrastructure patterns, and the
`TestCleanup` test is a flaky test. None of them counts as a dependency download. The JDBC
pattern would also match a real schema regression; that would fail every rerun and pause the
controller after the last one.

## Maven Central outages also hit downloads outside Gradle (observed, 2026-12-01)

Run 46771541363 of the prototype failed in event main-19, attempt 1, around 23:41Z, in
`CI Code Checks et al` (`buildToolsIntegrationTest`). Neither failure goes through Gradle's
dependency resolution or any cache:

- `:buildToolIntegrationGradle`: 29 of 40 `TestPublishedPoms` tests got
  `ArtifactNotFoundException`. The test uses Maven Resolver directly against
  `repo1.maven.org` to resolve the dependencies of the Nessie poms it has just published.
- `:buildToolIntegrationMaven`: the Maven wrapper's download of the Maven distribution failed:
  `wget: Failed to fetch https://repo.maven.apache.org/…/apache-maven-3.10.0-bin.zip`.

The reference's run of the same event (46771544544, about 23:38Z) failed on the nmcp settings
plugin in `CI Test` and on the Develocity plugin in `CI intTest integrations`. In both, the
plugin could not be resolved.

- Neither prototype message matched a pattern, so the controller paused. Since commit 4f2832b,
  `wget: Failed to fetch https://…` is an infrastructure pattern that counts as a dependency
  download. This attempt's cause is set by `failure_cause_overrides`.
- Any infrastructure match in a job's log decides the whole job, so the `ArtifactNotFoundException`
  half is rerun with it. On its own, without a failed download, a missing dependency in a
  published pom still pauses the controller. Catching such poms is what that test is for.
- Variance from this cannot be attributed to the cache: both variants run this download with the
  same client and settings.

## Maven Central throttling can also look like a missing dependency (observed, 2026-12-01)

Prototype run 46727537984 (main-18, the bump of `snappy-java` to 1.1.10.11), attempt 1:

- `CI Test` (19:35Z): `Could not HEAD '…/com.gradleup.nmcp.settings.gradle.plugin-1.6.2.jar'.
  Received status code 429 from server: Too Many Requests`. Classified as before.
- `Docker and Helm checks` (19:41Z): `Could not find org.xerial.snappy:snappy-java:1.1.10.11.`
  Gradle searched Maven Central, the plugin portal and Confluent's repository and got "not
  found" from each. Maven Central serves that pom (HTTP 200 at 20:57Z; the artifact's metadata
  was last updated in October), so the 404 came during the same throttling window, not from an
  unpublished version.

The reference's run of the same event failed on the Develocity plugin (see the incumbent entry
below), in `intTest Quarkus Events` and `Website`.

- Gradle reports this as "Could not find", without an HTTP status, so it didn't match the 429
  or infrastructure patterns. The controller paused on it. Since this entry's commit,
  `Could not find <group>:<artifact>:<version>.` is an infrastructure pattern that counts as a
  dependency download. This attempt's cause is set by `failure_cause_overrides`, because its
  evidence was collected as unknown.
- A genuinely missing dependency would also match; it would fail every rerun and pause the
  controller after the last one.
- The `HEAD` on the nmcp plugin jar is the same check against the remote for a local candidate
  that the reference runs for the Develocity jar. Mammoth hit it here too, next to the
  `opentelemetry-exporter-*` poms listed below.

## Helm tool downloads fail their verification, on both sides (observed, 2026-11-30/12-01)

`Docker and Helm checks` installs chart-testing and the helm-unittest plugin from GitHub
downloads at job time. Neither variant caches them. Repeatedly, a verification file came back
malformed, and the install step failed within a second:

- `Error: error during PEM decoding`: chart-testing's install script (`ct.sh`) verifies the
  download with cosign, and the key or signature wasn't valid PEM. Seen in prototype run
  46528933144, attempts 2–4 (manual reruns 06:32–06:37Z), and in reference run 46635815290,
  attempt 1 (11:28Z).
- `searching log query: [POST /api/v1/log/entries/retrieve][400] searchLogQueryBadRequest`
  with "verifying signature: ecdsa: Invalid IEEE_P1363 encoded bytes": the same cosign check,
  this time with a signature Rekor rejected as malformed. Reference run 46635815290, attempt 2
  (12:05Z, a manual rerun). The prototype's run of the same event passed this step at 11:24Z.
- `sha256sum: 'standard input': no properly formatted checksum lines found`: the helm-unittest
  checksum file didn't parse; the 29 MB plugin archive itself downloaded fine. Seen in prototype
  run 46528933144, attempt 1 (22:51Z), which then failed with `plugin install hook for "unittest"
  exited with error`.

Most likely an error page or truncated response from the download host instead of the file; the
logs don't show the response. Prototype run 46528933144 succeeded in attempt 5.

Effect on the experiment: neither message was a known pattern, so the controller paused both
times, overnight for the prototype run, until a manual rerun. All three messages are
infrastructure patterns now (the first two since 755d5ac, `searchLogQueryBadRequest` a commit
later), so reruns happen automatically. A genuinely bad signature would also match; it would fail every
rerun and pause the controller after the last one, as before. They don't count as dependency
downloads: the tools aren't cached by either variant, so these reruns go to cause "other" in the
rerun metrics. Reruns before 755d5ac count as manual.

## Incumbent: warm-cache jobs still fetch the Develocity plugin from the network (observed, 2026-11-29)

Failed jobs of all scored runs up to main-07, by error in the job log:

| | Develocity plugin 4.6.0 | Other dependency | Not dependency-related |
| --- | --- | --- | --- |
| reference | 19 jobs in 7 runs | – | 2 |
| prototype | – | 4 (see below) | 2 (Website, GitHub API rate limit) |

- The reference fails on `com.gradle.develocity:4.6.0` also with a restored warm cache. It fails
  either as "could not resolve plugin artifact" or as `Could not HEAD
  'https://plugins.gradle.org/m2/com/gradle/develocity-gradle-plugin/4.6.0/develocity-gradle-plugin-4.6.0.jar'`.
  Run 46248320411 (main-07): `Code Checks et al` restored the `gradle-home` and
  `gradle-dependencies` entries (~1.9 GB), then failed 12 s into Gradle. The replay commit changes
  only a Maven wrapper property. In run 46228871850 attempt 1 (main-06), 7 of the reference jobs
  timed out on that HEAD request. The prototype run of the same event started in the same minute
  (05:22Z); all its Gradle jobs passed.
- The prototype's dependency failures:
  - the plugin `com.gradleup.nmcp.settings` in the cold seed;
  - the pom of `testcontainers-keycloak` 4.4.0, the version that event introduced (HTTP 429);
  - two HEAD timeouts on `opentelemetry-exporter-*` 1.31.0 poms (runs 46128165120, 46148029045).
    So Mammoth isn't immune to such network checks, but they hit it less often.
- Mechanism: a HEAD request on an artifact means that Gradle found a local candidate file but no
  cached resolution for that URL, so it checks the remote file before reusing the local one.
  The incumbent's worker deltas (`.github/actions/ci-incr-build-cache-save`) contain only files
  changed under `*/kotlin-dsl/`, `jars-*/`, `modules-*/files-*/` and `build-cache-*/`, not
  `modules-*/metadata-*`. Store Cache untars all deltas over one Gradle home
  (`ci-incr-build-cache-prepare`) and saves it. So a dependency downloaded by a worker reaches the
  cache as a file, but its resolution entry doesn't; the saved metadata is only what the Store
  Cache job itself had. Every later job finds the file without the entry and checks it against the
  repository. Merging the metadata as well wouldn't work this way: `metadata-*` holds Gradle's
  binary index stores, and untarring several workers' copies over each other leaves whichever
  came last, inconsistent with the files from the others. Mammoth instead restores Gradle's
  metadata atomically per directory (the `dependency-metadata` partition), together with
  the files, so Gradle reuses them without asking the repository.
- Not confirmed with a `--info` run, which would show the resolution decisions. Each failing job
  stops at the first plugin, so the logs don't show whether later dependencies are checked against
  the repository too.
- Effect on the comparison: every reference job contacts the plugin repositories at build start, even when nothing changed. So each job is exposed to
  throttling and timeouts. That's an inefficiency of the incumbent's caching, not of the replay.
  The controller classifies these failures as `dependency-download` and reruns them, so they show
  up in the rerun metrics: reruns, failed-job time and time until the run succeeds.

## Mammoth 0.6.0 doesn't cache Gradle 9's version-catalog accessors (observed, 2026-11-28)

Every Gradle job of the prototype warns "Omitted 8 Gradle files outside a supported workspace"
(scored seed, main-03 with 10, main-04 run 46170116090). The listed files are the two
`caches/9.7.1/kotlin-dsl/accessors/<32-hex>-VC/` workspaces, one per version catalog (`libs`,
`baselibs`). Mammoth's workspace pattern (`src/cache/immutable-workspaces.ts`, v0.6.0 and current
`main`) recognises `accessors/<32-hex>` and `<32-hex>-PS` only, so it skips the `-VC` layout
as a whole, without failing the save.

- Effect: every job regenerates the version-catalog accessors, while the incumbent restores
  them with the rest of the Gradle user home. That's a small time bias against Mammoth, likely
  around a second per job; not measured.
- Mammoth gap, not a replay defect. Gradle has written `-VC` folders, next to `<hash>` and
  `<hash>-PS`, since 8.1. Fixed in Mammoth 0.7.0. The scored campaign stays on 0.6.0 so that
  all events use the same Mammoth version.

The other warnings are noise for the comparison:

- Store Cache, "Worker merge selected winners for N differing contributions": several workers
  produced the same `build-cache-1` key with different bytes (non-reproducible task outputs), and
  Mammoth kept one (`choose-worker-directory`). N was 3256 in the cold seed and 14 in main-04; the
  log lists 10.
- `actions/setup-java` deprecations (`gpg-passphrase`, `server-username`, `server-password`): the
  prototype has them in every job, the reference only in `Website`. Both use the same
  `dev-tool-java` action with these inputs, so why the reference shows fewer annotations is
  unclear. They have no effect on caching.

## Mammoth's partial saves let reruns get past Maven Central throttling (observed, 2026-11-27)

Scored seed, caches cleared just before. In both variants only `intTest` failed in attempt 1;
the other 11 jobs resolved the same Gradle plugins and succeeded.

| | `intTest` attempt 1 | `intTest` attempt 2 | `intTest` attempt 3 | Run succeeded |
| --- | --- | --- | --- | --- |
| reference 46018806957 | failed after 14 s: could not resolve plugin artifact `com.gradle.develocity…:4.6.0` | failed after 11 s, same plugin | succeeded (cold) | 16:09:39Z, 3 attempts |
| prototype 46018809569 | failed after 17 s: could not resolve plugin artifact `com.gradleup.nmcp.settings…:1.6.2` | succeeded, every Mammoth partition restored (hits) | – | 15:53:38Z, 2 attempts |

Both runs started at 14:45:41Z.

Mechanism, confirmed for the prototype:

- Mammoth's store-cache runs with `always()`. Attempt 1's Store Cache (15:05:41–15:14:30Z) merged
  the deltas of all 9 workers and saved every Mammoth cache entry that existed before attempt 2
  (created 15:14:08–15:14:21Z; the gate had deleted all caches at 14:37Z). The attempt-2 `intTest`
  restored all partitions from those entries, and its log has no `Download https://` lines, so the
  plugins came from the cache, not Maven Central.
- The incumbent saves only when all producer jobs succeed; its Store Cache was skipped in attempts
  1 and 2. On a cold cache, every rerun of the failed job downloads everything again and gets
  through only when Maven Central happens not to throttle. That happened in attempt 3, about
  30 min later (reruns 2 and later wait in the scored campaign).

Result here: one rerun fewer, and the run succeeded 16 min earlier. Still one case; the
reference's success in attempt 3 shows that a cold rerun can also get through by chance. The
effect doesn't show in job timings (taken from first attempts) but in reruns per event and time
until the run succeeds. To watch in the scored campaign: reruns per variant after
`maven-central-429` and infrastructure failures.

## Incumbent: no cache save on a later attempt of the same commit (observed, 2026-11-27)

The incumbent's `gradle-home` cache key ends in the commit SHA, and `gradle/actions` doesn't save
on an exact key hit (GitHub cache entries can't be overwritten either). In reference run
45998965334 (`smoke/main-01`, head `0f545a8def`):

- attempt 1: Store Cache skipped, because `intTest Quarkus Server` failed (`ContainerFetchException`);
- attempt 2: Store Cache merged the 4 deltas and saved `gradle-home-v1|java-21|nessie-ci[ci]-0f545a8d…`
  (542 MiB);
- attempt 3 (the planned `code-checks` rerun): Store Cache restored that exact key and logged
  "Cache hit occurred on the cache key …, not saving cache". The new `code-checks` delta never
  reached the cache.

So once a commit has a cache entry, later attempts on it can't add to it. Not a defect of the replay
setup. It doesn't distort the scored comparison: there, the incumbent's Store Cache runs only in
the first fully successful attempt, and that attempt saves. (Of the artifacts that job downloads,
only `ci-gradle-caches-*-21` are cache deltas; reports and replay telemetry are ignored.)

## Mammoth reuses what failed and cancelled runs downloaded (observed, 2026-11-27)

The Mammoth store-cache job runs with `always()` on pushes to `main` (see DESIGN.md, "store-cache
difference"). Job [CI Test](https://github.com/snazy/nessie-mammoth-prototype/actions/runs/45989127716/job/140472190598)
of the prototype's smoke seed run restored every Mammoth partition (`current-lineage-hit`,
preparation 38 s), all written by two runs that did not succeed:

| Restored partition | Created (UTC) | Size | Written by |
| --- | --- | --- | --- |
| dependency-artifacts | 09:58:48 | 1.86 GB | a manual test run with 4 failed intTest jobs (MongoDB, see below) |
| wrapper-dists | 09:59:09 | 203 MB | same |
| transforms-metadata | 09:58:57 | 121 MB | same |
| kotlin-dsl, groovy-dsl, module-support | 09:58–09:59 | 45 MB, small | same |
| build-cache | 11:14:59 | 445 MB | cancelled seed run 45981942611 |
| dependency-metadata, generation record | 11:14 | 3.7 MB, 1.2 KB | same |

- After a failed run, the next run doesn't download the same dependencies again. The incumbent
  saves only when all producer jobs succeed, so it would have stored nothing after that run.
- `always()` also runs after a cancellation; the aggregator merged the deltas that were uploaded.
- Consequence: the smoke seed of the prototype started warm. The scored campaign starts after the
  `scored/clear-caches` gate, which deletes all caches.

## MongoDB test containers fail on the runners' kernel (observed, 2026-11-27)

"MongoDB cannot start: Linux kernel versions 6.19 and newer has a known incompatibility with this
version of MongoDB" ([SERVER-121912](https://jira.mongodb.org/browse/SERVER-121912)). It failed the
Mongo-based ITs in both variants (reference seed run 45897936513, the manual test run above), and
looked like test flakiness until the container log was visible. Fixed for the replay by the source
patch `02-mongodb-kernel-6.19.patch` (`GLIBC_TUNABLES=glibc.pthread.rseq=1`, as in Apache
Polaris); `01-container-startup-retry.patch` adds the container-state diagnostics. Confirmed: all
Mongo-based ITs passed in the first attempt of both smoke seed runs (reference 45989126099,
prototype 45991379878).

## No push run when `main` is force-pushed to an unrelated root commit (observed, 2026-11-27)

Force-pushing `main` from one replay seed (a root commit) to another root commit created no
workflow run, not even a pending one, in either repository; a commit on top did trigger. Moving
`main` from a shared root commit to its child seed triggers normally (runs 45981940560,
45981942611). Every replay history therefore starts at a shared, workflow-free root commit.

## Scheduled controller ticks rarely fire (observed, 2026-11-27)

The tick cron (every 15 minutes) fired once in the first ~14 hours after the controller was pushed
(03:40 UTC; it failed, most likely on the expected state-mismatch exception while the replay repos
were being reset; its log was not retrievable). A failed run doesn't disable a schedule, and the
workflow stayed `active`; the slots before that run didn't fire either. `REPLAY_PAUSED` doesn't
affect whether ticks start. Worked around since 12:00 UTC: an always-on machine dispatches the
ticks every 15 minutes (`tools/dispatch`); the cron stays as a backup.

## Mammoth 0.5.1: config-file values overridden by action defaults (observed, 2026-11-26)

`cache-gc-older-than-days: 2` from the config file did not apply: the action's input default (14)
won, because GitHub passes metadata defaults like explicit inputs. Fixed in Mammoth 0.6.0, which
the replay uses since 2026-11-27; 0.6.0 also stops counting failed Gradle workers towards GC sweep
coverage and lets the aggregator merge when a worker uploaded nothing.

## Early Gradle failures from Maven Central errors, on both sides (observed, 2026-11-26/27)

Three, then four Mammoth jobs of the first prototype seed run (2026-11-26) failed within ~20 s with
"could not resolve plugin artifact" for `com.gradle.develocity` / `com.gradleup.nmcp.settings`,
while no reference job did. `pluginManagement` resolves from Maven Central first, so this is
probably a non-404 response from Maven Central; Gradle shows the HTTP status only with `--info`.

The smoke seed runs (2026-11-27) showed it isn't Mammoth-specific:

- reference 45989126099, attempt 1: `code-checks` failed after 14 s with the same "could not resolve
  plugin artifact … com.gradle.develocity"; classified as infrastructure;
- prototype 45991379878, attempt 1: `int-test` failed after 16 s with three HTTP 429 responses from
  Maven Central; classified as `maven-central-429`.

Both passed on a manual rerun (attempt 2). So the failures are Maven Central throttling or errors
early in the build, hitting whichever jobs resolve first, on both sides. Both classes are rerun
automatically; in the scored campaign up to 5 times per run, with growing waits in between.

## Other

- GitHub's dependency submission creates `dynamic` runs (`update-pip-graph`) in both replay
  repositories; the controller ignores them.
