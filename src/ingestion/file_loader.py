import argparse
import os
import sys
import uuid
from pathlib import Path

import pandas as pd
from datetime import datetime, timezone

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SOURCE = REPO_ROOT / "data" / "bronze" / "sampledataset.csv"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "data" / "bronze"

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
    parser.add_argument("--source", default=str(DEFAULT_SOURCE),
                        help="source CSV (default: data/bronze/sampledataset.csv)")
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR),
                        help="landing directory (default: data/bronze)")
    args = parser.parse_args(argv)
    try:
        ingest_to_bronze(args.source, args.output_dir)
    except Exception as exc:  # any failure must give a non-zero exit code so CI fails
        print(f"INGESTION FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
