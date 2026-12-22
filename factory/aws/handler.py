"""The dispatcher as an AWS Lambda function.

A one-minute inbox timer, ECS jobs stopping and the sweep invoke it, all asynchronously. Each
run takes what waits in the SQS inbox itself: SQS never invokes it. Its reserved concurrency
of one makes it the only writer of task records, and the records' revision check guards
against anything else. An invocation that arrives during a run is throttled and Lambda tries
it again later, while new submissions wait in the inbox. (An SQS trigger would instead hide
a refused batch for the queue's visibility timeout and count each refusal toward parking it.)
"""

import json
import os
from collections.abc import Callable, Mapping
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
TIMER = "inbox"  # the inbox timer's event source: with nothing waiting, its run does nothing
BATCH = 10  # the most SQS returns, or deletes, at once
MAX_TAKEN = 100  # one run's share of the inbox; the rest wait for the next run


def handler(event: Mapping[str, Any], context: Any = None) -> dict[str, int]:
    inbox = Inbox(_client("sqs"), os.environ["FACTORY_INBOX_URL"], os.environ["FACTORY_PARKED_URL"])
    messages = inbox.receive()
    if event.get("source") == TIMER and not messages:
        return {"received": 0}
    received, malformed = submissions_from(messages)
    inbox.park(malformed)
    orchestrator = build(os.environ, inbox.parked)
    orchestrator.run(list(received.values()))
    taken = [h for h, s in received.items() if s.id not in orchestrator.unaccepted]
    # The others, whose repository couldn't be read or whose task couldn't be saved, come
    # back after the inbox's visibility timeout and, after many tries, are parked.
    inbox.delete(taken)
    return {"received": len(messages), "taken": len(taken), "parked": len(malformed)}


def submissions_from(
    messages: list[dict[str, Any]],
) -> tuple[dict[str, Submission], list[tuple[dict[str, Any], str]]]:
    """The submissions by receipt handle, and the messages that aren't one, with why."""
    submissions, malformed = {}, []
    for message in messages:
        try:
            submissions[message["ReceiptHandle"]] = Submission.model_validate_json(message["Body"])
        except ValidationError as e:
            print(f"message {message['MessageId']} isn't a submission: {e}")
            malformed.append((message, str(e)))
    return submissions, malformed


class Inbox:
    """The SQS queue every source sends submissions to, and its dead-letter queue, where
    those the factory couldn't take are parked for the maintainer."""

    def __init__(self, sqs: Any, url: str, parked_url: str):
        self.sqs, self.url, self.parked_url = sqs, url, parked_url

    def receive(self) -> list[dict[str, Any]]:
        """What waits, up to one run's share. Each message stays hidden from the next run for
        the queue's visibility timeout, longer than a run can last."""
        messages: list[dict[str, Any]] = []
        while len(messages) < MAX_TAKEN:
            got = self.sqs.receive_message(
                QueueUrl=self.url,
                MaxNumberOfMessages=min(BATCH, MAX_TAKEN - len(messages)),
                WaitTimeSeconds=1,  # asks every SQS server, so a short wait finds them all
            ).get("Messages", [])
            if not got:
                break
            messages += got
        return messages

    def delete(self, handles: list[str]) -> None:
        for i in range(0, len(handles), BATCH):
            batch = handles[i : i + BATCH]
            entries = [{"Id": str(n), "ReceiptHandle": h} for n, h in enumerate(batch)]
            done = self.sqs.delete_message_batch(QueueUrl=self.url, Entries=entries)
            for failed in done.get("Failed", []):
                # It arrives again, and the orchestrator ignores a submission it has seen.
                print(f"deleting a taken submission failed: {failed}")

    def park(self, malformed: list[tuple[dict[str, Any], str]]) -> None:
        """Parks messages that aren't a submission at once: trying them again can't help."""
        for message, why in malformed:
            try:
                self.sqs.send_message(
                    QueueUrl=self.parked_url,
                    MessageBody=message["Body"],
                    MessageAttributes={"reason": {"DataType": "String", "StringValue": why[:1000]}},
                )
                self.sqs.delete_message(QueueUrl=self.url, ReceiptHandle=message["ReceiptHandle"])
            except Exception as e:  # it stays, and the queue parks it after its tries
                print(f"parking message {message['MessageId']} failed: {e!r}")

    def parked(self) -> int:
        counts = self.sqs.get_queue_attributes(
            QueueUrl=self.parked_url,
            AttributeNames=["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"],
        )["Attributes"]
        return sum(int(n) for n in counts.values())


def build(env: Mapping[str, str], parked: Callable[[], int] = lambda: 0) -> Orchestrator:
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
    return Orchestrator(store, runner, host, policy, load_limits(env), now, feed, parked=parked)


@cache
def _client(name: str) -> Any:
    return boto3.client(name)


@cache
def _resource(name: str) -> Any:
    return boto3.resource(name)


@cache
def _secret(arn: str) -> str:
    return _client("secretsmanager").get_secret_value(SecretId=arn)["SecretString"]
