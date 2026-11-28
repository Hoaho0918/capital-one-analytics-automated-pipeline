"""
Report a failed pipeline run (used by .github/workflows/run_pipeline.yml with `if: failure()`).

Commands:
  record   append a WORKFLOW / FAILED row to data/audit/pipeline_runs.csv (feeds the dashboard banner)
  issue    open a GitHub issue for the failure, or update the existing open one (no duplicates)

Issue behaviour: at most one open issue carries the `pipeline-failure` label. If one is open,
its title is changed to the latest failing run ID and a comment with the details is added;
otherwise a new issue is created. Title: "Pipeline failure: run <run_id>".

Environment (set by GitHub Actions): GITHUB_TOKEN, GITHUB_REPOSITORY, GITHUB_RUN_ID,
GITHUB_RUN_ATTEMPT, GITHUB_SERVER_URL, GITHUB_API_URL, GITHUB_SHA.
Optional: STEPS_JSON (the workflow's `toJSON(steps)`), used when the jobs API is unavailable.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

LABEL = "pipeline-failure"
TITLE_PREFIX = "Pipeline failure: run "

Api = Callable[[str, str, Optional[dict]], object]


def github_api(method: str, path: str, body: Optional[dict] = None) -> object:
    """Minimal GitHub REST client using the workflow's GITHUB_TOKEN (never logged)."""
    base = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    request = urllib.request.Request(
        base + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = response.read()
    return json.loads(payload) if payload else None


def run_context() -> dict:
    env = os.environ
    repo, run_id = env["GITHUB_REPOSITORY"], env["GITHUB_RUN_ID"]
    attempt = env.get("GITHUB_RUN_ATTEMPT", "1")
    server = env.get("GITHUB_SERVER_URL", "https://github.com")
    return {
        "repo": repo, "run_id": run_id, "attempt": attempt, "sha": env.get("GITHUB_SHA", "")[:7],
        "run_url": f"{server}/{repo}/actions/runs/{run_id}" + (f"/attempts/{attempt}" if attempt != "1" else ""),
    }


def failed_step_names(api: Api, ctx: dict, steps_json: Optional[str]) -> list[str]:
    """Names of failed steps from the jobs API; falls back to step ids from the `steps` context."""
    try:
        jobs = api("GET", f"/repos/{ctx['repo']}/actions/runs/{ctx['run_id']}/attempts/{ctx['attempt']}/jobs", None)
        names = [step["name"] for job in jobs.get("jobs", []) for step in job.get("steps", [])
                 if step.get("conclusion") == "failure"]
        if names:
            return names
    except Exception as exc:  # noqa: BLE001 - fall back below
        print(f"Jobs API unavailable ({type(exc).__name__}); using the steps context.", file=sys.stderr)
    if steps_json:
        steps = json.loads(steps_json)
        ids = [step_id for step_id, info in steps.items() if info.get("outcome") == "failure"]
        if ids:
            return ids
    return ["unknown step"]


def render_body(ctx: dict, failed: list[str]) -> str:
    when = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    steps = "\n".join(f"- `{name}`" for name in failed)
    return (f"The data pipeline failed.\n\n**Run:** {ctx['run_id']} (attempt {ctx['attempt']})\n"
            f"**Run URL:** {ctx['run_url']}\n**Commit:** {ctx['sha'] or 'unknown'}\n**Time:** {when}\n\n"
            f"**Failed step(s):**\n{steps}\n")


def open_or_update_issue(api: Api, ctx: dict, failed: list[str]) -> dict:
    repo = ctx["repo"]
    title = f"{TITLE_PREFIX}{ctx['run_id']}"
    body = render_body(ctx, failed)
    query = urllib.parse.urlencode({"state": "open", "labels": LABEL, "per_page": 100})
    issues = [i for i in api("GET", f"/repos/{repo}/issues?{query}", None)
              if "pull_request" not in i and i.get("title", "").startswith(TITLE_PREFIX)]
    if issues:
        existing = min(issues, key=lambda i: i["number"])  # the oldest open one is the canonical issue
        api("PATCH", f"/repos/{repo}/issues/{existing['number']}", {"title": title})
        api("POST", f"/repos/{repo}/issues/{existing['number']}/comments", {"body": body})
        return {"action": "updated", "number": existing["number"], "title": title}
    try:
        api("GET", f"/repos/{repo}/labels/{LABEL}", None)
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        api("POST", f"/repos/{repo}/labels", {"name": LABEL, "color": "d73a4a",
                                               "description": "Automated data pipeline failure"})
    created = api("POST", f"/repos/{repo}/issues", {"title": title, "body": body, "labels": [LABEL]})
    return {"action": "created", "number": created["number"], "title": title}


def record_failure(ctx: dict, failed: list[str]) -> None:
    from src.quality.tests import initialize_audit_tables, log_pipeline_run

    initialize_audit_tables()
    log_pipeline_run(ctx["run_id"], "WORKFLOW", "FAILED", datetime.now(timezone.utc).isoformat(),
                     f"Failed step(s): {', '.join(failed)} | {ctx['run_url']}")


def main(argv: list[str], api: Api = github_api) -> int:
    if len(argv) != 1 or argv[0] not in {"record", "issue"}:
        print("usage: report_failure.py record|issue", file=sys.stderr)
        return 2
    ctx = run_context()
    failed = failed_step_names(api, ctx, os.environ.get("STEPS_JSON"))
    if argv[0] == "record":
        record_failure(ctx, failed)
        print(f"Recorded workflow failure for run {ctx['run_id']}: {', '.join(failed)}")
    else:
        result = open_or_update_issue(api, ctx, failed)
        print(f"Issue #{result['number']} {result['action']}: {result['title']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
