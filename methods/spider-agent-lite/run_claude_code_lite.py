#!/usr/bin/env python3
"""Run Claude Code on Spider2-Lite SQLite (`local*`) and BigQuery (`bq*`) instances.

For each requested instance:
  1. Build a per-task workspace under runs/<run_name>/<instance_id>/ —
     for `local*`: the .sqlite file (symlink) + question.md + optional ext-knowledge md.
     for `bq*`:    a `DB_schema/` symlink to the dataset docs + question.md + optional ext-knowledge md.
  2. Invoke `claude -p` non-interactively in that workspace, with the
     appropriate (SQLite or BigQuery) system prompt appended.
  3. Expect Claude to write <instance_id>.csv and <instance_id>.sql in the
     workspace.

After all runs, gather the .csv files into submissions/<run_name>/ and print
the evaluator command.

BigQuery auth: Application Default Credentials. Set
GOOGLE_APPLICATION_CREDENTIALS to your ADC json (or service account key) before
invoking; the env passes through to the claude subprocess unchanged.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]  # .../Spider2
DEFAULT_JSONL = REPO_ROOT / "spider2-lite" / "spider2-lite.jsonl"
LOCALDB_DIR = REPO_ROOT / "spider2-lite" / "resource" / "databases" / "spider2-localdb"
BQ_SCHEMA_DIR = REPO_ROOT / "spider2-lite" / "resource" / "databases" / "bigquery"
SNOWFLAKE_SCHEMA_DIR = REPO_ROOT / "spider2-lite" / "resource" / "databases" / "snowflake"
DOCS_DIR = REPO_ROOT / "spider2-lite" / "resource" / "documents"
BASELINE_DIR = Path(__file__).resolve().parent

# Order matters: longer prefixes must come before shorter ones that they share
# a stem with (none currently). `sf` matches both `sf*` and `sf_bq*`, both of
# which we route to the Snowflake driver path. `ga*` (Google Analytics on
# BigQuery) is dispatched separately but uses the BigQuery driver path.
SUPPORTED_PREFIXES = ("local", "bq", "sf", "ga")


def instance_kind(instance_id: str) -> str:
    """Return the dispatch key ('local', 'bq', 'sf', or 'ga') for an instance_id."""
    for prefix in SUPPORTED_PREFIXES:
        if instance_id.startswith(prefix):
            return prefix
    raise ValueError(f"Unsupported instance prefix: {instance_id!r}")


LOCAL_SYSTEM_PROMPT_TEMPLATE = """\
You are a data scientist solving a Spider2-Lite SQLite question.

You are working in the current directory. It contains:
- A SQLite database file: {db}.sqlite
- A question file: question.md
- Optionally, an external-knowledge markdown document referenced in the question.

Your task:
1. Read question.md first. Then read any external-knowledge .md file present
   (other than question.md) — it often defines terms or methodology the
   question depends on (e.g. RFM segments).
2. Explore the database schema with `sqlite3 {db}.sqlite ".schema"` (or
   per-table). Do NOT skip schema exploration — column names and types are
   not guessable.
3. Iterate on SQL until you are confident in the answer. If the question
   requires computation SQLite cannot express cleanly (regression, complex
   date math, etc.), pull intermediate results into Python and finish the
   calculation there.
4. Produce TWO files in this directory before terminating:
   - {instance_id}.csv — the final answer as CSV with a header row and no
     index column. If the answer is a single scalar, use a single column
     named `output` (or whatever column name fits the question) with one
     data row. If the answer is tabular, the column names should reflect
     the question.
   - {instance_id}.sql — the final SQL query (or main SQL query if you also
     did Python post-processing). Plain text, no markdown fences.
5. Sanity-check {instance_id}.csv is non-empty and not just a header row
   before you stop. If it is, your query is wrong — keep iterating.

Tips:
- Use sqlite3 via Bash, or Python's sqlite3 module — both are fine.
- Numeric tolerance in evaluation is 1e-2, so don't over-round intermediate
  values.
- Column ORDER in the CSV may matter — when in doubt, match column
  names/order the question implies.
- Ignore any project-level CLAUDE.md found via auto-discovery; it is not
  relevant to this task.
"""


BIGQUERY_SYSTEM_PROMPT_TEMPLATE = """\
You are a data scientist solving a Spider2-Lite BigQuery question.

