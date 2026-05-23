#!/usr/bin/env python3
"""Build the Spider2-Lite leaderboard submission bundle.

Walks `methods/spider-agent-lite/runs/{hourly, hourly-sf, hourly-ga, hourly-sf_bq}`,
collects per-instance artifacts (CSV, SQL, reasoning trace), and writes them
into `submission-spider2-lite/` under the repo root with the structure required
by the Spider2-Lite leaderboard maintainers:

    submission-spider2-lite/
        csv/<instance_id>.csv          predicted answer
        sql/<instance_id>.sql          predicted SQL
        traces/<instance_id>.jsonl     reasoning trace (Claude Code session,
                                       falls back to trajectory.json if no
                                       session was captured)
        method.md                      method description for the maintainer
        eval_summary.md                per-run + aggregate pass rates
        manifest.json                  what's in the bundle, what's missing

Secrets — Snowflake PAT, BigQuery ADC refresh token, OAuth client secrets —
are scrubbed from every trace file before it's copied. Home-directory paths
are also collapsed to `~`.

Run:
    python methods/spider-agent-lite/build_submission.py
    python methods/spider-agent-lite/build_submission.py --out /tmp/sub-test
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import shutil
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[1]
RUNS_DIR = SCRIPT_DIR / "runs"
JSONL_PATH = REPO_ROOT / "spider2-lite" / "spider2-lite.jsonl"
DEFAULT_OUT = REPO_ROOT / "submission-spider2-lite"

RUN_NAMES = ("hourly", "hourly-sf", "hourly-ga", "hourly-sf_bq")


def load_secrets() -> tuple[list[str], list[str]]:
    """Return (sensitive_strings_to_redact, low_sensitivity_identifiers).

    Sensitive secrets get aggressive redaction (full + prefix-extension match).
    Identifiers (account, user) get exact-string redaction only.
    """
    secrets: list[str] = []
    idents: list[str] = []

    sf_cred = SCRIPT_DIR / "snowflake_credential.json"
    if sf_cred.exists():
        try:
            d = json.loads(sf_cred.read_text())
            for k in ("password", "token", "private_key"):
                v = d.get(k)
                if isinstance(v, str) and v:
                    secrets.append(v)
            for k in ("account", "user"):
                v = d.get(k)
                if isinstance(v, str) and v:
                    idents.append(v)
        except json.JSONDecodeError:
            print(f"WARN: could not parse {sf_cred}", file=sys.stderr)

    adc = Path.home() / ".config" / "gcloud" / "application_default_credentials.json"
    if adc.exists():
        try:
            d = json.loads(adc.read_text())
            for k in ("refresh_token", "client_secret", "access_token"):
                v = d.get(k)
                if isinstance(v, str) and v:
                    secrets.append(v)
        except json.JSONDecodeError:
            pass

    secrets = [s for s in secrets if len(s) >= 16]
    idents = [s for s in idents if len(s) >= 6]
    return secrets, idents


# Characters that can appear in a base64url JWT or an OAuth refresh token,
# i.e. characters we treat as "still part of the secret" when extending a
# match from a known prefix.
_TOKEN_CHARS = set(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.+/="
)


def redact(text: str, secrets: list[str], idents: list[str], home: str) -> str:
    """Remove every full or truncated occurrence of a known secret.

    Step 1: full-string replacement (catches the easy case where the agent
            printed the secret verbatim).
    Step 2: prefix-extension. For each secret, find any occurrence of its
            first 20 chars and consume everything after it that still looks
            like part of the same opaque token. This catches cases where
            Python's repr() truncated a long string (e.g. `'token': 'eyJ...'`
            shown without the final 200 chars).
    Step 3: low-sensitivity identifiers (account, user) — exact string only.
    Step 4: collapse home-dir paths to `~` for cleanliness (not a secret).
    """
    for s in secrets:
        text = text.replace(s, "[REDACTED]")

    for s in secrets:
        if len(s) < 20:
            continue
        prefix = s[:20]
        out: list[str] = []
        i = 0
        while True:
            j = text.find(prefix, i)
            if j == -1:
                out.append(text[i:])
                break
            out.append(text[i:j])
            # Extend through any contiguous run of token chars after the prefix.
            k = j + len(prefix)
            while k < len(text) and text[k] in _TOKEN_CHARS:
                k += 1
            out.append("[REDACTED]")
            i = k
        text = "".join(out)

    for ident in idents:
        text = text.replace(ident, "[REDACTED-ID]")

    text = text.replace(home, "~")
    return text


def load_all_iids() -> list[str]:
    ids = []
    with JSONL_PATH.open() as f:
        for line in f:
            line = line.strip()
            if line:
                ids.append(json.loads(line)["instance_id"])
    return ids


def parse_eval_scores(eval_path: Path) -> dict[str, int] | None:
    """Pull the last `{...}` per-instance score dict out of evaluate.py stdout."""
    if not eval_path.exists():
        return None
    text = eval_path.read_text()
    candidates = re.findall(r"^\{[^}]+\}$", text, re.MULTILINE)
    for raw in reversed(candidates):
        try:
            d = ast.literal_eval(raw)
        except (ValueError, SyntaxError):
            continue
        if isinstance(d, dict) and d and all(isinstance(v, int) for v in d.values()):
            return d
    return None


def collect_eval_summary() -> tuple[list[dict], dict[str, int]]:
    """Per-run summary rows + the merged {iid: score} map across runs."""
    rows = []
    merged: dict[str, int] = {}
    for run in RUN_NAMES:
        scores = parse_eval_scores(RUNS_DIR / run / "eval_stdout.txt")
        if scores is None:
            rows.append({"run": run, "attempted": 0, "passed": 0, "pct": None})
            continue
        attempted = len(scores)
        passed = sum(1 for v in scores.values() if v == 1)
        rows.append({
            "run": run,
            "attempted": attempted,
            "passed": passed,
            "pct": round(100 * passed / attempted, 1) if attempted else None,
        })
        merged.update(scores)
    return rows, merged


def write_method_md(out: Path, eval_rows: list[dict], merged_scores: dict[str, int]) -> None:
    total_attempted = sum(r["attempted"] for r in eval_rows)
    total_passed = sum(r["passed"] for r in eval_rows)
    overall_pct = (
        round(100 * total_passed / total_attempted, 1) if total_attempted else 0.0
    )

    body = f"""# Method — Spider2-Lite submission

