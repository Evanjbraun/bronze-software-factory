"""The repository kit: the files a target repository needs, and a check that it's ready."""

from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Literal

import yaml

from factory.contract import FIELDS
from factory.policy import load_policy
from factory.workflow import load_workflow

# Where each template goes in the target repository.
TEMPLATES = {
    ".factory/policy.yml": "policy.yml",
    ".factory/workflow.yml": "workflow.yml",
    ".factory/roles/builder.md": "builder.md",
    ".factory/roles/reviewer.md": "reviewer.md",
    ".github/ISSUE_TEMPLATE/factory-task.yml": "factory-task.yml",
}
# The GitHub backend's workflows, for `factory init --github`.
GITHUB_TEMPLATES = {
    ".github/workflows/factory-dispatch.yml": "factory-dispatch.yml",
    ".github/workflows/factory-job.yml": "factory-job.yml",
}

DEV_ENVIRONMENTS = (
    ".devcontainer/devcontainer.json",
    ".devcontainer.json",
    "compose.yaml",
    "compose.yml",
    "docker-compose.yaml",
    "docker-compose.yml",
)
LOCKFILES = (
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "uv.lock",
    "poetry.lock",
    "Pipfile.lock",
    "go.sum",
    "Cargo.lock",
    "Gemfile.lock",
    "composer.lock",
    "packages.lock.json",
)
SECRET_SCANNERS = ("gitleaks", "trufflehog", "detect-secrets")
STATIC_ANALYZERS = ("codeql", "semgrep", "bandit", "gosec", "sonar")


@dataclass(frozen=True)
class Check:
    name: str
    status: Literal["pass", "warn", "fail"]
    detail: str


def template(name: str) -> str:
    return (files("factory") / "templates" / name).read_text(encoding="utf-8")


def init(root: Path, github: bool = False) -> list[tuple[str, bool]]:
    """Write each kit file that's missing. Returns each path and whether it was written."""
    written = []
    for target, name in (TEMPLATES | GITHUB_TEMPLATES if github else TEMPLATES).items():
        path = root / target
        if path.exists():
            written.append((target, False))
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(template(name), encoding="utf-8", newline="\n")
        written.append((target, True))
    return written


def doctor(root: Path) -> list[Check]:
    workflows = _workflows(root)
    ci_text = "\n".join(text for _, text in workflows).lower()
    return [
        _policy(root),
        _workflow(root),
        _exists(root, "Role prompts", (".factory/roles/builder.md", ".factory/roles/reviewer.md")),
        _task_form(root),
        _any_of(root, "Navigation file", ("AGENTS.md", "CLAUDE.md")),
        _any_of(root, "Reproducible environment", DEV_ENVIRONMENTS),
        _pull_request_ci(workflows),
        _lockfile(root),
        _mentions(ci_text, "Secret scanning", SECRET_SCANNERS),
        _mentions(ci_text, "Static analysis", STATIC_ANALYZERS),
    ]


def _policy(root: Path) -> Check:
    path = root / ".factory/policy.yml"
    if not path.exists():
        return Check("Policy", "fail", ".factory/policy.yml is missing; run factory init")
    try:
        load_policy(path)
    except ValueError as e:
        return Check("Policy", "fail", str(e))
    return Check("Policy", "pass", ".factory/policy.yml")


def _workflow(root: Path) -> Check:
    path = root / ".factory/workflow.yml"
    if not path.exists():
        return Check("Workflow", "fail", ".factory/workflow.yml is missing; run factory init")
    try:
        workflow = load_workflow(path)
    except ValueError as e:
        return Check("Workflow", "fail", str(e))
    if not workflow.checks:
        return Check("Workflow", "warn", "no checks: list the repository's tests under checks")
    return Check("Workflow", "pass", ", ".join(workflow.checks))


def _exists(root: Path, name: str, paths: tuple[str, ...]) -> Check:
    missing = [p for p in paths if not (root / p).exists()]
    if missing:
        return Check(name, "fail", "missing: " + ", ".join(missing) + "; run factory init")
    return Check(name, "pass", ", ".join(paths))


def _any_of(root: Path, name: str, paths: tuple[str, ...]) -> Check:
    found = [p for p in paths if (root / p).exists()]
    if found:
        return Check(name, "pass", found[0])
    return Check(name, "fail", "add one of: " + ", ".join(paths))


def _task_form(root: Path) -> Check:
    path = root / ".github/ISSUE_TEMPLATE/factory-task.yml"
    if not path.exists():
        return Check("Task form", "fail", f"{path.relative_to(root).as_posix()} is missing")
    try:
        form = yaml.safe_load(path.read_text(encoding="utf-8"))
        labels = {item["attributes"]["label"].lower() for item in form["body"]}
    except (yaml.YAMLError, KeyError, TypeError) as e:
        return Check("Task form", "fail", f"can't read its fields: {e}")
    problems = []
    if missing := {"objective", "acceptance criteria"} - labels:
        problems.append("missing fields: " + ", ".join(sorted(missing)))
    if unknown := labels - FIELDS.keys():
        problems.append("fields the factory doesn't read: " + ", ".join(sorted(unknown)))
    if problems:
        return Check("Task form", "fail", "; ".join(problems))
    return Check("Task form", "pass", ".github/ISSUE_TEMPLATE/factory-task.yml")


def _workflows(root: Path) -> list[tuple[Path, str]]:
    folder = root / ".github/workflows"
    if not folder.is_dir():
        return []
    paths = sorted([*folder.glob("*.yml"), *folder.glob("*.yaml")])
    return [(p, p.read_text(encoding="utf-8")) for p in paths]


def _pull_request_ci(workflows: list[tuple[Path, str]]) -> Check:
    for path, text in workflows:
        try:
            data = yaml.safe_load(text) or {}
        except yaml.YAMLError:
            continue
        # YAML 1.1 reads a bare `on:` key as True.
        triggers = data.get("on", data.get(True)) if isinstance(data, dict) else None
        if isinstance(triggers, str):
            triggers = [triggers]
        if triggers and {"pull_request", "merge_group"} & set(triggers):
            return Check("CI on pull requests", "pass", path.name)
    return Check(
        "CI on pull requests", "fail", "no workflow in .github/workflows runs on pull_request"
    )


def _lockfile(root: Path) -> Check:
    candidates = [root, *(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))]
    for folder in candidates:
        for name in LOCKFILES:
            if (folder / name).exists():
                return Check("Lockfile", "pass", (folder / name).relative_to(root).as_posix())
    return Check("Lockfile", "warn", "no lockfile found; pin dependencies so runs are repeatable")


def _mentions(ci_text: str, name: str, tools: tuple[str, ...]) -> Check:
    found = [t for t in tools if t in ci_text]
    if found:
        return Check(name, "pass", ", ".join(found))
    return Check(
        name,
        "warn",
        f"no CI workflow runs {' or '.join(tools[:2])}; ignore this if it runs elsewhere",
    )
