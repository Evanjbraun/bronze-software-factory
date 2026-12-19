"""The `factory` command."""

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import fields
from pathlib import Path

from factory import kit
from factory.contract import parse_issue, readiness_problems
from factory.harness import ClaudeCode
from factory.limits import Limits, env_name, load_limits
from factory.local import run_local
from factory.model import State
from factory.policy import Policy, load_policy
from factory.workflow import load_workflow


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="factory", description="Bronze Software Factory")
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="add the factory's files to a repository")
    init.add_argument("path", nargs="?", default=".")
    doctor = commands.add_parser("doctor", help="check a repository is ready for the factory")
    doctor.add_argument("path", nargs="?", default=".")
    commands.add_parser("limits", help="show the limits in effect")
    contract = commands.add_parser("contract", help="check a task contract saved from an issue")
    contract.add_argument("file")
    contract.add_argument("--policy", default=".factory/policy.yml")
    run = commands.add_parser("run", help="run one task on this machine until it needs you")
    run.add_argument("file", help="the task contract, an issue body saved to a file")
    run.add_argument("--repo", default=".")
    run.add_argument("--task", default="local")
    _aws_parser(commands)
    args = parser.parse_args(argv)
    try:
        match args.command:
            case "init":
                return _init(Path(args.path))
            case "aws":
                return _aws(args, os.environ)
            case "doctor":
                return _doctor(Path(args.path))
            case "limits":
                return _limits()
            case "run":
                return _run(Path(args.file), Path(args.repo), args.task)
            case _:
                return _contract(Path(args.file), Path(args.policy))
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


def _init(root: Path) -> int:
    for path, written in kit.init(root):
        print(f"{'created' if written else 'kept   '} {path}")
    print("Next: factory doctor", root)
    return 0


def _doctor(root: Path) -> int:
    checks = kit.doctor(root)
    for c in checks:
        print(f"{c.status.upper():4} {c.name}: {c.detail}")
    return 1 if any(c.status == "fail" for c in checks) else 0


def _limits() -> int:
    limits = load_limits()
    for f in fields(Limits):
        print(f"{env_name(f.name)}={getattr(limits, f.name)}")
    return 0


def _contract(path: Path, policy_path: Path) -> int:
    policy = load_policy(policy_path) if policy_path.exists() else Policy()
    contract = parse_issue(path.read_text(encoding="utf-8"))
    problems = readiness_problems(contract, frozenset(policy.unattended_risks))
    print(contract.model_dump_json(indent=2))
    for p in problems:
        print(f"not ready: {p}")
    return 1 if problems else 0


def _run(path: Path, repo: Path, task_id: str) -> int:
    contract = parse_issue(path.read_text(encoding="utf-8"))
    workflow = load_workflow(repo / ".factory/workflow.yml")
    harness = ClaudeCode.from_env(model=workflow.model)
    task = run_local(repo, contract, task_id, harness, load_limits())
    cost = sum(r.cost_usd for r in task.runs)
    print(f"task {task.id}: {task.state}, {len(task.runs)} run(s), ${cost:.2f} at API rates")
    return 0 if task.state == State.AWAITING_APPROVAL else 1


def _aws_parser(commands: argparse._SubParsersAction) -> None:
    aws = commands.add_parser("aws", help="the AWS backend")
    steps = aws.add_subparsers(dest="step", required=True)
    submit = steps.add_parser("submit", help="send a task contract to the factory's queue")
    submit.add_argument("file", help="the task contract, an issue body saved to a file")
    submit.add_argument("--repo", required=True, help="owner/name of the repository to change")
    submit.add_argument("--task", default="", help="restart this task instead of a new one")
    submit.add_argument("--queue-url", default="", help="default: FACTORY_QUEUE_URL")
    steps.add_parser("job", help="run one job; the job container's entry point")


def _aws(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    import boto3  # the aws extra; only these commands need it

    if args.step == "submit":
        from factory.aws.submit import from_file, send

        queue_url = args.queue_url or env.get("FACTORY_QUEUE_URL", "")
        if not queue_url:
            raise ValueError("give --queue-url or set FACTORY_QUEUE_URL (a Terraform output)")
        who = boto3.client("sts").get_caller_identity()["Arn"]
        submission = from_file(Path(args.file), args.repo, args.task, requested_by=who)
        send(boto3.client("sqs"), queue_url, submission)
        task = submission.task or submission.id
        print(f"submitted {submission.id} for {submission.repo} as task {task}")
        return 0
    from factory.aws.container import run_container

    result = run_container(env, boto3.client("s3"), Path(env.get("FACTORY_WORKDIR", "/work")))
    print(f"job {result.job}: " + (result.died or "finished"))
    return 0
