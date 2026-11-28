"""
Explain failed data-quality checks with Claude. Never modifies data.

Reads data/audit/data_quality_checks.csv, takes the FAIL rows of the latest run, and for
each one builds a masked prompt with:
  - the check name and its rule (from dbt's manifest),
  - the failing row count,
  - up to 20 sample failing rows (the test's compiled SQL, run on a READ-ONLY DuckDB connection),
  - the SQL of the dbt model under test.
The answer (likely cause + suggested fix) is appended to data/audit/fault_reports.csv.

PII rules (applied before any prompt is built; enforced again by assert_masked):
  - columns for address, employment history and age are dropped (and SQL lines that
    mention them are removed);
  - customer_id and every other UUID value is replaced by a salted hash. The salt is read
    from the PII_HASH_SALT environment variable;
  - a check whose own name or column refers to a PII field is never sent to the model.

Usage (from the repo root):
    python -m src.quality.investigator --dry-run            # print prompts + token estimates, no API call, no writes
    python -m src.quality.investigator --max-checks 5       # call the API for at most 5 checks (hard cap 10)

Environment:
    PII_HASH_SALT       required; salt for hashing identifiers
    ANTHROPIC_API_KEY   required unless --dry-run; read from the environment only, never written anywhere
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

import duckdb
import pandas as pd

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
MODEL = "claude-haiku-5-5"
MAX_TOKENS = 500                 # hard ceiling for each response (must stay <= 500)
EFFORT = "low"                   # short, focused answers; thinking is disabled so all 500 tokens go to the answer
MAX_CHECKS_CAP = 10              # never investigate more than this many failed checks per run
SAMPLE_ROW_LIMIT = 20
RETRY_DELAY_SECONDS = 2.0
CHARS_PER_TOKEN = 4              # rough estimate used by --dry-run (no network call to count tokens)
SALT_ENV_VAR = "PII_HASH_SALT"
API_KEY_ENV_VAR = "ANTHROPIC_API_KEY"

REPO_ROOT = Path(__file__).resolve().parents[2]
CHECKS_CSV = REPO_ROOT / "data" / "audit" / "data_quality_checks.csv"
FAULTS_CSV = REPO_ROOT / "data" / "audit" / "fault_reports.csv"
WAREHOUSE = Path(os.environ.get("DUCKDB_PATH", REPO_ROOT / "data" / "warehouse.duckdb"))
MANIFEST = REPO_ROOT / "dbt" / "target" / "manifest.json"
DBT_DIR = REPO_ROOT / "dbt"

FAULT_COLUMNS = [
    "run_id", "check_id", "check_name", "failing_row_count",
    "likely_cause", "suggested_fix", "model_used", "created_at",
]

# Known data limitation, not a fault (docs/kpi_definitions.md, D5/D6 caveat).
KNOWN_LIMITATION_PATTERNS = ("high_velocity_threshold_breaches", "days_above", "above_cap")

# ---------------------------------------------------------------------------
# Masking
# ---------------------------------------------------------------------------
# "age" only as its own token: matches customer_age, "Customer Profile.age", AGE;
# not average, page, usage, agent.
BANNED_FIELD_PATTERNS = {
    "address": re.compile(r"address", re.IGNORECASE),
    "employment_history": re.compile(r"employment[\s_.-]*history", re.IGNORECASE),
    "age": re.compile(r"(?<![a-z])age(?![a-z])", re.IGNORECASE),
}
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
HEX32_RE = re.compile(r"(?<![0-9a-f])[0-9a-f]{32}(?![0-9a-f])", re.IGNORECASE)
RAW_ID_PATTERNS = (UUID_RE, HEX32_RE)


class MaskingError(RuntimeError):
    """Raised when a prompt would contain a banned field or a raw identifier."""


def get_salt() -> str:
    salt = os.environ.get(SALT_ENV_VAR)
    if not salt:
        raise SystemExit(f"{SALT_ENV_VAR} is not set. Set it to a secret value before running the investigator.")
    return salt


def salted_hash(value: object, salt: str) -> str:
    return "h_" + hashlib.sha256((salt + str(value)).encode("utf-8")).hexdigest()[:12]


def is_banned_name(name: str) -> bool:
    return any(p.search(name) for p in BANNED_FIELD_PATTERNS.values())


def hash_raw_ids(text: str, salt: str) -> str:
    for pattern in RAW_ID_PATTERNS:
        text = pattern.sub(lambda m: salted_hash(m.group(0).lower(), salt), text)
    return text


def mask_rows(df: pd.DataFrame, salt: str) -> pd.DataFrame:
    """Drop banned columns, replace customer_id with a salted hash, hash any other raw ID."""
    out = df.drop(columns=[c for c in df.columns if is_banned_name(str(c))]).copy()
    for col in list(out.columns):
        if "customer_id" in str(col).lower():
            new_col = re.sub("customer_id", "customer_key", str(col), flags=re.IGNORECASE)
            out[new_col] = out[col].map(lambda v: "" if pd.isna(v) else salted_hash(str(v).lower(), salt))
            out = out.drop(columns=[col])
    for col in out.columns:
        if out[col].dtype == object:  # strings, uuid.UUID objects, mixed values
            out[col] = out[col].map(
                lambda v: v if v is None or isinstance(v, (int, float, bool)) else hash_raw_ids(str(v), salt))
    return out


def mask_sql(sql: str, salt: str) -> str:
    """Remove SQL lines that mention a banned field; hash any raw ID literal."""
    lines = []
    for line in sql.splitlines():
        if is_banned_name(line):
            lines.append("-- [line removed: references a masked PII column]")
        else:
            lines.append(line)
    return hash_raw_ids("\n".join(lines), salt)


def assert_masked(prompt: str) -> None:
    """Raise MaskingError if the prompt contains a banned field or a raw ID pattern."""
    found = [name for name, p in BANNED_FIELD_PATTERNS.items() if p.search(prompt)]
    if found:
        raise MaskingError(f"Prompt contains banned field(s): {', '.join(found)}")
    for pattern in RAW_ID_PATTERNS:
        if pattern.search(prompt):
            raise MaskingError("Prompt contains a raw identifier (UUID / 32-hex pattern)")


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------
def latest_failed_checks(checks_csv: Path) -> pd.DataFrame:
    if not checks_csv.exists():
        return pd.DataFrame(columns=["run_id", "check_id", "test_name", "failure_count", "status", "layer"])
    checks = pd.read_csv(checks_csv, dtype=str, keep_default_na=False)
    if checks.empty:
        return checks
    checks["_checked_at"] = pd.to_datetime(checks["checked_at"], utc=True, format="ISO8601", errors="coerce")
    latest_run = checks.sort_values("_checked_at").iloc[-1]["run_id"]
    failed = checks[(checks["run_id"] == latest_run) & (checks["status"] == "FAIL")]
    return failed.drop(columns="_checked_at").reset_index(drop=True)


def load_manifest(manifest_path: Path) -> dict:
    if not manifest_path.exists():
        return {"nodes": {}}
    return json.loads(manifest_path.read_text())


def find_test_node(manifest: dict, test_name: str) -> Optional[dict]:
    for node in manifest.get("nodes", {}).values():
        if node.get("resource_type") == "test" and node.get("name") == test_name:
            return node
    return None


def describe_rule(test_node: Optional[dict], test_name: str) -> str:
    if not test_node:
        return f"{test_name} (not a dbt test; no rule metadata available)"
    meta = test_node.get("test_metadata") or {}
    kwargs = {k: v for k, v in (meta.get("kwargs") or {}).items() if k != "model"}
    model = (test_node.get("attached_node") or "").split(".")[-1] or "unknown model"
    args = ", ".join(f"{k}={v}" for k, v in kwargs.items())
    return f"dbt test `{meta.get('name', 'custom')}` on `{model}`" + (f" ({args})" if args else "")


def related_model_sql(manifest: dict, test_node: Optional[dict], dbt_dir: Path) -> tuple[str, str]:
    """Return (model name, model source code) for the model the test is attached to."""
    if not test_node:
        return "", ""
    model_id = test_node.get("attached_node") or next(iter(test_node.get("depends_on", {}).get("nodes", [])), "")
    model = manifest.get("nodes", {}).get(model_id)
    if not model:
        return "", ""
    code = model.get("raw_code") or ""
    if not code and model.get("original_file_path"):
        path = dbt_dir / model["original_file_path"]
        code = path.read_text() if path.exists() else ""
    return model.get("name", ""), code


def _is_select(sql: str) -> bool:
    stripped = re.sub(r"--[^\n]*", "", sql).strip().lower()
    return stripped.startswith("select") or stripped.startswith("with")


def sample_failing_rows(warehouse: Path, test_node: Optional[dict], limit: int = SAMPLE_ROW_LIMIT) -> tuple[pd.DataFrame, str]:
    """Run the test's compiled SQL read-only. Returns (rows, note)."""
    if not test_node or not test_node.get("compiled_code"):
        return pd.DataFrame(), "no compiled test SQL available"
    sql = test_node["compiled_code"]
    if not _is_select(sql):
        return pd.DataFrame(), "compiled test SQL is not a SELECT; not executed"
    if not warehouse.exists():
        return pd.DataFrame(), f"warehouse not found at {warehouse.name}"
    try:
        con = duckdb.connect(str(warehouse), read_only=True)
        try:
            con.execute("SET enable_external_access = false")  # no file reads/writes from SQL
            con.execute("SET lock_configuration = true")
            rows = con.execute(f"select * from ({sql}) as failing_rows limit {int(limit)}").df()
        finally:
            con.close()
        return rows, ""
    except duckdb.Error as exc:
        return pd.DataFrame(), f"could not sample rows ({type(exc).__name__})"


