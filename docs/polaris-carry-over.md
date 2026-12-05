# Carry-over for the Polaris experiment

What the Nessie campaign taught that the Polaris setup should start with. Draft as of
2026-12-05, before the Nessie campaign finished; to be updated with its final results.
Details and evidence are in [observations.md](observations.md).

## Reuse as is

- **Controller and its operation**: ticks dispatched from an always-on machine
  (`tools/dispatch`), because GitHub's schedule barely fires; automatic reruns of known
  failures with backoff (`max_reruns: 5`, `rerun_backoff_minutes: 15` doubling to 120);
  pause on unknown failures; immutable evidence; the estimated end in `status.md`.
- **Infrastructure patterns** that aren't Nessie-specific, from `profiles/nessie.json`:
  - Maven Central and plugin portal: `could not resolve plugin artifact`,
    `Could not (?:HEAD|GET) 'https?://`, `Could not find <group>:<artifact>:<version>.`
    (404s during throttling), `wget: Failed to fetch https?://`; these also go into
    `dependency_failure_patterns`.
  - GitHub API rate limits without a token: `Cannot index string with string "tag_name"`.
  - Tool downloads from GitHub releases with broken verification: `error during PEM decoding`,
    `searchLogQueryBadRequest`, `no properly formatted checksum lines found`.
  - Test containers: `ContainerFetchException`.
  - mkdocs strict mode on external asset timeouts: `Couldn't retrieve https?://`.
  - The Nessie-specific ones (`IllegalStateException at JdbcBackend.java`, the `TestCleanup`
    flaky test) don't carry over.
- **Patterns first, rerun second**: evidence is classified when it's collected. A pattern pushed
  after a run was collected doesn't help that run; it needs a manual rerun and a
  `failure_cause_overrides` entry. So review the target project's known flaky tests and
  external downloads before the scored campaign starts.

## Set up differently

- **Only the jobs that matter for caching**: disable long-running workflow jobs that are
  irrelevant for the comparison, in both variants alike. Which ones is still to be decided.
- **Archive logs from the start.** Mammoth's per-partition sizes and GC sweeps are only in the
  `Store Cache` (aggregator) job logs, and tick logs expired within days. Either have the
  collector extract `<partition>: captured=… files/… logical bytes` and the GC phase into the
  evidence, or archive the aggregator logs at every collection.
- **Mammoth GC settings**: keep shortened GC values (`cache-gc-older-than-days: 2`,
  `dependency-gc-interval-days: 1`) so a campaign of about 10 days sees several sweeps. In
  Nessie, sweeps kept the build cache at 1.6–3.0 GB instead of growing by about 0.3 GB per event.
- **Mammoth version**: Polaris runs Mammoth 0.8.4; Nessie's numbers are for 0.6.0. Compare the
  aggregator's phases (preparation about 163 s median, base discovery and admission about 64 s,
  finalization about 67 s in 0.6.0) and the critical path, where 0.6.0 was about 10% slower than
  the incumbent.
- **`expected_event_minutes`**: keep 30. First attempts took a median of 17–18 minutes per
  variant, but an event ends when both variants have finished, and Mammoth's p90 was 26 minutes.
- **GitHub token for site builds**: if the project's site build calls the GitHub API (Nessie's
  did, for Iceberg releases), pass `GITHUB_TOKEN` in the overlay. Nessie's frozen workflows
  didn't, which caused repeated reruns.
- **Storage**: both variants exceeded GitHub's default 10 GB Actions cache limit in Nessie
  (prototype 12.4 GB, reference 16.2 GB plus 7.9 GB of delta artifacts). Check the target
  repos' cache limit, and record cache usage in the evidence.

## Expect

- Throttling and outages at Maven Central and the Gradle plugin portal hit both variants and
  dominate reruns. The incumbent's delta caches don't restore Gradle's resolution metadata, so
  warm jobs still fetch plugins (Develocity, nmcp) from the network; Mammoth restores metadata
  per directory. In Nessie up to main-21, reruns for dependency downloads: 18 reference, 12 Mammoth.
- Reruns for other causes (tool downloads, flaky tests, site assets) are luck and not
  cache-related; in Nessie up to main-21, 3 reference, 12 Mammoth.
