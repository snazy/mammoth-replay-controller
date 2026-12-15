# Archived job logs

Raw logs that the evidence in `runs/` doesn't fully cover, kept before GitHub's log retention
deletes them. Collected manually, not by the controller.

- `store-cache/<variant>/<run>-a<attempt>-store-cache-<job>.log.gz`: the `Store Gradle Cache` job
  of every scored attempt (Mammoth's aggregator; the incumbent's cache merge and save). Mammoth's
  per-partition sizes (`<partition>: captured=… files/… logical bytes`) and its GC sweeps are
  only in these logs.

Archived on 2026-12-15: every scored attempt up to scored/main-69, the end of the campaign, 132 jobs
(70 Mammoth, 62 reference), including the first `scored/seed` with Mammoth 0.8.5. Attempts in which
the job was skipped have no log: all PR events, and the reference's `main` attempts with failed
producer jobs.
