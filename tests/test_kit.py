from pathlib import Path

import pytest

from factory import kit
from factory.cli import main
from factory.policy import Policy, load_policy

CI = """name: ci
on:
  pull_request:
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: gitleaks/gitleaks-action@v2
      - run: semgrep scan
"""


def ready_repo(root: Path) -> Path:
    kit.init(root)
    (root / "AGENTS.md").write_text("Run uv run pytest.\n")
    (root / "compose.yaml").write_text("services: {}\n")
    (root / "uv.lock").write_text("")
    (root / ".github/workflows").mkdir(parents=True)
    (root / ".github/workflows/ci.yml").write_text(CI)
    (root / ".factory/workflow.yml").write_text("checks: [python -m unittest]\n")
    return root


def statuses(root: Path) -> dict[str, str]:
    return {c.name: c.status for c in kit.doctor(root)}


def test_init_writes_the_kit_and_never_overwrites(tmp_path):
    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory/policy.yml").write_text("max_diff_lines: 50\n")
    written = dict(kit.init(tmp_path))
    assert written[".factory/policy.yml"] is False
    assert written[".factory/roles/builder.md"] is True
    assert load_policy(tmp_path / ".factory/policy.yml").max_diff_lines == 50


def test_the_policy_template_matches_the_defaults(tmp_path):
    kit.init(tmp_path)
    assert load_policy(tmp_path / ".factory/policy.yml") == Policy()


def test_doctor_passes_a_ready_repository(tmp_path):
    assert set(statuses(ready_repo(tmp_path)).values()) == {"pass"}


def test_doctor_reads_a_task_form_with_text_blocks(tmp_path):
    root = ready_repo(tmp_path)
    form = root / ".github/ISSUE_TEMPLATE/factory-task.yml"
    text = form.read_text(encoding="utf-8")
    intro = "body:\n  - type: markdown\n    attributes:\n      value: Describe one task.\n"
    form.write_text(text.replace("body:\n", intro, 1), encoding="utf-8")
    assert "type: markdown" in form.read_text(encoding="utf-8")
    assert statuses(root)["Task form"] == "pass"


def test_doctor_names_what_an_empty_repository_lacks(tmp_path):
    failing = {name for name, status in statuses(tmp_path).items() if status == "fail"}
    assert failing == {
        "Policy",
        "Workflow",
        "Role prompts",
        "Task form",
        "Navigation file",
        "Reproducible environment",
        "CI on pull requests",
    }


@pytest.mark.parametrize(
    "trigger", ["on: pull_request", "on: [push, pull_request]", "'on': {merge_group: {}}"]
)
def test_doctor_reads_each_way_of_writing_ci_triggers(tmp_path, trigger):
    root = ready_repo(tmp_path)
    (root / ".github/workflows/ci.yml").write_text(f"{trigger}\njobs: {{}}\n")
    assert statuses(root)["CI on pull requests"] == "pass"


def test_doctor_reports_an_invalid_policy(tmp_path):
    root = ready_repo(tmp_path)
    (root / ".factory/policy.yml").write_text("skip_markers: ['(']\n")
    check = next(c for c in kit.doctor(root) if c.name == "Policy")
    assert check.status == "fail" and "regular expression" in check.detail


def test_cli_exit_codes(tmp_path, monkeypatch, capsys):
    assert main(["doctor", str(tmp_path)]) == 1
    assert main(["doctor", str(ready_repo(tmp_path))]) == 0
    monkeypatch.setenv("FACTORY_MAX_OPEN_PRS", "9")
    assert main(["limits"]) == 0 and "FACTORY_MAX_OPEN_PRS=9" in capsys.readouterr().out
    monkeypatch.setenv("FACTORY_MAX_OPEN_PRS", "many")
    assert main(["limits"]) == 2 and "FACTORY_MAX_OPEN_PRS" in capsys.readouterr().err


def test_cli_checks_a_contract(tmp_path):
    issue = tmp_path / "issue.md"
    issue.write_text("### Objective\n\nX\n\n### Acceptance criteria\n\n- works | pytest\n")
    assert main(["contract", str(issue), "--policy", str(tmp_path / "none.yml")]) == 0
    issue.write_text("### Objective\n\nX\n")
    assert main(["contract", str(issue)]) == 1
