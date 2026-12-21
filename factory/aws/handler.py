"""The dispatcher as an AWS Lambda function.

Submissions arriving on the SQS queue, ECS jobs stopping, and an EventBridge schedule all
invoke it. Its reserved concurrency of one makes it the only writer of task records, and the
records' revision check guards against anything else.
"""

import json
import os
from collections.abc import Mapping
from datetime import UTC, datetime
from functools import cache
from typing import Any

import boto3
from pydantic import ValidationError

from factory.aws.runner import EcsRunner
from factory.aws.store import DynamoStore
from factory.feed import open_storage
from factory.github.client import GitHub, GitHubApp, RestGitHub
from factory.limits import load_limits
from factory.orchestrator import Orchestrator, Submission
from factory.policy import Policy, parse_settings

# The dispatcher publishes branches, opens pull requests, comments and merges.
DISPATCHER_PERMISSIONS = {"contents": "write", "pull_requests": "write"}


def handler(event: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
    received, rejected = submissions_from(event)
    orchestrator = build(os.environ)
    orchestrator.run(list(received.values()))
    rejected += [m for m, s in received.items() if s.id in orchestrator.unaccepted]
    # Malformed messages, and those whose repository couldn't be read, go back to the queue
    # and, after a few tries, to its dead-letter queue. The rest of the batch is done.
    return {"batchItemFailures": [{"itemIdentifier": m} for m in rejected]}


def submissions_from(event: Mapping[str, Any]) -> tuple[dict[str, Submission], list[str]]:
    """The batch's submissions by message ID, and the IDs of messages that aren't one."""
    submissions, rejected = {}, []
    for record in event.get("Records", []):
        if record.get("eventSource") != "aws:sqs":
            continue
        try:
            submissions[record["messageId"]] = Submission.model_validate_json(record["body"])
        except ValidationError as e:
            print(f"rejected message {record['messageId']}: {e}")
            rejected.append(record["messageId"])
    return submissions, rejected


def build(env: Mapping[str, str]) -> Orchestrator:
    app = GitHubApp(env["FACTORY_APP_CLIENT_ID"], _secret(env["FACTORY_APP_KEY_SECRET"]))
    hosts: dict[str, GitHub] = {}

    def host(repo: str) -> GitHub:
        if repo not in hosts:  # one token per repository per run; tokens last an hour
            hosts[repo] = RestGitHub(repo, app.token(repo, DISPATCHER_PERMISSIONS))
        return hosts[repo]

    def policy(repo: str) -> Policy:
        gh = host(repo)
        text = gh.read_file(".factory/policy.yml", gh.default_branch)
        return parse_settings(text or "", Policy, f"{repo}:.factory/policy.yml")

    def now() -> datetime:
        return datetime.now(UTC)

    s3, bucket = _client("s3"), env["FACTORY_BUCKET"]
    runner = EcsRunner(
        ecs=_client("ecs"),
        s3=s3,
        bucket=bucket,
        cluster=env["FACTORY_CLUSTER"],
        definitions=json.loads(env["FACTORY_TASK_DEFINITIONS"]),
        subnets=env["FACTORY_SUBNETS"].split(","),
        security_groups=env["FACTORY_SECURITY_GROUPS"].split(","),
        seal_key=_secret(env["FACTORY_SEAL_SECRET"]).encode(),
        read_token=lambda repo: app.token(repo, {"contents": "read"}),
        now=now,
    )
    store = DynamoStore(_resource("dynamodb").Table(env["FACTORY_TABLE"]))
    feed = open_storage(env["FACTORY_FEED"])
    return Orchestrator(store, runner, host, policy, load_limits(env), now, feed)


@cache
def _client(name: str) -> Any:
    return boto3.client(name)


@cache
def _resource(name: str) -> Any:
    return boto3.resource(name)


@cache
def _secret(arn: str) -> str:
    return _client("secretsmanager").get_secret_value(SecretId=arn)["SecretString"]
