import json
import tempfile
import unittest
from pathlib import Path

from replay import classify, collect, report

from tests.test_controller import make_plan


def ts(sec: int) -> str:
    sec += 3600
    return f"2026-12-01T{10 + sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}Z"


def job(job_id, name, start, end, steps, conclusion="success", created=None):
    return {
        "job": job_id, "name": name, "conclusion": conclusion, "status": "completed",
        "created_at": ts(created if created is not None else start - 5), "started_at": ts(start), "completed_at": ts(end),
        "steps": [{"name": n, "started_at": ts(a), "completed_at": ts(b), "conclusion": "success"} for n, a, b in steps],
        "log": {"http_429": 0, "scan_urls": [f"https://scans.gradle.com/s/{job_id}{start}"]},
    }


def attempt_record(variant, event, run_id, attempt, jobs, conclusion="success"):
    return {
        "variant": variant, "event": event, "run_id": run_id, "attempt": attempt, "jobs": jobs, "failures": [],
        "run": {"conclusion": conclusion},
        "telemetry": {
            "build": {"job": {"cacheOutputs": {"dependency-gc-due": "true"} if variant == "mammoth" else {}},
                      "deps": {"begin": {"files": 10, "bytes": 1000}, "end": {"files": 13, "bytes": 1600}},
                      "invocations": [{"outcomes": {"from-cache": 40, "executed": 2}}, {"outcomes": {"up-to-date": 5}}]},
        },
    }


