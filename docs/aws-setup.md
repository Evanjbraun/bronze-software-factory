# Run the factory on AWS

GitHub stays the code host: the factory reads repositories and opens pull requests there.
Its compute, state and secrets live in your AWS account, deployed with Terraform.

## What gets created

| Piece | AWS service | Notes |
|---|---|---|
| Dispatcher | Lambda | The only writer of task records. Woken by submissions, jobs stopping, and a 10-minute sweep. |
| Jobs | ECS Fargate | Builder, reviewer, checks, merge checks and publishing, each in a fresh container. |
| Task records | DynamoDB | One item per task, saved only over the revision it read. |
| Ingest path | SQS | Every task source sends a submission here. Permission to send is the approval. |
| Artifacts and report | S3 | Job inputs and results under `jobs/`, kept 30 days, and `report.md`. |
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
uv run python scripts/build_lambda.py           # dist/lambda.zip, the dispatcher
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
checking it merged into the current default branch. `s3://<artifacts_bucket>/report.md` is
the morning report, and job logs are in CloudWatch under `/bronze-factory/jobs`.
