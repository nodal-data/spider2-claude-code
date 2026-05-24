# Results

## Headline

Claude Code (`claude-sonnet-4-6`) on Spider2-lite: 

## By data source

| Source | Instances | Pass | Pass rate |
|---|---:|---:|---:|
| hourly (BigQuery + sqlite (`bq*`) | 312 | 195 | 62.3% |
| hourly-sf (Snowflake, `sf*`) | 18 | 12 | 66.7% |
| hourly-ga GA4 (`ga*`) | 25 | 11 | 44.0% |
| hourly-sf_bq (`SF+BQ cross`) | 188 | 117 | 62.2% |
| **Overall** | 547 | 335 | 61.2% |

## Run details

- Agent: `claude-sonnet-4-6`
- Driver: `methods/spider-agent-lite/run_claude_code_lite.py` 
- Eval: `spider2-lite/evaluation_suite/evaluate.py` (upstream, unmodified)
- Hardware: Single MacBook running `loop.sh`, batches of 10/hour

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

