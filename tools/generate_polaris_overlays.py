"""Generates the Polaris overlay patches from upstream's .github/workflows/ci.yml at overlay.keep_from.

Usage: python3 -m tools.generate_polaris_overlays <polaris-checkout>

Writes overlays/polaris/common/patches/01-ci.patch (push/PR triggers, only the jobs that use the
Gradle cache, no non-Gradle network steps in build-checks, telemetry, job timeouts) and
overlays/polaris/mammoth/patches/01-ci.patch (Mammoth replaces the incumbent cache actions).
The patches are the reviewed artifacts; this script documents and reproduces them.
"""

import json
import re
import sys
import tempfile
from pathlib import Path

from replay import gitops
from replay.gitops import git
from tools.generate_nessie_overlays import write_patch

ROOT = Path(__file__).resolve().parent.parent
PROFILE = json.loads((ROOT / "profiles" / "polaris.json").read_text())
REMOVED_JOBS = ["docker-image-build", "docker-image-scan", "helm-tests", "python-client", "regtest",
                "spark-regtest", "markdown-link-check", "site", "test-site-guides",
                # fails with any producer and matches no failure pattern, so it would pause the controller
                "required-checks"]
PRODUCERS = PROFILE["jobs"]["producers"]
AGGREGATOR = PROFILE["jobs"]["aggregator"]
# non-Gradle steps of build-checks that download tools at job time or check the ASF repository setup
REMOVED_STEPS = ["Verify Copilot instructions", "Set up Node 26", "Renovate Configuration Validation",
                 "Verify bundled OpenAPI spec is up to date"]
PRODUCER_TIMEOUT = 45
MAMMOTH = "buildish-tooling/buildish-mammoth-cache/actions/github/gradle@5c0dee59a9c967b022c674b2f442f181511c8df7 # v0.8.4"


def split_jobs(text):
    head, _, body = text.partition("\njobs:\n")
    names = list(re.finditer(r"^  ([a-z0-9-]+):\n", body, re.M))
    jobs = {}
    for i, m in enumerate(names):
        end = names[i + 1].start() if i + 1 < len(names) else len(body)
        jobs[m.group(1)] = body[m.start():end]
    return head, jobs


def join_jobs(head, jobs):
    return head + "\njobs:\n" + "".join(jobs.values())


def split_steps(job):
    """(prefix up to 'steps:', [step texts])"""
    pre, sep, rest = job.partition("    steps:\n")
    starts = [m.start() for m in re.finditer(r"^      - ", rest, re.M)]
    steps = [rest[a:b] for a, b in zip(starts, starts[1:] + [len(rest)])]
    # comment lines at step level before a step belong to it, so they're removed with it
    out, carry = [], ""
    for st in steps:
        lines = st.splitlines(keepends=True)
        trail = []
        while len(lines) > 1 and lines[-1].startswith("      #"):
            trail.insert(0, lines.pop())
        out.append(carry + "".join(lines))
        carry = "".join(trail)
    if carry:
        out[-1] += carry
    return pre + sep, out


def step_name(step):
    m = re.search(r"^      - name: (.+)$", step, re.M)
    return m.group(1).strip() if m else None


def step_uses(step):
    m = re.search(r"^        uses: (\S+)", step, re.M) or re.search(r"^      - uses: (\S+)", step, re.M)
    return m.group(1) if m else ""


def common(text):
    head, jobs = split_jobs(text)
    head = re.sub(r"\non:\n  workflow_call:\n(?:    .*\n|      .*\n|\s*#.*\n)*",
                  "\non:\n  push:\n    branches: [ main ]\n  pull_request:\n\npermissions:\n  contents: read\n", head)
    assert "workflow_call" not in head, head
    for j in REMOVED_JOBS:
        del jobs[j]
    for j in PRODUCERS + [AGGREGATOR]:
        pre, steps = split_steps(jobs[j])
        if j in PRODUCERS:
            assert "timeout-minutes" not in pre, j
            pre = pre.replace("    runs-on: ubuntu-26.04\n", f"    runs-on: ubuntu-26.04\n    timeout-minutes: {PRODUCER_TIMEOUT}\n", 1)
        out = []
        for s in steps:
            name, uses = step_name(s), step_uses(s)
            if j == "build-checks" and (name in REMOVED_STEPS or "allowlist-check" in uses):
                continue
            if uses.endswith("/ci-incr-build-cache-prepare"):
                s = s.replace(f"      - name: {name}\n", f"      - name: {name}\n        id: gradle-cache\n", 1)
                out.append(s.rstrip("\n") + "\n")
                out.append("      - name: Replay telemetry / begin\n        uses: ./.github/actions/replay-telemetry-begin\n")
                if j == AGGREGATOR:
                    out[-1] += telemetry_end(j)
                continue
            if uses.endswith("/ci-incr-build-cache-save"):
                out.append(telemetry_end(j))
            out.append(s)
        # the blank line between jobs may have been part of a removed or moved step
        jobs[j] = (pre + "".join(out)).rstrip("\n") + "\n\n"
        if j != AGGREGATOR:
            assert "Replay telemetry / end" in jobs[j], j
    text = join_jobs(head, jobs)
    # comment lines that introduced removed build-checks steps
    text = re.sub(r"      #\n      # The following are not strictly \"Gradle build checks\", but run quite fast\.\n      #\n"
                  r"      # Adding separate jobs for these requires a new GH runner instance, which requires even more resources\.\n      #\n", "", text)
    text = re.sub(r"      # Intentionally unpinned to always use the latest allowlist from the ASF\.\n", "", text)
    return text


