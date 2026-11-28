"""Tests for the refresh/alert automation: newest-file ingestion, failure issues, data-output publishing.
Run from the repo root: python -m pytest tests/ -v
"""
import json
import os
import shutil
import subprocess
import sys
import urllib.error
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from src.ingestion import file_loader  # noqa: E402
import report_failure  # noqa: E402


# ---------------------------------------------------------------------------
# Ingestion picks the newest file in data/incoming/, else the fallback
# ---------------------------------------------------------------------------
def test_newest_incoming_file_wins(tmp_path, monkeypatch):
    monkeypatch.setattr(file_loader, "_git_commit_time", lambda p: None)  # plain folder, no git history
    old, new = tmp_path / "batch_a.csv", tmp_path / "batch_b.csv"
    old.write_text("x\n1\n"); new.write_text("x\n2\n")
    (tmp_path / "notes.txt").write_text("ignored")
    os.utime(old, (1_700_000_000, 1_700_000_000))
    os.utime(new, (1_800_000_000, 1_800_000_000))
    assert file_loader.resolve_source(tmp_path, Path("fallback.csv")) == new


def test_commit_time_beats_checkout_mtime(tmp_path, monkeypatch):
    a, b = tmp_path / "a.csv", tmp_path / "b.csv"
    a.write_text("x\n"); b.write_text("x\n")
    os.utime(a, (1_900_000_000, 1_900_000_000))  # newer mtime (e.g. checkout order) ...
    monkeypatch.setattr(file_loader, "_git_commit_time", lambda p: {"a.csv": 100, "b.csv": 200}[p.name])
    assert file_loader.resolve_source(tmp_path, Path("fallback.csv")) == b  # ... but b was committed later


def test_empty_or_missing_incoming_falls_back(tmp_path):
    (tmp_path / "empty").mkdir()
    assert file_loader.resolve_source(tmp_path / "empty", Path("fallback.csv")) == Path("fallback.csv")
    assert file_loader.resolve_source(tmp_path / "missing", Path("fallback.csv")) == Path("fallback.csv")


def test_cli_fails_with_nonzero_exit_on_bad_source(tmp_path):
    assert file_loader.main(["--source", str(tmp_path / "nope.csv"), "--output-dir", str(tmp_path)]) == 1


# ---------------------------------------------------------------------------
# Failure issue: create once, then update (no duplicates)
# ---------------------------------------------------------------------------
class FakeGitHub:
    def __init__(self, label_exists=False, jobs_error=False):
        self.issues, self.comments, self.labels, self.calls = [], [], set(), []
        if label_exists:
            self.labels.add(report_failure.LABEL)
        self.jobs_error = jobs_error

    def __call__(self, method, path, body=None):
        self.calls.append((method, path))
        if "/actions/runs/" in path:
            if self.jobs_error:
                raise urllib.error.URLError("api down")
            return {"jobs": [{"steps": [{"name": "Checkout Code", "conclusion": "success"},
                                        {"name": "Build and Test dbt Models (DuckDB)", "conclusion": "failure"},
                                        {"name": "Open or Update Failure Issue", "conclusion": None}]}]}
        if method == "GET" and "/issues?" in path:
            return [i for i in self.issues if i["state"] == "open" and report_failure.LABEL in i["labels"]]
        if method == "GET" and "/labels/" in path:
            if report_failure.LABEL not in self.labels:
                raise urllib.error.HTTPError(path, 404, "Not Found", None, None)
            return {"name": report_failure.LABEL}
        if method == "POST" and path.endswith("/labels"):
            self.labels.add(body["name"]); return body
        if method == "POST" and path.endswith("/issues"):
            issue = {"number": len(self.issues) + 1, "state": "open", **body}
            self.issues.append(issue); return issue
        if method == "PATCH":
            number = int(path.rsplit("/", 1)[1])
            next(i for i in self.issues if i["number"] == number).update(body); return {}
        if method == "POST" and path.endswith("/comments"):
            self.comments.append(body["body"]); return {}
        raise AssertionError(f"unexpected call {method} {path}")


