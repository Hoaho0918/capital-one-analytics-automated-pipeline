"""Tests for src/quality/investigator.py. Run from the repo root: python -m pytest tests/ -v"""
import json
import socket
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from src.quality import investigator as inv  # noqa: E402

SALT = "unit-test-salt"
RAW_CUSTOMER_ID = "2bfad44e-e5a1-4f34-9083-66ea0f5469fe"
RAW_ACCOUNT_ID = "c6937bed-8726-4dfa-b4e5-d4f4c4faf839"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv(inv.SALT_ENV_VAR, SALT)
    monkeypatch.delenv(inv.API_KEY_ENV_VAR, raising=False)


# ---------------------------------------------------------------------------
# Masking removes banned fields
# ---------------------------------------------------------------------------
def test_mask_rows_drops_banned_fields_and_hashes_ids():
    df = pd.DataFrame({
        "customer_id": [RAW_CUSTOMER_ID],
        "Customer Profile.address": ["32483 Miranda Rapid Suite 942"],
        "home_address": ["32483 Miranda Rapid Suite 942"],
        "employment_history": ['[{"sector": "Retail"}]'],
        "Customer Profile.employment_history": ['[{"sector": "Retail"}]'],
        "customer_age": [57],
        "Customer Profile.age": [57],
        "account_id": [uuid.UUID(RAW_ACCOUNT_ID)],  # DuckDB can return uuid.UUID objects
        "average_balance": [1234.5],                # "age" inside a word must NOT be dropped
        "amount": [10.0],
    })
    masked = mask = inv.mask_rows(df, SALT)

    assert not any(inv.is_banned_name(c) for c in masked.columns)
    assert "customer_id" not in masked.columns
    assert masked.loc[0, "customer_key"] == inv.salted_hash(RAW_CUSTOMER_ID, SALT)
    assert {"average_balance", "amount", "account_id"} <= set(mask.columns)

    rendered = masked.to_csv(index=False)
    assert RAW_CUSTOMER_ID not in rendered and RAW_ACCOUNT_ID not in rendered
    assert "Miranda" not in rendered and "Retail" not in rendered
    inv.assert_masked(rendered)


def test_mask_sql_removes_banned_lines_from_real_model():
    sql = (REPO_ROOT / "dbt/models/staging/stg_customer_profile.sql").read_text()
    masked = inv.mask_sql(sql, SALT)
    inv.assert_masked(masked)                      # no banned field left
    assert "occupation" in masked                  # unrelated lines kept
    assert "[line removed: references a masked PII column]" in masked


def test_build_prompt_contains_no_pii():
    samples = pd.DataFrame({
        "customer_id": [RAW_CUSTOMER_ID],
        "home_address": ["1 Secret Lane"],
        "customer_age": [44],
        "amount": [-5.0],
    })
    prompt = inv.build_prompt("unique_stg_x_amount", "dbt test `unique` on `stg_x` (column_name=amount)", 3,
                              samples, "", "stg_x", "select amount,\n  home_address\nfrom raw", SALT)
    assert "Secret Lane" not in prompt and RAW_CUSTOMER_ID not in prompt and "44" not in prompt
    assert inv.salted_hash(RAW_CUSTOMER_ID, SALT) in prompt
    inv.assert_masked(prompt)


def test_salt_changes_the_hash(monkeypatch):
    assert inv.salted_hash(RAW_CUSTOMER_ID, "a") != inv.salted_hash(RAW_CUSTOMER_ID, "b")


# ---------------------------------------------------------------------------
# assert_masked fails when a banned field is present
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("text", [
    "columns: home_address, amount",
    "Customer Profile.address",
    "employment_history",
    "Employment History",
    "customer_age",
    "Customer Profile.age",
    "AGE = 57",
    f"customer {RAW_CUSTOMER_ID}",
    "id 2bfad44ee5a14f34908366ea0f5469fe",
])
def test_assert_masked_raises_on_banned_content(text):
    with pytest.raises(inv.MaskingError):
        inv.assert_masked(text)


