# Carry-over for the Polaris experiment

What the Nessie campaign taught that the Polaris setup should start with. Final as of
2026-12-06, after the scored campaign (Mammoth 0.6.0, 44 CI events) and the `probe-084` campaign
(Mammoth 0.8.4, 8 CI events). Details and evidence are in [observations.md](observations.md).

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
  - The Nessie-specific ones (`IllegalStateException at JdbcBackend.java`,
    `HttpResponseException at TestPublishedPoms.java`, the `TestCleanup` flaky test) don't
    carry over. Look for the same kind in the target project: tests that download from Maven
    Central themselves, outside Gradle, fail without a URL in the log.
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
- **Mammoth version**: Polaris runs Mammoth 0.8.4. Nessie's scored numbers are for 0.6.0; the
  `probe-084` campaign reran 8 later Nessie commits with 0.8.4 on top of the warm 0.6.0 setup
  (a cold start for Mammoth, schema 10). Over its 6 warm events, against the scored campaign:
  - the `Store Cache` aggregator took a median of 78 s instead of 252 s (preparation 47 s instead
    of 163 s, base discovery and admission 37 s instead of 64 s, finalization 21 s instead of 66 s);
  - in jobs that succeeded on the first attempt in both variants, Mammoth's cache steps took
    0.66× the incumbent's (0.6.0: 1.23×), and the whole jobs 0.72× (0.6.0: 0.84×);
  - Mammoth's warm runs downloaded a median of 0 dependency files (4 of 6 runs none at all), the
    incumbent's 116. Per the 0.8.4 release notes, 0.6.0's restored dependency metadata pointed
    to files it didn't restore.

  Not settled: the critical path. In the scored campaign it was 1071 s for Mammoth against
  1035 s for the incumbent (medians of first-attempt runs, main events). In the probe every
  warm incumbent run needed a rerun, so the report has no first-attempt runs to compare. Polaris
  will be the first campaign with 0.8.4 throughout.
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
  per directory. In Nessie's scored campaign, reruns for dependency downloads: 32 reference, 24
  Mammoth; in the probe, 7 reference, 5 Mammoth. Mammoth's restore doesn't help with downloads
  that are new or that a test makes itself.
- Reruns for other causes (tool downloads, flaky tests, site assets) are luck and not
  cache-related; in the scored campaign, 7 reference, 14 Mammoth.
- Outages can make a job hang rather than fail: in probe main-09, `TestPublishedPoms` waited 1–8
  minutes per HTTP error until the 60-minute job timeout. Keep job timeouts in the overlay.
