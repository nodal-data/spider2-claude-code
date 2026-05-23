#!/usr/bin/env bash
# tmux-managed runner for the Spider2 hourly batch loop.
#
# Wraps `run_hourly.sh --loop` inside a detached tmux session, with `caffeinate`
# preventing the Mac from sleeping. State persists in runs/hourly/, so stopping
# and restarting transparently picks up where the previous run left off.
#
# Subcommands:
#   ./loop.sh start    create a detached tmux session and start the loop
#   ./loop.sh attach   attach to the running loop (Ctrl-b then d to detach)
#   ./loop.sh stop     kill the loop
#   ./loop.sh status   show running state + last 20 log lines
#   ./loop.sh log      tail the log live (Ctrl-c stops tailing, NOT the loop)

set -euo pipefail

SESSION="spider2-hourly"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
RUNNER="$SCRIPT_DIR/run_hourly.sh"
LOG_FILE="$SCRIPT_DIR/runs/hourly/_logs/loop.log"

mkdir -p "$(dirname "$LOG_FILE")"

require_tmux() {
    if ! command -v tmux >/dev/null 2>&1; then
        echo "ERROR: tmux is not installed. Install it with: brew install tmux" >&2
        exit 127
    fi
}

cmd_start() {
    require_tmux
    if tmux has-session -t "$SESSION" 2>/dev/null; then
        echo "Session '$SESSION' is already running."
        echo "Attach with: $0 attach    Stop with: $0 stop"
        exit 0
    fi
    # caffeinate -dimsu = display/idle/system/user-active assertions, kept while child runs.
    # The pipe to `tee -a` mirrors all output to the log file so you don't need to attach.
    tmux new-session -d -s "$SESSION" \
        "caffeinate -dimsu bash -c '$RUNNER --loop 2>&1 | tee -a $LOG_FILE'"
    echo "Started detached tmux session '$SESSION'."
    echo "Attach:  $0 attach    Watch log:  $0 log    Stop:  $0 stop"
}

cmd_attach() {
    require_tmux
    if ! tmux has-session -t "$SESSION" 2>/dev/null; then
        echo "No session '$SESSION' is running. Start it with: $0 start"
        exit 1
    fi
    echo "Attaching — press Ctrl-b then d to detach (the loop will keep running)."
    sleep 1
    tmux attach -t "$SESSION"
}

cmd_stop() {
    require_tmux
    if ! tmux has-session -t "$SESSION" 2>/dev/null; then
        echo "Session '$SESSION' isn't running."
        exit 0
    fi
    tmux kill-session -t "$SESSION"
    echo "Killed session '$SESSION'. Any in-flight claude calls will exit shortly."
    echo "Resume later with: $0 start"
}

cmd_status() {
    if command -v tmux >/dev/null 2>&1 && tmux has-session -t "$SESSION" 2>/dev/null; then
        echo "Session '$SESSION': RUNNING"
    else
        echo "Session '$SESSION': not running"
    fi
    echo "--- progress so far ---"
    if [[ -d "$SCRIPT_DIR/runs/hourly" ]]; then
        local total done_count
        total=$(awk 'BEGIN{n=0} /^\{.*"instance_id":/ {if (match($0,/"instance_id": "(local|bq)[0-9]+"/)) n++} END{print n}' "$SCRIPT_DIR/../../spider2-lite/spider2-lite.jsonl")
        done_count=$(find "$SCRIPT_DIR/runs/hourly" -mindepth 2 -maxdepth 2 -type f -name '*.csv' -size +0c 2>/dev/null | wc -l | tr -d ' ')
        echo "  completed: $done_count / $total instances"
    fi
    echo "--- last 20 log lines ---"
    tail -n 20 "$LOG_FILE" 2>/dev/null || echo "(no log yet — start the loop first)"
}

cmd_log() {
    if [[ ! -f "$LOG_FILE" ]]; then
        echo "Log file doesn't exist yet — start the loop first: $0 start"
        exit 1
    fi
    echo "Tailing $LOG_FILE — Ctrl-C to stop tailing (the loop will keep running)"
    tail -f "$LOG_FILE"
}

case "${1:-}" in
    start)  cmd_start ;;
    attach) cmd_attach ;;
    stop)   cmd_stop ;;
    status) cmd_status ;;
    log)    cmd_log ;;
    -h|--help|"")
        sed -n '2,/^set -euo pipefail/p' "$0" | sed 's/^# \?//' | head -n -1
        exit 0
        ;;
    *)
        echo "Unknown subcommand: $1" >&2
        echo "Usage: $0 {start|attach|stop|status|log}" >&2
        exit 2
        ;;
esac