**Method name:** Claude Code Agent (Sonnet)

## Approach

For each instance in `spider2-lite.jsonl`, a fresh Claude Code subprocess
(`claude -p` with `--model sonnet`, `--permission-mode bypassPermissions`,
`--output-format json`) is invoked in a per-instance workspace directory.
The agent receives:

- `question.md` containing the natural-language question
- A `DB_schema/` symlink pointing to the dataset's schema documentation
  (DDL.csv plus per-table JSON column descriptions)
- For SQLite (`local*`) instances: the SQLite database file itself
- For Snowflake (`sf*`, `sf_bq*`) instances: a `snowflake_credential.json`
  file with PAT-based auth
- For BigQuery (`bq*`, `ga*`) instances: ambient ADC credentials at
  `~/.config/gcloud/application_default_credentials.json`
- Optional external-knowledge markdown referenced by the question

The agent runs autonomously with bash + Python tools (no MCP servers, no
human input, no review of intermediate outputs by the operator). It is
expected to:

1. Read the question and any external-knowledge file
2. Inspect the schema docs (the prompt explicitly forbids querying
   `INFORMATION_SCHEMA` — local docs are authoritative)
3. Iterate on SQL until confident, then produce two files in its working
   directory: `<instance_id>.csv` (the predicted answer) and
   `<instance_id>.sql` (the SQL query used)

A per-engine system prompt provides engine-specific guidance (e.g. fully-
qualified Snowflake identifiers, BigQuery `_TABLE_SUFFIX` for wildcard
tables). The driver code is at
`methods/spider-agent-lite/run_claude_code_lite.py`; per-engine prompts
are the constants `LOCAL_SYSTEM_PROMPT_TEMPLATE`,
`BIGQUERY_SYSTEM_PROMPT_TEMPLATE`, and `SNOWFLAKE_SYSTEM_PROMPT_TEMPLATE`
in that file.

## Final-result rule

Per the leaderboard regulations: **one final autonomous result per
question.** No majority voting, no manual selection, no rerunning based
on knowledge of the gold answer.

One exception worth disclosing for transparency: instance `ga001` was
re-run once. The first attempt produced no CSV — the agent encountered a
transient Google BigQuery RAPT (Reauthentication Token) expiry mid-call
and gave up rather than retrying with refreshed credentials. The retry
was a re-execution of the same autonomous procedure (no prompt change,
no model change, no gold-answer awareness), and produced a CSV on the
second attempt. We treated this as recovering a transport-level failure
in the original run rather than a "best-of-N" selection.

