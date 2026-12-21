"""The AWS adapters against moto, which fakes AWS in memory. Dummy credentials make sure no
test can reach a real account."""

import gzip
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import boto3
import pytest
from helpers import FakeHarness, contract, implement, sample_repo
from moto import mock_aws

from factory import git
from factory.aws import container, handler, relay
from factory.aws.feed import S3Storage
from factory.aws.runner import EcsRunner
from factory.aws.store import DynamoStore
from factory.aws.submit import from_file, send
from factory.feed import open_storage
from factory.jobs import Job, JobResult
from factory.model import ChecksFinished, Role, Run, State, Task
from factory.orchestrator import Conflict, Submission, TaskRecord

NOW = datetime(2027, 1, 4, 22, 0, tzinfo=UTC)
BUCKET = "factory-artifacts"


@pytest.fixture(autouse=True)
def fake_aws(monkeypatch):
    for name, value in {
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
        "AWS_SESSION_TOKEN": "testing",
        "AWS_DEFAULT_REGION": "us-east-1",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with mock_aws():
        yield


def table() -> Any:
    return boto3.resource("dynamodb").create_table(
        TableName="tasks",
        KeySchema=[{"AttributeName": "task", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "task", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )


def bucket() -> Any:
    s3 = boto3.client("s3")
    s3.create_bucket(Bucket=BUCKET)
    return s3


def record(
    task: str = "t1", state: State = State.RUNNING, revision: int = 1, ended: datetime | None = None
) -> TaskRecord:
    runs = (Run(id=f"{task}-builder-1", role=Role.BUILDER, started_at=NOW, finished_at=ended),)
    return TaskRecord(
        task=Task(id=task, state=state, runs=runs if ended else ()),
        repo="acme/app",
        revision=revision,
    )


def test_the_store_saves_only_over_the_revision_it_read():
    store = DynamoStore(table())
    store.save(record(revision=1), None)
    store.save(record(revision=2), 1)
    with pytest.raises(Conflict):
        store.save(record(revision=3), 1)
    with pytest.raises(Conflict):
        store.save(record(revision=1), None)
    stored = store.get("t1")
    assert stored is not None and stored.revision == 2


def test_the_store_lists_current_tasks_and_finds_finished_ones():
    store = DynamoStore(table())
    store.save(record("running"), None)
    store.save(record("merged", State.DONE), None)
    store.save(record("dropped", State.CANCELLED), None)
    store.save(record("spent", State.DONE, ended=NOW), None)  # its cost still counts
    store.save(record("old", State.DONE, ended=NOW - timedelta(days=40)), None)
    assert set(store.current(NOW - timedelta(days=1))) == {"running", "spent"}
    assert set(store.current(NOW + timedelta(hours=1))) == {"running"}
    assert store.done({"running", "merged", "dropped", "unknown"}) == {"merged"}


@dataclass
class StubEcs:
    started: list[dict[str, Any]] = field(default_factory=list)
    stopped: list[str] = field(default_factory=list)
    status: dict[str, str] = field(default_factory=dict)  # task ARN -> lastStatus
    on_describe: Any = None  # called before describing, to change things in between

    def run_task(self, **kwargs: Any) -> dict[str, Any]:
        self.started.append(kwargs)
        self.status["arn:task/1"] = "PROVISIONING"
        return {"tasks": [{"taskArn": "arn:task/1"}], "failures": []}

    def stop_task(self, cluster: str, task: str, reason: str) -> None:
        self.stopped.append(task)

    def describe_tasks(self, cluster: str, tasks: list[str]) -> dict[str, Any]:
        if self.on_describe:
            self.on_describe()
        found = [t for t in tasks if t in self.status]
        return {
            "tasks": [
                {"taskArn": t, "lastStatus": self.status[t]}
                | (
                    {"stoppedReason": "Essential container exited"}
                    if self.status[t] == "STOPPED"
                    else {}
                )
                for t in found
            ]
        }


def runner(ecs: StubEcs, s3: Any, now: datetime = NOW) -> EcsRunner:
    return EcsRunner(
        ecs=ecs,
        s3=s3,
        bucket=BUCKET,
        cluster="factory",
        definitions={"agent": "arn:agent", "check": "arn:check", "publish": "arn:publish"},
        subnets=["subnet-1"],
        security_groups=["sg-1"],
        seal_key=b"secret",
        read_token=lambda repo: "test-read-token",
        now=lambda: now,
    )


def job(kind: str = "builder", **fields: Any) -> Job:
    defaults = {
        "id": "t1-builder-1",
        "run": "t1-builder-1",
        "branch": "factory-runs/t1-builder-1",
        "task": "t1",
        "repo": "acme/app",
        "sha": "abc",
        "launched_at": NOW,
    }
    return Job.model_validate({"kind": kind, **defaults, **fields})


def environment(started: dict[str, Any]) -> dict[str, str]:
    [override] = started["overrides"]["containerOverrides"]
    return {e["name"]: e["value"] for e in override["environment"]}


def test_a_launch_writes_the_inputs_to_a_sealed_folder_and_starts_the_right_definition():
    ecs, s3 = StubEcs(), bucket()
    r = runner(ecs, s3)
    r.launch(job(), Task(id="t1"))
    [started] = ecs.started
    env = environment(started)
    assert started["taskDefinition"] == "arn:agent"
    assert started["networkConfiguration"]["awsvpcConfiguration"]["assignPublicIp"] == "ENABLED"
    assert env["FACTORY_PREFIX"] == r.prefix("t1-builder-1") != "jobs/t1-builder-1"
    assert env["FACTORY_CLONE_TOKEN"] == "test-read-token" and "FACTORY_CLONE_URL" not in env
    stored = s3.get_object(Bucket=BUCKET, Key=f"{env['FACTORY_PREFIX']}/job.json")["Body"].read()
    assert Job.model_validate_json(stored) == job()


def test_publish_jobs_get_the_builder_s_folder_and_no_clone_token():
    ecs, s3 = StubEcs(), bucket()
    r = runner(ecs, s3)
    r.launch(job("publish", id="t1-builder-1-publish"), Task(id="t1"))
    env = environment(ecs.started[0])
    assert ecs.started[0]["taskDefinition"] == "arn:publish"
    assert env["FACTORY_BUILT_PREFIX"] == r.prefix("t1-builder-1")
    assert "FACTORY_CLONE_TOKEN" not in env


def test_a_result_is_read_once_written_and_a_silent_stop_is_a_death():
    ecs, s3 = StubEcs(), bucket()
    r = runner(ecs, s3)
    built = job().model_copy(update={"ref": r.launch(job(), Task(id="t1"))})
    assert built.ref == "arn:task/1"
    ecs.status[built.ref] = "RUNNING"
    assert r.result(built) is None
    ecs.status[built.ref] = "STOPPED"
    died = r.result(built)
    assert died is not None and died.died == "Essential container exited"
    done = JobResult(job=built.id, bundle=True)
    s3.put_object(
        Bucket=BUCKET, Key=f"{r.prefix(built.id)}/result.json", Body=done.model_dump_json()
    )
    assert r.result(built) == done


def test_a_job_ecs_has_forgotten_dies_only_after_its_timeout():
    ecs, s3 = StubEcs(), bucket()
    assert runner(ecs, s3).result(job()) is None
    later = NOW + timedelta(minutes=job().timeout_min + 61)
    gone = runner(ecs, s3, later).result(job())
    assert gone is not None and "gone" in gone.died


def test_a_result_written_just_before_the_task_stopped_is_not_a_death():
    ecs, s3 = StubEcs(), bucket()
    r = runner(ecs, s3)
    built = job().model_copy(update={"ref": r.launch(job(), Task(id="t1"))})
    done = JobResult(job=built.id, bundle=True)

    def finish() -> None:  # between the first look for a result and the look at the task
        key = f"{r.prefix(built.id)}/result.json"
        s3.put_object(Bucket=BUCKET, Key=key, Body=done.model_dump_json())
        ecs.status[built.ref] = "STOPPED"

    ecs.on_describe = finish
    assert r.result(built) == done


def test_cancel_stops_the_job_s_task_unless_it_already_stopped():
    ecs, s3 = StubEcs(), bucket()
    r = runner(ecs, s3)
    built = job().model_copy(update={"ref": r.launch(job(), Task(id="t1"))})
    r.cancel(built)
    assert ecs.stopped == ["arn:task/1"]
    ecs.status[built.ref] = "STOPPED"
    r.cancel(built)
    assert ecs.stopped == ["arn:task/1"]


def test_the_container_runs_a_check_job_and_writes_its_result(tmp_path, monkeypatch):
    origin, task = mirror(tmp_path)
    s3, r = bucket(), runner(StubEcs(), boto3.client("s3"))
    check = job("evidence", id="t1-evidence-1", sha=task.base_sha, run="", branch="")
    prefix = r.prefix(check.id)
    s3.put_object(Bucket=BUCKET, Key=f"{prefix}/job.json", Body=check.model_dump_json())
    s3.put_object(Bucket=BUCKET, Key=f"{prefix}/task.json", Body=task.model_dump_json())
    env = {"FACTORY_BUCKET": BUCKET, "FACTORY_PREFIX": prefix, "FACTORY_CLONE_URL": str(origin)}
    result = container.run_container(env, s3, tmp_path / "work")
    assert isinstance(result.events[1], ChecksFinished)
    stored = s3.get_object(Bucket=BUCKET, Key=f"{prefix}/result.json")["Body"].read()
    assert JobResult.model_validate_json(stored) == result


def test_the_container_uploads_a_builder_s_bundle(tmp_path, monkeypatch):
    origin, task = mirror(tmp_path)
    s3, r = bucket(), runner(StubEcs(), boto3.client("s3"))
    harness = lambda **kw: FakeHarness([implement], on_line=kw["on_line"])  # noqa: E731
    monkeypatch.setattr(container.ClaudeCode, "from_env", harness)
    build = job(sha=task.base_sha)
    prefix = r.prefix(build.id)
    s3.put_object(Bucket=BUCKET, Key=f"{prefix}/job.json", Body=build.model_dump_json())
    s3.put_object(Bucket=BUCKET, Key=f"{prefix}/task.json", Body=task.model_dump_json())
    env = {"FACTORY_BUCKET": BUCKET, "FACTORY_PREFIX": prefix, "FACTORY_CLONE_URL": str(origin)}
    result = container.run_container(env, s3, tmp_path / "work")
    assert result.bundle
    s3.head_object(Bucket=BUCKET, Key=f"{prefix}/run.bundle")
    whole = s3.get_object(Bucket=BUCKET, Key=f"{prefix}/transcript.jsonl.gz")["Body"].read()
    chunk = s3.get_object(Bucket=BUCKET, Key=f"{prefix}/live/00000000.jsonl")["Body"].read()
    assert gzip.decompress(whole) == chunk and chunk.count(b"\n") == 2


def test_the_relay_copies_only_sealed_transcript_files_into_the_feed():
    s3, r = bucket(), runner(StubEcs(), boto3.client("s3"))
    s3.create_bucket(Bucket="feed")
    prefix = r.prefix("t1-builder-1")
    forged = "jobs/t1-builder-2-" + "0" * 32
    keys = [f"{prefix}/live/00000000.jsonl", f"{prefix}/transcript.jsonl.gz"]
    for key in [*keys, f"{prefix}/result.json", f"{forged}/live/00000000.jsonl"]:
        s3.put_object(Bucket=BUCKET, Key=key, Body=b"{}")
    keys += [f"{prefix}/result.json", f"{forged}/live/00000000.jsonl"]
    event = {"Records": [{"s3": {"bucket": {"name": BUCKET}, "object": {"key": k}}} for k in keys]}
    event["Records"].append({"s3": {"bucket": {"name": "other"}, "object": {"key": keys[0]}}})
    copied = relay.relay(event, s3, b"secret", BUCKET, "s3://feed/factory")
    assert copied == [
        "factory/live/t1-builder-1/00000000.jsonl",
        "factory/transcripts/t1-builder-1.jsonl.gz",
    ]
    assert open_storage("s3://feed/factory").keys("") == [
        k.removeprefix("factory/") for k in copied
    ]


def mirror(tmp_path: Path) -> tuple[Path, Task]:
    sample = sample_repo(tmp_path)
    origin = tmp_path / "origin.git"
    git.git(tmp_path, "clone", "--quiet", "--bare", str(sample), str(origin))
    task = Task(id="t1", state=State.RUNNING, contract=contract(), base_sha=git.rev(sample))
    return origin, task


def test_the_handler_takes_submissions_and_rejects_malformed_messages():
    good = Submission(id="s1", repo="acme/app", contract=contract())
    event = {
        "Records": [
            {"eventSource": "aws:sqs", "messageId": "m1", "body": good.model_dump_json()},
            {"eventSource": "aws:sqs", "messageId": "m2", "body": json.dumps({"id": "x"})},
        ]
    }
    submissions, rejected = handler.submissions_from(event)
    assert submissions == {"m1": good} and rejected == ["m2"]
    assert handler.submissions_from({"detail-type": "ECS Task State Change"}) == ({}, [])


def test_the_handler_sends_back_only_the_submissions_whose_repository_failed(monkeypatch):
    good = Submission(id="s1", repo="acme/app", contract=contract())
    bad = Submission(id="s2", repo="acme/gone", contract=contract())

    class Ran:
        unaccepted: list[str] = []

        def run(self, submissions: list[Submission]) -> None:
            assert submissions == [good, bad]
            self.unaccepted = ["s2"]

    monkeypatch.setattr(handler, "build", lambda env: Ran())
    event = {
        "Records": [
            {"eventSource": "aws:sqs", "messageId": "m1", "body": good.model_dump_json()},
            {"eventSource": "aws:sqs", "messageId": "m2", "body": bad.model_dump_json()},
        ]
    }
    assert handler.handler(event) == {"batchItemFailures": [{"itemIdentifier": "m2"}]}


def test_submit_sends_a_ready_contract_to_the_queue(tmp_path):
    sqs = boto3.client("sqs")
    queue = sqs.create_queue(QueueName="inbox")["QueueUrl"]
    issue = tmp_path / "issue.md"
    issue.write_text("### Objective\n\nX\n\n### Acceptance criteria\n\n- works | pytest\n")
    submission = from_file(
        issue, "acme/app", requested_by="arn:aws:iam::123456789012:user/maintainer"
    )
    send(sqs, queue, submission)
    [message] = sqs.receive_message(QueueUrl=queue)["Messages"]
    assert Submission.model_validate_json(message["Body"]) == submission
    assert submission.source == "cli:issue.md"


def test_submit_refuses_a_contract_that_isn_t_ready(tmp_path):
    issue = tmp_path / "issue.md"
    issue.write_text("### Objective\n\nX\n")
    with pytest.raises(ValueError, match="no acceptance criteria"):
        from_file(issue, "acme/app")
    sample = sample_repo(tmp_path)
    with pytest.raises(ValueError, match="owner/name"):
        from_file(sample / "issues/slugify.md", "app")


def test_the_s3_feed_reads_writes_and_lists_under_its_prefix():
    s3 = bucket()
    feed = open_storage(f"s3://{BUCKET}/feed")
    assert isinstance(feed, S3Storage)
    assert feed.read("status.json") is None
    feed.write("status.json", b"{}")
    feed.write("events/2027-01-04/a.jsonl", b"line\n")
    s3.put_object(Bucket=BUCKET, Key="jobs/other", Body=b"")
    assert feed.read("status.json") == b"{}"
    assert feed.keys("") == ["events/2027-01-04/a.jsonl", "status.json"]
    assert s3.get_object(Bucket=BUCKET, Key="feed/status.json")["Body"].read() == b"{}"
    feed.delete("events/2027-01-04/a.jsonl")
    assert feed.keys("") == ["status.json"]
