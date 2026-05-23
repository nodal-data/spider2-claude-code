# spider2-claude-code

Run the [Spider2-lite](https://github.com/xlang-ai/Spider2) text-to-SQL benchmark
with [Claude Code](https://github.com/anthropics/claude-code) as the underlying
agent. This repo is a thin overlay on top of the upstream benchmark — about
eight small scripts that spawn `claude -p` per question, capture output, and
feed results to the official evaluator.

Published by [Nodal](https://nodaldata.io) so anyone can reproduce the numbers
we posted.

See [`RESULTS.md`](./RESULTS.md) for the latest run.

## Quickstart

```bash
git clone https://github.com/nodaldata/spider2-claude-code.git
cd spider2-claude-code

./bootstrap.sh                # clones xlang-ai/Spider2 and overlays it here

# (For local* instances only) download the 1.6 GB SQLite DB pack and unzip into
#   spider2-lite/resource/databases/spider2-localdb/
# Direct link:
#   https://drive.google.com/file/d/1coEVsCZq-Xvj9p2TnhBFoFTsY-UoYGmG/view
# Skip this if you only want to run bq*/sf*/ga* instances.

# credentials (only for the sources you'll use)
cp methods/spider-agent-lite/snowflake_credential.example.json \
   methods/spider-agent-lite/snowflake_credential.json
# edit snowflake_credential.json with your PAT
gcloud auth application-default login   # for BigQuery and GA4 instances

# install + smoke test
python -m venv .venv && source .venv/bin/activate
pip install -e .
python methods/spider-agent-lite/run_batch.py --limit 3 --run-name smoke
```

You also need the `claude` CLI on your PATH. See
<https://docs.claude.com/en/docs/claude-code>.

## What's in this repo

Everything outside `bootstrap.sh` and the docs lives under
`methods/spider-agent-lite/`:

| File | Purpose |
|---|---|
| `run_claude_code_lite.py` | Core driver. Spawns `claude -p` per instance in an isolated workspace; handles SQLite, BigQuery, Snowflake, and GA4 sources; collects CSV/SQL output. |
| `run_batch.py` | Batch coordinator. Picks N instances (by limit, sample, or id list), runs them in parallel, assembles a submission, and runs the official evaluator. |
| `run_hourly.sh` | Bash daemon. Runs batches of 10 instances every hour, skipping completed ones; persists progress under `runs/hourly/`. |
| `loop.sh` | tmux wrapper around `run_hourly.sh` with `start / attach / stop / status / log` subcommands. Uses `caffeinate` to keep the machine awake. |
| `build_submission.py` | Packages a run into the leaderboard submission format. Redacts credentials from session traces. |
| `session_viewer.py` | Streamlit UI for browsing captured `session.jsonl` transcripts. |

The rest of the working directory — the actual benchmark questions, schemas, and
evaluator — is populated by `bootstrap.sh` from the upstream Spider2 repo and
is `.gitignore`d here.

## Credentials

Spider2-lite questions span four data sources. You only need to set up the ones
you want to run against (`run_batch.py` will skip instances whose source isn't
configured).

- **SQLite (`local*` instances)**: download the 1.6 GB DB pack from [Google Drive](https://drive.google.com/file/d/1coEVsCZq-Xvj9p2TnhBFoFTsY-UoYGmG/view) and unzip into `spider2-lite/resource/databases/spider2-localdb/`. (Upstream Spider2 hosts these out of git.)
- **BigQuery (`bq*`, `ga*` instances)**: `gcloud auth application-default login`. The driver uses ADC at `~/.config/gcloud/application_default_credentials.json`.
- **Snowflake (`sf*` instances)**: copy `methods/spider-agent-lite/snowflake_credential.example.json` to `snowflake_credential.json` and fill in a [Programmatic Access Token](https://docs.snowflake.com/en/user-guide/programmatic-access-tokens).

## Running at scale

For long sweeps, use `loop.sh` to keep an hourly batch running in a detached tmux session:

```bash
methods/spider-agent-lite/loop.sh start
methods/spider-agent-lite/loop.sh status
methods/spider-agent-lite/loop.sh log     # tail
methods/spider-agent-lite/loop.sh stop
```

Each batch writes into `runs/hourly/`. Already-completed instances are skipped on subsequent runs.

## Building a submission

When you have a run you want to submit to the [Spider2 leaderboard](https://spider2-sql.github.io/):

```bash
python methods/spider-agent-lite/build_submission.py --run-name hourly
```

Output lands in `submissions/<run-name>/` with `csv/`, `sql/`, `traces/` plus a `manifest.json` and `eval_summary.md`. Tokens and refresh tokens are stripped from trace files automatically.

## Credits

- **Benchmark**: [`xlang-ai/Spider2`](https://github.com/xlang-ai/Spider2) — Apache-2.0.
  > Lei, F. et al. *Spider 2.0: Evaluating Language Models on Real-World Enterprise Text-to-SQL Workflows*. 2024.
- **Agent**: [Claude Code](https://github.com/anthropics/claude-code) by Anthropic.
- **Harness**: this repo, by [Nodal](https://nodaldata.io). Licensed Apache-2.0 (see [LICENSE](./LICENSE)).