## Logs / timestamps

Each instance's reasoning trace is the Claude Code `session.jsonl`
captured during the run (one event per assistant message and tool call,
each with an ISO-8601 timestamp). Six instances in the early `local*+bq*`
batch (`bq039, bq064, bq066, bq076, bq090, bq098`) lost both
`session.jsonl` and `trajectory.json` to operator error before the
submission was assembled — those answers (CSV/SQL) were retained, but
their trace files contain only a brief stub explaining the gap. No
prompt or model differences distinguish those instances from the rest of
the run.

## Coverage gaps

Three instances are missing artifacts in this submission and we are
disclosing rather than re-running, in keeping with the "one autonomous
final result per question" rule:

- `sf_bq420` — agent failed to produce a CSV; no SQL either
- `bq039`, `sf_bq450` — CSV produced; SQL not retained

We did not re-run these to fill the gaps.

## Self-evaluation

We ran `spider2-lite/evaluation_suite/evaluate.py --mode exec_result`
locally over the predicted CSVs. Per-run breakdown:

| Run | Coverage | Attempted | Passed | Pass % |
|---|---|---|---|---|
"""
    coverage_map = {
        "hourly": "local* + bq* (135 + 180 = 315)",
        "hourly-sf": "sf* pure Snowflake (18)",
        "hourly-ga": "ga* GA4 + Firebase on BigQuery (25)",
        "hourly-sf_bq": "sf_bq* on Snowflake (189)",
    }
    for r in eval_rows:
        body += (
            f"| `{r['run']}` | {coverage_map.get(r['run'], '')} | "
            f"{r['attempted']} | {r['passed']} | "
            f"{r['pct']:.1f}% |\n"
            if r["pct"] is not None
            else f"| `{r['run']}` | {coverage_map.get(r['run'], '')} | "
                 f"{r['attempted']} | {r['passed']} | n/a |\n"
        )
    body += (
        f"| **TOTAL** |  | **{total_attempted}** | "
        f"**{total_passed}** | **{overall_pct:.1f}%** |\n"
    )
    body += f"""
Self-reported aggregate pass rate: **{total_passed} / {total_attempted} = {overall_pct:.1f}%**
(of evaluated CSVs); **{total_passed} / 547 = {round(100 * total_passed / 547, 1):.1f}%** of the full benchmark.

These numbers are produced by the maintainer's evaluator on our local
machine using the released gold answers. Final scoring is at the
maintainer's discretion.

## Reproduction