class TestReport(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data = Path(self._tmp.name)
        self.plan = make_plan()
        self.plan["settings"]["warmup_events"] = 1
        self.plan["settings"]["cache_steps"] = {"reference": ["Prepare cache", "Save cache"], "mammoth": ["Mammoth cache"]}
        self.plan["settings"]["representative_events"] = ["scored/main-01"]

        def write(variant, event, run_id, attempt, jobs, conclusion="success"):
            collect.write_atomic(collect.run_path(self.data, variant, run_id, attempt), attempt_record(variant, event, run_id, attempt, jobs, conclusion))

        # scored/seed is warm-up; scored/main-01 is the scored pair; scored/main-02 needed a rerun in mammoth
        for event, base in (("scored/seed", 0), ("scored/main-01", 1000), ("scored/main-02", 2000)):
            write("reference", event, base + 1, 1, [
                job("build", "CI Build", 0, 600, [("Prepare cache", 0, 60), ("Gradle", 60, 550), ("Replay telemetry / end", 550, 580), ("Save cache", 580, 590), ("Post Prepare cache", 590, 600)]),
                job("store-cache", "CI Store Cache", 610, 760, [("Prepare cache", 610, 700), ("Replay telemetry / end", 700, 710)]),
            ])
        for event, base in (("scored/seed", 0), ("scored/main-01", 1000)):
            write("mammoth", event, base + 2, 1, [
                job("build", "CI Build", 0, 500, [("Mammoth cache", 0, 20), ("Gradle", 20, 470), ("Replay telemetry / end", 470, 480), ("Post Mammoth cache", 480, 500)]),
                job("store-cache", "CI Store Cache", 510, 590, [("Mammoth cache", 510, 570), ("Replay telemetry / end", 570, 580)]),
            ])
        write("mammoth", "scored/main-02", 2002, 1, [job("build", "CI Build", 0, 300, [], conclusion="failure")], conclusion="failure")
        write("mammoth", "scored/main-02", 2002, 2, [job("build", "CI Build", 400, 900, [])])

    def tearDown(self):
        self._tmp.cleanup()

    def test_rows(self):
        jobs, runs = report.build_rows(self.plan, self.data)
        r = {(x["event"], x["variant"]): x for x in runs}
        ref = r[("scored/main-01", "reference")]
        mam = r[("scored/main-01", "mammoth")]
        # build: 600 - 30 telemetry = 570; store-cache: 150 - 10 = 140
        self.assertEqual(ref["total_exec_s"], 710)
        self.assertEqual(ref["critical_path_s"], 710)
        # cache: prepare 60 + save 10 + post 10 in build, plus the aggregator's net 140
        self.assertEqual(ref["cache_s"], 220)
        self.assertEqual(ref["measurement_s"], 40)
        self.assertEqual((mam["total_exec_s"], mam["cache_s"]), (490 + 70, 20 + 20 + 70))
        self.assertEqual(mam["gc_due_jobs"], 1)
        self.assertEqual(mam["tasks"], {"from-cache": 40, "executed": 2, "up-to-date": 5})
        self.assertEqual(mam["dep_files_added"], 3)
        self.assertEqual(r[("scored/seed", "reference")]["flags"], ["warm-up"])
        self.assertEqual(ref["flags"], [])
        rerun = r[("scored/main-02", "mammoth")]
        self.assertEqual((rerun["attempts"], rerun["flags"], rerun["total_exec_s"], rerun["final_conclusion"]), (2, ["rerun"], None, "success"))
        self.assertEqual(r[("scored/main-02", "reference")]["total_exec_s"], 710)
        missing = r[("smoke/seed", "reference")]
        self.assertEqual(missing["missing"], "not collected")
        build = next(j for j in jobs if j["event"] == "scored/main-01" and j["variant"] == "reference" and j["job"] == "build")
        self.assertEqual((build["queue_s"], build["net_s"]), (5, 570))

    def test_summary_and_files(self):
        out = self.data / "report"
        summary = report.write_report(self.plan, self.data, out)
        main = summary["groups"]["main"]["total_exec_s"]
        # only scored/main-01 is unflagged in both; reference also has scored/main-02
        self.assertEqual(main["mammoth"], {"n": 1, "median": 560})
        self.assertEqual(main["reference"], {"n": 2, "median": 710})
        page = (out / "index.html").read_text()
        self.assertIn("scored/main-01", page)
        self.assertIn("https://scans.gradle.com/s/build0", page)  # representative scan links
        self.assertTrue((out / "runs.csv").read_text().startswith("event,"))
        self.assertTrue(json.loads((out / "summary.json").read_text())["groups"])

    def test_successful_executions(self):
        # scored/main-02 in mammoth: build failed in attempt 1 and succeeded in attempt 2
        jobs, runs = report.build_rows(self.plan, self.data)
        r = {(x["event"], x["variant"]): x for x in runs}
        rerun = r[("scored/main-02", "mammoth")]
        self.assertEqual((rerun["total_exec_s"], rerun["success_total_exec_s"], rerun["success_critical_path_s"], rerun["success_cache_s"]), (None, 500, 500, 0))
        self.assertEqual(r[("scored/main-01", "mammoth")]["success_total_exec_s"], 560)
        self.assertEqual([j["attempt"] for j in jobs if j["event"] == "scored/main-02" and j["variant"] == "mammoth"], [1, 2])
        summary = report.summarize(self.plan, runs)
        self.assertEqual(summary["groups"]["main"]["total_exec_s"]["mammoth"], {"n": 1, "median": 560})
        self.assertEqual(summary["groups"]["main"]["success_total_exec_s"]["mammoth"], {"n": 2, "median": 530})
        pairs = report.summarize_job_pairs(self.plan, jobs, runs)["main"]
        # build of main-01 and main-02, store-cache of main-01; the warm-up seed is excluded
        self.assertEqual(pairs["pairs"], 3)
        self.assertEqual(pairs["net_s"], {"reference": 570 + 570 + 140, "mammoth": 490 + 500 + 70, "ratio": (490 + 500 + 70) / (570 + 570 + 140)})
        self.assertEqual(pairs["cache_s"]["mammoth"], 40 + 0 + 70)

    def test_runs_of_other_plan_commits_ignored(self):
        # a run of the same event from before the replay restarted with a rebuilt plan
        e = next(e for e in self.plan["events"] if f"{e['campaign']}/{e['id']}" == "scored/main-01")
        e["sha"] = {"reference": "a" * 40, "mammoth": "b" * 40}
        stale = attempt_record("mammoth", "scored/main-01", 9000, 1, [job("build", "CI Build", 0, 9999, [])])
        collect.write_atomic(collect.run_path(self.data, "mammoth", 9000, 1), {**stale, "sha": "c" * 40})
        _, runs = report.build_rows(self.plan, self.data)
        r = {(x["event"], x["variant"]): x for x in runs}
        self.assertEqual(r[("scored/main-01", "mammoth")]["success_total_exec_s"], 560)

    def test_later_campaign_kept_apart(self):
        # a probe after the scored campaign has its own warm-up and medians, and doesn't count as scored
        self.plan["events"] += [
            {"campaign": "probe", "id": "start", "type": "gate"},
            {"campaign": "probe", "id": "main-01", "type": "main"},
            {"campaign": "probe", "id": "main-02", "type": "main"},
        ]
        self.plan["campaign_settings"] = {"probe": {"warmup_events": 1}}
        for event, base in (("probe/main-01", 5000), ("probe/main-02", 6000)):
            for v, end in (("reference", 400), ("mammoth", 300)):
                collect.write_atomic(collect.run_path(self.data, v, base, 1), attempt_record(v, event, base, 1, [job("build", "CI Build", 0, end, [])]))
        _, runs = report.build_rows(self.plan, self.data)
        r = {(x["event"], x["variant"]): x for x in runs}
        self.assertEqual(r[("probe/main-01", "mammoth")]["flags"], ["warm-up"])
        self.assertEqual(r[("probe/main-02", "mammoth")]["flags"], [])
        summary = report.summarize(self.plan, runs)
        self.assertEqual(summary["groups"]["main"]["total_exec_s"]["mammoth"], {"n": 1, "median": 560})
        self.assertEqual(summary["groups"]["probe main"]["total_exec_s"], {"reference": {"n": 1, "median": 400}, "mammoth": {"n": 1, "median": 300}})
        self.assertNotIn("probe pr", summary["groups"])
        self.assertEqual(summary["reruns"]["mammoth"]["runs"], 3)  # scored runs only

    def test_reruns(self):
        def run(at, conclusion="success", started=None):
            return {"conclusion": conclusion, "run_started_at": ts(started if started is not None else at), "updated_at": ts(at)}

        dep = job("build", "CI Build", 3000, 3020, [], conclusion="failure")
        dep["failure_class"] = "infrastructure"
        dep["log"]["infrastructure_lines"] = ["- Plugin Repositories (could not resolve plugin artifact 'x:y:1')"]
        site = job("site", "CI Site", 3000, 3100, [], conclusion="failure")
        site["failure_class"] = "infrastructure"
        ok_site = job("site", "CI Site", 3000, 3100, [])
        # attempt 1: both fail; attempt 2 (controller): build fails again with 429; attempt 3 (manual): all pass
        a1 = attempt_record("reference", "scored/main-02", 2001, 1, [dep, site], "failure") | {"run": run(3100, "failure", 3000)}
        again = job("build", "CI Build", 4000, 4030, [], conclusion="failure")
        again["failure_class"] = "maven-central-429"
        a2 = attempt_record("reference", "scored/main-02", 2001, 2, [again, ok_site], "failure") | {"run": run(4030, "failure", 3900)}
        a3 = attempt_record("reference", "scored/main-02", 2001, 3, [job("build", "CI Build", 9000, 9600, []), ok_site]) | {"run": run(9600, started=8000)}
        for rec in (a1, a2, a3):
            collect.write_atomic(collect.run_path(self.data, "reference", 2001, rec["attempt"]), rec)
        (self.data / "actions.jsonl").write_text("\n".join(json.dumps(r) for r in [
            {"type": "rerun_failed", "phase": "intent", "variant": "reference", "run_id": 2001, "attempt": 1},
            {"type": "rerun_failed", "phase": "done", "variant": "reference", "run_id": 2001, "attempt": 1},
            {"type": "rerun_failed", "phase": "intent", "variant": "reference", "run_id": 2001, "attempt": 2},
            {"type": "rerun_failed", "phase": "error", "variant": "reference", "run_id": 2001, "attempt": 2},
        ]) + "\n")
        self.plan["settings"]["dependency_failure_patterns"] = ["could not resolve plugin artifact"]
        _, runs = report.build_rows(self.plan, self.data)
        r = next(x for x in runs if (x["event"], x["variant"]) == ("scored/main-02", "reference"))
        self.assertEqual((r["reruns"], r["reruns_controller"], r["reruns_manual"]), (2, 1, 1))
        self.assertEqual(r["reruns_by_cause"], {"dependency-download": 2})
        # attempt 2 reran only build (30 s), attempt 3 only build (600 s); the site jobs were carried over
        self.assertEqual(r["rerun_exec_s"], 630)
        self.assertEqual(r["failed_exec_s"], 20 + 100 + 30)
        self.assertEqual(r["failed_exec_s_by_cause"], {"dependency-download": 50, "other": 100})
        # waits: 3100 -> 3900 and 4030 -> 8000
        self.assertEqual(r["rerun_wait_s"], 800 + 3970)
        self.assertEqual(r["delay_to_success_s"], 6500)
        s = report.summarize_reruns(["reference", "mammoth"], runs)
        self.assertEqual((s["reference"]["reruns"], s["reference"]["reruns_manual"], s["reference"]["runs_with_reruns"]), (2, 1, 1))
        # mammoth's main-02 rerun (fixture without timestamps) counts as manual and has no wait
        self.assertEqual((s["mammoth"]["reruns"], s["mammoth"]["reruns_manual"], s["mammoth"]["rerun_wait_s"]), (1, 1, None))
        self.assertEqual(s["mammoth"]["reruns_by_cause"], {"other": 1})
        # an attempt collected before its pattern existed
        self.plan["settings"]["failure_cause_overrides"] = {"reference/2001/1": "dependency-download"}
        _, runs = report.build_rows(self.plan, self.data)
        r = next(x for x in runs if (x["event"], x["variant"]) == ("scored/main-02", "reference"))
        self.assertEqual(r["failed_exec_s_by_cause"], {"dependency-download": 150})
        report.write_report(self.plan, self.data, self.data / "report")
        self.assertIn("Reruns and wasted runner time", (self.data / "report/index.html").read_text())

    def test_mammoth_phases(self):
        log = (
            "2026-11-28T17:22:50.0400000Z Mammoth: Started base SDK restore [partition=dependency-artifacts].\n"
            "2026-11-28T17:22:50.0400000Z Mammoth: Finished base SDK restore [partition=dependency-artifacts] after 00:20.748 (hit).\n"
            "2026-11-28T17:25:20.0000000Z Mammoth: Finished preparation after 02:43.256 (current-lineage-hit).\n"
        )
        self.assertEqual(classify.mammoth_phases(log), [
            {"phase": "base SDK restore", "attrs": "partition=dependency-artifacts", "s": 20.748, "outcome": "hit"},
            {"phase": "preparation", "attrs": "", "s": 163.256, "outcome": "current-lineage-hit"},
        ])
        self.assertNotIn("mammoth_phases", classify.extract("no phases here\n"))

        # scored/main-01: new evidence carries the phases, the older seed record gets them from phases/
        for event, run_id in (("scored/main-01", 1002), ("scored/seed", 2)):
            path = collect.run_path(self.data, "mammoth", run_id, 1)
            rec = json.loads(path.read_text())
            if event == "scored/main-01":
                rec["collector_version"] = 2
                rec["jobs"][0]["log"]["mammoth_phases"] = [{"phase": "preparation", "attrs": "", "s": 50.0, "outcome": "hit"}]
            else:
                collect.write_atomic(collect.phases_path(self.data, "mammoth", run_id, 1), {"jobs": {"build": [{"phase": "preparation", "attrs": "", "s": 70.0, "outcome": "hit"}]}})
            collect.write_atomic(path, rec)
        rows = []
        report.build_rows(self.plan, self.data, rows)
        self.assertEqual([(r["event"], r["mode"], r["s"]) for r in rows], [("scored/seed", "worker", 70.0), ("scored/main-01", "worker", 50.0)])
        # the seed is warm-up, so only main-01 counts
        self.assertEqual(report.summarize_phases(rows), [{"variant": "mammoth", "mode": "worker", "phase": "preparation", "attrs": "", "n": 1, "median_s": 50.0, "max_s": 50.0}])
        report.write_report(self.plan, self.data, self.data / "report")
        self.assertIn("Mammoth phases", (self.data / "report/index.html").read_text())
        self.assertTrue((self.data / "report/phases.csv").exists())

    def test_backfill_phases(self):
        class Api:
            calls = []

            def job_log(self, repo, job_id):
                Api.calls.append(job_id)
                if job_id == 99:
                    raise RuntimeError("HTTP 410: gone")
                return "x Mammoth: Finished preparation after 00:54.074 (current-lineage-hit).\n"

        rec = json.loads(collect.run_path(self.data, "mammoth", 1002, 1).read_text())
        for i, j in enumerate(rec["jobs"]):
            j["api_id"] = 98 + i
        collect.write_atomic(collect.run_path(self.data, "mammoth", 1002, 1), rec)
        now = report.parse_ts("2026-12-02T10:00:00Z")
        # mammoth runs 2, 1002 and 2002 (two attempts) have Mammoth steps; the reference runs don't
        notes = collect.backfill_phases(self.plan, Api(), self.data, now, budget=1)
        self.assertIn("budget exhausted", notes[-1])
        notes += collect.backfill_phases(self.plan, Api(), self.data, now, budget=10)
        side = json.loads(collect.phases_path(self.data, "mammoth", 1002, 1).read_text())
        self.assertEqual(side["jobs"]["build"], [{"phase": "preparation", "attrs": "", "s": 54.074, "outcome": "current-lineage-hit"}])
        self.assertIn("missing", side["jobs"]["store-cache"])
        self.assertFalse(collect.phases_path(self.data, "reference", 1001, 1).exists())
        Api.calls.clear()
        self.assertEqual(collect.backfill_phases(self.plan, Api(), self.data, now), [])
        self.assertEqual(Api.calls, [])


if __name__ == "__main__":
    unittest.main()
