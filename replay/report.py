"""Offline report from collected evidence: CSV/JSON tables and a static HTML page.

Timing rules:
- job execution time = completed_at - started_at (queue excluded), minus "Replay telemetry /" steps
- timings come from the first attempt; jobs that needed a rerun are counted separately
- success_* timings take each job's successful execution, from whichever attempt it succeeded in, so
  runs that needed reruns count too; jobs of different attempts didn't run together, so their
  critical path is the one of a run in which every job succeeded the first time
- job pairs compare the successful executions of the same job of the same event in both variants
- cache machinery = cache steps (including their post steps) + the aggregator job's net time
- missing data stays missing; nothing is reported as zero

Rerun rules:
- a later attempt's job counts as rerun when it started after that attempt's run started; the others
  are carried over from the previous attempt
- reruns the controller didn't start (no rerun intent in actions.jsonl) count as manual
- a rerun is caused by a dependency download when a job that failed in the previous attempt is
  maven-central-429 or has an infrastructure line matching settings.dependency_failure_patterns;
  settings.failure_cause_overrides ("<variant>/<run id>/<attempt>": cause) sets the cause of all failed
  jobs of attempts collected before a pattern existed

Mammoth phases: the "Mammoth: Finished ..." timings of successful first-attempt jobs, from the
evidence or, for attempts collected before collector version 2, from phases/ (backfilled).
"""

import csv
import html
import json
import re
import statistics
from collections import Counter
from pathlib import Path

from .decide import event_key, parse_ts

MEASUREMENT_PREFIX = "Replay telemetry /"
FAILED = ("failure", "cancelled", "timed_out")
DEPENDENCY = "dependency-download"


def seconds(a: str | None, b: str | None) -> float | None:
    ta, tb = parse_ts(a), parse_ts(b)
    if ta is None or tb is None:
        return None
    return (tb - ta).total_seconds()


def step_seconds(step: dict) -> float:
    return seconds(step.get("started_at"), step.get("completed_at")) or 0.0


def is_cache_step(name: str, cache_steps: list[str]) -> bool:
    base = name[len("Post "):] if name.startswith("Post ") else name
    return base in cache_steps


def job_metrics(job: dict, variant: str, telemetry: dict, settings: dict, aggregator: str) -> dict:
    cache_steps = settings.get("cache_steps", {}).get(variant, [])
    exec_s = seconds(job.get("started_at"), job.get("completed_at"))
    measurement = sum(step_seconds(s) for s in job["steps"] if (s.get("name") or "").startswith(MEASUREMENT_PREFIX))
    cache = sum(step_seconds(s) for s in job["steps"] if is_cache_step(s.get("name") or "", cache_steps))
    net = exec_s - measurement if exec_s is not None else None
    m = {
        "job": job.get("job") or job["name"],
        "conclusion": job["conclusion"],
        "queue_s": seconds(job.get("created_at"), job.get("started_at")),
        "exec_s": exec_s,
        "measurement_s": measurement,
        "net_s": net,
        "cache_s": net if job.get("job") == aggregator else cache,
        "http_429": (job.get("log") or {}).get("http_429"),
        "scan_urls": (job.get("log") or {}).get("scan_urls", []),
        "failure_class": job.get("failure_class"),
    }
    t = telemetry.get(m["job"]) or {}
    if "invocations" in t:
        outcomes = {}
        for inv in t["invocations"]:
            for k, n in inv["outcomes"].items():
                outcomes[k] = outcomes.get(k, 0) + n
        m["tasks"] = outcomes
        deps = t.get("deps", {})
        if "begin" in deps and "end" in deps:
            m["dep_files_added"] = deps["end"]["files"] - deps["begin"]["files"]
            m["dep_bytes_added"] = deps["end"]["bytes"] - deps["begin"]["bytes"]
        outputs = (t.get("job") or {}).get("cacheOutputs") or {}
        if "dependency-gc-due" in outputs:
            m["gc_due"] = outputs["dependency-gc-due"]
    elif t.get("missing"):
        m["telemetry_missing"] = t["missing"]
    else:
        m["telemetry_missing"] = "no artifact"
    return m


