import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st

from factory.contract import FIELDS, acceptance_test_files, parse_issue, readiness_problems
from factory.kit import template
from factory.model import Criterion
from factory.policy import Policy

BODY = """### Objective

Replaying a booking webhook leaves one reservation.

### Acceptance criteria

- [ ] Replaying the same event leaves one record | pytest tests/test_webhooks.py::test_replay
- Out-of-order cancellation wins | `npm test -- cancel | tee out.txt`

### Context

_No response_

### Depends on

#12, #15

### Risk

standard

### Access

path: .github/workflows/ci.yml
sandbox: payments

### Budget (USD)

$5
"""

RISKS = frozenset({"low", "standard"})


def test_reads_an_issue_form_body():
    contract = parse_issue(BODY)
    assert contract.objective == "Replaying a booking webhook leaves one reservation."
    assert contract.acceptance == (
        Criterion(
            text="Replaying the same event leaves one record",
            check="pytest tests/test_webhooks.py::test_replay",
        ),
        Criterion(text="Out-of-order cancellation wins", check="npm test -- cancel | tee out.txt"),
    )
    assert (contract.context, contract.depends_on, contract.budget_usd) == ("", ("12", "15"), 5)
    assert contract.allowed_paths == (".github/workflows/ci.yml",)
    assert readiness_problems(contract, RISKS) == []


def test_an_empty_body_lists_what_is_missing():
    problems = readiness_problems(parse_issue(""), RISKS)
    assert problems == ["the objective is empty", "there are no acceptance criteria"]


def test_a_criterion_needs_a_check():
    contract = parse_issue("### Objective\n\nX\n\n### Acceptance criteria\n\n- it works\n")
    assert readiness_problems(contract, RISKS) == [
        "no test or command proves 'it works'; write it as 'criterion | check'"
    ]


def test_high_risk_needs_the_policy_to_allow_it():
    contract = parse_issue(BODY.replace("standard", "high"))
    assert readiness_problems(contract, RISKS) == [
        "high-risk tasks don't run unattended under this policy"
    ]


@pytest.mark.parametrize(
    "section, value, message",
    [
        ("Risk", "urgent", "Risk"),
        ("Budget (USD)", "lots", "Budget"),
        ("Budget (USD)", "-3", "Budget"),
        ("Depends on", "the login task", "Depends on"),
    ],
)
def test_malformed_fields_are_refused(section, value, message):
    with pytest.raises(ValueError, match=message):
        parse_issue(f"### {section}\n\n{value}\n")


def test_the_issue_form_has_exactly_the_fields_the_parser_reads():
    form = yaml.safe_load(template("factory-task.yml"))
    labels = {item["attributes"]["label"].lower() for item in form["body"]}
    assert labels == set(FIELDS)


def test_finds_the_test_files_the_checks_name():
    contract = parse_issue(BODY)
    contract = contract.model_copy(
        update={
            "acceptance": (
                *contract.acceptance,
                Criterion(text="again", check="pytest 'tests/test_webhooks.py'"),
            )
        }
    )
    assert acceptance_test_files(contract, Policy()) == ("tests/test_webhooks.py",)


def test_test_files_are_named_as_git_names_them():
    contract = parse_issue(BODY).model_copy(
        update={"acceptance": (Criterion(text="x", check="python -m pytest ./tests/test_a.py"),)}
    )
    assert acceptance_test_files(contract, Policy()) == ("tests/test_a.py",)


@given(
    st.lists(
        st.tuples(st.sampled_from([*FIELDS, "Other"]), st.text()),
        max_size=6,
    )
)
def test_any_form_body_parses_or_says_what_is_wrong(sections):
    body = "\n".join(f"### {name.title()}\n\n{value}\n" for name, value in sections)
    try:
        parse_issue(body)
    except ValueError as e:
        assert str(e)
