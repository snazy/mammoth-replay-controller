# Observations

What the Polaris replay showed so far, newest first. **Observed** entries are backed by runs (links
may stop working when runs are deleted or expire); **suspected** entries are explanations still to
be confirmed. Smoke-campaign observations don't count towards the scored comparison.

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
