#!/usr/bin/env python3
"""Batch runner for Spider2-Lite SQLite (`local*`) instances.

Selects a set of `local*` instances (all / first-N / random sample / explicit
list), runs Claude Code on each (in parallel), assembles the submission folder,
and invokes the official evaluator.

Examples:
  # First 10 local* instances, 4 in parallel, with session transcripts
  python run_batch.py --limit 10 --parallel 4 --debug --run-name probe10

  # Random sample of 30, fixed seed for reproducibility
  python run_batch.py --sample 30 --seed 42 --run-name sample30

  # All 135 local* instances (long — multiple hours)
  python run_batch.py --all --parallel 6 --run-name full

  # Resume a partial run: re-runs only instances missing a CSV
  python run_batch.py --all --run-name full --skip-existing
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import json
import os
import random
import subprocess
import sys
import time
import traceback
from pathlib import Path

from tqdm import tqdm

# Reuse the per-instance helpers from the existing driver.
from run_claude_code_lite import (
    BASELINE_DIR,
    DEFAULT_JSONL,
    REPO_ROOT,
    SUPPORTED_PREFIXES,
    assemble_submission,
    build_workspace,
    copy_session_jsonl,
    instance_kind,
    load_instances,
    preflight_bigquery,
    preflight_snowflake,
    run_claude,
)


def select_instance_ids(all_ids: list[str], args: argparse.Namespace) -> list[str]:
    types = {t.strip() for t in args.types.split(",") if t.strip()}
    bad_types = types - set(SUPPORTED_PREFIXES)
    if bad_types:
        sys.exit(f"ERROR: --types accepts {SUPPORTED_PREFIXES}; got: {bad_types}")

    pool = sorted(iid for iid in all_ids if any(iid.startswith(t) for t in types))

    if args.instances:
        explicit = [s.strip() for s in args.instances.split(",") if s.strip()]
        bad = [iid for iid in explicit if iid not in all_ids]
        if bad:
            sys.exit(f"ERROR: unknown instance_ids: {bad}")
        unsupported = [iid for iid in explicit if not any(iid.startswith(p) for p in SUPPORTED_PREFIXES)]
        if unsupported:
            sys.exit(f"ERROR: driver supports prefixes {SUPPORTED_PREFIXES}; got: {unsupported}")
        return explicit

    if args.all:
        return pool
    if args.limit:
        return pool[: args.limit]
    if args.sample:
        rng = random.Random(args.seed)
        return sorted(rng.sample(pool, min(args.sample, len(pool))))
    sys.exit("ERROR: pick one of --all / --limit N / --sample N / --instances …")


def run_one(
    iid: str,
    row: dict,
    run_dir: Path,
    timeout_s: int,
    debug: bool,
    skip_existing: bool,
) -> dict:
    """Build the workspace, run claude, persist artifacts. Returns a status dict."""
    workspace = run_dir / iid
    csv_path = workspace / f"{iid}.csv"

    if skip_existing and csv_path.exists() and csv_path.stat().st_size > 0:
        return {
            "instance_id": iid,
            "skipped": True,
            "csv": True,
            "sql": (workspace / f"{iid}.sql").exists(),
            "duration_s": 0.0,
            "reason": "skip-existing",
        }

    started = time.time()
    try:
        build_workspace(workspace, row)
        result = run_claude(workspace, row, timeout_s=timeout_s)
        (workspace / "trajectory.json").write_text(result.get("stdout") or "")
        if result.get("stderr"):
            (workspace / "stderr.txt").write_text(result["stderr"])
        if debug:
            copy_session_jsonl(workspace, result.get("stdout") or "")
    except Exception:
        return {
            "instance_id": iid,
            "skipped": False,
            "csv": False,
            "sql": False,
            "duration_s": time.time() - started,
            "reason": "exception",
            "error": traceback.format_exc(),
        }

    return {
        "instance_id": iid,
        "skipped": False,
        "csv": csv_path.exists() and csv_path.stat().st_size > 0,
        "sql": (workspace / f"{iid}.sql").exists(),
        "duration_s": result.get("duration_s", time.time() - started),
        "reason": result.get("reason"),
        "ok": result.get("ok"),
    }


def run_evaluator(submissions_root: Path, run_dir: Path) -> dict:
    """Invoke evaluate.py and capture per-instance scores from its stdout."""
    eval_script = REPO_ROOT / "spider2-lite" / "evaluation_suite" / "evaluate.py"
    gold_dir = REPO_ROOT / "spider2-lite" / "evaluation_suite" / "gold"
    cmd = [
        sys.executable,
        str(eval_script),
        "--result_dir",
        str(submissions_root),
        "--gold_dir",
        str(gold_dir),
        "--mode",
        "exec_result",
    ]
    print(f"\n$ {' '.join(cmd)}\n")
    proc = subprocess.run(cmd, capture_output=True, text=True)
    print(proc.stdout)
    if proc.returncode != 0:
        print(proc.stderr, file=sys.stderr)
        return {"ok": False, "stdout": proc.stdout, "stderr": proc.stderr}

    # Parse the per-instance score dict that evaluate.py prints, e.g.
    # {'local003': 0, 'sf001': 1, 'bq010': 0}. The dict's keys are instance ids,
    # so we recognize it by spotting a quoted supported-prefix substring.
    scores: dict[str, int] = {}
    for line in proc.stdout.splitlines():
        line = line.strip()
        looks_like_scores = (
            line.startswith("{")
            and line.endswith("}")
            and any(f"'{p}" in line for p in SUPPORTED_PREFIXES + ("ga",))
        )
        if looks_like_scores:
            try:
                scores = json.loads(line.replace("'", '"'))
                break
            except json.JSONDecodeError:
                pass

    (run_dir / "eval_stdout.txt").write_text(proc.stdout)
    return {"ok": True, "scores": scores, "stdout": proc.stdout}


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sel = parser.add_argument_group("instance selection (pick exactly one of --all/--limit/--sample/--instances)")
    sel.add_argument("--all", action="store_true", help="Run every supported instance under --types")
    sel.add_argument("--limit", type=int, help="Run the first N ids (sorted) under --types")
    sel.add_argument("--sample", type=int, help="Random sample of N ids under --types")
    sel.add_argument("--instances", help="Explicit comma list, e.g. local008,bq010")
    sel.add_argument("--seed", type=int, default=42, help="Seed for --sample (default 42)")
    sel.add_argument("--types", default="local",
                     help=f"Comma list of instance prefixes to consider for --all/--limit/--sample. "
                          f"Supported: {','.join(SUPPORTED_PREFIXES)}. Default: local. Use 'local,bq' for both.")

    parser.add_argument("--run-name", default=dt.datetime.now().strftime("batch-%Y%m%d-%H%M%S"))
    parser.add_argument("--parallel", type=int, default=4,
                        help="Concurrent claude -p subprocesses (default 4)")
    parser.add_argument("--timeout", type=int, default=600,
                        help="Per-task timeout in seconds (default 600 = 10 min)")
    parser.add_argument("--debug", action="store_true",
                        help="Capture session.jsonl per task")
    parser.add_argument("--skip-existing", action="store_true",
                        help="Skip instances whose <id>.csv already exists (resume mode)")
    parser.add_argument("--no-evaluate", action="store_true",
                        help="Skip the final evaluator call")
    parser.add_argument("--jsonl", default=str(DEFAULT_JSONL))
    args = parser.parse_args()

    if sum(map(bool, [args.all, args.limit, args.sample, args.instances])) != 1:
        sys.exit("ERROR: pick exactly one of --all / --limit / --sample / --instances")

    instances = load_instances(Path(args.jsonl))
    selected = select_instance_ids(list(instances.keys()), args)

    if any(instance_kind(iid) in ("bq", "ga") for iid in selected):
        for w in preflight_bigquery():
            print(f"WARNING: {w}", file=sys.stderr)
    if any(instance_kind(iid) == "sf" for iid in selected):
        for w in preflight_snowflake():
            print(f"WARNING: {w}", file=sys.stderr)

    kind_counts: dict[str, int] = {}
    for iid in selected:
        kind_counts[instance_kind(iid)] = kind_counts.get(instance_kind(iid), 0) + 1

    run_dir = BASELINE_DIR / "runs" / args.run_name
    run_dir.mkdir(parents=True, exist_ok=True)
    print(f"Run name : {args.run_name}")
    print(f"Run dir  : {run_dir}")
    print(f"Selected : {len(selected)} instance(s) {kind_counts} — parallel={args.parallel}")

    # Persist the run config for reproducibility.
    (run_dir / "run_config.json").write_text(json.dumps({
        "run_name": args.run_name,
        "selected": selected,
        "parallel": args.parallel,
        "timeout": args.timeout,
        "debug": args.debug,
        "skip_existing": args.skip_existing,
        "seed": args.seed,
        "started_at": dt.datetime.now().isoformat(),
    }, indent=2))

    results: list[dict] = []
    overall_started = time.time()
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.parallel) as exe:
            future_to_iid = {
                exe.submit(
                    run_one,
                    iid,
                    instances[iid],
                    run_dir,
                    args.timeout,
                    args.debug,
                    args.skip_existing,
                ): iid
                for iid in selected
            }
            with tqdm(total=len(future_to_iid), desc="running", unit="task") as pbar:
                for fut in concurrent.futures.as_completed(future_to_iid):
                    iid = future_to_iid[fut]
                    try:
                        results.append(fut.result())
                    except Exception as e:
                        results.append({
                            "instance_id": iid,
                            "skipped": False,
                            "csv": False,
                            "sql": False,
                            "duration_s": 0.0,
                            "reason": f"future-exception: {e}",
                        })
                    pbar.update(1)
    except KeyboardInterrupt:
        print("\nInterrupted — finishing in-flight tasks then exiting.", file=sys.stderr)
        # ThreadPoolExecutor's __exit__ will join; partial results still useful.

    elapsed = time.time() - overall_started

    # Sort results back into selected-order for readability.
    by_id = {r["instance_id"]: r for r in results}
    ordered = [by_id[iid] for iid in selected if iid in by_id]

    # Summary stats.
    n_total = len(ordered)
    n_skipped = sum(1 for r in ordered if r.get("skipped"))
    n_csv = sum(1 for r in ordered if r.get("csv"))
    n_no_csv = n_total - n_csv

    print("\n=== Run summary ===")
    print(f"  total={n_total}  produced_csv={n_csv}  no_csv={n_no_csv}  skipped={n_skipped}")
    print(f"  wall-clock: {elapsed:.1f}s ({elapsed/60:.1f} min)")

    # Persist per-instance results.
    (run_dir / "run_results.json").write_text(json.dumps(ordered, indent=2, default=str))

    submissions_root, found, missing = assemble_submission(run_dir, selected)
    print(f"\nSubmission dir: {submissions_root}")
    print(f"  included={len(found)}  missing={len(missing)}")
    if missing:
        print(f"  MISSING: {missing[:20]}{' …' if len(missing) > 20 else ''}")

    if args.no_evaluate or not found:
        if not found:
            print("\nNo CSVs to evaluate — skipping evaluator.")
        else:
            eval_script = REPO_ROOT / "spider2-lite" / "evaluation_suite" / "evaluate.py"
            gold_dir = REPO_ROOT / "spider2-lite" / "evaluation_suite" / "gold"
            print("\nTo evaluate later:")
            print(f"  python {eval_script} \\\n    --result_dir {submissions_root} \\\n    --gold_dir {gold_dir} \\\n    --mode exec_result")
        return 0

    eval_result = run_evaluator(submissions_root, run_dir)
    if eval_result.get("ok") and eval_result.get("scores"):
        scores = eval_result["scores"]
        passed = [iid for iid, s in scores.items() if s == 1]
        failed = [iid for iid, s in scores.items() if s == 0]
        print("\n=== Eval breakdown ===")
        print(f"  passed: {len(passed)} / {len(scores)} ({100*len(passed)/max(1,len(scores)):.1f}%)")
        if passed:
            print(f"  ✓ {passed[:30]}{' …' if len(passed) > 30 else ''}")
        if failed:
            print(f"  ✗ {failed[:30]}{' …' if len(failed) > 30 else ''}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
