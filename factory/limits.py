"""Limits, each from a FACTORY_* environment variable or its default."""

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, fields
from typing import Any


@dataclass(frozen=True)
class Limits:
    max_workers: int = 2
    max_open_prs: int = 6
    max_attempts: int = 3
    max_review_repairs: int = 1
    max_attempt_usd: float = 10.0
    max_day_usd: float = 40.0
    max_month_usd: float = 600.0
    attempt_timeout_min: int = 90
    preview_ttl_hours: int = 24


# Zero would end every run or preview at once.
_AT_LEAST_ONE = {"attempt_timeout_min", "preview_ttl_hours"}


def env_name(field: str) -> str:
    return f"FACTORY_{field.upper()}"


def load_limits(env: Mapping[str, str] = os.environ) -> Limits:
    values: dict[str, Any] = {}
    for f in fields(Limits):
        raw = env.get(env_name(f.name), "").strip()
        if raw:  # GitHub Actions passes an unset variable as an empty string
            values[f.name] = _parse(f.name, raw, int if isinstance(f.default, int) else float)
    return Limits(**values)


def _parse(name: str, raw: str, kind: type[int] | type[float]) -> int | float:
    minimum = 1 if name in _AT_LEAST_ONE else 0
    try:
        value = kind(raw)
    except ValueError:
        value = None
    if value is None or not math.isfinite(value) or value < minimum:
        noun = "a whole number" if kind is int else "a number"
        raise ValueError(f"{env_name(name)} must be {noun} of at least {minimum}, got {raw!r}")
    return value
