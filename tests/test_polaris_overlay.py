"""Structural checks of the generated Polaris overlays.

Needs a Polaris checkout (POLARIS_CHECKOUT, default: /home/snazy/devel/polaris/polaris) and PyYAML;
skipped otherwise."""

import json
import os
import re
import tempfile
import unittest
from pathlib import Path

from replay import build

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

ROOT = Path(__file__).resolve().parent.parent
POLARIS = Path(os.environ.get("POLARIS_CHECKOUT", "/home/snazy/devel/polaris/polaris"))
PROFILE = json.loads((ROOT / "profiles" / "polaris.json").read_text())
MAMMOTH = "buildish-tooling/buildish-mammoth-cache/actions/github/gradle@5c0dee59a9c967b022c674b2f442f181511c8df7"
INCUMBENT = ("$/.github/actions/ci-incr-build-cache-prepare", "$/.github/actions/ci-incr-build-cache-save")


def is_cache_step(step: dict) -> bool:
    uses = step.get("uses", "")
    return uses.startswith(MAMMOTH) or uses in INCUMBENT


class TestPolarisOverlayFiles(unittest.TestCase):
    def test_license_headers(self):
        # Polaris's quick-checks run Apache RAT over the whole tree, .github/ included
        files = [p for p in (ROOT / "overlays" / "polaris").glob("*/files/**/*") if p.is_file()]
        self.assertTrue(files)
        for p in files:
            self.assertIn("Licensed under the Apache License, Version 2.0", p.read_text(), p)


