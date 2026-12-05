# Archived job logs

Raw logs that the evidence in `runs/` doesn't fully cover, kept before GitHub's log retention
deletes them. Collected manually, not by the controller.

- `store-cache/<variant>/<run>-a<attempt>-store-cache-<job>.log.gz`: the `Store Cache` job of
  every scored attempt (Mammoth's aggregator; the incumbent's cache merge and save). Mammoth's
  per-partition sizes (`<partition>: captured=… files/… logical bytes`) and its GC sweeps are
  only in these logs.

Archived on 2026-12-05: every scored attempt up to scored/main-40, the end of the campaign, 120 jobs.
