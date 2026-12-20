"""The feed in an S3 bucket, under an optional prefix."""

from typing import Any

import boto3
from botocore.exceptions import ClientError


class S3Storage:
    def __init__(self, bucket: str, prefix: str = "", s3: Any = None):
        self.bucket, self.s3 = bucket, s3 or boto3.client("s3")
        self.prefix = f"{prefix.strip('/')}/" if prefix.strip("/") else ""

    def read(self, key: str) -> bytes | None:
        try:
            body = self.s3.get_object(Bucket=self.bucket, Key=self.prefix + key)
        except ClientError as e:
            # A reader without s3:ListBucket gets AccessDenied here, never NoSuchKey; that
            # raises, so a misconfigured role fails loudly instead of reading as empty.
            if e.response["Error"]["Code"] in ("NoSuchKey", "404"):
                return None
            raise
        return body["Body"].read()

    def write(self, key: str, data: bytes) -> None:
        self.s3.put_object(Bucket=self.bucket, Key=self.prefix + key, Body=data)

    def delete(self, key: str) -> None:
        self.s3.delete_object(Bucket=self.bucket, Key=self.prefix + key)

    def keys(self, prefix: str) -> list[str]:
        found: list[str] = []
        pages = self.s3.get_paginator("list_objects_v2")
        for page in pages.paginate(Bucket=self.bucket, Prefix=self.prefix + prefix):
            found += [o["Key"].removeprefix(self.prefix) for o in page.get("Contents", [])]
        return sorted(found)
