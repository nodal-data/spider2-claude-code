# Nodal harness overview

This directory contains six small scripts that adapt the
[Spider2-lite](https://github.com/xlang-ai/Spider2) benchmark to run with
[Claude Code](https://github.com/anthropics/claude-code).

After running `../../bootstrap.sh` from the repo root, this folder also
contains the upstream Spider2 contents (gitignored) — those are the benchmark
data and evaluator, not part of our contribution.

## Scripts

```
run_claude_code_lite.py   # the core: one instance -> one claude subprocess
run_batch.py              # parallel runner over N instances + invokes evaluator
run_hourly.sh             # cron-friendly wrapper: 10 instances/hour
loop.sh                   # tmux + caffeinate wrapper around run_hourly.sh
build_submission.py       # package a run into Spider2's leaderboard format
session_viewer.py         # Streamlit transcript viewer (debug aid)
```

## Typical flows

**One-off smoke test:**
```bash
python run_batch.py --limit 3 --run-name smoke
```

**Re-run a specific instance:**
```bash
python run_claude_code_lite.py --instance-id bq001 --run-name debug --debug
```

**Long sweep:**
```bash
./loop.sh start
./loop.sh log     # tail in another shell
```

**Build a submission from `runs/hourly/`:**
```bash
python build_submission.py --run-name hourly
```

**Browse a session transcript:**
```bash
streamlit run session_viewer.py -- --run-dir ../../runs/smoke
```

## Where outputs land

- `runs/<run-name>/<instance_id>/` — per-instance workspace with `*.csv`, `*.sql`, `question.md`, `trajectory.json`, optional `session.jsonl`.
- `submissions/<run-name>/` — packaged for the leaderboard.

Both are gitignored.