def critical_path(jobs: dict[str, float], needs: dict[str, list[str]]) -> float | None:
    memo: dict[str, float] = {}

    def longest(j: str) -> float:
        if j not in memo:
            memo[j] = jobs[j] + max((longest(n) for n in needs.get(j, []) if n in jobs), default=0.0)
        return memo[j]

    return max((longest(j) for j in jobs), default=None)


def load_runs(data_dir: Path) -> list[dict]:
    root = data_dir / "runs"
    return [json.loads(f.read_text()) for f in sorted(root.glob("*/*.json"))] if root.exists() else []


def controller_reruns(data_dir: Path) -> Counter:
    """Reruns the controller started, per (variant, run_id): rerun intents without an error row."""
    p = data_dir / "actions.jsonl"
    rows = [json.loads(x) for x in p.read_text().splitlines() if x.strip()] if p.exists() else []
    reruns = [r for r in rows if r.get("type") in ("rerun_failed", "rerun_job")]
    key = lambda r: (r.get("variant"), r.get("run_id"), r.get("attempt"), r.get("type"))
    errors = {key(r) for r in reruns if r.get("phase") == "error"}
    return Counter((r.get("variant"), r.get("run_id")) for r in reruns if r.get("phase") == "intent" and key(r) not in errors)


def ran_in_attempt(job: dict, rec: dict, first: bool) -> bool:
    if job.get("conclusion") == "skipped" or not job.get("started_at"):
        return False
    started, run_started = parse_ts(job["started_at"]), parse_ts(rec["run"].get("run_started_at"))
    return first or run_started is None or started >= run_started


def failure_cause(job: dict, dependency_patterns: list[str]) -> str:
    if job.get("failure_class") == "maven-central-429":
        return DEPENDENCY
    lines = (job.get("log") or {}).get("infrastructure_lines", [])
    return DEPENDENCY if any(re.search(p, line) for p in dependency_patterns for line in lines) else "other"


def rerun_metrics(attempts: dict[int, dict], controller: int, dependency_patterns: list[str], overrides: dict | None = None) -> dict:
    """Extra work of one run: reruns, their runner time and causes, waits and the delay until success."""
    order = sorted(attempts)
    first, final = attempts[order[0]], attempts[order[-1]]
    reruns = order[-1] - order[0]
    rerun_exec = failed_exec = 0.0
    failed_by_cause, reruns_by_cause = Counter(), Counter()
    waits = []
    overrides = overrides or {}

    def cause(j: dict, rec: dict) -> str:
        return overrides.get(f"{rec['variant']}/{rec['run_id']}/{rec['attempt']}") or failure_cause(j, dependency_patterns)

    for i, k in enumerate(order):
        rec = attempts[k]
        for j in rec["jobs"]:
            if not ran_in_attempt(j, rec, i == 0):
                continue
            exec_s = seconds(j.get("started_at"), j.get("completed_at")) or 0.0
            if i > 0:
                rerun_exec += exec_s
            if j["conclusion"] in FAILED:
                failed_exec += exec_s
                failed_by_cause[cause(j, rec)] += exec_s
        if i > 0:
            prev = attempts[order[i - 1]]
            failed = [j for j in prev["jobs"] if j["conclusion"] in FAILED]
            causes = {cause(j, prev) for j in failed}
            reruns_by_cause[DEPENDENCY if DEPENDENCY in causes else "other"] += k - order[i - 1]
            waits.append(seconds(prev["run"].get("updated_at"), rec["run"].get("run_started_at")))
    succeeded = final["run"].get("conclusion") == "success"
    by_controller = min(controller, reruns)
    return {
        "reruns": reruns,
        "reruns_controller": by_controller,
        "reruns_manual": reruns - by_controller,
        "reruns_by_cause": dict(reruns_by_cause),
        "rerun_exec_s": rerun_exec,
        "failed_exec_s": failed_exec,
        "failed_exec_s_by_cause": dict(failed_by_cause),
        "rerun_wait_s": sum(waits) if waits and None not in waits else None,
        "delay_to_success_s": seconds(first["run"].get("updated_at"), final["run"].get("updated_at")) if reruns and succeeded else None,
    }