@pytest.fixture
def actions_env(monkeypatch, tmp_path):
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "1")
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
    monkeypatch.setenv("GITHUB_SHA", "abcdef1234567")
    monkeypatch.delenv("STEPS_JSON", raising=False)


def test_first_failure_creates_issue_then_updates_instead_of_duplicating(actions_env, monkeypatch, capsys):
    gh = FakeGitHub()
    monkeypatch.setenv("GITHUB_RUN_ID", "101")
    assert report_failure.main(["issue"], api=gh) == 0
    assert len(gh.issues) == 1 and report_failure.LABEL in gh.labels
    issue = gh.issues[0]
    assert issue["title"] == "Pipeline failure: run 101"
    assert "Build and Test dbt Models (DuckDB)" in issue["body"]
    assert "https://github.com/owner/repo/actions/runs/101" in issue["body"]

    monkeypatch.setenv("GITHUB_RUN_ID", "102")
    assert report_failure.main(["issue"], api=gh) == 0
    assert len(gh.issues) == 1                                   # no duplicate
    assert gh.issues[0]["title"] == "Pipeline failure: run 102"  # retitled with the latest run ID
    assert len(gh.comments) == 1 and "actions/runs/102" in gh.comments[0]


def test_failed_steps_fall_back_to_steps_context(actions_env, monkeypatch):
    gh = FakeGitHub(label_exists=True, jobs_error=True)
    monkeypatch.setenv("GITHUB_RUN_ID", "103")
    monkeypatch.setenv("STEPS_JSON", json.dumps({"ingest": {"outcome": "failure"}, "install": {"outcome": "success"}}))
    report_failure.main(["issue"], api=gh)
    assert "`ingest`" in gh.issues[0]["body"]


def test_record_writes_failed_workflow_row(actions_env, monkeypatch, tmp_path):
    import src.quality.tests as audit
    monkeypatch.setattr(audit, "AUDIT_DIR", tmp_path)
    monkeypatch.setattr(audit, "AUDIT_RUNS_PATH", str(tmp_path / "runs.csv"))
    monkeypatch.setattr(audit, "AUDIT_CHECKS_PATH", str(tmp_path / "checks.csv"))
    monkeypatch.setenv("GITHUB_RUN_ID", "104")
    report_failure.main(["record"], api=FakeGitHub())
    row = (tmp_path / "runs.csv").read_text().splitlines()[-1]
    assert row.startswith("104,WORKFLOW,FAILED,") and "Build and Test dbt Models (DuckDB)" in row


# ---------------------------------------------------------------------------
# Publishing: only gold Parquet + audit CSV, one orphan commit, force-updated
# ---------------------------------------------------------------------------
@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_publish_only_allowed_files_as_single_commit(tmp_path):
    work, remote = tmp_path / "work", tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    for rel, content in {
        "data/gold/a.parquet": b"PAR1", "data/audit/pipeline_runs.csv": b"run_id\n",
        "data/warehouse.duckdb": b"db", "data/bronze/sampledataset.csv": b"src",
        "data/bronze/bronze_raw_landing.csv": b"raw", "dbt/target/run_results.json": b"{}",
        "data/incoming/new.csv": b"x", "README.md": b"readme",
    }.items():
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_bytes(content)
    git = lambda *a: subprocess.run(["git", "-C", str(work), *a], check=True, capture_output=True, text=True)  # noqa: E731
    git("init", "-q"); git("add", "-A")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
    git("remote", "add", "origin", str(remote))
    script = REPO_ROOT / "scripts" / "publish_data_output.sh"

    for _ in range(2):
        subprocess.run(["bash", str(script)], cwd=work, check=True, capture_output=True)

    files = subprocess.run(["git", "--git-dir", str(remote), "ls-tree", "-r", "--name-only", "data-output"],
                           check=True, capture_output=True, text=True).stdout.split()
    assert files == ["data/audit/pipeline_runs.csv", "data/gold/a.parquet"]
    count = subprocess.run(["git", "--git-dir", str(remote), "rev-list", "--count", "data-output"],
                           check=True, capture_output=True, text=True).stdout.strip()
    assert count == "1"
    assert git("status", "--porcelain").stdout == ""  # working tree and index untouched
