"""The review packet: the PR body a maintainer reads instead of agent transcripts."""

from factory.model import Checks, Role, Task


def render_packet(task: Task) -> str:
    contract = task.contract
    if contract is None:
        raise ValueError(f"task {task.id} has no contract to describe")
    builds = [r for r in task.runs if r.role == Role.BUILDER]
    cost = sum(r.cost_usd for r in task.runs)
    gates = task.gates or ()
    out = [
        f"**Factory task {task.id}:** {contract.objective}",
        "",
        f"Commit `{task.head_sha[:12]}` · risk {contract.risk} · "
        f"{len(builds)} build attempt(s) · ${cost:.2f}",
        "",
        "### Acceptance criteria",
        *(f"- {c.text}: `{c.check}`" for c in contract.acceptance),
        "",
        "### Evidence",
        f"- CI: {_checks(task.checks)}",
        *(f"- Gate {g.name}: {g.status}" + (f", {g.message}" if g.message else "") for g in gates),
    ]
    decisions = [g.message for g in gates if g.status == "flag"]
    decisions += [f"{f.location}: {f.issue}" for f in task.findings if f.severity == "blocking"]
    if decisions:
        out += ["", "### Needs your decision", *(f"- {d}" for d in decisions)]
    notes = [f"- {f.location}: {f.issue}" for f in task.findings if f.severity == "note"]
    if notes:
        out += ["", "### Reviewer notes", *notes]
    summary = next((r.summary for r in reversed(builds) if r.summary), "")
    if summary:
        out += ["", "### Builder's summary", "", summary]
    out += [
        "",
        "### Runs",
        "",
        "| Run | Outcome | Cost |",
        "|---|---|---|",
        *(f"| {r.id} | {r.outcome or 'running'} | ${r.cost_usd:.2f} |" for r in task.runs),
        "",
        "Approve this commit to merge it through the merge queue, or request changes.",
    ]
    return "\n".join(out) + "\n"


def _checks(checks: Checks | None) -> str:
    if checks is None:
        return "not finished"
    status = "failed: " + ", ".join(checks.failing) if checks.failing else "passed"
    return f"{status} ([evidence]({checks.url}))" if checks.url else status