def load_phase_sidecar(data_dir: Path, rec: dict) -> dict:
    p = data_dir / "phases" / rec["variant"] / f"{rec['run_id']}-a{rec['attempt']}.json"
    return json.loads(p.read_text())["jobs"] if p.exists() else {}


def phase_mode(job: str, telemetry: dict, aggregator: str) -> str:
    if job == aggregator:
        return "aggregator"
    outputs = ((telemetry.get(job) or {}).get("job") or {}).get("cacheOutputs") or {}
    return "read-only" if outputs.get("read-only") == "true" else "worker"


def phase_rows_of(rec: dict, data_dir: Path, aggregator: str, base: dict) -> list[dict]:
    sidecar = None
    rows = []
    for j in rec["jobs"]:
        if j["conclusion"] != "success":
            continue
        job = j.get("job") or j["name"]
        phases = (j.get("log") or {}).get("mammoth_phases")
        if phases is None and rec.get("collector_version", 1) < 2:
            sidecar = load_phase_sidecar(data_dir, rec) if sidecar is None else sidecar
            phases = sidecar.get(job)
        if not isinstance(phases, list):
            continue
        mode = phase_mode(job, rec.get("telemetry", {}), aggregator)
        rows += [{**base, "job": job, "mode": mode, "phase": ph["phase"], "attrs": ph["attrs"], "s": ph["s"], "outcome": ph["outcome"]} for ph in phases]
    return rows


def build_rows(plan: dict, data_dir: Path, phase_rows: list[dict] | None = None) -> tuple[list[dict], list[dict]]:
    settings = plan["settings"]
    aggregator = plan["jobs"].get("aggregator")
    needs = {jid: j["needs"] for jid, j in plan["workflow"]["jobs"].items()}
    campaign_settings = plan.get("campaign_settings", {})
    dependency_patterns = settings.get("dependency_failure_patterns", [])
    cause_overrides = settings.get("failure_cause_overrides", {})
    by_controller = controller_reruns(data_dir)
    by_attempt = {}
    plan_sha = {(v, event_key(e)): sha for e in plan["events"] for v, sha in e.get("sha", {}).items()}
    for rec in load_runs(data_dir):
        # runs of a replay restarted with a rebuilt plan don't count
        if rec.get("sha") and rec["sha"] != plan_sha.get((rec["variant"], rec["event"]), rec["sha"]):
            continue
        by_attempt.setdefault((rec["variant"], rec["event"]), {})[rec["attempt"]] = rec

    job_rows, run_rows = [], []
    main_seen = Counter()
    for e in plan["events"]:
        if e["type"] == "gate":
            continue
        key = event_key(e)
        campaign = e["campaign"]
        flags = []
        if campaign == "smoke":
            flags.append("smoke")
        elif e["type"] in ("seed", "main"):
            if main_seen[campaign] < campaign_settings.get(campaign, {}).get("warmup_events", settings.get("warmup_events", 3)):
                flags.append("warm-up")
            main_seen[campaign] += 1
        for v in plan["variants"]:
            attempts = by_attempt.get((v, key), {})
            if not attempts:
                run_rows.append({"event": key, "campaign": campaign, "event_type": e["type"], "variant": v, "missing": "not collected", "flags": flags})
                continue
            first = attempts[min(attempts)]
            final = attempts[max(attempts)]
            metrics = [job_metrics(j, v, first.get("telemetry", {}), settings, aggregator) for j in first["jobs"] if j["conclusion"] != "skipped"]
            rerun_jobs = sorted({m["job"] for m in metrics if m["conclusion"] != "success"})
            if phase_rows is not None:
                phase_rows += phase_rows_of(first, data_dir, aggregator, {"event": key, "campaign": campaign, "variant": v, "run_id": first["run_id"], "flags": list(flags)})
            for m in metrics:
                job_rows.append({"event": key, "event_type": e["type"], "variant": v, "run_id": first["run_id"], "attempt": first["attempt"], **m})
            # each job's last successful execution; later attempts' jobs that ran in them are added to the job rows
            succeeded = {m["job"]: m for m in metrics if m["conclusion"] == "success"}
            for k in sorted(attempts)[1:]:
                rec = attempts[k]
                for j in rec["jobs"]:
                    if ran_in_attempt(j, rec, False):
                        m = job_metrics(j, v, rec.get("telemetry", {}), settings, aggregator)
                        job_rows.append({"event": key, "event_type": e["type"], "variant": v, "run_id": rec["run_id"], "attempt": k, **m})
                        if m["conclusion"] == "success":
                            succeeded[m["job"]] = m
            done = final["run"].get("conclusion") == "success"
            ok_all = {j: m["net_s"] for j, m in succeeded.items() if m["net_s"] is not None}
            ok = {m["job"]: m["net_s"] for m in metrics if m["conclusion"] == "success" and m["net_s"] is not None}
            row_flags = list(flags) + (["rerun"] if rerun_jobs else [])
            gc_due = sum(1 for m in metrics if str(m.get("gc_due")) == "true")
            run_rows.append({
                "event": key,
                "campaign": campaign,
                "event_type": e["type"],
                "variant": v,
                "run_id": first["run_id"],
                "attempts": len(attempts),
                "final_conclusion": final["run"]["conclusion"],
                "total_exec_s": sum(ok.values()) if not rerun_jobs else None,
                "critical_path_s": critical_path(ok, needs) if not rerun_jobs else None,
                "cache_s": sum(m["cache_s"] for m in metrics if m["conclusion"] == "success") if not rerun_jobs else None,
                "success_total_exec_s": sum(ok_all.values()) if done else None,
                "success_critical_path_s": critical_path(ok_all, needs) if done else None,
                "success_cache_s": sum(m["cache_s"] for m in succeeded.values()) if done else None,
                "measurement_s": sum(m["measurement_s"] for m in metrics),
                "jobs": len(metrics),
                "rerun_jobs": rerun_jobs,
                "failure_classes": sorted({f["class"] for a in attempts.values() for f in a.get("failures", [])}),
                "tasks": _sum_tasks(metrics),
                "dep_files_added": _sum_opt(m.get("dep_files_added") for m in metrics),
                "http_429": _sum_opt(m.get("http_429") for m in metrics),
                "gc_due_jobs": gc_due,
                "scan_urls": [u for m in metrics for u in m["scan_urls"]],
                "flags": row_flags,
                **rerun_metrics(attempts, by_controller[(v, first["run_id"])], dependency_patterns, cause_overrides),
            })
    return job_rows, run_rows