def telemetry_end(job):
    return (f"      - name: Replay telemetry / end\n        if: always()\n        uses: ./.github/actions/replay-telemetry-end\n"
            f"        with:\n          job: {job}\n          cache-outputs: ${{{{ toJSON(steps.gradle-cache.outputs) }}}}\n")


def mammoth(text):
    head, jobs = split_jobs(text)
    for j in PRODUCERS + [AGGREGATOR]:
        pre, steps = split_steps(jobs[j])
        out = []
        for s in steps:
            uses = step_uses(s)
            if uses.endswith("/ci-incr-build-cache-save"):
                continue
            if uses.endswith("/ci-incr-build-cache-prepare"):
                if j == AGGREGATOR:
                    s = ("      - name: Mammoth Gradle cache (aggregator)\n        id: gradle-cache\n"
                         f"        uses: {MAMMOTH}\n        with:\n          config-file: .github/mammoth-gradle.yml\n"
                         "          job-mode: distributed-aggregator\n"
                         f"          dependent-jobs: {', '.join(PRODUCERS)}\n"
                         "          github-needs: ${{ toJSON(needs) }}\n")
                else:
                    s = ("      - name: Mammoth Gradle cache (distributed worker)\n        id: gradle-cache\n"
                         f"        uses: {MAMMOTH}\n        with:\n          config-file: .github/mammoth-gradle.yml\n"
                         "          job-mode: distributed-worker\n")
            out.append(s)
        jobs[j] = (pre + "".join(out)).rstrip("\n") + "\n\n"
    agg = jobs[AGGREGATOR]
    old = "    if: github.event_name == 'push' && github.ref == 'refs/heads/main'\n"
    assert old in agg
    jobs[AGGREGATOR] = agg.replace(old, "    # Unlike the incumbent, also store after failed builds: Mammoth consumes the deltas of failed\n"
                                        "    # workers, so a later build doesn't download the same things again.\n"
                                        "    if: always() && github.event_name == 'push' && github.ref == 'refs/heads/main'\n", 1)
    text = join_jobs(head, jobs)
    assert "ci-incr-build-cache" not in text
    return text


def main(argv: list[str]) -> int:
    upstream = Path(argv[1]).resolve()
    rev = gitops.rev_parse(upstream, PROFILE["overlay"]["keep_from"])
    ci_path = ".github/workflows/ci.yml"
    upstream_ci = git(upstream, "show", f"{rev}:{ci_path}")
    common_ci = finish(common(upstream_ci))
    mammoth_ci = finish(mammoth(common_ci))
    incumbent_actions = {}
    for action in ("ci-incr-build-cache-prepare", "ci-incr-build-cache-save"):
        rel = f".github/actions/{action}/action.yml"
        incumbent_actions[rel] = git(upstream, "show", f"{rev}:{rel}")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        git(work, "init", "-q", "-b", "main")
        write_patch(work, {ci_path: upstream_ci}, {ci_path: common_ci}, ROOT / "overlays/polaris/common/patches/01-ci.patch")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        git(work, "init", "-q", "-b", "main")
        write_patch(
            work,
            {ci_path: common_ci, **incumbent_actions},
            {ci_path: mammoth_ci, **{k: None for k in incumbent_actions}},
            ROOT / "overlays/polaris/mammoth/patches/01-ci.patch",
        )
    print("wrote overlays/polaris/{common,mammoth}/patches/01-ci.patch")
    return 0


def finish(text: str) -> str:
    return text.rstrip("\n") + "\n"


if __name__ == "__main__":
    sys.exit(main(sys.argv))
