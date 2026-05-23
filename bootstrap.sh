#!/usr/bin/env bash
# bootstrap.sh — fetch the upstream Spider2 benchmark tree and overlay this
# repo's harness files on top so the working directory is ready to run.
#
# Idempotent: safe to re-run. It will not overwrite any file shipped in this repo.
set -euo pipefail

UPSTREAM_URL="https://github.com/xlang-ai/Spider2.git"
UPSTREAM_DIR=".spider2-upstream"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_ROOT"

if ! command -v rsync >/dev/null 2>&1; then
  echo "error: rsync is required (install via your package manager)" >&2
  exit 1
fi

if [ ! -d "$UPSTREAM_DIR/.git" ]; then
  echo "==> Cloning $UPSTREAM_URL into $UPSTREAM_DIR (depth 1)"
  git clone --depth 1 "$UPSTREAM_URL" "$UPSTREAM_DIR"
else
  echo "==> Upstream already present at $UPSTREAM_DIR (skipping clone)"
fi

echo "==> Overlaying upstream contents into working tree"
# --ignore-existing: never clobber files we ship in this repo (your overlay wins).
# --exclude '.git*': upstream's git metadata stays inside .spider2-upstream/.
rsync -a --ignore-existing \
  --exclude '.git' \
  --exclude '.gitignore' \
  --exclude '.gitattributes' \
  "$UPSTREAM_DIR"/ ./

echo ""
echo "Bootstrap complete."
echo ""
echo "Next steps:"
echo "  1. Set up credentials:"
echo "       cp methods/spider-agent-lite/snowflake_credential.example.json \\"
echo "          methods/spider-agent-lite/snowflake_credential.json"
echo "       # edit the new file with your Snowflake PAT, then run:"
echo "       gcloud auth application-default login   # for BigQuery / GA4"
echo ""
echo "  2. Install dependencies:"
echo "       python -m venv .venv && source .venv/bin/activate"
echo "       pip install -e ."
echo ""
echo "  3. Smoke test (3 instances):"
echo "       python methods/spider-agent-lite/run_batch.py --limit 3 --run-name smoke"
