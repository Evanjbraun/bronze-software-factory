"""The transcript relay, an AWS Lambda function: copies agents' transcripts into the feed.

Jobs run code a model wrote, so they may write only under their own sealed folder in the
artifacts bucket, never to the feed. S3 invokes the relay for each transcript file a job
writes there. The relay copies the file into the feed only if the folder's seal matches its
job, so code in one job can't write another job's transcript.

    jobs/<job>-<seal>/live/<n>.jsonl     ->  live/<job>/<n>.jsonl
    jobs/<job>-<seal>/transcript.jsonl.gz  ->  transcripts/<job>.jsonl.gz
"""

import hmac
import os
import re
from collections.abc import Mapping
from functools import cache
from typing import Any
from urllib.parse import unquote_plus

import boto3

from factory.aws.feed import S3Storage
from factory.aws.runner import seal

KEY = re.compile(
    r"jobs/(?P<job>[A-Za-z0-9._-]{1,200})-(?P<seal>[0-9a-f]{32})/"
    r"(?:live/(?P<chunk>\d{8})\.jsonl|transcript\.jsonl\.gz)"
)


def feed_key(key: str, seal_key: bytes) -> str | None:
    """Where a job's transcript file goes in the feed; None for anything else."""
    found = KEY.fullmatch(key)
    if found is None or not hmac.compare_digest(found["seal"], seal(seal_key, found["job"])):
        return None
    job = found["job"]
    return f"live/{job}/{found['chunk']}.jsonl" if found["chunk"] else f"transcripts/{job}.jsonl.gz"


def relay(
    event: Mapping[str, Any], s3: Any, seal_key: bytes, artifacts: str, feed: str
) -> list[str]:
    """Copies each transcript file named in the S3 event; returns the feed keys written."""
    bucket, _, prefix = feed.removeprefix("s3://").partition("/")
    under = S3Storage(bucket, prefix, s3).prefix
    copied = []
    for record in event.get("Records", []):
        source = record["s3"]["bucket"]["name"]
        key = unquote_plus(record["s3"]["object"]["key"])
        target = feed_key(key, seal_key) if source == artifacts else None
        if target is None:
            print(f"ignored {key}: not a sealed transcript file")
            continue
        target = under + target
        s3.copy_object(Bucket=bucket, Key=target, CopySource={"Bucket": source, "Key": key})
        copied.append(target)
    return copied


def handler(event: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
    env = os.environ
    key = _seal_key(env["FACTORY_SEAL_SECRET"])
    copied = relay(event, _client("s3"), key, env["FACTORY_BUCKET"], env["FACTORY_FEED"])
    return {"copied": len(copied)}


@cache
def _client(name: str) -> Any:
    return boto3.client(name)


@cache
def _seal_key(arn: str) -> bytes:
    return _client("secretsmanager").get_secret_value(SecretId=arn)["SecretString"].encode()
