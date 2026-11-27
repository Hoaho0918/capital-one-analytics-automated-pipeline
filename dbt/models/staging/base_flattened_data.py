"""
Bronze landing model: one row per input CSV row (one account / customer).

- Reads data/bronze/bronze_raw_landing.csv (written by src/ingestion/file_loader.py).
- Enforces the frozen header contract from docs/schema_freeze.md.
- Keeps every value as text; staging models cast types explicitly.
- Converts Python-repr list cells (e.g. "[datetime.date(2024, 5, 9), ...]",
  "[np.float64(1.0), ...]") into valid JSON so DuckDB can parse/unnest them
  downstream. Exploding the time series happens in staging, not here, so the
  customer-level grain is preserved and large text columns are not repeated.
"""
import ast
import json
import os
import re

import pandas as pd

LANDING_FILE = os.path.join("data", "bronze", "bronze_raw_landing.csv")

# Must match docs/schema_freeze.md exactly. Do not rename, add, or drop.
FROZEN_COLUMNS = [
    # Customer
    "Customer Profile.customer_id", "Customer Profile.age", "Customer Profile.occupation",
    "Customer Profile.education_level", "Customer Profile.marital_status",
    "Customer Profile.dependents", "Customer Profile.region",
    "Customer Profile.employment_history", "Customer Profile.address",
    # Transaction
    "Transaction Description", "Account Activity.account_id", "Account Activity.balance",
    "Account Activity.deposits", "Account Activity.withdrawals", "Account Activity.transfers",
    "Account Activity.international_transfers", "Account Activity.investments",
    "Account Activity.account_type", "Loan Application Summary.loan_amount",
    "Loan Application Summary.loan_purpose", "Loan Application Summary.loan_term",
    "Loan Application Summary.interest_rate", "Time Series Data.transactions",
    "Time Series Data.repayments",
    # Risk / behavior
    "Customer Profile.risk_tolerance", "Customer Profile.investment_goals",
    "Customer Profile.financial_history", "Customer Profile.sector",
    "Customer Profile.income_level", "Account Activity.customer_id",
    "Account Activity.transaction_threshold", "Loan Application Summary.employment_status",
    "Loan Application Summary.loan_status",
    # Date/time
    "Time Series Data.dates",
]
METADATA_COLUMNS = ["ingested_at", "source_file", "batch_id"]

LIST_COLUMNS = [
    "Transaction Description",
    "Customer Profile.employment_history",
    "Time Series Data.dates",
    "Time Series Data.transactions",
    "Time Series Data.repayments",
]

_DATE_RE = re.compile(r"datetime\.date\((\d+),\s*(\d+),\s*(\d+)\)")
_NP_FLOAT_RE = re.compile(r"np\.float64\(([^()]*)\)")


def _find_landing_file() -> str:
    """Absolute path to the landing CSV, independent of the working directory."""
    override = os.environ.get("BRONZE_LANDING_PATH")
    if override:
        return os.path.abspath(override)
    path = os.getcwd()
    while True:
        candidate = os.path.join(path, LANDING_FILE)
        if os.path.exists(candidate):
            return candidate
        parent = os.path.dirname(path)
        if parent == path:
            raise FileNotFoundError(
                f"Could not find {LANDING_FILE} in {os.getcwd()} or any parent directory. "
                "Run src/ingestion/file_loader.py first or set BRONZE_LANDING_PATH."
            )
        path = parent


def _repr_to_json(value):
    """Turn a Python-repr list/dict string into a JSON string. None stays None."""
    if value is None:
        return None
    text = _DATE_RE.sub(lambda m: f"'{int(m[1]):04d}-{int(m[2]):02d}-{int(m[3]):02d}'", value)
    text = _NP_FLOAT_RE.sub(r"\1", text)
    return json.dumps(ast.literal_eval(text))


def model(dbt, session):
    dbt.config(materialized="table")

    source_path = _find_landing_file()
    df = pd.read_csv(source_path, dtype=str, keep_default_na=False)
    df = df.replace({"": None})

    missing = [c for c in FROZEN_COLUMNS + METADATA_COLUMNS if c not in df.columns]
    unexpected = [c for c in df.columns if c not in FROZEN_COLUMNS + METADATA_COLUMNS]
    if missing or unexpected:
        raise ValueError(
            f"Schema freeze violation in {source_path}. "
            f"Missing: {missing}. Unexpected: {unexpected}."
        )

    for col in LIST_COLUMNS:
        df[col] = df[col].map(_repr_to_json)

    return df[FROZEN_COLUMNS + METADATA_COLUMNS]
