"""Task records in DynamoDB: one item per task, saved only if nobody saved it since it was read."""

from typing import Any

from botocore.exceptions import ClientError

from factory.model import State
from factory.orchestrator import Conflict, TaskRecord

FINISHED = {State.DONE, State.CANCELLED}


class DynamoStore:
    """`table` is a boto3 DynamoDB Table whose partition key is the string `task`."""

    def __init__(self, table: Any):
        self.table = table

    def active(self) -> dict[str, TaskRecord]:
        records: dict[str, TaskRecord] = {}
        scan: dict[str, Any] = {
            "FilterExpression": "active = :yes",
            "ExpressionAttributeValues": {":yes": 1},
        }
        while True:
            page = self.table.scan(**scan)
            for item in page.get("Items", []):
                record = TaskRecord.model_validate_json(item["record"])
                records[record.task.id] = record
            if "LastEvaluatedKey" not in page:
                return records
            scan["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def get(self, task: str) -> TaskRecord | None:
        item = self.table.get_item(Key={"task": task}).get("Item")
        return TaskRecord.model_validate_json(item["record"]) if item else None

    def done(self, tasks: set[str]) -> set[str]:
        return {t for t in tasks if (record := self.get(t)) and record.task.state == State.DONE}

    def save(self, record: TaskRecord, expected: int | None) -> None:
        item = {
            "task": record.task.id,
            "record": record.model_dump_json(),
            "revision": record.revision,
            "active": 0 if record.task.state in FINISHED else 1,
        }
        if expected is None:
            condition: dict[str, Any] = {"ConditionExpression": "attribute_not_exists(task)"}
        else:
            condition = {
                "ConditionExpression": "revision = :expected",
                "ExpressionAttributeValues": {":expected": expected},
            }
        try:
            self.table.put_item(Item=item, **condition)
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise Conflict(f"task {record.task.id} changed since it was read") from e
            raise
