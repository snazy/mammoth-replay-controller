import json
import re
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from replay import classify, collect, controller
from replay.decide import Decision, Env, estimate_end
from replay.decide import event_not_before as controller_not_before
from replay.decide import rerun_wait as controller_rerun_wait
from replay.decide import spacing_minutes as controller_spacing

from tests.fake_github import FakeGitHub

VARIANTS = {"reference": "me/ref", "mammoth": "me/mam"}
T0 = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)
SPACING = 300
ROOT = "r" * 40


def sha(variant, name):
    return f"{variant[0]}{name}".ljust(40, "0")


def make_plan():
    def ev(campaign, eid, typ, name=None, **kw):
        e = {"campaign": campaign, "id": eid, "type": typ, **kw}
        if name:
            e["upstream"] = f"u{name}".ljust(40, "0")
            e["sha"] = {v: sha(v, name) for v in VARIANTS}
        if typ == "pr":
            e["branch"] = f"replay/{campaign}/{eid}"
            e["title"] = f"Title {eid}"
        return e

    events = [
        ev("smoke", "seed", "seed", "s0"),
        ev("smoke", "main-01", "main", "s1", rerun_job="build"),
        ev("smoke", "pr-02", "pr", "s2", push_after=False),
        {"campaign": "scored", "id": "clear-caches", "type": "gate", "action": "delete-caches-and-artifacts"},
        ev("scored", "seed", "seed", "c0"),
        ev("scored", "pr-01", "pr", "c1", push_after=True),
        ev("scored", "main-01", "main", "c1"),
        ev("scored", "main-02", "main", "c2"),
    ]
    return {
        "schema": 1,
        "profile": "test",
        "root": ROOT,
        "variants": {v: {"repo": r, "overlay_tree": "t"} for v, r in VARIANTS.items()},
        "settings": {"max_reruns": 2, "min_event_spacing_minutes": SPACING, "run_visibility_timeout_minutes": 30,
                     "run_max_duration_minutes": 360, "on_unknown_failure": "pause",
                     "failure_patterns": {"flaky_tests": [r"FlakyTest"]}},
        "workflow": {"file": "ci.yml", "name": "CI", "jobs": {"build": {"name": "CI Build", "needs": []}, "store-cache": {"name": "CI Store Cache", "needs": ["build"]}}},
        "jobs": {"producers": ["build"], "aggregator": "store-cache"},
        "events": events,
        "dropped": [],
        "staging_refs": {v: {"refs/tags/replay-staging/main": sha(v, "c2"), "refs/tags/replay-staging/smoke-pr-02": sha(v, "s2")} for v in VARIANTS},
    }


