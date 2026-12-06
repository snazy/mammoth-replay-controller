"""Read-only launch checks. Prints OK/WARN/FAIL lines; changes nothing."""

import re

MAMMOTH_REPO = "buildish-tooling/buildish-mammoth-cache"
MAMMOTH_USES = re.compile(rf"{re.escape(MAMMOTH_REPO)}/[^@\s]+@([0-9a-f]{{40}})")


def overlay_commits(plan: dict, variant: str) -> dict[str, str]:
    """One plan commit per overlay of the variant: the base one and each campaign's own."""
    own = set(plan["variants"][variant].get("campaign_overlay_trees", {}))
    out = {}
    for e in plan["events"]:
        if e["type"] in ("seed", "main"):
            out.setdefault(e["campaign"] if e["campaign"] in own else "base", e["sha"][variant])
    return out


def mammoth_commits(plan: dict, api, out: list) -> set[str]:
    """The Mammoth action commits the pushed workflows use, read from the replay repos."""
    shas = set()
    path = f".github/workflows/{plan['workflow']['file']}"
    for v, cfg in plan["variants"].items():
        for overlay, commit in overlay_commits(plan, v).items():
            text = api.file_at(cfg["repo"], commit, path)
            if text is None:
                out.append(("FAIL", f"{v}: {path} not readable at {commit[:10]} ({overlay} overlay)"))
                continue
            shas |= set(MAMMOTH_USES.findall(text))
    return shas


def preflight(plan: dict, api) -> list[tuple[str, str]]:
    out = []
    chain = {}
    for e in plan["events"]:
        if e["type"] in ("seed", "main"):
            for v, s in e["sha"].items():
                chain.setdefault(v, set()).add(s)
    for v, cfg in plan["variants"].items():
        repo = cfg["repo"]
        info = api.get_repo(repo)
        if info is None:
            out.append(("FAIL", f"{v}: {repo} not found or not accessible with this token"))
            continue
        out.append(("OK" if info.get("visibility") == "public" else "FAIL", f"{v}: {repo} visibility {info.get('visibility')}"))
        if info.get("archived"):
            out.append(("FAIL", f"{v}: {repo} is archived"))
        perms = info.get("permissions") or {}
        out.append(("OK" if perms.get("push") else "FAIL", f"{v}: token push permission {perms.get('push')}"))
        for feature in ("has_issues", "has_wiki", "has_projects"):
            if info.get(feature):
                out.append(("WARN", f"{v}: {feature} is enabled (not needed for the experiment)"))
        tags = api.matching_refs(repo, "tags/replay-staging")
        for ref, sha in plan["staging_refs"][v].items():
            out.append(("OK" if tags.get(ref) == sha else "FAIL", f"{v}: {ref} {'matches the plan' if tags.get(ref) == sha else f'is {tags.get(ref)}, plan expects {sha[:10]}'}"))
        main = api.get_ref(repo, "heads/main")
        if main is None:
            out.append(("WARN", f"{v}: main does not exist; push it at the root commit {plan['root'][:10]}"))
        elif main == plan.get("root"):
            out.append(("OK", f"{v}: main at the root commit (the controller moves it to the seed)"))
        else:
            out.append(("OK" if main in chain[v] else "FAIL", f"{v}: main at {main[:10]} {'is a plan commit' if main in chain[v] else 'is NOT a plan commit'}"))
        extra = [r for r in api.matching_refs(repo, "heads") if r != "refs/heads/main" and not r.startswith("refs/heads/replay/")]
        if extra:
            out.append(("WARN", f"{v}: unexpected branches: {', '.join(extra)}"))
    shas = mammoth_commits(plan, api, out)
    if not shas:
        out.append(("FAIL", f"no {MAMMOTH_REPO} action pinned by commit in the pushed workflows"))
    for sha in sorted(shas):
        out.append(("OK" if api.commit_exists(MAMMOTH_REPO, sha) else "FAIL", f"Mammoth action commit {sha[:10]} in {MAMMOTH_REPO}"))
    return out
