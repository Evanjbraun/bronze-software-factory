"""The few git operations the factory needs, run with the git CLI."""

import subprocess
from pathlib import Path

from factory.gates import Change

# The factory's commits name it as their author, not the maintainer.
IDENTITY = ("-c", "user.name=Bronze Software Factory", "-c", "user.email=factory@bronze.invalid")


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {repo}: {result.stderr.strip()}")
    return result.stdout


def rev(repo: Path, ref: str = "HEAD") -> str:
    return git(repo, "rev-parse", ref).strip()


def last_change(repo: Path, path: Path) -> str:
    """The commit that last changed `path`, or "" if git has no record of it."""
    try:
        return git(repo, "log", "-1", "--format=%H", "--", str(path)).strip()
    except RuntimeError:
        return ""


def common_dir(repo: Path) -> Path:
    """The repository's .git folder, shared by its worktrees."""
    return (repo / git(repo, "rev-parse", "--git-common-dir").strip()).resolve()


def add_worktree(repo: Path, path: Path, sha: str, branch: str = "") -> None:
    if branch:
        git(repo, "worktree", "add", "-B", branch, str(path), sha)
    else:
        git(repo, "worktree", "add", "--detach", str(path), sha)


def remove_worktree(repo: Path, path: Path) -> None:
    git(repo, "worktree", "remove", "--force", str(path))


def commit_all(worktree: Path, message: str) -> str:
    """Commit everything the agent changed. Returns the new head, or the old one if nothing did."""
    git(worktree, "add", "--all")
    if git(worktree, "status", "--porcelain"):
        git(worktree, *IDENTITY, "commit", "--quiet", "--no-verify", "-m", message)
    return rev(worktree)


def set_branch(repo: Path, branch: str, sha: str) -> None:
    git(repo, "branch", "--force", branch, sha)


def exists_at(repo: Path, sha: str, path: str) -> bool:
    try:
        git(repo, "cat-file", "-e", f"{sha}:{path}")
    except RuntimeError:
        return False
    return True


# Whatever the machine's git config says: no external diff tool, colour, text conversion or
# submodule log, so the patches match --name-status and read the same everywhere.
PLAIN = ("--no-ext-diff", "--no-color", "--no-textconv", "--submodule=short")


def diff(repo: Path, base: str, head: str) -> str:
    return git(repo, "diff", *PLAIN, "--find-renames", base, head)


def changes(repo: Path, base: str, head: str) -> list[Change]:
    """One Change per file, with its patch, from `git diff`."""
    # Patch headers quote unusual paths; -z name-status gives them verbatim, in patch order.
    names = git(repo, "diff", *PLAIN, "--find-renames", "--name-status", "-z", base, head)
    fields = names.split("\0")
    paths: list[tuple[str, str]] = []  # (path, previous path)
    i = 0
    while i < len(fields) - 1:  # the output ends with a NUL
        if fields[i][0] in "RC":  # renamed or copied: the old path, then the new one
            paths.append((fields[i + 2], fields[i + 1]))
            i += 3
        else:
            paths.append((fields[i + 1], ""))
            i += 2
    patches: list[list[str]] = []
    # Not splitlines(): it also splits on form feeds and other characters a file may hold.
    for line in diff(repo, base, head).split("\n"):
        if line.startswith("diff --git "):
            patches.append([])
        elif patches:
            patches[-1].append(line)
    if len(patches) != len(paths):
        raise RuntimeError(f"git diff {base} {head}: {len(paths)} paths but {len(patches)} patches")
    return [
        Change(path=path, previous_path=previous, patch="\n".join(patch))
        for (path, previous), patch in zip(paths, patches, strict=True)
    ]
