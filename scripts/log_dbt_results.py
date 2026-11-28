"""
Log the results of the last `dbt build` to data/audit/ without Airflow.

Usage (from anywhere, after `cd dbt && dbt build`):
    python scripts/log_dbt_results.py [path/to/dbt/target]

- Each dbt node (model, test, hook) becomes a row in data/audit/data_quality_checks.csv
  (status PASS / WARN / SKIPPED / FAIL, real dbt node names).
- One row is added to data/audit/pipeline_runs.csv with layer DBT_BUILD and status
  SUCCESS or FAILED.
- run_id is dbt's invocation_id, so running this twice for the same build does not
  create duplicate rows.
- Exit code: 0 when logged (even if dbt had failures; dbt's own exit code reports those),
  1 when run_results.json is missing.
"""
import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import pandas as pd  # noqa: E402

from src.quality.tests import (  # noqa: E402
    AUDIT_RUNS_PATH,
    initialize_audit_tables,
    log_dbt_test_results,
    log_pipeline_run,
)

LAYER = "DBT_BUILD"
FAILED_DBT_STATUSES = {"error", "fail", "runtime error"}


def _write_github_output(name: str, value: str) -> None:
    """Expose a step output when running in GitHub Actions (no-op locally)."""
    output_file = os.environ.get("GITHUB_OUTPUT")
    if output_file:
        with open(output_file, "a") as f:
            f.write(f"{name}={value}\n")


def main(target_dir: Path) -> int:
    initialize_audit_tables()
    results_file = target_dir / "run_results.json"

    if not results_file.exists():
        _write_github_output("failed_checks", "false")  # no dbt results, so no quality checks to investigate
        now = datetime.now(timezone.utc).isoformat()
        log_pipeline_run(str(uuid.uuid4()), LAYER, "FAILED", now,
                         f"run_results.json not found in {target_dir}")
        print(f"No run_results.json in {target_dir}; logged a FAILED run.", file=sys.stderr)
        return 1

    data = json.loads(results_file.read_text())
    run_id = data["metadata"]["invocation_id"]

    failed_nodes = sorted(
        r["unique_id"].split(".")[2] if r["unique_id"].count(".") >= 2 else r["unique_id"]
        for r in data.get("results", [])
        if str(r.get("status", "")).lower() in FAILED_DBT_STATUSES
    )
    _write_github_output("failed_checks", "true" if failed_nodes else "false")

    already_logged = pd.read_csv(AUDIT_RUNS_PATH, dtype=str)["run_id"].eq(run_id).any()
    if already_logged:
        print(f"dbt invocation {run_id} is already in the audit log; nothing to do.")
        return 0

    generated_at = datetime.fromisoformat(data["metadata"]["generated_at"].replace("Z", "+00:00"))
    started_at = (generated_at - timedelta(seconds=float(data.get("elapsed_time", 0)))).isoformat()

    log_dbt_test_results(run_id, str(target_dir), LAYER)
    log_pipeline_run(
        run_id,
        LAYER,
        "FAILED" if failed_nodes else "SUCCESS",
        started_at,
        f"Failed dbt nodes: {', '.join(failed_nodes)}" if failed_nodes else "",
    )
    print(f"Logged dbt invocation {run_id}: {len(data.get('results', []))} nodes, "
          f"{len(failed_nodes)} failed.")
    return 0


if __name__ == "__main__":
    target = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else REPO_ROOT / "dbt" / "target"
    sys.exit(main(target))
