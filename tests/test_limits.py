import pytest
from hypothesis import given
from hypothesis import strategies as st

from factory.limits import Limits, load_limits


def test_defaults_when_nothing_is_set():
    assert load_limits({}) == Limits()


def test_reads_each_variable():
    limits = load_limits({"FACTORY_MAX_OPEN_PRS": "8", "FACTORY_MAX_DAY_USD": "12.5"})
    assert (limits.max_open_prs, limits.max_day_usd) == (8, 12.5)


def test_an_empty_variable_means_the_default():
    assert load_limits({"FACTORY_MAX_OPEN_PRS": " "}) == Limits()


@pytest.mark.parametrize(
    "name, raw",
    [
        ("FACTORY_MAX_OPEN_PRS", "six"),
        ("FACTORY_MAX_OPEN_PRS", "2.5"),
        ("FACTORY_MAX_DAY_USD", "-1"),
        ("FACTORY_MAX_DAY_USD", "nan"),
        ("FACTORY_ATTEMPT_TIMEOUT_MIN", "0"),
    ],
)
def test_an_invalid_value_is_refused_by_name(name, raw):
    with pytest.raises(ValueError, match=name):
        load_limits({name: raw})


@given(st.text())
def test_any_value_loads_or_names_the_variable(raw):
    try:
        load_limits({"FACTORY_MAX_WORKERS": raw, "FACTORY_MAX_MONTH_USD": raw})
    except ValueError as e:
        assert "FACTORY_MAX_" in str(e)