def test_assert_masked_allows_clean_text():
    inv.assert_masked("average balance per page; usage; agent; stage; message; customer_key h_0123456789ab")
    inv.assert_masked(inv.SYSTEM_PROMPT)


# ---------------------------------------------------------------------------
# Dry run makes no network call and writes nothing
# ---------------------------------------------------------------------------
def _fixture_project(tmp_path: Path) -> dict:
    """Tiny warehouse + manifest + audit CSV with PII columns and three kinds of FAIL rows."""
    warehouse = tmp_path / "warehouse.duckdb"
    con = duckdb.connect(str(warehouse))
    con.execute("create schema silver")
    con.execute("create table silver.stg_x (customer_id varchar, customer_age int, home_address varchar, amount double)")
    con.execute("insert into silver.stg_x values (?, 44, '1 Secret Lane', -5.0), (?, 30, '2 Hidden Rd', -1.0)",
                [RAW_CUSTOMER_ID, str(uuid.uuid4())])
    con.close()

    manifest = {"nodes": {
        "test.p.positive_stg_x_amount.abc": {
            "resource_type": "test", "name": "positive_stg_x_amount", "column_name": "amount",
            "attached_node": "model.p.stg_x", "depends_on": {"nodes": ["model.p.stg_x"]},
            "test_metadata": {"name": "positive", "kwargs": {"column_name": "amount", "model": "{{ ref('stg_x') }}"}},
            "compiled_code": "select customer_id, customer_age, home_address, amount from silver.stg_x where amount < 0",
        },
        "test.p.not_null_stg_x_customer_age.def": {
            "resource_type": "test", "name": "not_null_stg_x_customer_age", "column_name": "customer_age",
            "attached_node": "model.p.stg_x", "depends_on": {"nodes": ["model.p.stg_x"]},
            "compiled_code": "select customer_age from silver.stg_x where customer_age is null",
        },
        "model.p.stg_x": {
            "resource_type": "model", "name": "stg_x", "language": "sql",
            "raw_code": 'select\n  "Customer Profile.customer_id" as customer_id,\n'
                        '  cast("Customer Profile.age" as int) as customer_age,\n'
                        '  "Customer Profile.address" as home_address,\n  amount\nfrom raw',
        },
    }}
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest))

    rows = [
        # older run: must be ignored
        {"check_id": str(uuid.uuid4()), "run_id": "old-run", "layer": "DBT_BUILD", "test_name": "positive_stg_x_amount",
         "target_column": "DBT_ASSERTION", "status": "FAIL", "failure_count": "9", "checked_at": "2026-01-01T00:00:00+00:00"},
        # latest run
        {"check_id": str(uuid.uuid4()), "run_id": "new-run", "layer": "DBT_BUILD", "test_name": "positive_stg_x_amount",
         "target_column": "DBT_ASSERTION", "status": "FAIL", "failure_count": "2", "checked_at": "2026-02-01T00:00:00+00:00"},
        {"check_id": str(uuid.uuid4()), "run_id": "new-run", "layer": "DBT_BUILD", "test_name": "not_null_stg_x_customer_age",
         "target_column": "DBT_ASSERTION", "status": "FAIL", "failure_count": "1", "checked_at": "2026-02-01T00:00:00+00:00"},
        {"check_id": str(uuid.uuid4()), "run_id": "new-run", "layer": "DBT_BUILD", "test_name": "high_velocity_threshold_breaches_by_type",
         "target_column": "DBT_ASSERTION", "status": "FAIL", "failure_count": "5", "checked_at": "2026-02-01T00:00:00+00:00"},
        {"check_id": str(uuid.uuid4()), "run_id": "new-run", "layer": "DBT_BUILD", "test_name": "unique_stg_x_id",
         "target_column": "DBT_ASSERTION", "status": "PASS", "failure_count": "0", "checked_at": "2026-02-01T00:00:00+00:00"},
    ]
    checks_csv = tmp_path / "data_quality_checks.csv"
    pd.DataFrame(rows).to_csv(checks_csv, index=False)
    return {"checks_csv": checks_csv, "faults_csv": tmp_path / "fault_reports.csv", "warehouse": warehouse,
            "manifest_path": manifest_path, "dbt_dir": tmp_path}