def _sum_tasks(metrics: list[dict]) -> dict:
    out = {}
    for m in metrics:
        for k, n in (m.get("tasks") or {}).items():
            out[k] = out.get(k, 0) + n
    return out


def _sum_opt(values) -> int | None:
    vals = [v for v in values if v is not None]
    return sum(vals) if vals else None


SCORED = "scored"
SUMMARY_METRICS = ("total_exec_s", "critical_path_s", "cache_s", "success_total_exec_s", "success_critical_path_s", "success_cache_s")


def campaign_label(campaign: str, label: str) -> str:
    """Results of campaigns after the scored one (e.g. a probe of another Mammoth release) are shown apart."""
    return label if campaign == SCORED else f"{campaign} {label}"


def summarize_phases(phase_rows: list[dict]) -> list[dict]:
    """Median phase time per (mode, phase, attrs) over unflagged runs; durations in seconds."""
    groups = {}
    for r in phase_rows:
        if not r["flags"]:
            groups.setdefault((r["variant"], campaign_label(r["campaign"], r["mode"]), r["phase"], r["attrs"]), []).append(r["s"])
    out = [{"variant": v, "mode": m, "phase": ph, "attrs": a, "n": len(x), "median_s": statistics.median(x), "max_s": max(x)} for (v, m, ph, a), x in groups.items()]
    return sorted(out, key=lambda r: (r["variant"], r["mode"], -r["median_s"]))


