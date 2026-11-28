import argparse
import os
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Optional

import pandas as pd
from datetime import datetime, timezone

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SOURCE = REPO_ROOT / "data" / "bronze" / "sampledataset.csv"   # fallback when data/incoming/ is empty
DEFAULT_INCOMING_DIR = REPO_ROOT / "data" / "incoming"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "data" / "bronze"


def _git_commit_time(path: Path) -> Optional[int]:
    """Unix time of the last commit touching `path`, or None (untracked file, no git, shallow history)."""
    try:
        result = subprocess.run(
            ["git", "log", "-1", "--format=%ct", "--", str(path)],
            cwd=REPO_ROOT, capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    value = result.stdout.strip()
    return int(value) if result.returncode == 0 and value.isdigit() else None


def newest_incoming_file(incoming_dir: Path) -> Optional[Path]:
    """Newest *.csv in incoming_dir. Ranked by last git commit time (a CI checkout gives every
    file the same mtime), falling back to the file's mtime; ties broken by file name."""
    if not incoming_dir.is_dir():
        return None
    candidates = [p for p in incoming_dir.glob("*.csv") if p.is_file()]
    if not candidates:
        return None
    return max(candidates, key=lambda p: (_git_commit_time(p) or int(p.stat().st_mtime), p.name))


def resolve_source(incoming_dir: Path = DEFAULT_INCOMING_DIR, fallback: Path = DEFAULT_SOURCE) -> Path:
    newest = newest_incoming_file(incoming_dir)
    return newest if newest is not None else fallback

def ingest_to_bronze(source_file_path: str, output_directory: str):
    print("--- PIPELINE DIAGNOSTICS ---")
    print(f"Current working directory: {os.getcwd()}")
    print(f"Looking for source file at: {os.path.abspath(source_file_path)}")
    
    if os.path.exists("data"):
        print(f"Contents of 'data/': {os.listdir('data')}")
    if os.path.exists(output_directory):
        print(f"Contents of landing directory: {os.listdir(output_directory)}")
    else:
        print(f"Directory not found. Instantiating directory path at: {output_directory}")
    print("--------------------------------\n")
    
    if not os.path.exists(source_file_path):
        raise FileNotFoundError(f"PIPELINE CRASHED: The file '{source_file_path}' does not exist. Please upload your CSV to data/bronze/ first!")
        
    print(f"Starting Ingestion for: {source_file_path}")
    df = pd.read_csv(source_file_path, dtype=str)
    
    df['ingested_at'] = datetime.now(timezone.utc).isoformat()
    df['source_file'] = os.path.basename(source_file_path)
    df['batch_id'] = str(uuid.uuid4())
    
    os.makedirs(output_directory, exist_ok=True)
    output_filename = "bronze_raw_landing.csv"
    final_output_path = os.path.join(output_directory, output_filename)
    
    df.to_csv(final_output_path, index=False)
    print(f"Ingestion successful! Stored data at: {final_output_path}")
    
    return final_output_path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Ingest the source CSV into data/bronze/bronze_raw_landing.csv.")
    parser.add_argument("--source", default=None,
                        help="explicit source CSV (default: newest *.csv in --incoming-dir, "
                             "else data/bronze/sampledataset.csv)")
    parser.add_argument("--incoming-dir", default=str(DEFAULT_INCOMING_DIR),
                        help="folder searched for the newest CSV (default: data/incoming)")
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR),
                        help="landing directory (default: data/bronze)")
    args = parser.parse_args(argv)
    source = Path(args.source) if args.source else resolve_source(Path(args.incoming_dir), DEFAULT_SOURCE)
    print(f"Selected source file: {source}")
    try:
        ingest_to_bronze(str(source), args.output_dir)
    except Exception as exc:  # any failure must give a non-zero exit code so CI fails
        print(f"INGESTION FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
