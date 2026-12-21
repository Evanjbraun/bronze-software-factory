"""Task contracts: read from a GitHub issue-form body and checked for readiness."""

import posixpath
import re

from factory.model import Contract, Criterion
from factory.policy import Policy, matches

# Issue-form labels, as `.github/ISSUE_TEMPLATE/factory-task.yml` names them.
FIELDS = {
    "objective": "objective",
    "acceptance criteria": "acceptance",
    "context": "context",
    "exclusions": "exclusions",
    "depends on": "depends_on",
    "risk": "risk",
    "access": "access",
    "budget (usd)": "budget_usd",
}

_EMPTY = "_No response_"  # what GitHub writes for an empty optional field
_LIST_MARK = re.compile(r"^\s*(?:[-*]|\d+\.)\s+(?:\[[ xX]\]\s+)?")


def parse_issue(body: str) -> Contract:
    sections = _sections(body)
    risk = sections.get("risk", "").strip().lower() or "standard"
    if risk not in ("low", "standard", "high"):
        raise ValueError(f"Risk must be low, standard or high, got {risk!r}")
    return Contract(
        objective=sections.get("objective", "").strip(),
        acceptance=tuple(_criterion(line) for line in _lines(sections.get("acceptance", ""))),
        context=sections.get("context", "").strip(),
        exclusions=sections.get("exclusions", "").strip(),
        depends_on=_depends_on(sections.get("depends_on", "")),
        risk=risk,
        access=tuple(_lines(sections.get("access", ""))),
        budget_usd=_budget(sections.get("budget_usd", "")),
    )


def readiness_problems(contract: Contract, unattended_risks: frozenset[str]) -> list[str]:
    problems = []
    if not contract.objective:
        problems.append("the objective is empty")
    if not contract.acceptance:
        problems.append("there are no acceptance criteria")
    problems += [
        f"no test or command proves {c.text!r}; write it as 'criterion | check'"
        for c in contract.acceptance
        if not c.check
    ]
    if contract.risk not in unattended_risks:
        problems.append(f"{contract.risk}-risk tasks don't run unattended under this policy")
    return problems


def acceptance_test_files(contract: Contract, policy: Policy) -> tuple[str, ...]:
    """Test files the acceptance checks name. Those that exist at approval get frozen."""
    found = []
    for criterion in contract.acceptance:
        for token in criterion.check.split():
            # As git names it, so the frozen-tests gate compares like with like.
            path = posixpath.normpath(token.strip("'\"").split("::")[0].replace("\\", "/"))
            if matches(path, policy.test_files) and path not in found:
                found.append(path)
    return tuple(found)


def _sections(body: str) -> dict[str, str]:
    sections: dict[str, list[str]] = {}
    current = None
    for line in body.splitlines():
        if line.startswith("### "):
            current = FIELDS.get(line[4:].strip().lower())
            if current:
                sections[current] = []
        elif current:
            sections[current].append(line)
    return {name: _strip_empty("\n".join(lines)) for name, lines in sections.items()}


def _strip_empty(text: str) -> str:
    return "" if text.strip() == _EMPTY else text


def _lines(text: str) -> list[str]:
    return [_LIST_MARK.sub("", line).strip() for line in text.splitlines() if line.strip()]


def _criterion(line: str) -> Criterion:
    text, _, check = line.partition("|")
    return Criterion(text=text.strip(), check=check.strip().strip("`").strip())


def _depends_on(text: str) -> tuple[str, ...]:
    ids = []
    for token in re.split(r"[\s,]+", text.strip()):
        if not token:
            continue
        task = token.removeprefix("#")
        if not task.isascii() or not task.isdigit():
            raise ValueError(f"Depends on lists issue numbers such as #12, got {token!r}")
        ids.append(task)
    return tuple(ids)


def _budget(text: str) -> float | None:
    text = text.strip().removeprefix("$").strip()
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        value = -1.0
    if not 0 < value < float("inf"):
        raise ValueError(f"Budget (USD) must be a positive number, got {text!r}")
    return value