def summarize(plan: dict, run_rows: list[dict]) -> dict:
    variants = list(plan["variants"])
    groups = {}
    campaigns = [c for c in dict.fromkeys(r["campaign"] for r in run_rows) if c != "smoke"]
    for campaign in campaigns:
        for group in ("main", "pr"):
            types = ("seed", "main") if group == "main" else ("pr",)
            if campaign != SCORED and not any(r["campaign"] == campaign and r["event_type"] in types for r in run_rows):
                continue
            for metric in SUMMARY_METRICS:
                # success_* metrics include runs that needed reruns
                excluded = {"rerun"} if metric.startswith("success_") else set()
                for v in variants:
                    vals = [r[metric] for r in run_rows if r["campaign"] == campaign and r["variant"] == v and r["event_type"] in types and not set(r["flags"]) - excluded and r.get(metric) is not None]
                    groups.setdefault(campaign_label(campaign, group), {}).setdefault(metric, {})[v] = {"n": len(vals), "median": statistics.median(vals) if vals else None}
    return {"groups": groups, "reruns": summarize_reruns(variants, run_rows), "variants": variants}


def summarize_job_pairs(plan: dict, job_rows: list[dict], run_rows: list[dict]) -> dict:
    """Per group, the sums of the same jobs' successful executions in both variants, and their ratios."""
    variants = list(plan["variants"])
    runs = {(r["event"], r["variant"]): r for r in run_rows if "missing" not in r}
    succeeded = {}
    for j in sorted(job_rows, key=lambda j: j["attempt"]):
        if j["conclusion"] == "success" and j["net_s"] is not None:
            succeeded[(j["event"], j["job"], j["variant"])] = j
    out = {}
    for event, job in dict.fromkeys((e, jb) for e, jb, _ in succeeded):
        rows = [runs.get((event, v)) for v in variants]
        pair = [succeeded.get((event, job, v)) for v in variants]
        if None in rows or None in pair or rows[0]["campaign"] == "smoke" or set(rows[0]["flags"] + rows[1]["flags"]) - {"rerun"}:
            continue
        group = "main" if rows[0]["event_type"] in ("seed", "main") else "pr"
        g = out.setdefault(campaign_label(rows[0]["campaign"], group), {"pairs": 0, **{m: {v: 0.0 for v in variants} for m in ("net_s", "cache_s")}})
        g["pairs"] += 1
        for m in ("net_s", "cache_s"):
            for v, x in zip(variants, pair):
                g[m][v] += x[m]
    for g in out.values():
        for m in ("net_s", "cache_s"):
            a, b = (g[m][v] for v in variants)
            g[m]["ratio"] = b / a if a else None
    return out


def summarize_reruns(variants: list[str], run_rows: list[dict]) -> dict:
    """Extra work per variant over all collected scored runs, warm-up and flagged ones included."""
    out = {}
    for v in variants:
        rows = [r for r in run_rows if r["variant"] == v and "missing" not in r and r["campaign"] == SCORED]
        by_cause, failed_by_cause = Counter(), Counter()
        for r in rows:
            by_cause.update(r["reruns_by_cause"])
            failed_by_cause.update(r["failed_exec_s_by_cause"])
        out[v] = {
            "runs": len(rows),
            "runs_with_reruns": sum(1 for r in rows if r["reruns"]),
            "runs_not_succeeded": sum(1 for r in rows if r["final_conclusion"] != "success"),
            **{k: sum(r[k] for r in rows) for k in ("reruns", "reruns_controller", "reruns_manual", "rerun_exec_s", "failed_exec_s")},
            "reruns_by_cause": dict(by_cause),
            "failed_exec_s_by_cause": dict(failed_by_cause),
            "rerun_wait_s": _sum_opt(r["rerun_wait_s"] for r in rows),
            "delay_to_success_s": _sum_opt(r["delay_to_success_s"] for r in rows),
        }
    return out


def write_report(plan: dict, data_dir: Path, out_dir: Path) -> dict:
    phase_rows = []
    job_rows, run_rows = build_rows(plan, data_dir, phase_rows)
    summary = summarize(plan, run_rows)
    summary["job_pairs"] = summarize_job_pairs(plan, job_rows, run_rows)
    summary["mammoth_phases"] = summarize_phases(phase_rows)
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_csv(out_dir / "jobs.csv", job_rows)
    _write_csv(out_dir / "runs.csv", run_rows)
    _write_csv(out_dir / "phases.csv", phase_rows)
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    (out_dir / "index.html").write_text(render_html(plan, run_rows, summary, data_dir))
    return summary


