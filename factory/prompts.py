"""`prompts.json` in the feed: each repository's role prompts, with their recent versions.

The dispatcher reads a repository again only when its default branch has moved, and reuses
the text of versions it already holds, so most runs make one GitHub call per repository.
How each version did comes from the runs in the event log, which record their prompt's
commit; this file holds only the prompts.
"""

from collections.abc import Callable, Iterable
from datetime import datetime

from pydantic import ValidationError

from factory.feed import PROMPTS, Storage
from factory.github.client import GitHub, GitHubError
from factory.model import Record, Role
from factory.policy import parse_settings
from factory.workflow import Workflow

ROLES = (Role.BUILDER, Role.REVIEWER)
MAX_VERSIONS = 10


class PromptVersion(Record):
    sha: str  # the commit that changed the prompt
    at: datetime
    message: str  # that commit's subject line
    text: str


class RolePrompt(Record):
    path: str
    versions: tuple[PromptVersion, ...]  # newest first


class Prompts(Record):
    at: datetime | None = None
    heads: dict[str, str] = {}  # repository -> the default-branch commit it was read at
    models: dict[str, str] = {}  # repository -> the model its workflow names; "" is the default
    repos: dict[str, dict[str, RolePrompt]] = {}  # repository -> role -> its prompt


def read_prompts(storage: Storage) -> Prompts:
    data = storage.read(PROMPTS)
    try:
        return Prompts.model_validate_json(data) if data else Prompts()
    except ValidationError:
        return Prompts()  # written by an older version: read everything again


def write_prompts(storage: Storage, prompts: Prompts) -> None:
    storage.write(PROMPTS, prompts.model_dump_json().encode())


def refresh(
    prompts: Prompts,
    repos: Iterable[str],
    host: Callable[[str], GitHub],
    now: datetime,
    say: Callable[[str], None] = print,
) -> Prompts:
    """`prompts` with each repository whose default branch moved read again. A repository
    that can't be read keeps what it had, and the next run tries again."""
    heads, models, found = dict(prompts.heads), dict(prompts.models), dict(prompts.repos)
    for repo in sorted(set(repos)):
        try:
            gh = host(repo)
            main = gh.branch_sha(gh.default_branch)
            if not main or heads.get(repo) == main:
                continue
            found[repo] = _roles(gh, main, found.get(repo, {}))
            models[repo] = _model(gh, main, repo)
            heads[repo] = main
        except (GitHubError, ValueError) as e:
            say(f"prompts for {repo} not read: {e}")
    if heads == prompts.heads:
        return prompts
    return Prompts(at=now, heads=heads, models=models, repos=found)


def _roles(gh: GitHub, main: str, known: dict[str, RolePrompt]) -> dict[str, RolePrompt]:
    out: dict[str, RolePrompt] = {}
    for role in ROLES:
        path = f".factory/roles/{role}.md"
        texts = {v.sha: v.text for v in known[role].versions} if role in known else {}
        versions = []
        for commit in gh.commits(path, main, MAX_VERSIONS):
            text = texts.get(commit.sha)
            if text is None:
                text = gh.read_file(path, commit.sha)
            if text is None:
                continue  # the commit deleted it
            versions.append(
                PromptVersion(sha=commit.sha, at=commit.at, message=commit.message, text=text)
            )
        if versions:
            out[role] = RolePrompt(path=path, versions=tuple(versions))
    return out


def _model(gh: GitHub, main: str, repo: str) -> str:
    text = gh.read_file(".factory/workflow.yml", main)
    return parse_settings(text, Workflow, f"{repo}/.factory/workflow.yml").model if text else ""
