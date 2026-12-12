"""Collects the pre-Mammoth baseline of projectnessie/nessie's "CI build" runs.

Per run attempt: run and job metadata with steps, and replay.classify.extract() of every job log.
Raw logs are kept only for the cache-saving job ("Store Cache"). Oldest runs first, because their
logs expire first; already collected attempts are skipped, so it can be restarted.

Usage: python3 collect_upstream.py <controller-checkout> <out-dir>   (token from GITHUB_TOKEN)
"""

import gzip
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from replay import classify  # noqa: E402
from replay.github import GitHubApi  # noqa: E402

REPO = "projectnessie/nessie"
WORKFLOW = 53024652  # "CI build" (ci.yml)
SINCE = "2026-09-10"
MERGE = "2026-12-09T16:10:48Z"  # c5eb25b424, CI switched to Mammoth (#13453)
CACHE_JOB = "Store Cache"
RUN_KEYS = ("event", "status", "conclusion", "created_at", "updated_at", "run_started_at", "run_attempt",
            "html_url", "head_sha", "head_branch")

controller = Path(sys.argv[1])
out = Path(sys.argv[2])
patterns = json.loads((controller / "plans/nessie.json").read_text())["settings"].get("failure_patterns", {})
api = GitHubApi(os.environ["GITHUB_TOKEN"])


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def throttle() -> None:
    core = api._request("GET", "/rate_limit")["resources"]["core"]
    if core["remaining"] < 100:
        wait = core["reset"] - time.time() + 5
        print(f"rate limit: waiting {wait:.0f}s", flush=True)
        time.sleep(max(wait, 0))


def list_runs() -> list[dict]:
    """All runs, listed per week: GitHub returns at most 1000 runs per filtered query."""
    runs = {}
    start = datetime.fromisoformat(SINCE).replace(tzinfo=timezone.utc)
    end = datetime.fromisoformat(MERGE.replace("Z", "+00:00"))
    while start < end:
        stop = min(start + timedelta(days=7), end)
        for event in ("push", "pull_request"):
            page = 1
            while True:
                resp = api._request("GET", f"/repos/{REPO}/actions/workflows/{WORKFLOW}/runs",
                                    {"event": event, "created": f"{iso(start)}..{iso(stop)}", "per_page": 100, "page": page})
                items = resp["workflow_runs"]
                assert resp["total_count"] < 1000, f"too many runs from {start} to {stop}"
                runs.update({r["id"]: r for r in items if event != "push" or r["head_branch"] == "main"})
                if len(items) < 100:
                    break
                page += 1
        start = stop
    return sorted(runs.values(), key=lambda r: r["created_at"])


def collect(run: dict, attempt: int) -> None:
    path = out / "runs" / f"{run['id']}-a{attempt}.json"
    if path.exists():
        return
    attempt_run = api.get_run_attempt(REPO, run["id"], attempt)
    jobs = api.list_attempt_jobs(REPO, run["id"], attempt)
    records = []
    for j in jobs:
        rec = {
            "api_id": j["id"],
            "name": j["name"],
            "status": j["status"],
            "conclusion": j["conclusion"],
            "created_at": j.get("created_at"),
            "started_at": j.get("started_at"),
            "completed_at": j.get("completed_at"),
            "runner_name": j.get("runner_name"),
            "labels": j.get("labels", []),
            "steps": [{k: s.get(k) for k in ("number", "name", "status", "conclusion", "started_at", "completed_at")}
                      for s in j.get("steps") or []],
        }
        if j["conclusion"] not in (None, "skipped"):
            try:
                log = api.job_log(REPO, j["id"])
                rec["log"] = classify.extract(log, patterns)
                if j["name"].endswith(CACHE_JOB):
                    lp = out / "logs" / "store-cache" / f"{run['id']}-a{attempt}-store-cache-{j['id']}.log.gz"
                    lp.parent.mkdir(parents=True, exist_ok=True)
                    lp.write_bytes(gzip.compress(log.encode()))
            except Exception as ex:  # noqa: BLE001 - recorded as missing evidence
                rec["log"] = {"missing": f"log download failed: {ex}"}
        if j["conclusion"] in ("failure", "cancelled", "timed_out"):
            log = rec.get("log", {})
            rec["failure_class"] = classify.classify(j["conclusion"], log, patterns) if "missing" not in log else "unknown"
        records.append(rec)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({
        "schema": 1,
        "collector_version": classify.COLLECTOR_VERSION,
        "collected_at": iso(datetime.now(timezone.utc)),
        "repo": REPO,
        "run_id": run["id"],
        "attempt": attempt,
        "pull_requests": [p["number"] for p in run.get("pull_requests") or []],
        "run": {k: attempt_run.get(k) for k in RUN_KEYS},
        "jobs": records,
    }, indent=1) + "\n")
    tmp.replace(path)


runs = list_runs()
print(f"{len(runs)} runs, {sum(r['run_attempt'] for r in runs)} attempts", flush=True)
for i, run in enumerate(runs, 1):
    for attempt in range(1, run["run_attempt"] + 1):
        throttle()
        try:
            collect(run, attempt)
        except Exception as ex:  # noqa: BLE001 - keep going, report at the end of the line
            print(f"run {run['id']} attempt {attempt}: {ex}", flush=True)
    if i % 25 == 0:
        print(f"{i}/{len(runs)} runs, up to {run['created_at']}", flush=True)
print("done", flush=True)
