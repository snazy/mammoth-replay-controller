# Adopting Mammoth in Polaris

What `apache/polaris` would change to use
[buildish-mammoth-cache](https://github.com/buildish-tooling/buildish-mammoth-cache) instead of its
current Gradle caching, based on the replay ([report.md](report.md)). It describes the state of
2026-12-15: Polaris `main` at `d055cfe881` and Mammoth 0.8.7. Nothing here has been proposed
upstream; the replay's overlay (`overlays/polaris/mammoth/`) is a working example of most of it.

## Prerequisites

- **Allowed action.** Polaris's CI only accepts actions on the ASF infrastructure allowlist
  (`apache/infrastructure-actions/allowlist-check` in `ci.yml`). The Mammoth action isn't on it,
  so it has to be allowed before Polaris can use it. The replay removed that check.
- **Mammoth 0.8.7 or later.** 0.8.7 fixes what the replay ran into with 0.8.6: the failed unmount
  in the worker post step, and the needless `groovy-dsl`, `module-support` and `wrapper-dists`
  changes (see [observations.md](observations.md)). Pin the action by commit SHA, as Polaris does
  for its other actions.
- **Linux runners.** All of Polaris's CI jobs run on `ubuntu-26.04`, which is what the replay
  tested (on `ubuntu-24.04`).

## Changes to `ci.yml`

- **Producer jobs** (`quick-checks`, `build-checks`, `runtime-service-tests`,
  `runtime-service-int-tests`, `admin-tool-tests`, `integration-tests`): replace `Prepare Gradle
  build cache` with Mammoth in `distributed-worker` mode, and remove `Save partial Gradle build
  cache`:

  ```yaml
  - name: Mammoth Gradle cache (distributed worker)
    id: gradle-cache
    uses: buildish-tooling/buildish-mammoth-cache/actions/github/gradle@<sha> # v0.8.7
    with:
      config-file: .github/mammoth-gradle.yml
      job-mode: distributed-worker
  ```

- **`store-gradle-cache`**: replace `Collect partial Gradle build caches` with the aggregator, and
  let the job also run after failed producers, so that their downloads aren't lost:

  ```yaml
  if: always() && github.event_name == 'push' && github.ref == 'refs/heads/main'
  ...
  - name: Mammoth Gradle cache (aggregator)
    id: gradle-cache
    uses: buildish-tooling/buildish-mammoth-cache/actions/github/gradle@<sha> # v0.8.7
    with:
      config-file: .github/mammoth-gradle.yml
      job-mode: distributed-aggregator
      dependent-jobs: quick-checks, build-checks, runtime-service-tests, runtime-service-int-tests, admin-tool-tests, integration-tests
      github-needs: ${{ toJSON(needs) }}
  ```

- **`build-checks` also runs `rat`**: remove `-x rat` from its `Run Checks` step. `build-checks`
  is the only job that saves Gradle's dependency metadata, and the rat plugin resolves
  `apache-rat-core` through a detached configuration that only running `rat` resolves. Without it,
  every Quick Checks build checks `apache-rat-core` against Maven Central, which caused 4 of
  Mammoth's 5 reruns in the replay. `rat` takes seconds.
- **Jobs that only read the cache** (`docker-image-build`, `spark-regtest`, `test-site-guides`):
  replace `Prepare Gradle build cache` with a read-only standalone step. These jobs weren't part
  of the replay.

  ```yaml
  - name: Mammoth Gradle cache (read-only)
    uses: buildish-tooling/buildish-mammoth-cache/actions/github/gradle@<sha> # v0.8.7
    with:
      config-file: .github/mammoth-gradle.yml
      job-mode: standalone
      read-only: 'true'
  ```

- **Pull requests** need nothing extra: Mammoth is read-only for `pull_request` events, and
  `store-gradle-cache` doesn't run for them.
- A step that writes `~/.gradle/gradle.properties` has to run before the Mammoth step.

## New file `.github/mammoth-gradle.yml`

```yaml
cache-partitions:
  # build-checks resolves the widest set of dependencies, so it writes Gradle's dependency metadata.
  - id: dependency-metadata
    writer: build-checks
# The workers' deltas are only needed until the aggregator of the same run consumed them.
worker-artifact-retention-days: 1
```

The replay shortened Mammoth's cleanup (`cache-gc-older-than-days: 2`,
`dependency-gc-interval-days: 1`) to see several sweeps; Polaris should keep the defaults (14 and
3 days).

## Other workflows

- **`nightly.yml`** publishes snapshots with repository secrets. It shouldn't restore a cache at
  all, so that a cache entry can't influence a job that has access to secrets: remove its
  `Prepare Gradle build cache` step instead of replacing it.
- **`nightly-iceberg.yml`**: read-only standalone step as above.

## Cleanup

- Remove `.github/actions/ci-incr-build-cache-prepare` and `ci-incr-build-cache-save`.
- Remove the Renovate rule for `gradle/actions` in `.github/renovate.json5`; Polaris then no longer
  uses `gradle/actions/setup-gradle`.

## Rollout

- The first push to `main` after the change starts cold: Mammoth's cache entries are new, and the
  old ones age out of the Actions cache on their own. The second push is warm.
- To check that it works, after a few warm pushes:
  - the producer jobs' logs show `Mammoth: Finished base SDK restore ... (hit)` for every
    partition;
  - in the workers' logs, `dependency-metadata: captured=` is a few files, not dozens, for every
    job except `build-checks`;
  - reruns for HTTP 429 from Maven Central become rare.
- Rollback is a revert of the change; Mammoth's cache entries then age out.

## What to expect

From the replay (58 warm pushes to `main`, see [report.md](report.md)): job time 0.87× the
current caching's, critical path about 2 minutes shorter, more time in the cache steps (1.23×),
and far fewer reruns for Maven Central throttling, because warm builds no longer check their
dependencies against the repositories. The current caching's loss of its dependency cache in its
Store Gradle Cache job doesn't happen with Mammoth.

## Open points

- **Actions cache size.** Both variants used about 11–12 GB in the replay, above GitHub's default
  of 10 GB per repository, with Mammoth's shortened cleanup. With the default cleanup Mammoth keeps
  older files longer; how much larger that makes its cache wasn't measured.
- **Jobs not replayed.** The read-only jobs above and the nightly workflows only restore; they
  weren't tested with Mammoth.
