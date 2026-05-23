# Results

> Fill this in once the run you want to publish is finalized. The structure
> below is a template — replace the placeholder numbers with your actual eval
> output before announcing.

## Headline

Claude Code (`claude-opus-4-7`) on Spider2-lite: **TODO%** pass rate across
**TODO** instances (run date: TODO).

## By data source

| Source | Instances | Pass | Pass rate |
|---|---:|---:|---:|
| BigQuery (`bq*`) | TODO | TODO | TODO% |
| Snowflake (`sf*`) | TODO | TODO | TODO% |
| GA4 (`ga*`) | TODO | TODO | TODO% |
| SQLite (`local*`) | TODO | TODO | TODO% |
| **Overall** | **TODO** | **TODO** | **TODO%** |

## Run details

- Agent: `claude-opus-4-7`
- Driver: `methods/spider-agent-lite/run_claude_code_lite.py` at commit `TODO`
- Eval: `spider2-lite/evaluation_suite/evaluate.py` (upstream, unmodified)
- Hardware: TODO (single MacBook running `loop.sh`, batches of 10/hour)
- Wall-clock: TODO hours

## Reproduce

See the [README](./README.md) quickstart. The exact command for the published
run was:

```bash
methods/spider-agent-lite/loop.sh start   # let it run until all 547 instances complete
python methods/spider-agent-lite/build_submission.py --run-name hourly
```

## Links

- LinkedIn post: TODO
- Nodal blog post: TODO
- Submission bundle (if hosted): TODO