# ---------------------------------------------------------------------------
# Prompt
# ---------------------------------------------------------------------------
SYSTEM_PROMPT = (
    "You are a data-quality analyst for a dbt + DuckDB medallion pipeline. "
    "You receive one failed dbt test: its name and rule, the number of failing rows, "
    "a few sample failing rows, and the SQL of the model under test. Identifiers in the "
    "samples are salted hashes, and some personal columns were removed on purpose; do not "
    "ask for them. Explain the most likely cause and suggest one concrete fix in the model "
    "SQL or the source handling. Base the answer only on the evidence shown; if it is not "
    "enough, say what to check next. Keep likely_cause and suggested_fix under 60 words each. "
    "Never describe anything as fraud."
)

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "likely_cause": {"type": "string"},
        "suggested_fix": {"type": "string"},
    },
    "required": ["likely_cause", "suggested_fix"],
    "additionalProperties": False,
}


def build_prompt(check_name: str, rule: str, failing_row_count: int, samples: pd.DataFrame,
                 sample_note: str, model_name: str, model_sql: str, salt: str) -> str:
    """Build the user prompt from already-collected evidence. Masks everything, then verifies."""
    masked_samples = mask_rows(samples, salt) if not samples.empty else samples
    if masked_samples.empty or masked_samples.shape[1] == 0:
        sample_text = f"(no sample rows: {sample_note or 'query returned no rows'})"
    else:
        sample_text = masked_samples.head(SAMPLE_ROW_LIMIT).to_csv(index=False).strip()
    sql_text = mask_sql(model_sql, salt) if model_sql else "(model SQL not available)"

    prompt = "\n".join([
        f"Check name: {hash_raw_ids(check_name, salt)}",
        f"Rule: {hash_raw_ids(rule, salt)}",
        f"Failing row count: {int(failing_row_count)}",
        "",
        f"Sample failing rows (up to {SAMPLE_ROW_LIMIT}, CSV):",
        sample_text,
        "",
        f"SQL of the related dbt model `{model_name or 'unknown'}`:",
        "```sql",
        sql_text,
        "```",
    ])
    assert_masked(prompt)
    return prompt


