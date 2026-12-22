# Bronze Software Factory

Turns approved task contracts into verified, reviewable pull requests while you're away,
and stops at your approval.

Code controls every handoff; coding agents do the assigned work. A task is done when trusted
checks prove it, not when an agent says so. New work starts only while the review queue has
room, so the factory never produces more than you can read.

## Status

In development, not yet ready for production use. Built so far:

- the Durable Orchestrator's rules: a pure transition function, admission control, a
  circuit breaker and spend caps (`factory/transition.py`, `factory/dispatch.py`);
- the gates the builder can't edit (`factory/gates.py`);
- the review packet and the morning report;
- the repository kit: `factory init` and `factory doctor`;
- the Claude Code worker and the local backend: `factory run` takes one task through
  build, checks, gates and review on this machine, and stops when it needs you;
- the AWS backend, built and tested offline: a Lambda dispatcher, jobs on ECS Fargate,
  task records in DynamoDB, an SQS ingest path any task source can feed, and a Terraform
  module. GitHub is only the code host. [Setup](docs/aws-setup.md).

Next: the first deployment and an unattended run on a sandbox repository.

## How it works

1. A source submits a task contract to the factory's queue: today the `factory aws submit`
   command, later ticket systems or chat.
2. A builder works in a fresh container on its own branch.
3. The factory publishes the result to a draft pull request, then runs its gates and the
   checks in another container.
4. A fresh reviewer reads the contract, the diff and the evidence.
5. Failed checks or blocking findings go back to the builder, within limits.
6. A passing change becomes a ready pull request with a review packet. You approve the exact
   commit, and the factory merges it after checking it against the current default branch.

## Use it

```
uv sync
uv run factory init path/to/repo      # add the kit files; never overwrites
uv run factory doctor path/to/repo    # check the repository is ready
uv run factory contract issue.md      # check a contract saved from an issue
uv run factory limits                 # show the limits in effect
uv run factory run issue.md --repo path/to/repo   # run one task until it needs you
uv run factory aws submit issue.md --repo owner/name   # send a task to the AWS factory
uv run factory status                 # is the factory running? its morning report
uv run factory stop --reason "..."    # start no new agent runs; `factory resume` undoes it
uv run factory ui                     # the control center, in your browser
uv run factory ui --demo              # the same, on a month of invented work
```

`status`, `stop`, `resume` and `ui` read the factory's feed from `FACTORY_FEED` (the `feed`
Terraform output) or `--feed`. The control center runs on this machine only and reads
nothing but the feed; the only thing it can change is the Stop switch.

`factory run` uses the Claude Code CLI you're signed in to. `FACTORY_MODEL_AUTH` picks how
it's paid for: `subscription` (the default) uses your plan, and refuses to run while
`ANTHROPIC_API_KEY` is set; `api` requires the key. Each run's cost is still reported at API
rates. Branches `factory/<task>` and `factory-runs/<run>` hold the work; logs and the review
packet are under `.git/factory/`.

## Limits

Each limit comes from an environment variable, or its default when unset. An invalid value
stops the factory with an error.

| Variable | Default | Meaning |
|---|---|---|
| `FACTORY_MAX_WORKERS` | 2 | Runs at once. 0 stops dispatch. |
| `FACTORY_MAX_OPEN_PRS` | 6 | Open factory PRs before new work waits. |
| `FACTORY_MAX_ATTEMPTS` | 3 | Builder runs per task. |
| `FACTORY_MAX_REVIEW_REPAIRS` | 1 | Repairs the reviewer may start per task. |
| `FACTORY_MAX_ATTEMPT_USD` | 10 | Spend cap per run. |
| `FACTORY_MAX_DAY_USD` | 40 | Spend cap over the last 24 hours. |
| `FACTORY_MAX_MONTH_USD` | 600 | Spend cap per calendar month. |
| `FACTORY_ATTEMPT_TIMEOUT_MIN` | 90 | Minutes before a run is stopped. |
| `FACTORY_PREVIEW_TTL_HOURS` | 24 | Hours a preview environment lives. |

## Develop

```
uv run pytest
uv run ruff check .
uv run ruff format .
uv run ty check
FACTORY_LIVE=1 uv run pytest tests/test_live.py   # the sample task with the real Claude Code
```

## License

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
