# Launch plan: Polaris

The second project of the experiment: Mammoth 0.8.6 against the incumbent's delta caches, on a
replay of recent `apache/polaris` history. Same controller, same procedure as
[Nessie](../nessie/launch-plan.md); what Nessie taught is in
[polaris-carry-over.md](../polaris-carry-over.md); what the replay showed so far is in
[observations.md](observations.md).

Every step below that changes GitHub state needs explicit approval, batch by batch. Nothing here
touches `apache/polaris` or any other upstream repository.

## Scope

| Item | Value |
| --- | --- |
| Repositories (new, public, personal account) | `snazy/polaris-mammoth-reference`, `snazy/polaris-mammoth-prototype`; the controller stays `snazy/mammoth-replay-controller` |
| Upstream range | First-parent commits of `apache/polaris` `main` after the seed `dc60aa6606` (2026-11-30, #6092) up to `68d4d06173` (2026-12-06): 75 commits. 6 are skipped because they don't compile (see below), 9 dropped because they change nothing outside `.github/`. |
| Pushed by you/us once | Replay repos: the two `replay-staging/*` tags and `main` at the plan's root commit (no workflows, so no CI). Controller: profile, overlays, plan. |
| Pushed later by the controller only | Replay repos: `main` through the plan's commits, branches `replay/<campaign>/pr-NN`, PRs (opened and closed, never merged) |
| CI runs per replay repo | Smoke: 3 runs plus 1 job rerun. Scored: 67 runs (seed, 60 `main` pushes, 6 PRs). Automatic reruns of known failures: at most 5 per run, with 15/30/60/120 min waits before reruns 2–5. |
| Deletions | Once, at gate `scored/clear-caches` after you release it: all Actions caches and artifacts in both replay repos |
| Duration | Smoke a few hours, then about 8.5 days for the scored campaign at 3 h from event start to event start, plus pauses |
| Cost | Public repositories on standard runners: no Actions minutes billed |
| Limits | At most 6 mutations per tick; no force-push; runs are never cancelled; unrecognised failures pause the replay |

## The workflow under test

One fixed workflow for all events, so that the comparison shows what each cache does for Polaris
as it is today, not how its CI evolved:

- `.github/workflows/ci.yml` from `apache/polaris` `main` at `68d4d06173`, in every replayed
  commit. PRs #6338 and #6353 stay out: they only change jobs removed below.
- `ci.yml` gets its own triggers (`push` to `main`, `pull_request`), replacing `workflow_call`;
  `ci-main.yml`, `ci-pr.yml` and all other workflows are removed.
- Removed jobs, none of them relevant for Gradle caching: `docker-image-build`,
  `docker-image-scan`, `helm-tests`, `python-client`, `regtest`, `spark-regtest`,
  `markdown-link-check`, `site`, `test-site-guides`. Also `required-checks`: it fails whenever a
  producer fails, with a message no failure pattern matches, so it would pause the controller on
  every infrastructure failure; it only gates merges.
- Removed steps of `build-checks` that don't use Gradle and download tools at job time or check
  the ASF repository setup: the Renovate config validation and its Node setup, the bundled OpenAPI
  spec check (`npx @redocly/cli`), the Copilot instructions check and the ASF actions allowlist
  check (unpinned, and it would reject the Mammoth action).
- Remaining jobs:
  - `changes`: decides which jobs run; on pushes all of them.
  - Producers: `quick-checks`, `build-checks`, `runtime-service-tests`,
    `runtime-service-int-tests`, `admin-tool-tests`, `integration-tests`.
  - Aggregator: `store-gradle-cache` (incumbent) or Mammoth's aggregator in the same job, on
    pushes to `main` only.
  - No job has a matrix.
- `dc60aa6606` is the earliest start: `build-checks` runs `stageSparkSboms`, which #6092
  introduced. `checkChangelogFragments` (#5967), the Makefile's `config-doc-verify` and
  Every Gradle invocation of the workflow resolves at the seed (`./gradlew --dry-run`, checked
  on 2026-12-06).
- Skipped commits: from #6290 (`5b785c0e80`) until the fix #6320 (`2c3d5ef8b8`),
  `PolarisAdminServiceTest` calls a method signature #6290 removed, so `build-checks` and
  `runtime-service-tests` fail (upstream runs 47104562414, 47130443661, 47144017637). The range
  skips those 6 commits (`skip` in the profile); their changes arrive with #6320. Other upstream
  failures in the range were in removed jobs only (Helm, Markdown links, Docker image).
- PR events (6): #6166 (`8d35e15a5b`, runtime: token realm binding), #6291 (`3f4f041f03`, Quarkus
  BOM update), #6210 (`abb436d505`, DynamoDB persistence), #6316 (`0c7b706641`, NoSQL), #6300
  (`b27ed8b7dc`, build logic: SBOMs), #6330 (`c02a609984`, S3 credential vending). On PRs the
  `changes` job runs only the affected jobs, as upstream.

Variants, as overlay layers on top of that workflow (`overlays/polaris/`):

- **reference**: the workflow as is, with Polaris's own `ci-incr-build-cache-prepare` and
  `-save` actions.
- **mammoth**: Mammoth instead of those actions: distributed workers in the producers, the
  aggregator in `store-gradle-cache`, read-only in PR runs. `github-needs` set as 0.8.3
  recommends. The smoke campaign runs v0.8.4 (5c0dee59a9); the scored campaign's layer
  `polaris/mammoth-0.8.6` pins v0.8.6 (62bcb8f3a5), which stops the Gradle daemons before a
  worker saves (0.8.5 skipped uploads, see [observations.md](observations.md)). Shortened GC as
  in Nessie: `cache-gc-older-than-days: 2`, `dependency-gc-interval-days: 1`.
- **both**: replay telemetry steps, 120-minute timeouts for the producer jobs (upstream sets none;
  its slowest jobs take up to about 36 minutes warm, longer cold), and
  the same `DEVELOCITY_*` setup: without the ASF secret, builds publish to `scans.gradle.com` only
  when the repository variable `GRADLE_TOS_ACCEPTED` is `true`.

The overlay patches are generated by `python3 -m tools.generate_polaris_overlays
<polaris-checkout>` and checked by `tests/test_polaris_overlay.py`.

## Batch A0: repositories (you, now)

You create the two replay repositories; nothing is pushed into them until Batch A.

```shell
for r in polaris-mammoth-reference polaris-mammoth-prototype; do
  gh repo create snazy/$r --public --disable-wiki \
    --description "Mammoth caching replay experiment (synthetic replay of apache/polaris history)"
  gh repo edit snazy/$r --enable-projects=false
done
```

In the GitHub UI, for both repositories:

- Settings > General > Features: **Pull requests** and **Issues** creation: **Collaborators only**,
  as for Nessie.
- Settings > Actions > General: workflow permissions **Read repository contents** (the default
  for new repositories).
- Actions cache: Nessie's variants went over the default 10 GB (12.4 and 16.2 GB). If the
  repository settings offer a cache storage limit, raise it equally for both, and note the value.
- Build scans: Polaris publishes scans to `scans.gradle.com` only with
  `GRADLE_TOS_ACCEPTED=true`, which accepts the [Gradle terms of
  service](https://gradle.com/terms-of-service) for those scans. The report links scans of
  representative events. If you accept them:
  `gh variable set GRADLE_TOS_ACCEPTED --body true --repo snazy/<repo>` for both repositories.

Fine-grained token, replacing Nessie's (the Nessie campaigns are finished; revoke that one):

- Resource owner `snazy`; repository access: only `polaris-mammoth-reference` and
  `polaris-mammoth-prototype`
- Permissions: Contents, Workflows, Pull requests, Actions: read and write
- Expiration: about 3 weeks

```shell
gh secret set REPLAY_TOKEN --repo snazy/mammoth-replay-controller   # paste the token at the prompt
gh variable set REPLAY_PAUSED --body true --repo snazy/mammoth-replay-controller
```

## Controller changes

In `snazy/mammoth-replay-controller`:

1. `replay.yml` takes the profile from a repository variable `REPLAY_PROFILE` (default `nessie`),
   for the plan (`plans/<profile>.json`) and the evidence (`data` branch, `<profile>/`). Nessie's
   evidence stays where it is.
2. Plan build: `overlay.keep_from` (the frozen `.github/` from a fixed commit) and `skip` in ranges.
3. `profiles/polaris.json`: repositories, jobs, cache steps, campaigns (smoke, scored), the
   infrastructure patterns from the carry-over, `min_event_spacing_minutes: 180`.
4. `overlays/polaris/`: `common` (the workflow above) and `mammoth`; the reference needs no layer
   of its own.
5. `plans/polaris.json`, built against local repositories `polaris-mammoth-reference` and
   `polaris-mammoth-prototype` next to the controller. Before Batch A, the staging tags are
   written into them with `--write-staging-refs`, and their `origin` remotes are added.

## Batch A: seed (no CI runs)

After the controller changes are pushed, and after the plan's staging tags were written into the
local replay repositories (`build-plan ... --write-staging-refs`, which reproduces the committed
plan):

```shell
B=/home/snazy/devel/projectnessie/nessie/mammoth-prototype
GH_CRED=(-c credential.helper= -c 'credential.helper=!gh auth git-credential')
cd $B/mammoth-replay-controller
ROOT=$(python3 -c 'import json; print(json.load(open("plans/polaris.json"))["root"])')
for r in polaris-mammoth-reference polaris-mammoth-prototype; do
  git -C $B/$r remote add origin https://github.com/snazy/$r.git
  git -C $B/$r "${GH_CRED[@]}" push origin 'refs/tags/replay-staging/*:refs/tags/replay-staging/*' "$ROOT:refs/heads/main"
done
gh variable set REPLAY_PROFILE --body polaris --repo snazy/mammoth-replay-controller
# Nessie released gates with the same keys (scored/clear-caches); they must not carry over
gh variable delete REPLAY_RELEASED_GATES --repo snazy/mammoth-replay-controller
gh workflow run replay.yml --repo snazy/mammoth-replay-controller -f command=preflight
```

Read-only checks: `gh api repos/snazy/<repo>/actions/permissions/workflow` shows
`default_workflow_permissions: read` for both, and preflight passes.

## Batch B: smoke campaign

```shell
gh variable set REPLAY_PAUSED --body false --repo snazy/mammoth-replay-controller
```

The controller moves `main` to the smoke seed (cold), to `smoke/main-01` with one job rerun, opens
and closes `replay/smoke/pr-02`, and stops at gate `scored/clear-caches`. Review before Batch C,
as for Nessie:

- exactly the remaining jobs ran in both repos, and nothing published
- telemetry and task outcomes collected; scan URLs found; post-step names match `cache_steps`
- Mammoth's aggregator published on `main`, the PR run stayed read-only
- Store Cache logs archived from the start (carry-over: per-partition sizes and GC sweeps are only
  there)

## Batch C: scored campaign

```shell
gh variable set REPLAY_RELEASED_GATES --body scored/clear-caches --repo snazy/mammoth-replay-controller
```

The controller deletes all caches and artifacts in both replay repos, then replays the scored
campaign from a cold seed.

## Restarting a variant, stop and rollback

As for Nessie: never force-push `main` to a different root commit; to restart a variant, pause,
force-push `main` back to the plan's root commit and unpause. Move `main` back to the root, not
to an earlier replay commit: moving it to a commit with workflows starts a push run, which the
controller counts as another run of that event (seen when the scored campaign restarted from
`smoke/main-01`: two extra smoke runs, and the gate waited for their collection). This works for
the scored campaign because the controller takes its position from the furthest applied event,
here the closed `smoke/pr-02`; if that were a `main` event, it would be pushed again. Pause with
`REPLAY_PAUSED=true`, stop the schedule with `gh workflow disable replay.yml`; running CI is never
cancelled, nothing is deleted by a rollback. Revoke the token when the experiment ends.