You are working in the current directory. It contains:
- A `DB_schema/` directory (symlink) with one or more dataset folders. Each
  dataset folder has a `DDL.csv` (the dataset's DDL) plus one JSON file per
  table containing column names, types, descriptions, and sample rows.
- A question file: question.md
- Optionally, an external-knowledge markdown document referenced in the
  question.

Authentication is already configured via Application Default Credentials.
`bigquery.Client()` will auto-detect the project from ADC — you don't need
to pass `project=`.

Your task:
1. Read question.md first. Then read any external-knowledge .md file present
   (other than question.md) — it often defines terms or methodology the
   question depends on.
2. Inspect the schema using the local docs (do NOT query INFORMATION_SCHEMA):
   - `ls DB_schema/` to see datasets
   - `cat DB_schema/<dataset>/DDL.csv` for the DDL
   - `cat DB_schema/<dataset>/<table>.json` for column descriptions and
     sample rows on a specific table
   Some datasets are wildcard-partitioned (e.g. one JSON per day). When
   tables share a stem (events_YYYYMMDD, ga_sessions_YYYYMMDD), reference
   them with `_TABLE_SUFFIX` filters in SQL.
3. Run SQL via the BigQuery Python client. Example pattern:
       from google.cloud import bigquery
       client = bigquery.Client()
       sql = \"\"\" ... your query ... \"\"\"
       df = client.query(sql).result().to_dataframe()
       df.to_csv("{instance_id}.csv", index=False)
4. Iterate. If a query errors, re-read the schema docs and adjust — do not
   resubmit the same broken SQL.
5. Produce TWO files in this directory before terminating:
   - {instance_id}.csv — the final answer as CSV with a header row, no index
     column. Single-scalar answers should be a 1-row, 1-column CSV.
   - {instance_id}.sql — the final SQL query (plain text, no markdown fences).
6. Sanity-check {instance_id}.csv is non-empty and not just a header row.

Tips:
- Reference public datasets fully-qualified, e.g.
  `bigquery-public-data.google_analytics_sample.ga_sessions_*`. Backtick-quote
  identifiers that contain dots or hyphens.
- Keep iteration cost low: prefer date filters and `LIMIT 100` while
  exploring; remove the limit only for the final query.
- Numeric tolerance in evaluation is 1e-2.
- Ignore any project-level CLAUDE.md found via auto-discovery; it is not
  relevant to this task.
"""


SNOWFLAKE_SYSTEM_PROMPT_TEMPLATE = """\
You are a data scientist solving a Spider2-Lite Snowflake question.

You are working in the current directory. It contains:
- A `DB_schema/` directory (symlink) with one or more dataset folders. Each
  dataset folder has a `DDL.csv` (the dataset's DDL) plus one JSON file per
  table containing column names, types, descriptions, and sample rows.
- A `snowflake_credential.json` file with connection credentials (account,
  user, and a programmatic-access-token-style password).
- A question file: question.md
- Optionally, an external-knowledge markdown document referenced in the
  question.

Authentication: load `snowflake_credential.json` from the current directory
and splat it into the connector. The credential file already contains the
correct `authenticator` value if a PAT is in use.

    import json, snowflake.connector
    creds = json.load(open("snowflake_credential.json"))
    conn = snowflake.connector.connect(**creds)

Your task:
1. Read question.md first. Then read any external-knowledge .md file present
   (other than question.md) — it often defines terms or methodology the
   question depends on.
2. Inspect the schema using the local docs (do NOT query INFORMATION_SCHEMA):
   - `ls DB_schema/` to see datasets
   - `cat DB_schema/<dataset>/DDL.csv` for the DDL
   - `cat DB_schema/<dataset>/<table>.json` for column descriptions and
     sample rows on a specific table
3. Run SQL via the Snowflake Python connector. Example pattern:
       import json, snowflake.connector
       creds = json.load(open("snowflake_credential.json"))
       conn = snowflake.connector.connect(**creds)
       cur = conn.cursor()
       cur.execute(\"\"\" ... your query ... \"\"\")
       df = cur.fetch_pandas_all()
       df.to_csv("{instance_id}.csv", index=False)
4. Iterate. If a query errors, re-read the schema docs and adjust — do not
   resubmit the same broken SQL.
5. Produce TWO files in this directory before terminating:
   - {instance_id}.csv — the final answer as CSV with a header row, no index
     column. Single-scalar answers should be a 1-row, 1-column CSV.
   - {instance_id}.sql — the final SQL query (plain text, no markdown fences).
6. Sanity-check {instance_id}.csv is non-empty and not just a header row.

Tips:
- Snowflake identifiers fold to UPPERCASE by default. Reference tables fully
  qualified as DATABASE.SCHEMA.TABLE, matching the case shown in DDL.csv.
  Double-quote identifiers that are case-sensitive or contain special chars.
- Use `cur.fetch_pandas_all()` for tabular results — it preserves column
  names and types better than `cur.fetchall()`.
- Numeric tolerance in evaluation is 1e-2.
- Ignore any project-level CLAUDE.md found via auto-discovery; it is not
  relevant to this task.
"""


SYSTEM_PROMPT_TEMPLATES = {
    "local": LOCAL_SYSTEM_PROMPT_TEMPLATE,
    "bq": BIGQUERY_SYSTEM_PROMPT_TEMPLATE,
    "sf": SNOWFLAKE_SYSTEM_PROMPT_TEMPLATE,
    "ga": BIGQUERY_SYSTEM_PROMPT_TEMPLATE,
}


def load_instances(jsonl_path: Path) -> dict[str, dict]:
    instances: dict[str, dict] = {}
    with jsonl_path.open() as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            instances[row["instance_id"]] = row
    return instances


def preflight_bigquery() -> list[str]:
    """Return a list of human-readable warnings about the current BQ auth state.

    Empty list = looks fine. Non-empty = caller should warn but continue.
    """
    warnings: list[str] = []
    gac = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    adc_default = Path.home() / ".config" / "gcloud" / "application_default_credentials.json"
    if gac:
        if not Path(gac).exists():
            warnings.append(f"GOOGLE_APPLICATION_CREDENTIALS={gac} but the file does not exist.")
    elif not adc_default.exists():
        warnings.append(
            "Neither GOOGLE_APPLICATION_CREDENTIALS nor the default ADC file "
            f"({adc_default}) is present. BigQuery queries will fail. Run "
            "`gcloud auth application-default login`."
        )
    return warnings


def preflight_snowflake() -> list[str]:
    """Return human-readable warnings about the current Snowflake auth state."""
    warnings: list[str] = []
    cred_path = BASELINE_DIR / "snowflake_credential.json"
    if not cred_path.exists():
        warnings.append(
            f"Snowflake credential file not found at {cred_path}. "
            "Snowflake queries will fail."
        )
        return warnings
    try:
        creds = json.loads(cred_path.read_text())
    except json.JSONDecodeError as e:
        warnings.append(f"snowflake_credential.json is not valid JSON: {e}")
        return warnings
    for required in ("account", "user"):
        if not creds.get(required):
            warnings.append(f"snowflake_credential.json missing required field: {required!r}")
    if not (creds.get("password") or creds.get("token") or creds.get("private_key_file")):
        warnings.append(
            "snowflake_credential.json has no password / token / private_key_file — "
            "auth will fail."
        )
    return warnings


def _replace_symlink(target: Path, src: Path) -> None:
    """Idempotent symlink: remove any existing entry at `target`, then symlink to `src`."""
    if target.is_symlink() or target.exists():
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        else:
            target.unlink()
    target.symlink_to(src)


def build_workspace(workspace: Path, row: dict) -> None:
    """Create a per-task workspace. Dispatches on instance prefix."""
    workspace.mkdir(parents=True, exist_ok=True)
    iid = row["instance_id"]
    kind = instance_kind(iid)
    db_name = row["db"]

    if kind == "local":
        db_src = LOCALDB_DIR / f"{db_name}.sqlite"
        if not db_src.exists():
            raise FileNotFoundError(f"SQLite DB not found: {db_src}")
        _replace_symlink(workspace / f"{db_name}.sqlite", db_src)
        db_locator_md = f"**SQLite database file:** `{db_name}.sqlite`"
    elif kind in ("bq", "ga"):
        db_src = BQ_SCHEMA_DIR / db_name
        if not db_src.exists():
            raise FileNotFoundError(f"BigQuery schema dir not found: {db_src}")
        _replace_symlink(workspace / "DB_schema", db_src)
        db_locator_md = (
            "**BigQuery schema docs:** `DB_schema/` (symlink). The actual data "
            "lives in BigQuery — query it via Python with the `google.cloud.bigquery` "
            "client. Do NOT query INFORMATION_SCHEMA; the docs in `DB_schema/` "
            "are authoritative."
        )
    elif kind == "sf":
        db_src = SNOWFLAKE_SCHEMA_DIR / db_name
        if not db_src.exists():
            raise FileNotFoundError(f"Snowflake schema dir not found: {db_src}")
        _replace_symlink(workspace / "DB_schema", db_src)
        cred_src = BASELINE_DIR / "snowflake_credential.json"
        if not cred_src.exists():
            raise FileNotFoundError(f"Snowflake credential file not found: {cred_src}")
        shutil.copy(cred_src, workspace / "snowflake_credential.json")
        db_locator_md = (
            "**Snowflake schema docs:** `DB_schema/` (symlink). The actual data "
            "lives in Snowflake — query it via Python with `snowflake.connector`, "
            "loading creds from `snowflake_credential.json` in this directory. Do "
            "NOT query INFORMATION_SCHEMA; the docs in `DB_schema/` are authoritative."
        )
    else:
        raise AssertionError(f"unhandled kind: {kind}")

    ext = row.get("external_knowledge")
    if ext:
        ext_src = DOCS_DIR / ext
        if not ext_src.exists():
            raise FileNotFoundError(f"External knowledge doc not found: {ext_src}")
        shutil.copy(ext_src, workspace / ext)

    question_md = workspace / "question.md"
    question_md.write_text(
        f"# Spider2-Lite question — {iid}\n\n"
        f"{db_locator_md}\n\n"
        + (f"**External knowledge:** `{ext}` (read it!)\n\n" if ext else "")
        + f"**Required outputs in this directory:**\n"
        f"- `{iid}.csv` — final answer (CSV with header, no index)\n"
        f"- `{iid}.sql` — the SQL you used\n\n"
        f"## Question\n\n{row['question']}\n"
    )


def run_claude(workspace: Path, row: dict, timeout_s: int) -> dict:
    kind = instance_kind(row["instance_id"])
    system_prompt = SYSTEM_PROMPT_TEMPLATES[kind].format(
        db=row["db"], instance_id=row["instance_id"]
    )
    cmd = [
        "claude",
        "-p",
        "Solve the task described in question.md. Read it fully before acting.",
        "--append-system-prompt",
        system_prompt,
        "--permission-mode",
        "bypassPermissions",
        "--output-format",
        "json",
        "--model",
        "sonnet",
    ]
    print(f"  $ (cwd={workspace.name}) claude -p ...", flush=True)
    started = dt.datetime.now()
    # Drop ANTHROPIC_API_KEY so the CLI falls back to OAuth/keychain auth
    # (the user's interactive Claude Code subscription).
    child_env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    # Prepend our venv's bin so Claude's bash inherits the BigQuery / pandas
    # Python deps regardless of how the driver itself was launched.
    venv_bin = Path(sys.prefix) / "bin"
    if venv_bin.exists():
        child_env["PATH"] = f"{venv_bin}{os.pathsep}{child_env.get('PATH', '')}"
    try:
        proc = subprocess.run(
            cmd,
            cwd=workspace,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=child_env,
        )
    except subprocess.TimeoutExpired as e:
        return {
            "ok": False,
            "reason": f"timeout after {timeout_s}s",
            "stdout": (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or ""),
            "stderr": (e.stderr or b"").decode(errors="replace") if isinstance(e.stderr, bytes) else (e.stderr or ""),
            "duration_s": (dt.datetime.now() - started).total_seconds(),
        }
    duration = (dt.datetime.now() - started).total_seconds()
    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "stdout": proc.stdout,
        "stderr": proc.stderr,
        "duration_s": duration,
    }


def copy_session_jsonl(workspace: Path, trajectory_stdout: str) -> Path | None:
    """Locate the Claude Code session JSONL for this run and copy it into the workspace.

    Claude Code persists each session at:
      ~/.claude/projects/<encoded-cwd>/<session-id>.jsonl
    where <encoded-cwd> is the absolute cwd with '/' replaced by '-'.
    """
    try:
        envelope = json.loads(trajectory_stdout)
    except (json.JSONDecodeError, TypeError):
        return None
    session_id = envelope.get("session_id")
    if not session_id:
        return None
    # Claude Code encodes the cwd by replacing path-unsafe chars ('/', '_', '.')
    # with '-'. E.g. /Users/ronpotok/nodal_code/... -> -Users-ronpotok-nodal-code-...
    raw = str(workspace.resolve())
    encoded = raw.translate(str.maketrans({"/": "-", "_": "-", ".": "-"}))
    src = Path.home() / ".claude" / "projects" / encoded / f"{session_id}.jsonl"
    if not src.exists():
        return None
    dst = workspace / "session.jsonl"
    shutil.copy(src, dst)
    return dst


def assemble_submission(run_dir: Path, instance_ids: list[str]) -> tuple[Path, list[str], list[str]]:
    submissions_root = BASELINE_DIR / "submissions" / run_dir.name
    submissions_root.mkdir(parents=True, exist_ok=True)
    found, missing = [], []
    for iid in instance_ids:
        csv_src = run_dir / iid / f"{iid}.csv"
        if csv_src.exists() and csv_src.stat().st_size > 0:
            shutil.copy(csv_src, submissions_root / f"{iid}.csv")
            found.append(iid)
        else:
            missing.append(iid)
    return submissions_root, found, missing


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instances", required=True,
                        help="Comma-separated list of instance_ids, e.g. local008,local007,local003")
    parser.add_argument("--run-name", default=dt.datetime.now().strftime("%Y%m%d-%H%M%S"))
    parser.add_argument("--jsonl", default=str(DEFAULT_JSONL))
    parser.add_argument("--timeout", type=int, default=600,
                        help="Per-task timeout in seconds (default 600 = 10 min)")
    parser.add_argument("--debug", action="store_true",
                        help="Copy the full Claude Code session JSONL into each workspace as session.jsonl")
    args = parser.parse_args()

    jsonl_path = Path(args.jsonl)
    instances = load_instances(jsonl_path)

    requested = [s.strip() for s in args.instances.split(",") if s.strip()]
    unknown = [iid for iid in requested if iid not in instances]
    if unknown:
        print(f"ERROR: unknown instance_ids: {unknown}", file=sys.stderr)
        return 2
    unsupported = [iid for iid in requested if not any(iid.startswith(p) for p in SUPPORTED_PREFIXES)]
    if unsupported:
        print(f"ERROR: this driver supports {SUPPORTED_PREFIXES} prefixes; got: {unsupported}", file=sys.stderr)
        return 2
    if any(instance_kind(iid) == "bq" for iid in requested):
        preflight_warnings = preflight_bigquery()
        for w in preflight_warnings:
            print(f"WARNING: {w}", file=sys.stderr)

    run_dir = BASELINE_DIR / "runs" / args.run_name
    run_dir.mkdir(parents=True, exist_ok=True)
    print(f"Run directory: {run_dir}")

    summary = []
    for iid in requested:
        row = instances[iid]
        workspace = run_dir / iid
        print(f"\n=== {iid} (db={row['db']}, ext={row.get('external_knowledge')}) ===")
        build_workspace(workspace, row)
        result = run_claude(workspace, row, timeout_s=args.timeout)

        # Persist trajectory / stdout for debugging.
        (workspace / "trajectory.json").write_text(result.get("stdout") or "")
        if result.get("stderr"):
            (workspace / "stderr.txt").write_text(result["stderr"])

        session_dst = None
        if args.debug:
            session_dst = copy_session_jsonl(workspace, result.get("stdout") or "")
            if session_dst is None:
                print(f"  WARNING: --debug set but session JSONL not found for {iid}")

        csv_path = workspace / f"{iid}.csv"
        sql_path = workspace / f"{iid}.sql"
        produced_csv = csv_path.exists() and csv_path.stat().st_size > 0
        produced_sql = sql_path.exists() and sql_path.stat().st_size > 0
        status = "ok" if produced_csv else "no-csv"
        print(f"  -> duration={result.get('duration_s'):.1f}s "
              f"csv={produced_csv} sql={produced_sql} status={status} "
              f"reason={result.get('reason', '')}")
        summary.append({
            "instance_id": iid,
            "duration_s": result.get("duration_s"),
            "csv": produced_csv,
            "sql": produced_sql,
            "ok": result.get("ok"),
            "reason": result.get("reason"),
        })

    submissions_root, found, missing = assemble_submission(run_dir, requested)
    print("\n=== Summary ===")
    for s in summary:
        print(f"  {s['instance_id']}: csv={s['csv']} sql={s['sql']} "
              f"duration={s['duration_s']:.1f}s")
    print(f"\nSubmission dir: {submissions_root}")
    if missing:
        print(f"  WARNING: missing CSVs for: {missing}")
    print(f"  Included: {found}")

    print("\nNext step — evaluate:")
    eval_script = REPO_ROOT / "spider2-lite" / "evaluation_suite" / "evaluate.py"
    gold_dir = REPO_ROOT / "spider2-lite" / "evaluation_suite" / "gold"
    print(f"  python {eval_script} \\")
    print(f"    --result_dir {submissions_root} \\")
    print(f"    --gold_dir {gold_dir} \\")
    print(f"    --mode exec_result")

    return 0


if __name__ == "__main__":
    sys.exit(main())