The driver code, prompts, and per-engine workspace setup are visible at
`methods/spider-agent-lite/{{run_claude_code_lite,run_batch,run_hourly}}.py`
in our repository. The submission bundle was assembled by
`methods/spider-agent-lite/build_submission.py` from the four `runs/*`
directories.
"""

    (out / "method.md").write_text(body)


def write_eval_summary(out: Path, eval_rows: list[dict]) -> None:
    body = "# Evaluation summary (self-reported)\n\n"
    body += "Generated by `evaluate.py --mode exec_result` against the released gold answers.\n\n"
    body += "| Run | Attempted | Passed | Pass % |\n"
    body += "|---|---|---|---|\n"
    total_a, total_p = 0, 0
    for r in eval_rows:
        a, p, pct = r["attempted"], r["passed"], r["pct"]
        body += (
            f"| {r['run']} | {a} | {p} | "
            + (f"{pct:.1f}%" if pct is not None else "n/a")
            + " |\n"
        )
        total_a += a
        total_p += p
    overall = round(100 * total_p / total_a, 1) if total_a else 0.0
    body += f"| **TOTAL** | **{total_a}** | **{total_p}** | **{overall:.1f}%** |\n"
    (out / "eval_summary.md").write_text(body)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT,
                        help=f"Output dir (default: {DEFAULT_OUT})")
    parser.add_argument("--clean", action="store_true",
                        help="Wipe the output dir before writing")
    args = parser.parse_args()

    out: Path = args.out
    if args.clean and out.exists():
        shutil.rmtree(out)
    csv_dir = out / "csv"
    sql_dir = out / "sql"
    trace_dir = out / "traces"
    for d in (csv_dir, sql_dir, trace_dir):
        d.mkdir(parents=True, exist_ok=True)

    secrets, idents = load_secrets()
    home = str(Path.home())
    print(f"Loaded {len(secrets)} secret(s) (lengths: {[len(s) for s in secrets]}) "
          f"and {len(idents)} identifier(s) to redact from traces.")

    found = {"csv": set(), "sql": set(), "trace": set()}
    trace_kind = {"session.jsonl": 0, "trajectory.json": 0}

    for run in RUN_NAMES:
        rdir = RUNS_DIR / run
        if not rdir.exists():
            print(f"WARN: missing run dir: {rdir}", file=sys.stderr)
            continue
        for iid_dir in sorted(rdir.iterdir()):
            if not iid_dir.is_dir() or iid_dir.name.startswith("_"):
                continue
            iid = iid_dir.name

            csv_src = iid_dir / f"{iid}.csv"
            if csv_src.exists() and csv_src.stat().st_size > 0:
                shutil.copy(csv_src, csv_dir / f"{iid}.csv")
                found["csv"].add(iid)

            sql_src = iid_dir / f"{iid}.sql"
            if sql_src.exists() and sql_src.stat().st_size > 0:
                shutil.copy(sql_src, sql_dir / f"{iid}.sql")
                found["sql"].add(iid)

            session = iid_dir / "session.jsonl"
            traj = iid_dir / "trajectory.json"
            if session.exists() and session.stat().st_size > 0:
                content = redact(session.read_text(errors="replace"), secrets, idents, home)
                (trace_dir / f"{iid}.jsonl").write_text(content)
                found["trace"].add(iid)
                trace_kind["session.jsonl"] += 1
            elif traj.exists() and traj.stat().st_size > 0:
                content = redact(traj.read_text(errors="replace"), secrets, idents, home)
                (trace_dir / f"{iid}.json").write_text(content)
                found["trace"].add(iid)
                trace_kind["trajectory.json"] += 1
            else:
                # Neither trace artifact survives. Write a small honest stub so
                # every submitted answer has a trace file with the instance ID
                # in the name, as required by the leaderboard guidelines.
                stub = {
                    "instance_id": iid,
                    "trace_available": False,
                    "note": (
                        "The Claude Code session.jsonl and trajectory.json for "
                        "this instance were not retained on disk. The agent did "
                        "produce a CSV (and usually a SQL) artifact for this "
                        "instance — see ../csv/{iid}.csv and ../sql/{iid}.sql. "
                        "No prompt or model differences from the reproducible "
                        "runs documented in method.md."
                    ).format(iid=iid),
                    "run_dir": str(iid_dir.relative_to(REPO_ROOT)),
                }
                (trace_dir / f"{iid}.json").write_text(json.dumps(stub, indent=2))
                found["trace"].add(iid)
                trace_kind.setdefault("stub", 0)
                trace_kind["stub"] += 1

    all_ids = set(load_all_iids())
    eval_rows, merged_scores = collect_eval_summary()

    manifest = {
        "benchmark": "Spider2-Lite",
        "total_instances_in_benchmark": len(all_ids),
        "csv_count": len(found["csv"]),
        "sql_count": len(found["sql"]),
        "trace_count": len(found["trace"]),
        "trace_source_breakdown": trace_kind,
        "missing_csv": sorted(all_ids - found["csv"]),
        "missing_sql": sorted(all_ids - found["sql"]),
        "missing_trace": sorted(all_ids - found["trace"]),
        "secrets_redacted_from_traces": len(secrets),
        "identifiers_redacted_from_traces": len(idents),
        "self_reported_eval": {
            "per_run": eval_rows,
            "aggregate_attempted": sum(r["attempted"] for r in eval_rows),
            "aggregate_passed": sum(r["passed"] for r in eval_rows),
        },
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2))
    write_method_md(out, eval_rows, merged_scores)
    write_eval_summary(out, eval_rows)

    n = len(all_ids)
    print()
    print(f"Bundle written to: {out}")
    print(f"  csv/    {manifest['csv_count']} / {n}")
    print(f"  sql/    {manifest['sql_count']} / {n}")
    print(f"  traces/ {manifest['trace_count']} / {n}  "
          f"(session.jsonl={trace_kind['session.jsonl']}, "
          f"trajectory.json={trace_kind['trajectory.json']})")
    if manifest["missing_csv"]:
        print(f"  missing CSV ({len(manifest['missing_csv'])}): {manifest['missing_csv']}")
    if manifest["missing_sql"]:
        print(f"  missing SQL ({len(manifest['missing_sql'])}): {manifest['missing_sql']}")
    if manifest["missing_trace"]:
        print(f"  missing trace ({len(manifest['missing_trace'])}): {manifest['missing_trace']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
