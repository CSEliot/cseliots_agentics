"""Tier delegation strategy (``delegation.backend: tiers``).

Each ``delegate_task`` task may name a ``tier``; the backend routes it to the
``model``, ``provider`` and ``reasoning_effort`` of that row in ``tiers.json``
(Director-owned data, read fresh on every route so an edit takes effect on the
next dispatch). A task with no tier takes the ``delegation`` section's route,
exactly as the default strategy answers. An unknown or suspended tier, and a
missing, unreadable or malformed file, refuse that task with the detail instead
of guessing a route.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping, Optional

from agent.delegation_provider import DelegationProvider, DelegationRouteError
from hermes_constants import VALID_REASONING_EFFORTS

#: The placeholder the shipped payload carries. ``install/hermes.py`` rewrites the
#: line below to the resolved framework root's absolute ``user/tiers.json`` when it
#: copies this plugin, so the installed copy carries the path and the shipped tree
#: carries none.
TIERS_FILE_PLACEHOLDER = "__AGENTICS_TIERS_FILE__"

#: The Director's framework-root data file, as the install wrote it; the backend's
#: ``file`` setting and ``AGENTICS_TIERS_FILE`` override it at runtime.
DEFAULT_TIERS_FILE = Path("__AGENTICS_TIERS_FILE__")

#: Exactly the keys a row carries: the route fields plus the classification contract.
ROW_KEYS = frozenset({"tier", "use_when", "model", "provider", "reasoning", "state"})

#: A row is routable only in the ``live`` state.
STATES = frozenset({"live", "suspended"})

#: Row keys that must be non-empty strings.
STRING_KEYS = ("use_when", "model", "provider", "reasoning")


def tiers_file(config: Optional[Mapping[str, Any]] = None) -> Path:
    """The data file for this call: this backend's ``file`` setting when present, else
    ``AGENTICS_TIERS_FILE``, else :data:`DEFAULT_TIERS_FILE`."""
    staged = TiersDelegationProvider().settings(config or {}).get("file")
    if isinstance(staged, str) and staged.strip():
        return Path(staged.strip())
    override = os.environ.get("AGENTICS_TIERS_FILE", "").strip()
    if override:
        return Path(override)
    if TIERS_FILE_PLACEHOLDER in str(DEFAULT_TIERS_FILE):
        # Belt for a broken copy: the plugin was installed by hand instead of by
        # install/hermes.py, so the placeholder survived and no tiers file can be
        # located. Refuse loudly rather than route every tier at a literal name.
        raise DelegationRouteError(
            f"tiers backend copied without its install step: DEFAULT_TIERS_FILE is still the "
            f"{TIERS_FILE_PLACEHOLDER} placeholder, so a tier route has no file to read. Run "
            f"install/hermes.py from the framework root (its copy rewrites this line), or set "
            f"AGENTICS_TIERS_FILE."
        )
    return DEFAULT_TIERS_FILE


def _row_error(path: Path, index: int, detail: str) -> DelegationRouteError:
    return DelegationRouteError(f"tiers file {path}: row {index}: {detail}.")


def _validate_row(path: Path, index: int, row: Any) -> Mapping[str, Any]:
    """One row, checked against the file contract; raises naming the file, the row and the violation."""
    if not isinstance(row, Mapping):
        raise _row_error(path, index, f"must be a JSON object, got {type(row).__name__}")
    missing = ROW_KEYS - set(row)
    if missing:
        raise _row_error(path, index, f"missing {', '.join(repr(key) for key in sorted(missing))}")
    extra = set(row) - ROW_KEYS
    if extra:
        raise _row_error(path, index, f"has unexpected {', '.join(repr(key) for key in sorted(extra))}")
    for key in STRING_KEYS:
        value = row[key]
        if not isinstance(value, str) or not value.strip():
            raise _row_error(path, index, f"'{key}' must be a non-empty string")
    tier = row["tier"]
    if not isinstance(tier, str) or not tier.strip() or any(char.isspace() for char in tier):
        raise _row_error(path, index, "'tier' must be a non-empty string without whitespace")
    if row["reasoning"] not in VALID_REASONING_EFFORTS:
        raise _row_error(
            path, index, "'reasoning' must be one of: " + ", ".join(VALID_REASONING_EFFORTS)
        )
    if row["state"] not in STATES:
        raise _row_error(path, index, f"'state' must be 'live' or 'suspended', got {row['state']!r}")
    return row


def load_tiers(config: Optional[Mapping[str, Any]] = None) -> dict[str, Mapping[str, Any]]:
    """``{tier: row}`` from the current file, validated; every fault names the file and the row."""
    path = tiers_file(config)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise DelegationRouteError(
            f"tiers file {path} does not exist; the tiers backend routes every tier from it. "
            f"Point AGENTICS_TIERS_FILE at it or create it."
        ) from None
    except UnicodeDecodeError as exc:
        raise DelegationRouteError(f"tiers file {path} is not valid UTF-8: {exc}.") from exc
    except OSError as exc:
        raise DelegationRouteError(f"tiers file {path} cannot be read: {exc}.") from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise DelegationRouteError(f"tiers file {path} is not valid JSON: {exc}.") from exc
    if not isinstance(data, Mapping) or not isinstance(data.get("tiers"), list):
        raise DelegationRouteError(f"tiers file {path} must be a JSON object with a 'tiers' list.")
    rows: dict[str, Mapping[str, Any]] = {}
    for index, row in enumerate(data["tiers"]):
        row = _validate_row(path, index, row)
        if row["tier"] in rows:
            raise _row_error(path, index, f"duplicates tier {row['tier']!r}")
        rows[row["tier"]] = row
    return rows


class TiersDelegationProvider(DelegationProvider):
    """Route each task by its ``tier``; a task without one follows the ``delegation`` section."""

    @property
    def name(self) -> str:
        return "tiers"

    @property
    def display_name(self) -> str:
        return "Tiers"

    @property
    def summary(self) -> str:
        return "Each subagent runs the model its task's `tier` names in tiers.json, else the delegation route."

    def task_parameters(self, config: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
        return {
            "tier": {
                "type": "string",
                "description": (
                    "The tier this task runs on: a row's `tier` value in tiers.json, which decides "
                    "the model. Omit it to run the profile's delegation route."
                ),
            }
        }

    def description(self, config: Mapping[str, Any]) -> str:
        return (
            "Pick each task's `tier` from the rows in tiers.json: a row's `use_when` clause is the "
            "classification contract. A task without a `tier` runs the profile's delegation route."
        )

    def route_task(self, task: Mapping[str, Any], config: Mapping[str, Any]) -> dict[str, Any]:
        tier = task.get("tier")
        if tier is None or (isinstance(tier, str) and not tier.strip()):
            # No tier: the delegation section itself, the default strategy's answer.
            return {key: value for key, value in config.items() if key != "service_tier"}
        if not isinstance(tier, str):
            raise DelegationRouteError(f"'tier' must be a string, got {type(tier).__name__}.")
        rows = load_tiers(config)
        row = rows.get(tier)
        if row is None:
            listed = ", ".join(sorted(rows)) or "no tiers"
            raise DelegationRouteError(
                f"unknown tier {tier!r}: tiers file {tiers_file(config)} lists {listed}. "
                f"Re-dispatch on a tier the file lists."
            )
        if row["state"] != "live":
            raise DelegationRouteError(
                f"tier {tier} is suspended; re-dispatch on a live tier or ask the Director"
            )
        return {
            "model": row["model"],
            "provider": row["provider"],
            "reasoning_effort": row["reasoning"],
        }


def register(ctx) -> None:
    ctx.register_delegation_provider(TiersDelegationProvider())
