"""The orchestrator's own checks on a PR diff. They run from default-branch code, so the
builder can't edit them."""

from collections.abc import Sequence

from factory.model import GateResult, Record
from factory.policy import Policy, matches, regex


class Change(Record):
    """One changed file, as GitHub's pull-request files API reports it."""

    path: str
    previous_path: str = ""
    patch: str = ""


def evaluate(
    changes: Sequence[Change],
    policy: Policy,
    allowed_paths: tuple[str, ...] = (),
    frozen_tests: tuple[str, ...] = (),
) -> tuple[GateResult, ...]:
    return (
        protected_paths(changes, policy, allowed_paths),
        frozen(changes, frozen_tests),
        erosion(changes, policy),
        dependencies(changes, policy),
        diff_size(changes, policy),
    )


def protected_paths(
    changes: Sequence[Change], policy: Policy, allowed_paths: tuple[str, ...]
) -> GateResult:
    touched = sorted({p for p in _paths(changes) if matches(p, policy.protected_paths)})
    disallowed = [p for p in touched if not matches(p, allowed_paths)]
    if disallowed:
        message = "changes protected paths, so CI results can't be trusted: " + ", ".join(
            disallowed
        )
        if allowed := [p for p in touched if p not in disallowed]:
            message += "; it also changes ones the contract allows: " + ", ".join(allowed)
        return GateResult(name="protected_paths", status="untrusted", message=message)
    if touched:
        message = "changes protected paths the contract allows: " + ", ".join(touched)
        return GateResult(name="protected_paths", status="flag", message=message)
    return GateResult(name="protected_paths", status="pass")


def frozen(changes: Sequence[Change], frozen_tests: tuple[str, ...]) -> GateResult:
    changed = sorted(set(_paths(changes)) & set(frozen_tests))
    if changed:
        message = "changes frozen acceptance tests: " + ", ".join(changed)
        return GateResult(name="frozen_tests", status="fail", message=message)
    return GateResult(name="frozen_tests", status="pass")


def erosion(changes: Sequence[Change], policy: Policy) -> GateResult:
    added = removed = 0
    skips: list[str] = []
    moved = [f"{c.previous_path} to {c.path}" for c in changes if _leaves_tests(c, policy)]
    for c in changes:
        plus, minus = _changed(c.patch, "+"), _changed(c.patch, "-")
        if matches(c.path, policy.test_files) or matches(c.previous_path, policy.test_files):
            added += sum(1 for line in plus if _any(line, policy.test_definitions))
            removed += sum(1 for line in minus if _any(line, policy.test_definitions))
        skips += [line.strip() for line in plus if _any(line, policy.skip_markers)]
    problems = []
    if removed > added:
        problems.append(
            f"{removed - added} fewer test definitions ({removed} removed, {added} added)"
        )
    if skips:
        problems.append("adds skip markers: " + "; ".join(skips[:3]))
    if problems:
        return GateResult(name="test_erosion", status="fail", message="; ".join(problems))
    if moved:  # a rename shows no removed lines, but the runner may no longer find its tests
        message = "renames test files so they may no longer run: " + "; ".join(moved[:3])
        return GateResult(name="test_erosion", status="flag", message=message)
    return GateResult(name="test_erosion", status="pass")


def _leaves_tests(c: Change, policy: Policy) -> bool:
    if not c.previous_path or not matches(c.previous_path, policy.test_files):
        return False
    if not matches(c.path, policy.test_files):
        return True
    # Still under a test folder, but no longer named like a test file.
    names = tuple(p for p in policy.test_files if "/" not in p.removeprefix("**/"))
    return matches(c.previous_path, names) and not matches(c.path, names)


def dependencies(changes: Sequence[Change], policy: Policy) -> GateResult:
    changed = sorted({p for p in _paths(changes) if matches(p, policy.dependency_files)})
    if changed:
        message = "changes dependencies, which need your approval: " + ", ".join(changed)
        return GateResult(name="dependencies", status="flag", message=message)
    return GateResult(name="dependencies", status="pass")


def diff_size(changes: Sequence[Change], policy: Policy) -> GateResult:
    lines = sum(
        len(_changed(c.patch, "+")) + len(_changed(c.patch, "-"))
        for c in changes
        if not matches(c.path, policy.dependency_files)  # lockfile churn isn't review work
    )
    if lines > policy.max_diff_lines:
        message = f"{lines} changed lines, over the reviewable limit of {policy.max_diff_lines}"
        return GateResult(name="diff_size", status="fail", message=message)
    return GateResult(name="diff_size", status="pass")


def _paths(changes: Sequence[Change]) -> list[str]:
    return [p for c in changes for p in (c.path, c.previous_path) if p]


def _changed(patch: str, sign: str) -> list[str]:
    """Added or removed lines of a patch. Lines before the first hunk are file headers."""
    lines = patch.splitlines()
    first_hunk = next((i for i, line in enumerate(lines) if line.startswith("@@")), -1)
    return [line[1:] for line in lines[first_hunk + 1 :] if line.startswith(sign)]


def _any(line: str, patterns: tuple[str, ...]) -> bool:
    return any(regex(p).search(line) for p in patterns)
