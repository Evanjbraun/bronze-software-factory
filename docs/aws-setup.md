# Run the factory on AWS

GitHub stays the code host: the factory reads repositories and opens pull requests there.
Its compute, state and secrets live in your AWS account, deployed with Terraform.

## What gets created

| Piece | AWS service | Notes |
|---|---|---|
| Dispatcher | Lambda | The only writer of task records. Woken by a one-minute inbox timer, jobs stopping, and a 10-minute sweep. |
| Transcript relay | Lambda | Copies each agent's transcript from its job's sealed folder into the feed, every 10 seconds while it works. |
| Jobs | ECS Fargate | Builder, reviewer, checks, merge checks and publishing, each in a fresh container. |
| Task records | DynamoDB | One item per task, saved only over the revision it read. |
| Ingest path | SQS | Every task source sends a submission here. Permission to send is the approval. Every dispatcher run reads it. Submissions the factory can't take are parked in a second queue. |
| Artifacts | S3 | Job inputs, results and bundles under `jobs/`, kept 30 days. |
| Feed | S3 | What the UI and `factory status` read: `status.json`, the event log (each finished day folded into one file), `report.md`, `prompts.json`, agents' transcripts, and `control.json`, the Stop switch. Transcripts move to Glacier Instant Retrieval after 30 days. |
| UI role | IAM | Reads the feed and can press Stop, nothing else. |
| Secrets | Secrets Manager | The Anthropic API key, the GitHub App's private key, and the job seal. |
| Image | ECR | The job image: the factory, git, Python, Node and Claude Code. |
| Network | VPC | Public subnets and no NAT gateway. Jobs accept nothing inbound and send only HTTPS. |

Idle, it costs about $2–3 a month, mostly Secrets Manager and image storage. Jobs cost about
10 cents per hour of builder time on Fargate, plus model tokens.

## 1. Create the factory's GitHub App

On GitHub: **Settings → Developer settings → GitHub Apps → New GitHub App**.

- **Webhook**: clear **Active**.
- **Repository permissions**: Contents and Pull requests, both **Read and write**. Metadata,
  read-only, is required. Leave everything else unset, including Workflows, so the factory
  can never change workflow files.
- **Where can this GitHub App be installed**: only on this account.

Note its **Client ID**, generate a **private key** (a `.pem` file), and install the app on
the repositories the factory may work in.

## 2. Deploy

```
uv run python scripts/build_lambda.py           # dist/lambda.zip: the dispatcher and relay
cd deploy/aws
terraform init
terraform plan -var app_client_id=<client id>
terraform apply -var app_client_id=<client id>
```

Keep Terraform's state somewhere durable, such as an S3 backend, before you rely on the
deployment. If the apply fails on `reserved_concurrent_executions`, the account's Lambda
concurrency quota is at its new-account minimum: ask AWS to raise it.

## 3. Set the secrets

Write each value to a file, store it, then delete the file, so it never lands in your shell
history:

```
aws secretsmanager put-secret-value --secret-id <app_key_secret_arn> --secret-string file://key.pem
aws secretsmanager put-secret-value --secret-id <model_key_secret_arn> --secret-string file://anthropic-key.txt
```

Use an API key from a Claude Console workspace with a spend limit.

## 4. Push the job image

```
aws ecr get-login-password | docker login --username AWS --password-stdin <ecr_repository_url>
docker build -f deploy/aws/job.Dockerfile -t <ecr_repository_url>:latest .
docker push <ecr_repository_url>:latest
```

The image has Python, uv, Node and git. A repository whose checks need more builds its own
image `FROM` this one and sets `image_tag`.

## 5. Prepare a repository

```
factory init path/to/repo
```

Fill in `.factory/workflow.yml` (setup commands, checks, and the commands the builder may
run), then commit and push it.

## 6. Submit a task

```
export FACTORY_QUEUE_URL=<queue_url>
factory aws submit issue.md --repo owner/name
```

The factory opens a draft pull request, runs its checks and review, and marks the pull
request ready with a review packet. Approve it on GitHub and the factory merges it, after
checking it merged into the current default branch. Job logs are in CloudWatch under
`/bronze-factory/jobs`.

A submission waits at most about a minute: every dispatcher run takes what is in the queue.
One the factory can't take, say because GitHub is down, is tried again every 10 minutes. After
about two and a half hours it is parked in the `parked_queue_url` queue, and so is a message
that isn't a submission at all. The UI and `factory status` show how many are parked. The
dispatcher's log (`/aws/lambda/<dispatcher>`) says why. Fix the cause, then send them back with
**Start DLQ redrive** on that queue in the SQS console. Parked submissions are kept 14 days.

## 7. Watch it, and stop it

Every dispatcher run publishes the feed. Read it, and stop the factory, through the UI role:
it can read the feed and write the Stop switch, nothing else. Add a profile that assumes it
to `~/.aws/config`, using your usual sign-in as the source:

```
[profile factory-ui]
role_arn = <ui_role_arn>
source_profile = default
```

Then:

```
export AWS_PROFILE=factory-ui FACTORY_FEED=<feed>
factory status                              # running or stopped, and the morning report
factory stop --reason "reviewing costs"     # no new agent run starts
factory resume
```

Stop takes effect at the dispatcher's next run. Agent runs already going finish within their
budget and timeout; checks, publishing and merges of approved work continue. If the Stop
switch can't be read, the dispatcher starts nothing.