@unittest.skipUnless(yaml is not None and (POLARIS / ".git").exists(), "needs PyYAML and a Polaris checkout")
class TestPolarisOverlay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.ci = {}
        cls.dirs = {}
        for variant, cfg in PROFILE["variants"].items():
            dest = Path(cls._tmp.name) / variant
            dest.mkdir()
            layers = [ROOT / "overlays" / n for n in [*PROFILE["overlay"]["common_layers"], *cfg["overlay_layers"]]]
            build.materialize_overlay(POLARIS, PROFILE["overlay"]["keep_from"], PROFILE["overlay"]["keep"], layers, dest)
            cls.dirs[variant] = dest
            cls.ci[variant] = yaml.safe_load((dest / ".github/workflows/ci.yml").read_text())

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def jobs(self, variant):
        return self.ci[variant]["jobs"]

    def test_job_sets(self):
        jobs = PROFILE["jobs"]
        expected = set(jobs["producers"]) | {jobs["aggregator"]} | set(jobs["other_measured"])
        for v in PROFILE["variants"]:
            self.assertEqual(set(self.jobs(v)), expected, v)
            self.assertEqual(self.ci[v]["name"], PROFILE["workflow"]["name"])

    def test_triggers(self):
        for v in PROFILE["variants"]:
            self.assertEqual(self.ci[v][True], {"push": {"branches": ["main"]}, "pull_request": None}, v)  # YAML 'on' key
            self.assertNotIn("concurrency", self.ci[v])
        workflows = sorted(p.name for p in (self.dirs["reference"] / ".github/workflows").iterdir())
        self.assertEqual(workflows, ["ci.yml"])

    def test_removed_non_gradle_steps(self):
        for v in PROFILE["variants"]:
            steps = json.dumps(self.jobs(v)["build-checks"]["steps"])
            for gone in ("renovate", "setup-node", "allowlist-check", "check-copilot-instructions", "spec-bundle-verify"):
                self.assertNotIn(gone, steps, v)
            self.assertIn("config-doc-verify", steps)

    def test_non_cache_steps_identical(self):
        for name, ref_job in self.jobs("reference").items():
            mam_job = self.jobs("mammoth")[name]
            ref_steps = [s for s in ref_job["steps"] if not is_cache_step(s)]
            mam_steps = [s for s in mam_job["steps"] if not is_cache_step(s)]
            self.assertEqual(ref_steps, mam_steps, name)
            for key in set(ref_job) | set(mam_job):
                # the aggregator's condition differs by design (see test_mammoth_roles)
                if key != "steps" and (name, key) != (PROFILE["jobs"]["aggregator"], "if"):
                    self.assertEqual(ref_job.get(key), mam_job.get(key), f"{name}.{key}")

    def test_timeouts(self):
        for v in PROFILE["variants"]:
            for name in PROFILE["jobs"]["producers"]:
                self.assertEqual(self.jobs(v)[name]["timeout-minutes"], 120, f"{v}/{name}")
            self.assertEqual(self.jobs(v)[PROFILE["jobs"]["aggregator"]]["timeout-minutes"], 30, v)

    def test_telemetry_around_cache_steps(self):
        for v in PROFILE["variants"]:
            for name, job in self.jobs(v).items():
                steps = job["steps"]
                idx = [i for i, s in enumerate(steps) if s.get("id") == "gradle-cache"]
                if name == "changes":
                    self.assertEqual(idx, [])
                    continue
                self.assertEqual(len(idx), 1, f"{v}/{name}")
                self.assertTrue(is_cache_step(steps[idx[0]]), f"{v}/{name}")
                self.assertEqual(steps[idx[0] + 1]["uses"], "./.github/actions/replay-telemetry-begin", f"{v}/{name}")
                ends = [s for s in steps if s.get("uses") == "./.github/actions/replay-telemetry-end"]
                self.assertEqual(len(ends), 1, f"{v}/{name}")
                self.assertEqual(ends[0]["if"], "always()")
                self.assertEqual(ends[0]["with"]["job"], name)
                # end runs after every build step (only the incumbent's save and the failure archive may follow)
                tail = steps[steps.index(ends[0]) + 1 :]
                self.assertTrue(all(s.get("uses") == INCUMBENT[1] or s.get("name") == "Archive test results" for s in tail), f"{v}/{name}: {tail}")

    def test_mammoth_roles(self):
        jobs = PROFILE["jobs"]
        for name, job in self.jobs("mammoth").items():
            cache = [s for s in job["steps"] if is_cache_step(s)]
            if name == "changes":
                self.assertEqual(cache, [])
                continue
            self.assertEqual(len(cache), 1, name)
            w = cache[0]["with"]
            self.assertEqual(w["config-file"], ".github/mammoth-gradle.yml")
            self.assertNotIn("cache-gc-older-than-days", w, name)
            if name in jobs["producers"]:
                self.assertEqual(w["job-mode"], "distributed-worker")
            else:
                self.assertEqual(name, jobs["aggregator"])
                self.assertEqual(w["job-mode"], "distributed-aggregator")
                self.assertEqual([j.strip() for j in w["dependent-jobs"].split(",")], jobs["producers"])
                self.assertEqual(w["github-needs"], "${{ toJSON(needs) }}")
                self.assertEqual(set(job["needs"]), set(jobs["producers"]))
                self.assertEqual(job["if"], "always() && github.event_name == 'push' && github.ref == 'refs/heads/main'")
                self.assertEqual(self.jobs("reference")[name]["if"], "github.event_name == 'push' && github.ref == 'refs/heads/main'")

    def test_mammoth_config(self):
        cfg = yaml.safe_load((self.dirs["mammoth"] / ".github/mammoth-gradle.yml").read_text())
        self.assertEqual(cfg["cache-partitions"], [{"id": "dependency-metadata", "writer": "build-checks"}])
        self.assertEqual(cfg["worker-artifact-retention-days"], 1)
        self.assertEqual(cfg["cache-gc-older-than-days"], 2)
        self.assertEqual(cfg["dependency-gc-interval-days"], 1)

    def test_reference_keeps_incumbent(self):
        jobs = PROFILE["jobs"]
        for name in jobs["producers"]:
            uses = [s.get("uses") for s in self.jobs("reference")[name]["steps"]]
            self.assertIn(INCUMBENT[0], uses, name)
            self.assertIn(INCUMBENT[1], uses, name)
        # unused in the prototype, but Polaris's LICENSE lists them (checkCopiedCodeMentionsExist)
        for v in PROFILE["variants"]:
            for action in INCUMBENT:
                self.assertTrue((self.dirs[v] / action.removeprefix("$/") / "action.yml").exists(), f"{v}: {action}")
        mammoth_uses = {s.get("uses") for job in self.jobs("mammoth").values() for s in job["steps"]}
        self.assertFalse(mammoth_uses & set(INCUMBENT))

    def test_cache_step_names_match_profile(self):
        for v, names in PROFILE["controller"]["cache_steps"].items():
            used = {s["name"] for job in self.jobs(v).values() for s in job["steps"] if is_cache_step(s)}
            self.assertEqual(used, set(names), v)

    def test_only_expected_secrets(self):
        # no deploy or publish steps: the only secrets are the run's token and the (unset) ASF Develocity key
        for v in PROFILE["variants"]:
            text = (self.dirs[v] / ".github/workflows/ci.yml").read_text()
            self.assertEqual(set(re.findall(r"secrets\.([A-Z_]+)", text)), {"GITHUB_TOKEN", "DEVELOCITY_ACCESS_KEY"}, v)


if __name__ == "__main__":
    unittest.main()
