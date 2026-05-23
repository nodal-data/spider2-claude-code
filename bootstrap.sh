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

LOCALDB_DIR="spider2-lite/resource/databases/spider2-localdb"
if [ ! -d "$LOCALDB_DIR" ] || [ -z "$(ls -A "$LOCALDB_DIR" 2>/dev/null)" ]; then
  cat <<'EOF'
NOTE: The local SQLite databases (~1.6 GB) are not in the upstream git tree.
      They are required to run the `local*` instances (the easiest source to
      start with — no cloud credentials needed).

      Download:
        https://drive.google.com/file/d/1coEVsCZq-Xvj9p2TnhBFoFTsY-UoYGmG/view

      Then unzip into:
        spider2-lite/resource/databases/spider2-localdb/

      You can skip this if you only want to run bq*/sf*/ga* instances.

EOF
fi

cat <<'EOF'
Next steps:
  1. Set up credentials for the sources you want to run:
       cp methods/spider-agent-lite/snowflake_credential.example.json \
          methods/spider-agent-lite/snowflake_credential.json
       # edit with your Snowflake PAT, then for BigQuery / GA4:
       gcloud auth application-default login

  2. Install dependencies:
       python -m venv .venv && source .venv/bin/activate
       pip install -e .

  3. Smoke test (3 local SQLite instances, ~1 min):
       python methods/spider-agent-lite/run_batch.py --limit 3 --run-name smoke
EOF
