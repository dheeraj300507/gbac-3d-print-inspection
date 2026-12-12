"""The three JSON contracts, loaded from package data.

One source of truth. The same file that validates a model's reply is the file
handed to vLLM as `response_format json_schema`, so the model and the checker
cannot drift apart.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

SCHEMA_DIR = Path(__file__).with_name("schemas")

VISION_REPORT = "vision_report"
FIX_PLAN = "fix_plan"
VALIDATION_VERDICT = "validation_verdict"


class ContractError(ValueError):
    """A payload does not match its schema."""


@lru_cache(maxsize=None)
def load_schema(name: str) -> dict[str, Any]:
    path = SCHEMA_DIR / f"{name}.schema.json"
    if not path.exists():
        raise ContractError(f"no schema named {name!r} in {SCHEMA_DIR}")
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


@lru_cache(maxsize=None)
def _validator(name: str) -> Draft202012Validator:
    schema = load_schema(name)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def validate(name: str, payload: Any) -> None:
    """Raise ContractError on the first mismatch, with the field path."""
    errors = sorted(_validator(name).iter_errors(payload), key=lambda e: list(e.path))
    if not errors:
        return
    first = errors[0]
    where = "/".join(str(part) for part in first.path) or "<root>"
    raise ContractError(f"{name}: {where}: {first.message}")


def check(name: str, payload: Any) -> str | None:
    """Same as validate, but returns the error text instead of raising."""
    try:
        validate(name, payload)
    except ContractError as exc:
        return str(exc)
    return None