def test_dry_run_makes_no_network_call_and_writes_nothing(tmp_path, monkeypatch):
    def no_network(*args, **kwargs):
        raise AssertionError("network access attempted during dry run")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket.socket, "connect_ex", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket, "getaddrinfo", no_network)

    def client_factory():
        raise AssertionError("API client created during dry run")

    paths = _fixture_project(tmp_path)
    before = {p: p.stat().st_mtime_ns for p in tmp_path.iterdir()}
    output: list[str] = []

    rc = inv.run(dry_run=True, client_factory=client_factory, out=output.append, **paths)

    assert rc == 0
    assert not paths["faults_csv"].exists()                                   # nothing written
    assert {p: p.stat().st_mtime_ns for p in tmp_path.iterdir()} == before    # no file touched
    text = "\n".join(output)
    assert "estimated input tokens" in text and "Dry run: no API call made, nothing written." in text
    assert "[skip] high_velocity_threshold_breaches_by_type" in text          # known limitation excluded
    assert "[pii] not_null_stg_x_customer_age" in text                        # PII check never prompted

    prompts = [o for o in output if o.startswith("Check name:")]
    assert len(prompts) == 1                                                  # only the latest-run, non-PII check
    assert "Failing row count: 2" in prompts[0]                               # latest run, not the old one (9)
    inv.assert_masked(prompts[0])
    assert "Secret Lane" not in prompts[0] and RAW_CUSTOMER_ID not in prompts[0]


# ---------------------------------------------------------------------------
# Real-run path with a fake client: request limits, cap, output columns
# ---------------------------------------------------------------------------
class _FakeMessages:
    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        body = json.dumps({"likely_cause": "Negative amounts in source.", "suggested_fix": "Filter or correct them."})
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=body)])


def test_real_run_writes_fault_rows_with_expected_columns(tmp_path):
    paths = _fixture_project(tmp_path)
    fake = SimpleNamespace(messages=_FakeMessages())

    rc = inv.run(dry_run=False, client_factory=lambda: fake, out=lambda s: None, **paths)

    assert rc == 0
    call = fake.messages.calls[0]
    assert call["model"] == inv.MODEL and call["max_tokens"] <= 500
    inv.assert_masked(call["messages"][0]["content"])
    faults = pd.read_csv(paths["faults_csv"])
    assert list(faults.columns) == inv.FAULT_COLUMNS
    assert set(faults["check_name"]) == {"positive_stg_x_amount", "not_null_stg_x_customer_age"}
    assert (faults.loc[faults["check_name"] == "not_null_stg_x_customer_age", "model_used"] == "none (PII excluded)").all()


def test_run_is_capped_at_ten_checks(tmp_path):
    paths = _fixture_project(tmp_path)
    many = [{"check_id": str(uuid.uuid4()), "run_id": "new-run", "layer": "DBT_BUILD", "test_name": f"custom_check_{i}",
             "target_column": "DBT_ASSERTION", "status": "FAIL", "failure_count": "1",
             "checked_at": "2026-02-01T00:00:00+00:00"} for i in range(15)]
    pd.DataFrame(many).to_csv(paths["checks_csv"], index=False)
    fake = SimpleNamespace(messages=_FakeMessages())

    inv.run(dry_run=False, max_checks=50, client_factory=lambda: fake, out=lambda s: None, **paths)

    assert len(fake.messages.calls) == inv.MAX_CHECKS_CAP == 10
