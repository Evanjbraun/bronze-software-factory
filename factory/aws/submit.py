"""The ingest path's first source: a contract file, sent to the factory's SQS queue.

Every source (a ticket system, a chat command, a dashboard) ends the same way: a
`Submission` on the queue. Permission to send to the queue is the approval, so grant it only
to maintainers.
"""

import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from factory.contract import parse_issue, readiness_problems
from factory.orchestrator import Submission

ALL_RISKS = frozenset({"low", "standard", "high"})  # the repository's policy decides later


def from_file(path: Path, repo: str, task: str = "", requested_by: str = "") -> Submission:
    contract = parse_issue(path.read_text(encoding="utf-8"))
    if problems := readiness_problems(contract, ALL_RISKS):
        raise ValueError(f"{path} isn't ready: " + "; ".join(problems))
    if repo.count("/") != 1:
        raise ValueError(f"--repo must be owner/name, got {repo!r}")
    submission_id = f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"
    return Submission(
        id=submission_id,
        repo=repo,
        contract=contract,
        task=task,
        source=f"cli:{path.name}",
        requested_by=requested_by,
    )


def send(sqs: Any, queue_url: str, submission: Submission) -> None:
    sqs.send_message(QueueUrl=queue_url, MessageBody=submission.model_dump_json())
