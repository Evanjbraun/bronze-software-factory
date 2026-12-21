"""Jobs on ECS Fargate, with their inputs and results in S3.

Each job reads and writes under its own S3 folder, `jobs/<id>-<seal>/`. The seal is an HMAC
of the job ID under a secret only the dispatcher holds, so code running in one job can't name,
read or overwrite another job's folder. Job roles may read and write `jobs/*` objects but may
not list the bucket.
"""

import hashlib
import hmac
import re
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any

from botocore.exceptions import ClientError

from factory.jobs import AGENT_KINDS, Job, JobResult
from factory.model import Task

CONTAINER = "job"  # the container's name in every task definition


class EcsRunner:
    def __init__(
        self,
        ecs: Any,
        s3: Any,
        bucket: str,
        cluster: str,
        definitions: Mapping[str, str],  # agent, check and publish -> task definition ARN
        subnets: list[str],
        security_groups: list[str],
        seal_key: bytes,
        read_token: Callable[[str], str],  # repo -> a contents:read token for cloning
        now: Callable[[], datetime],
    ):
        self.ecs, self.s3, self.bucket, self.cluster = ecs, s3, bucket, cluster
        self.definitions, self.subnets, self.security_groups = definitions, subnets, security_groups
        self.seal_key, self.read_token, self.now = seal_key, read_token, now

    def prefix(self, job_id: str) -> str:
        return f"jobs/{job_id}-{seal(self.seal_key, job_id)}"

    def launch(self, job: Job, task: Task) -> str:
        """Starts the job; returns its ECS task's ARN, which finds it again."""
        prefix = self.prefix(job.id)
        self._put(f"{prefix}/job.json", job.model_dump_json())
        self._put(f"{prefix}/task.json", task.model_dump_json())
        env = {"FACTORY_BUCKET": self.bucket, "FACTORY_PREFIX": prefix}
        if job.kind == "publish":
            env["FACTORY_BUILT_PREFIX"] = self.prefix(job.run)  # the builder's job is its run
            definition = self.definitions["publish"]
        else:
            env["FACTORY_CLONE_TOKEN"] = self.read_token(job.repo)  # revoked right after cloning
            definition = self.definitions["agent" if job.kind in AGENT_KINDS else "check"]
        started = self.ecs.run_task(
            cluster=self.cluster,
            taskDefinition=definition,
            launchType="FARGATE",
            count=1,
            startedBy=started_by(job.id),
            tags=[{"key": "factory-job", "value": job.id}],
            networkConfiguration={
                "awsvpcConfiguration": {
                    "subnets": self.subnets,
                    "securityGroups": self.security_groups,
                    "assignPublicIp": "ENABLED",  # public subnets, so no NAT gateway to pay for
                }
            },
            overrides={
                "containerOverrides": [
                    {
                        "name": CONTAINER,
                        "environment": [{"name": k, "value": v} for k, v in env.items()],
                    }
                ]
            },
        )
        if started.get("failures") or not started.get("tasks"):
            raise RuntimeError(f"ECS couldn't start job {job.id}: {started.get('failures')}")
        return started["tasks"][0]["taskArn"]

    def cancel(self, job: Job) -> None:
        found = self._task(job)
        if found and found.get("lastStatus") != "STOPPED":
            self.ecs.stop_task(
                cluster=self.cluster, task=job.ref, reason="cancelled by the factory"
            )

    def result(self, job: Job) -> JobResult | None:
        if done := self._result(job):
            return done
        found = self._task(job)
        if found and found.get("lastStatus") != "STOPPED":
            return None
        if done := self._result(job):  # it wrote its result and stopped since the first look
            return done
        if found:
            return JobResult(job=job.id, died=found.get("stoppedReason") or "it stopped")
        # ECS describes a stopped task for about an hour; after that, give up on it.
        if self.now() - job.launched_at > timedelta(minutes=job.timeout_min + 60):
            return JobResult(job=job.id, died="the job's container is gone without a result")
        return None

    def _result(self, job: Job) -> JobResult | None:
        try:
            body = self.s3.get_object(Bucket=self.bucket, Key=f"{self.prefix(job.id)}/result.json")
        except ClientError as e:
            if e.response["Error"]["Code"] not in ("NoSuchKey", "404"):
                raise
            return None
        return JobResult.model_validate_json(body["Body"].read())

    def _task(self, job: Job) -> dict[str, Any] | None:
        """The job's ECS task, while ECS still describes it."""
        if not job.ref:
            return None
        found = self.ecs.describe_tasks(cluster=self.cluster, tasks=[job.ref])
        return next(iter(found.get("tasks", [])), None)

    def _put(self, key: str, body: str) -> None:
        self.s3.put_object(Bucket=self.bucket, Key=key, Body=body.encode())


def seal(key: bytes, job_id: str) -> str:
    return hmac.new(key, job_id.encode(), hashlib.sha256).hexdigest()[:32]


def started_by(job_id: str) -> str:
    """A label for people reading the ECS console; the factory finds tasks by ARN.
    ECS allows letters, digits, '-', '/' and '_' in startedBy, up to 128 characters."""
    return re.sub(r"[^A-Za-z0-9_/-]", "_", job_id)[:128]