def _write_csv(path: Path, rows: list[dict]) -> None:
    keys = []
    for r in rows:
        keys += [k for k in r if k not in keys]
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        for r in rows:
            w.writerow({k: json.dumps(v) if isinstance(v, (list, dict)) else v for k, v in r.items()})


def _fmt(v) -> str:
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v / 60:.1f} min" if v >= 60 else f"{v:.0f} s"
    return html.escape(str(v))


def _ratio(v) -> str:
    return "—" if v is None else f"{v:.2f}"


def render_html(plan: dict, run_rows: list[dict], summary: dict, data_dir: Path) -> str:
    variants = summary["variants"]
    rep = set(plan["settings"].get("representative_events", []))
    first_sweep = next((r["event"] for r in run_rows if r.get("gc_due_jobs") and r["campaign"] == SCORED), None)
    if first_sweep:
        rep.add(first_sweep)
    rows = []
    by_event = {}
    for r in run_rows:
        by_event.setdefault(r["event"], {})[r["variant"]] = r
    for key, vr in by_event.items():
        cells = [f"<td>{html.escape(key)}</td>"]
        flags = sorted({f for r in vr.values() for f in r.get("flags", [])})
        for metric in ("total_exec_s", "critical_path_s", "cache_s"):
            vals = [vr.get(v, {}).get(metric) for v in variants]
            cells += [f"<td class=n>{_fmt(x)}</td>" for x in vals]
            delta = vals[1] - vals[0] if None not in vals else None
            cells.append(f"<td class=n>{'—' if delta is None else ('+' if delta >= 0 else '−') + _fmt(abs(delta))}</td>")
        for v in variants:
            t = vr.get(v, {}).get("tasks") or {}
            cells.append(f"<td class=n>{t.get('from-cache', '—')}/{t.get('executed', '—')}</td>")
        cells.append(f"<td>{html.escape(', '.join(flags))}</td>")
        scans = ""
        if key in rep:
            scans = " ".join(f"<a href='{html.escape(u)}'>{v[0]}</a>" for v in variants for u in vr.get(v, {}).get("scan_urls", []))
        cells.append(f"<td>{scans}</td>")
        rows.append("<tr>" + "".join(cells) + "</tr>")
    med = []
    for group, metrics in summary["groups"].items():
        for metric, per in metrics.items():
            med.append(f"<tr><td>{group}</td><td>{metric}</td>" + "".join(f"<td class=n>{_fmt(per[v]['median'])} (n={per[v]['n']})</td>" for v in variants) + "</tr>")
    pairs = [
        f"<tr><td>{group}</td><td class=n>{g['pairs']}</td>"
        + "".join(f"<td class=n>{_fmt(g[m][v])}</td>" for m in ("net_s", "cache_s") for v in variants)
        + "".join(f"<td class=n>{_ratio(g[m]['ratio'])}</td>" for m in ("net_s", "cache_s"))
        + "</tr>"
        for group, g in summary.get("job_pairs", {}).items()
    ]
    usage = []
    for v in variants:
        p = data_dir / "usage" / f"{v}.jsonl"
        samples = [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []
        peak = max((s["cache_bytes"] for s in samples), default=None)
        usage.append(f"<tr><td>{v}</td><td class=n>{'—' if peak is None else f'{peak / 1e9:.2f} GB'}</td><td class=n>{len(samples)}</td></tr>")
    rr = summary["reruns"]
    rerun_metrics_shown = [
        ("runs", "runs"), ("runs with reruns", "runs_with_reruns"), ("runs not succeeded", "runs_not_succeeded"),
        ("reruns", "reruns"), ("by the controller", "reruns_controller"), ("manual", "reruns_manual"),
        ("runner time of rerun jobs", "rerun_exec_s"), ("runner time of failed jobs", "failed_exec_s"),
        ("wait before reruns", "rerun_wait_s"), ("delay until success", "delay_to_success_s"),
    ]
    reruns = [f"<tr><td>{label}</td>" + "".join(f"<td class=n>{_fmt(rr[v][k])}</td>" for v in variants) + "</tr>" for label, k in rerun_metrics_shown]
    for label, k, fmt in (("reruns", "reruns_by_cause", str), ("runner time of failed jobs", "failed_exec_s_by_cause", float)):
        for cause in sorted({c for v in variants for c in rr[v][k]}):
            reruns.append(f"<tr><td>{label}, {cause}</td>" + "".join(f"<td class=n>{_fmt(fmt(rr[v][k].get(cause, 0)))}</td>" for v in variants) + "</tr>")
    phases = [
        f"<tr><td>{html.escape(r['mode'])}</td><td>{html.escape(r['phase'])}</td><td>{html.escape(r['attrs'])}</td>"
        f"<td class=n>{r['n']}</td><td class=n>{_fmt(float(r['median_s']))}</td><td class=n>{_fmt(float(r['max_s']))}</td></tr>"
        for r in summary.get("mammoth_phases", []) if r["median_s"] >= 1
    ]
    head = "".join(f"<th>{m} {v}</th>" for m in ("exec", "crit", "cache") for v in [*variants, "Δ"])
    return f"""<!doctype html>
<html lang=en><head><meta charset=utf-8><meta name=viewport content="width=device-width, initial-scale=1">
<title>Replay report</title>
<style>
:root {{ --bg:#fff; --fg:#1b1b1b; --muted:#666; --line:#ddd; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#161616; --fg:#e8e8e8; --muted:#999; --line:#333; }} }}
body {{ background:var(--bg); color:var(--fg); font:14px/1.4 system-ui, sans-serif; margin:16px; }}
table {{ border-collapse:collapse; margin:12px 0; }} td, th {{ border-bottom:1px solid var(--line); padding:3px 8px; text-align:left; }}
td.n {{ text-align:right; font-variant-numeric:tabular-nums; }} .muted {{ color:var(--muted); }} .wrap {{ overflow-x:auto; }}
</style></head><body>
<h1>Replay report: {html.escape(plan['profile'])}</h1>
<p class=muted>Variants: {', '.join(variants)} (Δ = {variants[1]} − {variants[0]}). Execution time excludes queue time and replay telemetry steps.
Rows with flags are excluded from medians. Tasks column: from-cache/executed. Missing values are shown as —.</p>
<h2>Medians</h2><table><tr><th>group</th><th>metric</th>{''.join(f'<th>{v}</th>' for v in variants)}</tr>{''.join(med)}</table>
<p class=muted>success_* medians take each job's successful execution, from a later attempt if it needed a rerun,
so they include runs flagged "rerun"; the other medians take clean first attempts only.</p>
<h2>Job pairs</h2>
<p class=muted>The same job of the same event, successful in both variants (from whichever attempt), warm-up excluded.
Ratio = {variants[1]} ÷ {variants[0]}.</p>
<table><tr><th>group</th><th>pairs</th>{''.join(f'<th>{m} {v}</th>' for m in ('exec', 'cache') for v in variants)}<th>exec ratio</th><th>cache ratio</th></tr>{''.join(pairs)}</table>
<h2>Events</h2><div class=wrap><table><tr><th>event</th>{head}{''.join(f'<th>tasks {v}</th>' for v in variants)}<th>flags</th><th>scans</th></tr>
{''.join(rows)}</table></div>
<h2>Reruns and wasted runner time</h2>
<p class=muted>All collected scored runs, warm-up and flagged ones included. Manual = reruns the controller didn't start.
Runner time is job execution time. Delay until success = from the end of the first attempt to the end of the successful one.</p>
<table><tr><th>metric</th>{''.join(f'<th>{v}</th>' for v in variants)}</tr>{''.join(reruns)}</table>
<h2>Mammoth phases</h2>
<p class=muted>Mammoth's own phase timings ("Mammoth: Finished …") of successful first-attempt jobs in unflagged runs, median ≥ 1 s.
Phases nest, so their times don't add up. All phases: phases.csv.</p>
<div class=wrap><table><tr><th>mode</th><th>phase</th><th>attributes</th><th>n</th><th>median</th><th>max</th></tr>{''.join(phases)}</table></div>
<h2>Cache storage</h2><table><tr><th>variant</th><th>peak cache size</th><th>samples</th></tr>{''.join(usage)}</table>
</body></html>
"""