class Harness(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data = Path(self._tmp.name) / "data"
        self.now = T0
        self.plan = make_plan()
        self.gh = FakeGitHub(lambda: self.now)
        for v, repo in VARIANTS.items():
            for ref, s in self.plan["staging_refs"][v].items():
                self.gh.repo(repo).refs[ref] = s
            self.gh.repo(repo).refs["refs/heads/main"] = ROOT  # pushed at launch, triggers no CI
        self.released = set()
        self.paused = False

    def tearDown(self):
        self._tmp.cleanup()

    def tick(self):
        env = Env(now=self.now, paused=self.paused, released_gates=frozenset(self.released))
        return controller.tick(self.plan, self.gh, self.data, env)

    def active_runs(self):
        return [(repo, r) for repo in VARIANTS.values() for r in self.gh.repo(repo).runs if r["status"] != "completed"]

    def finish_all(self, conclusion="success", **kw):
        for repo, r in self.active_runs():
            self.gh.finish_run(repo, r["id"], conclusion, **kw)

    def advance(self, minutes):
        self.now += timedelta(minutes=minutes)

    def mutations(self, method):
        return [c for c in self.gh.calls if c[0] == method]

    def main(self, variant):
        return self.gh.repo(VARIANTS[variant]).refs.get("refs/heads/main")


class TestHappyPath(Harness):
    def test_full_replay(self):
        trace = []
        for _ in range(400):
            d, notes = self.tick()
            trace.append((self.now, d.current, list(notes)))
            if d.finished:
                break
            if d.current == "scored/clear-caches" and not self.released:
                self.released.add("scored/clear-caches")
            self.advance(15)
            if self.active_runs():
                self.advance(45)
                self.finish_all()
        self.assertTrue(d.finished, trace[-3:])
        for v in VARIANTS:
            self.assertEqual(self.main(v), sha(v, "c2"))
            prs = self.gh.repo(VARIANTS[v]).prs
            self.assertEqual([(p["head_ref"], p["state"]) for p in prs], [("replay/smoke/pr-02", "closed"), ("replay/scored/pr-01", "closed")])
            self.assertIn("<!-- replay-event: scored/pr-01 -->", prs[1]["body"])
        # one rerun of the smoke job, no failed-job reruns
        self.assertEqual(len(self.mutations("rerun_job")), 2)
        self.assertEqual(self.mutations("rerun_failed_jobs"), [])
        # every completed attempt was collected
        files = sorted((self.data / "runs").glob("*/*.json"))
        attempts = sum(r["run_attempt"] for repo in VARIANTS.values() for r in self.gh.repo(repo).runs)
        self.assertEqual(len(files), attempts)
        rec = json.loads(files[0].read_text())
        self.assertEqual(rec["telemetry"]["build"]["invocations"][0]["outcomes"], {"from-cache": 1})
        # the gate deleted smoke caches/artifacts only after collection, before the scored seed
        deletes = [i for i, c in enumerate(self.gh.calls) if c[0] in ("delete_cache", "delete_artifact")]
        scored_seed = [i for i, c in enumerate(self.gh.calls) if c[0] == "update_ref" and c[3] in (sha("reference", "c0"), sha("mammoth", "c0"))]
        self.assertTrue(deletes and scored_seed and max(deletes) < min(scored_seed))

    def test_spacing_and_barrier(self):
        started = self.now
        self.tick()  # creates main for the seed in both variants
        self.assertEqual({v: self.main(v) for v in VARIANTS}, {v: sha(v, "s0") for v in VARIANTS})
        # one variant finishes, the other is still running: no next event
        ref_run = self.gh.repo("me/ref").runs[0]
        self.advance(30)
        self.gh.finish_run("me/ref", ref_run["id"])
        self.tick()
        self.assertEqual(self.main("reference"), sha("reference", "s0"))
        self.advance(30)
        self.finish_all()
        d, _ = self.tick()
        self.assertEqual(d.current, "smoke/main-01")
        # the spacing counts from the start of the previous event
        self.assertEqual(d.not_before, started + timedelta(minutes=SPACING))
        self.assertEqual(self.main("mammoth"), sha("mammoth", "s0"))
        self.advance(SPACING - 60 - 1)
        self.tick()
        self.assertEqual(self.main("mammoth"), sha("mammoth", "s0"))
        self.advance(2)
        self.tick()
        self.assertEqual({v: self.main(v) for v in VARIANTS}, {v: sha(v, "s1") for v in VARIANTS})
        status = json.loads((self.data / "status.json").read_text())
        self.assertEqual(status["current"], "smoke/main-01")

    def test_spacing_ignores_moves_to_replaced_commits(self):
        # a restart with a rebuilt plan: the event was applied before, with other commits
        earlier = self.now - timedelta(hours=10)
        for v in VARIANTS:
            controller.log_action(self.data, earlier, {"variant": v, "event": "smoke/seed", "type": "update_ref", "sha": "f" * 40}, "done")
        started = self.now
        self.tick()
        self.advance(30)
        self.finish_all()
        d, _ = self.tick()
        self.assertEqual(d.not_before, started + timedelta(minutes=SPACING))

    def test_campaign_spacing_override(self):
        self.plan["campaign_settings"] = {"smoke": {"min_event_spacing_minutes": 15}}
        self.tick()
        self.advance(30)
        self.finish_all()
        d, _ = self.tick()
        # smoke events use the campaign's spacing, not the default
        self.assertEqual(d.not_before, self.now + timedelta(minutes=15))
        self.advance(16)
        self.tick()
        self.assertEqual({v: self.main(v) for v in VARIANTS}, {v: sha(v, "s1") for v in VARIANTS})
        # a scored event falls back to the default
        self.assertEqual(controller_spacing(self.plan, {"campaign": "scored"}), SPACING)

    def test_spacing_after_a_long_previous_event(self):
        # the previous event took longer than the spacing (e.g. paused overnight): only the gap applies
        started = self.now
        self.tick()
        self.advance(SPACING + 120)
        self.finish_all()
        d, _ = self.tick()
        self.assertEqual(d.not_before, self.now + timedelta(minutes=15))
        self.assertGreater(d.not_before, started + timedelta(minutes=SPACING))
        self.advance(16)
        self.tick()
        self.assertEqual({v: self.main(v) for v in VARIANTS}, {v: sha(v, "s1") for v in VARIANTS})

    def test_event_not_before(self):
        plan = {"settings": {"min_event_spacing_minutes": 240}}
        e = {"campaign": "scored"}
        t = datetime(2026, 11, 28, 1, 7, tzinfo=timezone.utc)
        h = lambda n: timedelta(hours=n)  # noqa: E731
        # scored/main-02: started 01:07, finished 08:40 after a manual rerun
        self.assertEqual(controller_not_before(plan, e, t, t + h(7.5)), t + h(7.5) + timedelta(minutes=15))
        # a normal event: 4 h from its start
        self.assertEqual(controller_not_before(plan, e, t, t + h(1)), t + h(4))
        # no recorded start: from the finish, as before
        self.assertEqual(controller_not_before(plan, e, None, t + h(1)), t + h(5))


    def test_estimate_end(self):
        plan = {"settings": {"min_event_spacing_minutes": 240}, "events": [
            {"campaign": "scored", "id": "clear-caches", "type": "gate"},
            {"campaign": "scored", "id": "main-01", "type": "main"},
            {"campaign": "scored", "id": "pr-02", "type": "pr"},
            {"campaign": "scored", "id": "main-02", "type": "main"},
        ]}
        t = datetime(2026, 11, 29, 21, 52, tzinfo=timezone.utc)
        h = lambda n: timedelta(hours=n)  # noqa: E731
        # waiting for main-01: two more spacings, then the last event's CI
        d = Decision(current="scored/main-01", not_before=t)
        self.assertEqual(estimate_end(plan, d, t - h(1)), (t + h(8.5), None))
        # main-01 running since t: same; a past not_before counts from now
        self.assertEqual(estimate_end(plan, Decision(current="scored/main-01", started_at=t), t + h(1)), (t + h(8.5), None))
        self.assertEqual(estimate_end(plan, Decision(current="scored/main-01", not_before=t), t + h(1)), (t + h(9.5), None))
        # a long expected CI stretches the cadence
        plan["settings"]["expected_event_minutes"] = 300
        self.assertEqual(estimate_end(plan, Decision(current="scored/pr-02", started_at=t), t)[0], t + h(5.25 + 5))
        # an unreleased gate ahead, the current gate, finished
        plan["events"].append({"campaign": "next", "id": "gate", "type": "gate"})
        self.assertEqual(estimate_end(plan, Decision(current="scored/main-02", started_at=t), t), (None, "next/gate"))
        self.assertEqual(estimate_end(plan, Decision(current="scored/clear-caches"), t), (None, "scored/clear-caches"))
        self.assertEqual(estimate_end(plan, Decision(finished=True), t), (None, None))

    def test_status_shows_estimated_end(self):
        # the smoke campaign: the gate before the scored campaign bounds the estimate
        self.tick()
        status = json.loads((self.data / "status.json").read_text())
        self.assertEqual((status["eta"], status["eta_after_gate"]), (None, "scored/clear-caches"))
        self.assertIn("Estimated end: after gate `scored/clear-caches` is released.", (self.data / "status.md").read_text())
        # without the gates: the last event's CI after one smoke-spacing per later event
        self.plan["events"] = [e for e in self.plan["events"] if e["type"] != "gate"]
        self.tick()
        status = json.loads((self.data / "status.json").read_text())
        self.assertEqual(status["eta"], controller.iso(self.now + timedelta(minutes=6 * SPACING + 30)))
        self.assertIn(f"Estimated end: {status['eta']} (without further reruns or pauses).", (self.data / "status.md").read_text())

class TestFailures(Harness):
    def start_seed(self):
        self.tick()
        self.advance(20)

    def test_maven_429_is_rerun_up_to_limit(self):
        self.start_seed()
        log = "2026-01-01T00:00:00Z Could not GET 'https://repo.maven.apache.org/x.pom'. Received status code 429 from server: Too Many Requests\n> Task :x:compileJava FAILED\n"
        for attempt in (1, 2, 3):
            self.gh.finish_run("me/ref", self.gh.repo("me/ref").runs[0]["id"], "failure", failed_job_log=log)
            if attempt == 1:
                self.gh.finish_run("me/mam", self.gh.repo("me/mam").runs[0]["id"])
            d, _ = self.tick()
            self.advance(20)
        self.assertEqual(len(self.mutations("rerun_failed_jobs")), 2)
        self.assertTrue(any("rerun limit reached" in x for x in d.exceptions), d.exceptions)
        rec = json.loads(sorted((self.data / "runs" / "reference").glob("*-a1.json"))[0].read_text())
        self.assertEqual(rec["failures"][0]["class"], "maven-central-429")
        self.assertEqual(rec["jobs"][0]["log"]["http_429_maven_central"], 1)

    def test_campaign_rerun_limit_and_backoff(self):
        # the test plan's events are all in the smoke campaign; give it the scored campaign's settings
        self.plan["campaign_settings"] = {"smoke": {"max_reruns": 5, "rerun_backoff_minutes": 15}}
        self.start_seed()
        log = "2026-01-01T00:00:00Z Could not GET 'https://repo.maven.apache.org/x.pom'. Received status code 429 from server: Too Many Requests\n"
        self.gh.finish_run("me/mam", self.gh.repo("me/mam").runs[0]["id"])
        for rerun, wait in ((1, 0), (2, 15), (3, 30), (4, 60), (5, 120)):
            self.gh.finish_run("me/ref", self.gh.repo("me/ref").runs[0]["id"], "failure", failed_job_log=log)
            if wait:
                self.tick()
                self.advance(wait - 1)
                self.tick()
                self.assertEqual(len(self.mutations("rerun_failed_jobs")), rerun - 1, f"rerun {rerun} too early")
                self.advance(2)
            d, _ = self.tick()
            self.assertEqual(len(self.mutations("rerun_failed_jobs")), rerun, f"rerun {rerun} missing")
            self.advance(20)
        self.gh.finish_run("me/ref", self.gh.repo("me/ref").runs[0]["id"], "failure", failed_job_log=log)
        d, _ = self.tick()
        self.assertEqual(len(self.mutations("rerun_failed_jobs")), 5)
        self.assertTrue(any("rerun limit reached" in x for x in d.exceptions), d.exceptions)

    def test_rerun_wait(self):
        plan = {"settings": {"max_reruns": 2}, "campaign_settings": {"scored": {"max_reruns": 5, "rerun_backoff_minutes": 15}}}
        scored, smoke = {"campaign": "scored"}, {"campaign": "smoke"}
        self.assertEqual([controller_rerun_wait(plan, scored, n) for n in range(1, 6)], [timedelta(minutes=m) for m in (0, 15, 30, 60, 120)])
        self.assertEqual([controller_rerun_wait(plan, smoke, n) for n in (1, 2)], [timedelta(0)] * 2)

    def test_planned_job_rerun_after_429_rerun(self):
        # smoke/main-01 plans a rerun of "build"; a 429 rerun first must not skip it
        self.start_seed()
        self.finish_all()
        self.advance(SPACING + 1)
        self.tick()
        self.assertEqual({v: self.main(v) for v in VARIANTS}, {v: sha(v, "s1") for v in VARIANTS})
        self.advance(20)
        log = "2026-01-01T00:00:00Z Could not GET 'https://repo.maven.apache.org/x.pom'. Received status code 429 from server: Too Many Requests\n"
        self.gh.finish_run("me/mam", self.gh.repo("me/mam").runs[0]["id"], "failure", failed_job_log=log)
        self.gh.finish_run("me/ref", self.gh.repo("me/ref").runs[0]["id"])
        self.tick()  # mammoth: rerun failed jobs (attempt 2); reference: planned rerun of "build"
        self.assertEqual([c[1] for c in self.mutations("rerun_failed_jobs")], ["me/mam"])
        self.assertEqual([c[1] for c in self.mutations("rerun_job")], ["me/ref"])
        self.advance(20)
        self.finish_all()
        self.tick()  # mammoth attempt 2 succeeded: the planned rerun still happens; reference is done
        self.assertEqual(sorted(c[1] for c in self.mutations("rerun_job")), ["me/mam", "me/ref"])
        self.advance(20)
        self.finish_all()
        d, _ = self.tick()
        self.assertEqual(len(self.mutations("rerun_job")), 2)  # no second planned rerun
        self.assertEqual(d.current, "smoke/pr-02")

    def test_unknown_failure_pauses_until_manual_rerun(self):
        self.start_seed()
        self.gh.finish_run("me/ref", self.gh.repo("me/ref").runs[0]["id"], "failure", failed_job_log="Z AssertionError\n> Task :x:test FAILED\n")
        self.gh.finish_run("me/mam", self.gh.repo("me/mam").runs[0]["id"])
        d, notes = self.tick()
        self.assertEqual(self.mutations("rerun_failed_jobs"), [])
        self.assertTrue(any("unclassified failures" in x for x in d.exceptions))
        self.assertIn("exceptions present; no mutations", notes)
        # the user reruns manually; the controller continues
        self.gh.rerun_failed_jobs("me/ref", self.gh.repo("me/ref").runs[0]["id"])
        d, _ = self.tick()
        self.assertEqual(d.exceptions, [])
        self.gh.finish_run("me/ref", self.gh.repo("me/ref").runs[0]["id"])
        d, _ = self.tick()
        self.assertEqual(d.current, "smoke/main-01")

    def test_flaky_test_is_rerun(self):
        self.start_seed()
        self.gh.finish_run("me/ref", self.gh.repo("me/ref").runs[0]["id"], "failure", failed_job_log="Z FlakyTest > testIt() FAILED\n")
        self.tick()
        self.assertEqual(len(self.mutations("rerun_failed_jobs")), 1)

    def test_startup_failure_is_an_exception(self):
        self.start_seed()
        self.gh.finish_run("me/ref", self.gh.repo("me/ref").runs[0]["id"], "startup_failure")
        d, _ = self.tick()
        self.assertTrue(any("concluded startup_failure" in x for x in d.exceptions))

    def test_no_run_appears(self):
        self.start_seed()
        self.gh.repo("me/mam").runs.clear()
        self.advance(5)
        d, _ = self.tick()
        self.assertEqual(d.exceptions, [])
        self.advance(30)
        d, _ = self.tick()
        self.assertTrue(any("no CI run for smoke/seed" in x for x in d.exceptions))

    def test_duplicate_runs(self):
        self.start_seed()
        self.gh.start_run("me/ref", "push", sha("reference", "s0"), "main")
        d, _ = self.tick()
        self.assertTrue(any("2 runs for smoke/seed" in x for x in d.exceptions))

    def test_unexpected_main(self):
        self.start_seed()
        self.gh.repo("me/mam").refs["refs/heads/main"] = "f" * 40
        d, _ = self.tick()
        self.assertTrue(any("not a plan commit" in x for x in d.exceptions))

    def test_missing_staging(self):
        del self.gh.repo("me/ref").refs["refs/tags/replay-staging/main"]
        d, _ = self.tick()
        self.assertTrue(any("staging refs" in x for x in d.exceptions))
        self.assertEqual(self.mutations("create_ref"), [])

    def test_paused_collects_but_does_not_mutate(self):
        self.start_seed()
        self.finish_all()
        self.paused = True
        self.advance(SPACING + 1)
        before = len(self.mutations("update_ref"))
        _, notes = self.tick()
        self.assertEqual(len(self.mutations("update_ref")), before)
        self.assertEqual(len(list((self.data / "runs").glob("*/*.json"))), 2)
        self.assertTrue(any(n.startswith("paused") for n in notes))


class TestReconciliation(Harness):
    def advance_to_pr(self):
        # seed -> main-01 (with job rerun) -> pr-02
        for _ in range(40):
            d, _ = self.tick()
            if self.mutations("create_pr"):
                return d
            self.advance(SPACING + 1)
            self.finish_all()
        self.fail("did not reach the PR event")

    def test_lost_create_pr_response(self):
        self.gh.lose_next.add("create_pr")
        self.advance_to_pr()
        prs = {v: self.gh.repo(r).prs for v, r in VARIANTS.items()}
        lost_first = [v for v in VARIANTS if prs[v]]
        self.assertEqual(len(lost_first), 1, prs)  # the first variant's PR exists, response lost; tick stopped
        d, _ = self.tick()
        for r in VARIANTS.values():
            self.assertEqual(len(self.gh.repo(r).prs), 1)
        self.assertEqual(len(self.mutations("create_pr")), 2)

    def test_lost_seed_push_response(self):
        self.gh.lose_next.add("update_ref")
        self.tick()  # seed push response (root -> seed) lost in the first variant
        self.assertEqual(sum(1 for v in VARIANTS if self.main(v) != ROOT), 1)
        self.tick()
        self.assertEqual({v: self.main(v) for v in VARIANTS}, {v: sha(v, "s0") for v in VARIANTS})
        self.assertEqual(len(self.mutations("update_ref")), 2)

    def test_failed_write_is_not_retried_in_same_tick(self):
        self.gh.fail_next.add("update_ref")
        _, notes = self.tick()
        self.assertEqual(len(self.mutations("update_ref")), 1)
        self.assertTrue(any("failed" in n for n in notes))
        self.tick()
        self.assertEqual({v: self.main(v) for v in VARIANTS}, {v: sha(v, "s0") for v in VARIANTS})

    def test_absent_main_is_created(self):
        for r in VARIANTS.values():
            del self.gh.repo(r).refs["refs/heads/main"]
        self.tick()
        self.assertEqual({v: self.main(v) for v in VARIANTS}, {v: sha(v, "s0") for v in VARIANTS})
        self.assertEqual(len(self.mutations("create_ref")), 2)

    def test_update_ref_precondition(self):
        self.tick()
        self.advance(20)
        self.finish_all()
        self.advance(SPACING + 1)
        real_get_ref = self.gh.get_ref

        def moved(repo, ref):
            return "e" * 40 if repo == "me/ref" else real_get_ref(repo, ref)

        self.gh.get_ref = moved
        _, notes = self.tick()
        self.assertTrue(any("moved" in n for n in notes), notes)
        self.gh.get_ref = real_get_ref

    def test_gate_waits_for_release(self):
        for _ in range(60):
            d, _ = self.tick()
            if d.current == "scored/clear-caches":
                break
            self.advance(SPACING + 1)
            self.finish_all()
        self.assertTrue(any("waiting for release" in w for w in d.waiting))
        self.assertEqual(self.mutations("delete_cache"), [])
        self.released.add("scored/clear-caches")
        self.tick()
        self.assertTrue(self.mutations("delete_cache"))
        for r in VARIANTS.values():
            self.assertEqual(self.gh.repo(r).caches, [])
            self.assertEqual(self.gh.repo(r).artifacts, [])
        # the first event after the gate doesn't wait for the spacing
        self.plan["settings"]["min_event_spacing_minutes"] = 100_000
        self.advance(1)
        d, _ = self.tick()
        self.assertEqual(d.current, "scored/seed")
        self.assertEqual({v: self.main(v) for v in VARIANTS}, {v: sha(v, "c0") for v in VARIANTS})

    def test_gate_ignores_lagging_cache_usage(self):
        # GitHub's cache usage endpoint still reports deleted caches for a few minutes
        real_usage = self.gh.cache_usage
        self.gh.cache_usage = lambda repo: {**real_usage(repo), "active_caches_count": 7}
        for _ in range(60):
            d, _ = self.tick()
            if d.current == "scored/clear-caches":
                break
            self.advance(SPACING + 1)
            self.finish_all()
        self.released.add("scored/clear-caches")
        self.tick()  # deletes
        self.advance(1)
        d, _ = self.tick()
        self.assertEqual(d.current, "scored/seed")
        self.assertEqual({v: self.main(v) for v in VARIANTS}, {v: sha(v, "c0") for v in VARIANTS})


class TestClassify(unittest.TestCase):
    def test_extract(self):
        log = (
            "2026-11-26T10:00:00.1234567Z Publishing Build Scan...\n"
            "2026-11-26T10:00:01.0000000Z https://scans.gradle.com/s/abc123def\n"
            "2026-11-27T12:30:20.0000000Z Gradle 9.7.1 SUCCESS (config-cache miss) tasks=':x:generateDocs' project='nessie' scan=https://gradle.com/s/yshtdce64epgy\n"
            "2026-11-26T10:00:02.0000000Z Received status code 429 from server: Too Many Requests (repo1.maven.org)\n"
            "2026-11-26T10:00:03.0000000Z > Task :nessie-x:test FAILED\n"
        )
        x = classify.extract(log)
        self.assertEqual(x["scan_urls"], ["https://gradle.com/s/yshtdce64epgy", "https://scans.gradle.com/s/abc123def"])
        self.assertEqual((x["http_429"], x["http_429_maven_central"]), (1, 1))
        self.assertEqual(x["failure_excerpt"], ["> Task :nessie-x:test FAILED"])

    def test_classes(self):
        self.assertEqual(classify.classify("cancelled", {"failure_excerpt": []}, {}), "cancelled")
        self.assertEqual(classify.classify("failure", {"failure_excerpt": ["No space left on device"]}, {}), "infrastructure")
        flaky = {"flaky_tests": [r"TestFoo"]}
        self.assertEqual(classify.classify("failure", {"failure_excerpt": ["TestFoo > bar() FAILED"]}, flaky), "flaky-test")
        self.assertEqual(classify.classify("failure", {"failure_excerpt": ["TestFoo > bar() FAILED", "TestBaz > x() FAILED"]}, flaky), "unknown")
        self.assertEqual(classify.classify("failure", {"failure_excerpt": ["> Task :a FAILED"]}, {}), "unknown")

    def test_infrastructure_pattern_outside_failure_lines(self):
        # Gradle's settings plugin resolution failure (seen in the smoke seed run); the details aren't on a failure line
        log = (
            "2026-11-26T21:25:01.0000000Z * What went wrong:\n"
            "2026-11-26T21:25:01.0000000Z Plugin [id: 'com.gradle.develocity', version: '4.6.0'] was not found in any of the following sources:\n"
            "2026-11-26T21:25:01.0000000Z - Plugin Repositories (could not resolve plugin artifact 'com.gradle.develocity:com.gradle.develocity.gradle.plugin:4.6.0')\n"
            "2026-11-26T21:25:02.0000000Z ##[error]Process completed with exit code 1.\n"
        )
        profile = json.loads((Path(__file__).resolve().parent.parent / "profiles/nessie.json").read_text())
        patterns = profile["controller"]["failure_patterns"]
        x = classify.extract(log, patterns)
        self.assertEqual(len(x["infrastructure_lines"]), 1)
        self.assertEqual(classify.classify("failure", x, patterns), "infrastructure")
        self.assertEqual(classify.classify("failure", classify.extract(log), {}), "unknown")

    def test_container_fetch_failure_is_infrastructure(self):
        # Testcontainers couldn't fetch an image in time (reference smoke/main-01, intTest Quarkus Server)
        log = (
            "2026-11-27T12:40:00.0000000Z V2 > ITRestApiPersistCassandra [V2] > smoke() [V2] FAILED\n"
            "2026-11-27T12:40:00.0000000Z     java.lang.RuntimeException at QuarkusIntegrationTestExtension.java:435\n"
            "2026-11-27T12:40:00.0000000Z                 Caused by: org.testcontainers.containers.ContainerFetchException at GenericContainer.java:1308\n"
            "2026-11-27T12:40:00.0000000Z                     Caused by: org.testcontainers.shaded.org.awaitility.core.ConditionTimeoutException at ConditionAwaiter.java:167\n"
            "2026-11-27T12:40:02.0000000Z > Task :nessie-quarkus:intTest FAILED\n"
        )
        profile = json.loads((Path(__file__).resolve().parent.parent / "profiles/nessie.json").read_text())
        patterns = profile["controller"]["failure_patterns"]
        self.assertEqual(classify.classify("failure", classify.extract(log, patterns), patterns), "infrastructure")

    def test_site_github_api_rate_limit_is_infrastructure(self):
        # the site build lists Iceberg releases via the unauthenticated GitHub API (reference scored run 46091488490)
        log = (
            '2026-11-28T03:10:00.0000000Z jq: error (at <stdin>:1): Cannot index string with string "tag_name"\n'
            "2026-11-28T03:10:30.0000000Z KeyError: '1.11.0'\n"
            "2026-11-28T03:10:30.0000000Z make: *** [Makefile:12: build] Error 1\n"
        )
        profile = json.loads((Path(__file__).resolve().parent.parent / "profiles/nessie.json").read_text())
        patterns = profile["controller"]["failure_patterns"]
        self.assertEqual(classify.classify("failure", classify.extract(log, patterns), patterns), "infrastructure")

    def test_missing_published_dependency_is_a_dependency_download(self):
        # prototype run 46727537984, Docker and Helm checks: Maven Central answered 404 for a pom
        # it serves (snappy-java 1.1.10.11), while other jobs of the run got HTTP 429
        log = (
            "2026-12-01T19:41:01.5124496Z Could not determine the dependencies of task ':nessie-versioned-storage-common:compileJava'.\n"
            "2026-12-01T19:41:01.5125344Z > Could not resolve all dependencies for configuration ':nessie-versioned-storage-common:compileClasspath'.\n"
            "2026-12-01T19:41:01.5126201Z    > Could not find org.xerial.snappy:snappy-java:1.1.10.11.\n"
            "2026-12-01T19:41:01.5126711Z      Searched in the following locations:\n"
            "2026-12-01T19:41:01.5127379Z        - https://repo.maven.apache.org/maven2/org/xerial/snappy/snappy-java/1.1.10.11/snappy-java-1.1.10.11.pom\n"
            "2026-12-01T19:41:02.4681623Z ##[error]Process completed with exit code 1.\n"
        )
        profile = json.loads((Path(__file__).resolve().parent.parent / "profiles/nessie.json").read_text())
        patterns = profile["controller"]["failure_patterns"]
        extracted = classify.extract(log, patterns)
        self.assertEqual(classify.classify("failure", extracted, patterns), "infrastructure")
        dependency = profile["controller"]["dependency_failure_patterns"]
        self.assertTrue(any(re.search(p, line) for p in dependency for line in extracted["infrastructure_lines"]))
        # a Gradle method or property that doesn't exist is not a download failure
        self.assertNotEqual(classify.classify("failure", classify.extract("Could not find method foo() for arguments [x].\n", patterns), patterns), "infrastructure")

    def test_failed_maven_wrapper_download_is_a_dependency_download(self):
        # prototype run 46771541363, code checks: the Maven wrapper's download of the Maven
        # distribution failed, while TestPublishedPoms got ArtifactNotFoundException from Maven Central
        log = (
            "2026-12-01T23:42:13.9678781Z TestPublishedPoms > checkMainPom(String) > [1] \"nessie-client\" FAILED\n"
            "2026-12-01T23:42:13.9678782Z         Caused by: org.eclipse.aether.transfer.ArtifactNotFoundException at TestPublishedPoms.java:132\n"
            "2026-12-01T23:42:14.6654557Z > Task :buildToolIntegrationMaven FAILED\n"
            "2026-12-01T23:42:14.7000000Z wget: Failed to fetch https://repo.maven.apache.org/maven2/org/apache/maven/apache-maven/3.10.0/apache-maven-3.10.0-bin.zip\n"
            "2026-12-01T23:42:15.7000000Z ##[error]Process completed with exit code 1.\n"
        )
        profile = json.loads((Path(__file__).resolve().parent.parent / "profiles/nessie.json").read_text())
        patterns = profile["controller"]["failure_patterns"]
        extracted = classify.extract(log, patterns)
        self.assertEqual(classify.classify("failure", extracted, patterns), "infrastructure")
        dependency = profile["controller"]["dependency_failure_patterns"]
        self.assertTrue(any(re.search(p, line) for p in dependency for line in extracted["infrastructure_lines"]))
        # without the failed download, a missing dependency in a published pom stays unknown
        without_wget = "".join(line for line in log.splitlines(keepends=True) if "wget" not in line)
        self.assertEqual(classify.classify("failure", classify.extract(without_wget, patterns), patterns), "unknown")

    def test_published_pom_http_errors_are_a_dependency_download(self):
        # prototype run 47588759044 attempt 1, code checks: every TestPublishedPoms resolution got an
        # HTTP error from Maven Central after minutes, until the job's timeout cancelled it
        log = (
            "2026-12-06T01:34:31.1810410Z TestPublishedPoms > checkMainPom(String) > [22] \"nessie-versioned-storage-inmemory\" FAILED\n"
            "2026-12-06T01:34:31.1811805Z     org.eclipse.aether.resolution.DependencyResolutionException at TestPublishedPoms.java:132\n"
            "2026-12-06T01:34:31.1814792Z                         Caused by: org.eclipse.aether.transfer.ArtifactTransferException at TestPublishedPoms.java:132\n"
            "2026-12-06T01:34:31.1815323Z                             Caused by: org.apache.http.client.HttpResponseException at TestPublishedPoms.java:132\n"
            "2026-12-06T01:38:12.1731728Z ##[error]The operation was canceled.\n"
        )
        profile = json.loads((Path(__file__).resolve().parent.parent / "profiles/nessie.json").read_text())
        patterns = profile["controller"]["failure_patterns"]
        extracted = classify.extract(log, patterns)
        self.assertEqual(classify.classify("cancelled", extracted, patterns), "infrastructure")
        dependency = profile["controller"]["dependency_failure_patterns"]
        self.assertTrue(any(re.search(p, line) for p in dependency for line in extracted["infrastructure_lines"]))

    def test_site_asset_timeouts_and_flaky_tests_are_recognised(self):
        profile = json.loads((Path(__file__).resolve().parent.parent / "profiles/nessie.json").read_text())
        patterns = profile["controller"]["failure_patterns"]
        def classified(lines):
            log = "".join(f"2026-12-02T20:26:40.4763767Z {line}\n" for line in lines)
            return classify.classify("failure", classify.extract(log, patterns), patterns)
        # prototype run 46922653398 attempt 2, Website: mkdocs strict mode aborts on asset timeouts
        self.assertEqual(classified([
            "WARNING -  Couldn't retrieve https://unpkg.com/mermaid@11/dist/mermaid.min.js: "
            "HTTPSConnectionPool(host='unpkg.com', port=443): Read timed out. (read timeout=5)",
            "Aborted with 2 warnings in strict mode!",
            "##[error]Process completed with exit code 2."]), "infrastructure")
        # prototype run 46877973681 attempt 1: a leftover H2 'refs' table from another test
        self.assertEqual(classified([
            "TestH2Persist > CommitLogicTests > noCommonAncestor() FAILED",
            "    java.lang.IllegalStateException at JdbcBackend.java:277",
            "##[error]Process completed with exit code 1."]), "infrastructure")
        # reference run 46922652300 attempt 1
        self.assertEqual(classified([
            "TestCleanup > mustRestartWithBiggerFilterThrown() FAILED",
            "    org.assertj.core.error.AssertJMultipleFailuresError at ArrayList.java:1596",
            "> Task :nessie-versioned-storage-cleanup:test FAILED",
            "##[error]Process completed with exit code 1."]), "flaky-test")
        # another failed test next to it is not flaky
        self.assertEqual(classified([
            "TestCleanup > mustRestartWithBiggerFilterThrown() FAILED",
            "TestCleanup > againstEmptyRepositoryWithGarbage() FAILED",
            "##[error]Process completed with exit code 1."]), "unknown")

    def test_tool_download_verification_is_infrastructure(self):
        # Docker and Helm checks: chart-testing's cosign key or signature (reference run
        # 46635815290, attempts 1 and 2) and the helm-unittest checksum (prototype run
        # 46528933144, attempt 1) came back malformed
        profile = json.loads((Path(__file__).resolve().parent.parent / "profiles/nessie.json").read_text())
        patterns = profile["controller"]["failure_patterns"]
        for line in ("Error: error during PEM decoding",
                     "Error: searching log query: [POST /api/v1/log/entries/retrieve][400] searchLogQueryBadRequest "
                     '{"code":400,"message":"verifying signature: ecdsa: Invalid IEEE_P1363 encoded bytes"}',
                     "sha256sum: 'standard input': no properly formatted checksum lines found"):
            log = f"2026-12-01T11:28:21.7779827Z {line}\n2026-12-01T11:28:21.7814633Z ##[error]Process completed with exit code 1.\n"
            self.assertEqual(classify.classify("failure", classify.extract(log, patterns), patterns), "infrastructure", line)

    def test_gradle_repository_timeout_is_infrastructure(self):
        # the plugin portal timed out in most jobs of reference run 46228871850, attempt 1
        log = (
            "2026-11-29T05:27:07.0000000Z > Could not download develocity-gradle-plugin-4.6.0.jar (com.gradle:develocity-gradle-plugin:4.6.0)\n"
            "2026-11-29T05:27:07.0000000Z    > Could not get resource 'https://plugins.gradle.org/m2/com/gradle/develocity-gradle-plugin/4.6.0/develocity-gradle-plugin-4.6.0.jar'.\n"
            "2026-11-29T05:27:07.0000000Z       > Could not HEAD 'https://plugins.gradle.org/m2/com/gradle/develocity-gradle-plugin/4.6.0/develocity-gradle-plugin-4.6.0.jar'.\n"
            "2026-11-29T05:27:07.0000000Z          > Read timed out\n"
            "2026-11-29T05:27:08.0000000Z ##[error]Process completed with exit code 1.\n"
        )
        profile = json.loads((Path(__file__).resolve().parent.parent / "profiles/nessie.json").read_text())
        patterns = profile["controller"]["failure_patterns"]
        self.assertEqual(classify.classify("failure", classify.extract(log, patterns), patterns), "infrastructure")
        # a read timeout in a test is not an infrastructure failure
        test_log = (
            "2026-11-29T05:27:07.0000000Z TestRestClient > fetch() FAILED\n"
            "2026-11-29T05:27:07.0000000Z     java.net.SocketTimeoutException: Read timed out\n"
            "2026-11-29T05:27:08.0000000Z > Task :nessie-client:test FAILED\n"
        )
        self.assertNotEqual(classify.classify("failure", classify.extract(test_log, patterns), patterns), "infrastructure")

    def test_aggregator_failure_follows_producer_failure(self):
        plan = {"jobs": {"producers": ["test"], "aggregator": "store-cache"}}

        def attempt(*jobs):
            failures = [{"job": j, "conclusion": "failure", "class": c} for j, c in jobs]
            records = [{"job": j, "failure_class": c} for j, c in jobs]
            collect.mark_follow_on_failures(plan, failures, records)
            return [f["class"] for f in failures], [r["failure_class"] for r in records]

        self.assertEqual(attempt(("test", "infrastructure"), ("store-cache", "unknown")), (["infrastructure", "follow-on"], ["infrastructure", "follow-on"]))
        # the producer's own class still decides: an unknown producer failure keeps pausing
        self.assertEqual(attempt(("test", "unknown"), ("store-cache", "unknown"))[0], ["unknown", "follow-on"])
        # without a failed producer, an aggregator failure stays unknown
        self.assertEqual(attempt(("store-cache", "unknown"))[0], ["unknown"])

    def test_parse_telemetry(self):
        files = {
            "job.json": b'{"job":"test"}',
            "deps-begin.json": b'{"phase":"begin","files":10,"bytes":100}',
            "deps-end.json": b'{"phase":"end","files":12,"bytes":150}',
            "tasks-2.jsonl": b'{"schema":1,"startedAt":2}\n{"path":":b","outcome":"executed","start":1,"end":2}\n',
            "tasks-1.jsonl": b'{"schema":1,"startedAt":1}\n{"path":":a","outcome":"from-cache","start":1,"end":2}\n{"path":":c","outcome":"from-cache","start":1,"end":2}\n',
            "broken.jsonl": b"x",
            "tasks-3.jsonl": b"{broken",
        }
        t = collect.parse_telemetry(files)
        self.assertEqual([i["outcomes"] for i in t["invocations"]], [{"from-cache": 2}, {"executed": 1}])
        self.assertEqual(t["deps"]["end"]["files"] - t["deps"]["begin"]["files"], 2)
        self.assertEqual(len(t["errors"]), 1)


class TestPreflight(Harness):
    def test_preflight(self):
        from replay.preflight import overlay_commits as preflight_overlay_commits
        from replay.preflight import preflight

        uses = "uses: buildish-tooling/buildish-mammoth-cache/actions/github/gradle@{} # vX\n"
        path = f".github/workflows/{self.plan['workflow']['file']}"
        for v, cfg in self.plan["variants"].items():
            for commit in preflight_overlay_commits(self.plan, v).values():
                self.gh.repo(cfg["repo"]).files[(commit, path)] = uses.format("a" * 40) if v == "mammoth" else "uses: ./x\n"
        results = preflight(self.plan, self.gh)
        self.assertFalse([m for lvl, m in results if lvl == "FAIL"], results)
        self.assertTrue(any("main at the root commit" in m for lvl, m in results if lvl == "OK"))
        self.assertIn(("OK", f"Mammoth action commit {'a' * 10} in buildish-tooling/buildish-mammoth-cache"), results)
        # the commit comes from the pushed workflow, not from a constant
        for key in list(self.gh.repo("me/mam").files):
            self.gh.repo("me/mam").files[key] = uses.format("b" * 40)
        self.gh.commit_exists = lambda repo, sha: sha != "b" * 40
        self.assertIn(("FAIL", f"Mammoth action commit {'b' * 10} in buildish-tooling/buildish-mammoth-cache"), preflight(self.plan, self.gh))
        del self.gh.commit_exists
        self.gh.repo("me/mam").files.clear()
        fails = [m for lvl, m in preflight(self.plan, self.gh) if lvl == "FAIL"]
        self.assertTrue(any("not readable" in m for m in fails), fails)
        self.assertTrue(any("no buildish-tooling/buildish-mammoth-cache action" in m for m in fails), fails)
        for v, cfg in self.plan["variants"].items():
            for commit in preflight_overlay_commits(self.plan, v).values():
                self.gh.repo(cfg["repo"]).files[(commit, path)] = uses.format("a" * 40)
        self.gh.repo("me/mam").refs["refs/heads/main"] = "f" * 40
        self.gh.repo("me/ref").refs["refs/heads/other"] = "a" * 40
        del self.gh.repo("me/ref").refs["refs/tags/replay-staging/main"]
        results = preflight(self.plan, self.gh)
        fails = [m for lvl, m in results if lvl == "FAIL"]
        self.assertEqual(len(fails), 2, results)
        self.assertTrue(any("unexpected branches: refs/heads/other" in m for lvl, m in results if lvl == "WARN"))


if __name__ == "__main__":
    unittest.main()
