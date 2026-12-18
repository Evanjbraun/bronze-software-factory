from pathlib import Path

import pytest

from factory import git


def commit(repo: Path, message: str) -> str:
    git.git(repo, *git.IDENTITY, "add", "--all")
    git.git(repo, *git.IDENTITY, "commit", "-q", "-m", message)
    return git.rev(repo)


def new_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    git.git(repo, "init", "-q", "-b", "main")
    return repo


@pytest.mark.parametrize("name", ["docs/plain.md", "docs/my notes.md", "docs/café menu.md"])
def test_changes_report_the_exact_path(tmp_path, name):
    repo = new_repo(tmp_path)
    path = repo / name
    path.parent.mkdir(parents=True)
    path.write_text("one\n", encoding="utf-8")
    base = commit(repo, "base")
    path.write_text("two\n", encoding="utf-8")
    [change] = git.changes(repo, base, commit(repo, "change"))
    assert (change.path, change.previous_path) == (name, "")
    assert "+two" in change.patch.splitlines()


def test_a_rename_reports_both_paths(tmp_path):
    repo = new_repo(tmp_path)
    (repo / "old café.md").write_text("same\n" * 20, encoding="utf-8")
    base = commit(repo, "base")
    (repo / "old café.md").rename(repo / "new café.md")
    [change] = git.changes(repo, base, commit(repo, "rename"))
    assert (change.path, change.previous_path) == ("new café.md", "old café.md")
