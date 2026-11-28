#!/usr/bin/env bash
# Publish pipeline outputs to the `data-output` branch as a single orphan commit
# (force-updated, so the branch history stays one commit long).
#
# Only these files are published:
#   data/gold/*.parquet
#   data/audit/*.csv
# Nothing else is ever added: no .duckdb, no dbt/target, no source or raw bronze files.
# The working tree and the repository index are not modified (a temporary index is used).
#
# Usage: scripts/publish_data_output.sh [branch] [remote]
set -euo pipefail

BRANCH="${1:-data-output}"
REMOTE="${2:-origin}"
ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT"

shopt -s nullglob
files=(data/gold/*.parquet data/audit/*.csv)
shopt -u nullglob

parquet_count=0
for f in "${files[@]}"; do
  # Defensive allow-list check: refuse anything outside the two published patterns.
  case "$f" in
    data/gold/*.parquet) parquet_count=$((parquet_count + 1)) ;;
    data/audit/*.csv) ;;
    *) echo "Refusing to publish unexpected path: $f" >&2; exit 1 ;;
  esac
done
if [ "$parquet_count" -eq 0 ]; then
  echo "No data/gold/*.parquet files to publish; run scripts/export_gold.py first." >&2
  exit 1
fi

tmp_index="$(mktemp)"
trap 'rm -f "$tmp_index"' EXIT
export GIT_INDEX_FILE="$tmp_index"
git read-tree --empty
for f in "${files[@]}"; do
  blob="$(git hash-object -w -- "$f")"
  git update-index --add --cacheinfo "100644,$blob,$f"
done
tree="$(git write-tree)"

export GIT_AUTHOR_NAME="${GIT_AUTHOR_NAME:-GitHub Action}"
export GIT_AUTHOR_EMAIL="${GIT_AUTHOR_EMAIL:-action@github.com}"
export GIT_COMMITTER_NAME="$GIT_AUTHOR_NAME"
export GIT_COMMITTER_EMAIL="$GIT_AUTHOR_EMAIL"
source_sha="$(git rev-parse --short HEAD 2>/dev/null || echo unknown)"
commit="$(git commit-tree "$tree" -m "data-output: gold parquet + audit csv from ${source_sha} (run ${GITHUB_RUN_ID:-local})")"

git push --force "$REMOTE" "${commit}:refs/heads/${BRANCH}"
echo "Published ${#files[@]} file(s) to ${REMOTE}/${BRANCH} as ${commit}"
