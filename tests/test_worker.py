from hypothesis import given
from hypothesis import strategies as st

from factory.harness import HarnessResult
from factory.model import LaunchRun, Outcome, Role
from factory.worker import last_json, to_event


def launch(role: Role) -> LaunchRun:
    return LaunchRun(
        id="launch:1-builder-1",
        task="1",
        run="1-builder-1",
        role=role,
        start_sha="base",
        branch="factory-runs/1-builder-1",
        notes=(),
        budget_usd=10,
        timeout_min=90,
    )


def test_finds_the_last_result_object_after_code_and_fences():
    text = (
        'Here is code: {"a": 1} and more\n```json\n{"outcome": "succeeded", "summary": "ok"}\n```'
    )
    assert last_json(text, "outcome") == {"outcome": "succeeded", "summary": "ok"}
    assert last_json('{"outcome": "failed"} then {"other": 1}', "outcome") == {"outcome": "failed"}


def test_a_builder_result_becomes_a_run_finished_with_its_commit():
    result = HarnessResult("ok", '{"outcome": "missing_access", "summary": "no key"}', 0.7)
    event = to_event(launch(Role.BUILDER), result, "c1")
    assert (event.outcome, event.summary, event.cost_usd, event.head_sha) == (
        Outcome.NO_ACCESS,
        "no key",
        0.7,
        "c1",
    )


def test_a_builder_without_a_valid_result_line_failed():
    for text in ("All done!", '{"outcome": "celebrated"}'):
        event = to_event(launch(Role.BUILDER), HarnessResult("ok", text), "c1")
        assert event.outcome == Outcome.FAILED and "result line" in event.summary


def test_reviewer_findings_are_validated():
    good = '{"findings": [{"severity": "note", "location": "a.py:1", "issue": "naming"}]}'
    event = to_event(launch(Role.REVIEWER), HarnessResult("ok", good), "")
    assert event.outcome == Outcome.SUCCEEDED and event.findings[0].issue == "naming"
    bad = '{"findings": [{"severity": "urgent"}]}'
    assert to_event(launch(Role.REVIEWER), HarnessResult("ok", bad), "").outcome == Outcome.FAILED
    extra = '{"findings": [{"severity": "note", "location": "a", "issue": "b", "fix": "c"}]}'
    event = to_event(launch(Role.REVIEWER), HarnessResult("ok", extra), "")
    assert event.outcome == Outcome.SUCCEEDED and event.findings[0].issue == "b"


def test_harness_failures_map_to_outcomes():
    for kind, outcome in (("provider", Outcome.PROVIDER), ("timeout", Outcome.TIMED_OUT)):
        event = to_event(launch(Role.BUILDER), HarnessResult(kind, error="x"), "")
        assert event.outcome == outcome


@given(st.text())
def test_any_agent_text_gives_an_object_or_nothing(text):
    found = last_json(text, "outcome")
    assert found is None or "outcome" in found
