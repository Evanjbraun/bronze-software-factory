"""prompts.json: role prompts read from the code host when the default branch moves."""

from datetime import timedelta

from fake_github import FakeGitHub
from helpers import NOW, MemoryStorage

from factory.github.client import Commit, GitHubError
from factory.prompts import Prompts, read_prompts, refresh, write_prompts

REPO = "acme/app"
BUILDER = ".factory/roles/builder.md"
REVIEWER = ".factory/roles/reviewer.md"


def host() -> FakeGitHub:
    gh = FakeGitHub()
    gh.files[(".factory/workflow.yml", "m1")] = "model: claude-opus-5-5\n"
    gh.history[BUILDER] = [
        Commit("b2", NOW - timedelta(days=1), "Tell the builder to fix failures first"),
        Commit("b1", NOW - timedelta(days=9), "Add the factory"),
    ]
    gh.history[REVIEWER] = [Commit("b1", NOW - timedelta(days=9), "Add the factory")]
    gh.files[(BUILDER, "b2")] = "builder v2"
    gh.files[(BUILDER, "b1")] = "builder v1"
    gh.files[(REVIEWER, "b1")] = "reviewer v1"
    return gh


def test_each_role_prompt_is_read_with_its_versions_newest_first():
    gh = host()
    prompts = refresh(Prompts(), [REPO], lambda _: gh, NOW)
    builder = prompts.repos[REPO]["builder"]
    assert builder.path == BUILDER
    assert [(v.sha, v.text) for v in builder.versions] == [
        ("b2", "builder v2"),
        ("b1", "builder v1"),
    ]
    assert [v.sha for v in prompts.repos[REPO]["reviewer"].versions] == ["b1"]
    assert prompts.heads == {REPO: "m1"} and prompts.models == {REPO: "claude-opus-5-5"}


def test_an_unmoved_default_branch_is_not_read_again():
    gh = host()
    prompts = refresh(Prompts(), [REPO], lambda _: gh, NOW)
    gh.history.clear()  # anything read now would come back empty
    assert refresh(prompts, [REPO], lambda _: gh, NOW) is prompts


def test_a_new_version_reuses_the_texts_already_held():
    gh = host()
    prompts = refresh(Prompts(), [REPO], lambda _: gh, NOW)
    gh.branches["main"] = "m2"
    gh.files[(".factory/workflow.yml", "m2")] = ""
    gh.history[BUILDER].insert(0, Commit("b3", NOW, "Shorter"))
    gh.files[(BUILDER, "b3")] = "builder v3"
    del gh.files[(BUILDER, "b2")], gh.files[(BUILDER, "b1")]  # must come from what's held
    fresh = refresh(prompts, [REPO], lambda _: gh, NOW)
    texts = [v.text for v in fresh.repos[REPO]["builder"].versions]
    assert texts == ["builder v3", "builder v2", "builder v1"]
    assert fresh.heads[REPO] == "m2" and fresh.models[REPO] == ""


def test_a_repository_that_cant_be_read_keeps_what_it_had():
    gh = host()
    prompts = refresh(Prompts(), [REPO], lambda _: gh, NOW)

    def broken(repo: str) -> FakeGitHub:
        raise GitHubError("Bad credentials", 401)

    said: list[str] = []
    assert refresh(prompts, [REPO], broken, NOW, said.append) is prompts
    assert "Bad credentials" in said[0]


def test_the_prompts_file_round_trips_and_an_old_one_is_read_again():
    feed = MemoryStorage()
    prompts = refresh(Prompts(), [REPO], lambda _: host(), NOW)
    write_prompts(feed, prompts)
    assert read_prompts(feed) == prompts
    feed.write("prompts.json", b'{"repos": {"acme/app": {"builder": {"runs": 3}}}}')
    assert read_prompts(feed) == Prompts()