def estimate_tokens(*texts: str) -> int:
    return math.ceil(sum(len(t) for t in texts) / CHARS_PER_TOKEN)


# ---------------------------------------------------------------------------
# API call
# ---------------------------------------------------------------------------
class InvestigationError(RuntimeError):
    pass


def make_client():
    """Create the Anthropic client. The key comes from the environment and is never persisted."""
    import anthropic

    api_key = os.environ.get(API_KEY_ENV_VAR)
    if not api_key:
        raise SystemExit(f"{API_KEY_ENV_VAR} is not set (required unless --dry-run).")
    return anthropic.Anthropic(api_key=api_key, max_retries=0)  # retries are handled explicitly below


def _is_retryable(exc: Exception) -> bool:
    import anthropic

    if isinstance(exc, (anthropic.APIConnectionError, anthropic.RateLimitError)):
        return True
    return isinstance(exc, anthropic.APIStatusError) and exc.status_code >= 500


def explain(client, prompt: str, sleep: Callable[[float], None] = time.sleep) -> dict:
    """One Messages API call with a single retry on retryable errors."""
    assert_masked(prompt)
    assert_masked(SYSTEM_PROMPT)
    request = dict(
        model=MODEL,
        max_tokens=MAX_TOKENS,
        system=SYSTEM_PROMPT,
        thinking={"type": "disabled"},
        output_config={"effort": EFFORT, "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}},
        messages=[{"role": "user", "content": prompt}],
    )
    for attempt in (1, 2):
        try:
            response = client.messages.create(**request)
            break
        except Exception as exc:  # noqa: BLE001 - classified below
            if attempt == 1 and _is_retryable(exc):
                sleep(RETRY_DELAY_SECONDS)
                continue
            raise InvestigationError(f"API call failed: {type(exc).__name__}") from exc

    if response.stop_reason == "refusal":
        raise InvestigationError("model declined to answer (stop_reason=refusal)")
    if response.stop_reason == "max_tokens":
        raise InvestigationError(f"answer truncated at max_tokens={MAX_TOKENS}")
    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        data = json.loads(text)
        return {"likely_cause": str(data["likely_cause"]), "suggested_fix": str(data["suggested_fix"])}
    except (ValueError, KeyError) as exc:
        raise InvestigationError("response was not the expected JSON object") from exc


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------
def append_fault_rows(faults_csv: Path, rows: list[dict]) -> None:
    if not rows:
        return
    faults_csv.parent.mkdir(parents=True, exist_ok=True)
    write_header = not faults_csv.exists() or faults_csv.stat().st_size == 0
    with faults_csv.open("a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FAULT_COLUMNS)
        if write_header:
            writer.writeheader()
        writer.writerows(rows)


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------
def run(*, dry_run: bool, max_checks: int = MAX_CHECKS_CAP,
        checks_csv: Path = CHECKS_CSV, faults_csv: Path = FAULTS_CSV,
        warehouse: Path = WAREHOUSE, manifest_path: Path = MANIFEST, dbt_dir: Path = DBT_DIR,
        client_factory: Callable = make_client, out: Callable[[str], None] = print) -> int:
    salt = get_salt()
    limit = max(1, min(int(max_checks), MAX_CHECKS_CAP))
    if max_checks > MAX_CHECKS_CAP:
        out(f"--max-checks {max_checks} exceeds the cap; using {MAX_CHECKS_CAP}.")

    failed = latest_failed_checks(checks_csv)
    if failed.empty:
        out("No failed checks in the latest run. Nothing to investigate.")
        return 0
    if not dry_run and client_factory is make_client and not os.environ.get(API_KEY_ENV_VAR):
        out(f"{API_KEY_ENV_VAR} is not set; skipping the investigator (nothing written).")
        return 0

    manifest = load_manifest(manifest_path)
    now = lambda: datetime.now(timezone.utc).isoformat()  # noqa: E731
    client = None
    rows_to_write: list[dict] = []
    errors = 0
    investigated = 0

    for _, check in failed.iterrows():
        name = check["test_name"]
        if any(p in name.lower() for p in KNOWN_LIMITATION_PATTERNS):
            out(f"[skip] {name}: known data limitation (days above account-type cap), not a fault.")
            continue
        if investigated >= limit:
            out(f"[cap] stopping after {limit} checks; {len(failed)} failed in total.")
            break
        investigated += 1

        test_node = find_test_node(manifest, name)
        column = (test_node or {}).get("column_name") or ""
        failing_rows = int(float(check.get("failure_count") or 0))
        base = {"run_id": check["run_id"], "check_id": check["check_id"], "check_name": name,
                "failing_row_count": failing_rows}

        if is_banned_name(name) or is_banned_name(column):
            out(f"[pii] {name}: targets a PII column; not sent to the model.")
            rows_to_write.append({**base,
                                  "likely_cause": "Not investigated: this check targets a PII column, which is never sent to the LLM.",
                                  "suggested_fix": "Investigate manually in the warehouse.",
                                  "model_used": "none (PII excluded)", "created_at": now()})
            continue

        samples, note = sample_failing_rows(warehouse, test_node)
        model_name, model_sql = related_model_sql(manifest, test_node, dbt_dir)
        prompt = build_prompt(name, describe_rule(test_node, name), failing_rows, samples, note,
                              model_name, model_sql, salt)

        if dry_run:
            out(f"===== {name} =====")
            out(prompt)
            out(f"[estimated input tokens: ~{estimate_tokens(SYSTEM_PROMPT, prompt)} "
                f"(~{CHARS_PER_TOKEN} chars/token); max output tokens: {MAX_TOKENS}; model: {MODEL}]")
            continue

        if client is None:
            client = client_factory()
        try:
            answer = explain(client, prompt)
        except InvestigationError as exc:
            errors += 1
            out(f"[error] {name}: {exc}")
            continue
        rows_to_write.append({**base, **answer, "model_used": MODEL, "created_at": now()})
        out(f"[ok] {name}")

    if dry_run:
        out("Dry run: no API call made, nothing written.")
        return 0

    append_fault_rows(faults_csv, rows_to_write)
    out(f"Wrote {len(rows_to_write)} row(s) to {faults_csv.name}; {errors} error(s).")
    return 1 if errors else 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Explain failed data-quality checks (read-only).")
    parser.add_argument("--dry-run", action="store_true",
                        help="print each prompt and its estimated token count; no API call, no writes")
    parser.add_argument("--max-checks", type=int, default=MAX_CHECKS_CAP,
                        help=f"maximum failed checks to investigate (hard cap {MAX_CHECKS_CAP})")
    args = parser.parse_args(argv)
    if args.max_checks < 1:
        parser.error("--max-checks must be at least 1")
    return run(dry_run=args.dry_run, max_checks=args.max_checks)


if __name__ == "__main__":
    sys.exit(main())
