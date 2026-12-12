# projectnessie/nessie: pre-Mammoth baseline

Upstream "CI build" runs (`ci.yml`, workflow 53024652) from 2026-09-10 until projectnessie/nessie
switched its CI to Mammoth (c5eb25b424, #13453, merged 2026-12-09T16:10:48Z): `push` runs on `main`
and all `pull_request` runs. Collected 2026-12-12 with `collect_upstream.py`, for a before/after
comparison with the runs after the merge. Not part of the replay.

- `runs/<run>-a<attempt>.json`: one record per run attempt (2006): run metadata, linked PRs, and
  per job its steps, `log` as extracted by `replay.classify.extract()` with the failure patterns of
  `plans/nessie.json`, and `failure_class` for failed, cancelled and timed-out jobs.
- `logs/store-cache/<run>-a<attempt>-store-cache-<job>.log.gz`: raw logs of the `Store Cache` job
  (the incumbent's cache save).

Gaps (`log: {"missing": ...}`):

- HTTP 410: 483 jobs of runs from 2026-09-10 to 2026-09-13; GitHub had already deleted their logs
  (90-day retention).
- HTTP 404: 1100 cancelled jobs that never ran a step, so no log exists; plus two failed jobs whose
  logs were missing on a second try too (`41380631734-a1` `CI intTest Admin Tool`,
  `41529177552-a1` `CI Code Checks et al`).

Excluded: attempt 2 of run 48329870352, a rerun on 2026-12-12, after the merge.
