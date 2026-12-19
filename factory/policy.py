"""The repository's `.factory/policy.yml`: protected paths, test conventions and risk rules."""

import re
from functools import cache
from pathlib import Path

import yaml
from pydantic import ValidationError, field_validator

from factory.model import Record

PROTECTED_PATHS = (
    ".github/**",
    ".factory/**",
    ".gitlab-ci.yml",
    ".pre-commit-config.yaml",
    "CODEOWNERS",
    "**/CODEOWNERS",
    "**/.eslintrc*",
    "**/eslint.config.*",
    "**/.prettierrc*",
    "**/ruff.toml",
    "**/.ruff.toml",
    "**/pytest.ini",
    "**/setup.cfg",
    "**/tox.ini",
    "**/.coveragerc",
    "**/codecov.yml",
    "**/jest.config.*",
    "**/vitest.config.*",
)

DEPENDENCY_FILES = (
    "**/package.json",
    "**/package-lock.json",
    "**/pnpm-lock.yaml",
    "**/yarn.lock",
    "**/pyproject.toml",
    "**/uv.lock",
    "**/poetry.lock",
    "**/requirements*.txt",
    "**/Pipfile",
    "**/Pipfile.lock",
    "**/go.mod",
    "**/go.sum",
    "**/Cargo.toml",
    "**/Cargo.lock",
    "**/Gemfile",
    "**/Gemfile.lock",
    "**/composer.json",
    "**/composer.lock",
    "**/*.csproj",
    "**/packages.lock.json",
)

TEST_FILES = (
    "**/test_*.py",
    "**/*_test.py",
    "**/tests/**",
    "**/test/**",
    "**/__tests__/**",
    "**/*.test.*",
    "**/*.spec.*",
    "**/*_test.go",
    "**/*Test.java",
    "**/*Tests.cs",
)

TEST_DEFINITIONS = (
    r"^\s*(async\s+)?def\s+test",
    r"^\s*func\s+Test",
    r"^\s*(it|test)(\.only)?\s*\(",
    r"@Test\b",
    r"\[(Fact|Theory|Test)\]",
)

SKIP_MARKERS = (
    r"@pytest\.mark\.(skip|xfail)",
    r"\bpytest\.skip\(",
    r"@unittest\.skip",
    r"\b(it|test|describe)\.skip\(",
    r"\bx(it|test|describe)\(",
    r"\bt\.Skip(Now|f)?\(",
    r"@Disabled\b",
    r"\[Ignore\]",
)


class Policy(Record):
    protected_paths: tuple[str, ...] = PROTECTED_PATHS
    dependency_files: tuple[str, ...] = DEPENDENCY_FILES
    test_files: tuple[str, ...] = TEST_FILES
    test_definitions: tuple[str, ...] = TEST_DEFINITIONS
    skip_markers: tuple[str, ...] = SKIP_MARKERS
    max_diff_lines: int = 800
    unattended_risks: tuple[str, ...] = ("low", "standard")

    @field_validator("test_definitions", "skip_markers")
    @classmethod
    def _compiles(cls, patterns: tuple[str, ...]) -> tuple[str, ...]:
        for p in patterns:
            try:
                re.compile(p)
            except re.error as e:
                raise ValueError(f"{p!r} isn't a valid regular expression: {e}") from e
        return patterns

    @field_validator("unattended_risks")
    @classmethod
    def _known_risks(cls, risks: tuple[str, ...]) -> tuple[str, ...]:
        unknown = set(risks) - {"low", "standard", "high"}
        if unknown:
            raise ValueError(f"unknown risk tiers: {', '.join(sorted(unknown))}")
        return risks


def load_policy(path: Path) -> Policy:
    return load_settings(path, Policy)


def load_settings[R: Record](path: Path, kind: type[R]) -> R:
    return parse_settings(path.read_text(encoding="utf-8"), kind, str(path))


def parse_settings[R: Record](text: str, kind: type[R], source: str) -> R:
    path = source
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as e:
        raise ValueError(f"{path} isn't valid YAML: {e}") from e
    if not isinstance(data, dict):
        raise ValueError(f"{path} must be a mapping of settings")
    try:
        return kind.model_validate(data)
    except ValidationError as e:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in e.errors()
        )
        raise ValueError(f"{path}: {problems}") from e


def matches(path: str, patterns: tuple[str, ...]) -> bool:
    """Glob match where `*` and `?` stay within a folder and `**` crosses folders."""
    return any(_glob(p).fullmatch(path) for p in patterns)


@cache
def _glob(pattern: str) -> re.Pattern[str]:
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        else:
            out.append({"*": "[^/]*", "?": "[^/]"}.get(pattern[i], re.escape(pattern[i])))
            i += 1
    return re.compile("".join(out), re.DOTALL)


@cache
def regex(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern)
