from hypothesis import given
from hypothesis import strategies as st

from factory.gates import Change, evaluate
from factory.policy import Policy, matches

POLICY = Policy(max_diff_lines=10)


def statuses(changes: list[Change], **kwargs) -> dict[str, str]:
    return {g.name: g.status for g in evaluate(changes, POLICY, **kwargs)}


def patch(*lines: str) -> str:
    return "\n".join(["@@ -1,3 +1,3 @@", *lines])


def test_a_plain_change_passes_every_gate():
    changes = [Change(path="app/health.py", patch=patch("+def health():", "+    return 200"))]
    assert set(statuses(changes).values()) == {"pass"}


def test_globs_keep_single_stars_within_a_folder():
    assert matches("package.json", ("**/package.json",))
    assert matches("web/package.json", ("**/package.json",))
    assert matches(".github/workflows/ci.yml", (".github/**",))
    assert not matches("src/app.py", ("*.py",))
    assert matches("tests/a/test_x.py", ("**/tests/**",))
    assert not matches("src/x.github", (".github/**",))


def gate(name: str, changes: list[Change], **kwargs):
    return next(g for g in evaluate(changes, POLICY, **kwargs) if g.name == name)


def test_protected_paths_make_ci_untrusted():
    changes = [Change(path=".github/workflows/ci.yml")]
    assert statuses(changes)["protected_paths"] == "untrusted"


def test_a_protected_path_the_contract_allows_is_flagged_for_the_maintainer():
    changes = [Change(path=".github/workflows/ci.yml")]
    result = gate("protected_paths", changes, allowed_paths=(".github/workflows/ci.yml",))
    assert result.status == "flag"
    assert ".github/workflows/ci.yml" in result.message


def test_a_disallowed_protected_path_wins_over_an_allowed_one():
    changes = [Change(path=".github/workflows/ci.yml"), Change(path=".factory/policy.yml")]
    result = gate("protected_paths", changes, allowed_paths=(".github/workflows/ci.yml",))
    assert result.status == "untrusted"
    assert result.message.endswith(
        ".factory/policy.yml; it also changes ones the contract allows: .github/workflows/ci.yml"
    )


def test_a_rename_out_of_a_protected_path_counts():
    changes = [Change(path="docs/ci.yml", previous_path=".github/workflows/ci.yml")]
    assert statuses(changes)["protected_paths"] == "untrusted"


def test_frozen_acceptance_tests_cant_change():
    changes = [Change(path="tests/test_health.py", patch=patch("+    assert True"))]
    assert statuses(changes, frozen_tests=("tests/test_health.py",))["frozen_tests"] == "fail"


def test_dropping_tests_fails_but_renaming_them_doesnt():
    dropped = [Change(path="tests/test_x.py", patch=patch("-def test_a():", "-    assert f()"))]
    assert statuses(dropped)["test_erosion"] == "fail"
    renamed = [Change(path="tests/test_x.py", patch=patch("-def test_a():", "+def test_b():"))]
    assert statuses(renamed)["test_erosion"] == "pass"


def test_renaming_a_test_file_so_it_may_not_run_is_flagged():
    for path in ("tests/x_cases.py", "lib/x.py"):
        moved = [Change(path=path, previous_path="tests/test_x.py", patch="")]
        assert statuses(moved)["test_erosion"] == "flag", path
    kept = [Change(path="tests/test_y.py", previous_path="tests/test_x.py", patch="")]
    assert statuses(kept)["test_erosion"] == "pass"


def test_adding_a_skip_marker_fails():
    changes = [Change(path="tests/test_x.py", patch=patch("+@pytest.mark.skip", " def test_a():"))]
    gate = next(g for g in evaluate(changes, POLICY) if g.name == "test_erosion")
    assert gate.status == "fail" and "@pytest.mark.skip" in gate.message


def test_dependency_changes_are_flagged_and_dont_count_toward_size():
    lock = patch(*(f"+pkg{i}" for i in range(50)))
    changes = [
        Change(path="package.json", patch=patch('+"left-pad": "1.3.0"')),
        Change(path="package-lock.json", patch=lock),
    ]
    result = statuses(changes)
    assert (result["dependencies"], result["diff_size"]) == ("flag", "pass")


def test_a_large_diff_fails():
    changes = [Change(path="app.py", patch=patch(*(f"+line {i}" for i in range(11))))]
    assert statuses(changes)["diff_size"] == "fail"


def test_header_lines_arent_counted_but_lines_that_look_like_them_are():
    text = "\n".join(
        [
            "--- a/schema.sql",
            "+++ b/schema.sql",
            "@@ -1 +1 @@",
            "--- old comment",
            "+-- new comment",
        ]
    )
    changes = [Change(path="schema.sql", patch=text)]
    gate = next(g for g in evaluate(changes, Policy(max_diff_lines=1)) if g.name == "diff_size")
    assert gate.status == "fail" and gate.message.startswith("2 changed lines")


@given(st.text(), st.text())
def test_any_glob_and_path_match_without_errors(pattern, path):
    assert matches(path, (pattern,)) in (True, False)
