"""The `factory` command."""

import argparse
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import fields
from datetime import UTC, datetime
from pathlib import Path

from factory import kit
from factory.contract import parse_issue, readiness_problems
from factory.github import jobs
from factory.github.client import GhCli
from factory.github.dispatcher import Dispatcher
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
    init.add_argument("--github", action="store_true", help="also add the GitHub workflows")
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
    _github_parser(commands)
    args = parser.parse_args(argv)
    try:
        match args.command:
            case "init":
                return _init(Path(args.path), args.github)
            case "github":
                return _github(args, os.environ)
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


def _init(root: Path, github: bool) -> int:
    for path, written in kit.init(root, github):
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


def _github_parser(commands: argparse._SubParsersAction) -> None:
    github = commands.add_parser("github", help="the GitHub backend's steps, run by its workflows")
    steps = github.add_subparsers(dest="step", required=True)
    steps.add_parser("dispatch", help="one dispatcher run")
    for name in ("work", "publish"):
        step = steps.add_parser(name, help=f"the {name} half of a factory job")
        step.add_argument("--kind", required=True, choices=jobs.KINDS)
        step.add_argument("--task", required=True)
        step.add_argument("--id", required=True)
        step.add_argument("--branch", default="")
        step.add_argument("--out", default="out")
        if name == "work":
            step.add_argument("--sha", required=True)
            step.add_argument("--budget-usd", type=float, default=0.0)
            step.add_argument("--timeout-min", type=int, default=90)


def _github(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    """Run inside a GitHub workflow, from a checkout of the repository's default branch."""
    gh = GhCli(_required(env, "GITHUB_REPOSITORY"), env)
    bot, root, run_url = _required(env, "FACTORY_BOT"), Path.cwd(), env.get("FACTORY_RUN_URL", "")
    match args.step:
        case "dispatch":
            policy = load_policy(root / ".factory/policy.yml")
            dispatcher = Dispatcher(gh, policy, load_limits(env), bot, lambda: datetime.now(UTC))
            tasks = dispatcher.run()
            for task in tasks.values():
                print(f"task {task.id}: {task.state}")
        case "work":
            harness = None
            if args.kind in jobs.AGENT_KINDS:
                model = load_workflow(root / ".factory/workflow.yml").model
                harness = ClaudeCode.from_env(model=model, env=env)
            jobs.work(
                args.kind,
                args.task,
                args.id,
                args.sha,
                args.branch,
                args.budget_usd,
                args.timeout_min,
                gh,
                bot,
                root,
                Path(args.out),
                run_url,
                harness,
            )
        case _:
            jobs.publish(
                args.kind, args.task, args.id, args.branch, gh, root, Path(args.out), run_url
            )
    return 0


def _required(env: Mapping[str, str], name: str) -> str:
    value = env.get(name, "").strip()
    if not value:
        raise ValueError(f"{name} isn't set; the GitHub backend's steps run inside its workflows")
    return value
