#!/usr/bin/env bash
# Spider2 hourly batch runner.
#
# Runs the next batch of unfinished `local*` + `bq*` instances under a single
# canonical run-name ("hourly" by default). Re-invoking the script picks up
# right where the last invocation left off — instances whose <id>.csv already
# exists are skipped, and the script always processes the next BATCH_SIZE
# unfinished ids in deterministic sorted order.
#
# Usage:
#   ./run_hourly.sh               # run ONE batch of 10 and exit
#   ./run_hourly.sh --loop        # run forever, sleeping 1h between batches
#   ./run_hourly.sh --batch-size 20 --run-name custom
#
# Scheduling (recommended over --loop, since cron survives terminal/laptop sleep):
#
#   crontab -e   →   add the line:
#     5 * * * * /Users/ronpotok/nodal_code/Spider2/methods/spider-agent-lite/run_hourly.sh >> /Users/ronpotok/nodal_code/Spider2/methods/spider-agent-lite/runs/hourly/_logs/cron.log 2>&1
#
# Snowflake (`sf*`) instances are intentionally excluded — no creds yet.

set -euo pipefail

# ─── config ──────────────────────────────────────────────────────────────
REPO_ROOT="/Users/ronpotok/nodal_code/Spider2"
RUN_NAME="hourly"
BATCH_SIZE=10
SLEEP_BETWEEN_BATCHES=3600  # seconds
PARALLEL=4
TIMEOUT=900
PREFIXES="local,bq"
LOOP=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --loop)         LOOP=1; shift ;;
        --run-name)     RUN_NAME="$2"; shift 2 ;;
        --batch-size)   BATCH_SIZE="$2"; shift 2 ;;
        --parallel)     PARALLEL="$2"; shift 2 ;;
        --timeout)      TIMEOUT="$2"; shift 2 ;;
        --prefixes)     PREFIXES="$2"; shift 2 ;;
        --sleep)        SLEEP_BETWEEN_BATCHES="$2"; shift 2 ;;
        -h|--help)
            sed -n '2,/^set -euo pipefail/p' "$0" | sed 's/^# \?//' | head -n -1
            exit 0
            ;;
        *) echo "Unknown flag: $1" >&2; exit 2 ;;
    esac
done

VENV_PY="$REPO_ROOT/.venv/bin/python"
RUN_BATCH="$REPO_ROOT/methods/spider-agent-lite/run_batch.py"
JSONL="$REPO_ROOT/spider2-lite/spider2-lite.jsonl"
RUN_DIR="$REPO_ROOT/methods/spider-agent-lite/runs/$RUN_NAME"
LOG_DIR="$RUN_DIR/_logs"
mkdir -p "$LOG_DIR"

# ─── BigQuery ADC default (only set if not already exported) ─────────────
export GOOGLE_APPLICATION_CREDENTIALS="${GOOGLE_APPLICATION_CREDENTIALS:-$HOME/.config/gcloud/application_default_credentials.json}"

# ─── one batch ────────────────────────────────────────────────────────────
run_one_batch() {
    local stamp; stamp=$(date +%Y%m%d-%H%M%S)
    local logfile="$LOG_DIR/batch-${stamp}.log"
    echo "===================================================================="
    echo "[$(date)] starting batch (run_name=$RUN_NAME size=$BATCH_SIZE prefixes=$PREFIXES)"
    echo "log -> $logfile"

    # Pick the next BATCH_SIZE unfinished instance_ids, deterministic sort order.
    local next
    next=$("$VENV_PY" - "$JSONL" "$RUN_DIR" "$PREFIXES" "$BATCH_SIZE" <<'PY'
import json, sys
from pathlib import Path

jsonl_path, run_dir_str, prefixes_str, batch_size_str = sys.argv[1:5]
prefixes = tuple(p.strip() for p in prefixes_str.split(",") if p.strip())
batch_size = int(batch_size_str)
run_dir = Path(run_dir_str)

ids = []
with open(jsonl_path) as f:
    for line in f:
        row = json.loads(line)
        iid = row["instance_id"]
        if iid.startswith(prefixes):
            ids.append(iid)
ids.sort()

def is_done(iid: str) -> bool:
    csv = run_dir / iid / f"{iid}.csv"
    return csv.exists() and csv.stat().st_size > 0

remaining = [i for i in ids if not is_done(i)]
total = len(ids)
done = total - len(remaining)
print(f"PROGRESS:{done}/{total}", file=sys.stderr)
print(",".join(remaining[:batch_size]))
PY
)

    # The Python helper prints "PROGRESS:done/total" to stderr — surface it.
    # (set -e is fine because the helper succeeds with empty output when done.)

    if [[ -z "$next" ]]; then
        echo "[$(date)] all instances complete — nothing to do."
        return 1   # signal "done; loop should exit"
    fi

    local count; count=$(awk -F',' '{print NF}' <<<"$next")
    echo "[$(date)] queueing $count instance(s): $next"

    "$VENV_PY" "$RUN_BATCH" \
        --instances "$next" \
        --run-name "$RUN_NAME" \
        --skip-existing \
        --debug \
        --parallel "$PARALLEL" \
        --timeout "$TIMEOUT" \
        2>&1 | tee "$logfile"

    # Snapshot the per-batch summary so it isn't overwritten by the next run.
    cp -f "$RUN_DIR/run_results.json"  "$LOG_DIR/run_results-${stamp}.json"  2>/dev/null || true
    cp -f "$RUN_DIR/eval_stdout.txt"   "$LOG_DIR/eval_stdout-${stamp}.txt"   2>/dev/null || true
    return 0
}

# ─── single-shot or loop ──────────────────────────────────────────────────
if [[ "$LOOP" -eq 0 ]]; then
    run_one_batch || exit 0
else
    echo "[$(date)] --loop enabled (sleep ${SLEEP_BETWEEN_BATCHES}s between batches)"
    while true; do
        if ! run_one_batch; then
            echo "[$(date)] no more work — exiting loop."
            exit 0
        fi
        echo "[$(date)] sleeping ${SLEEP_BETWEEN_BATCHES}s before next batch..."
        sleep "$SLEEP_BETWEEN_BATCHES"
    done
fi
