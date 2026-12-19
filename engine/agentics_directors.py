"""Director account storage for the task protocol engine.

``user/directors.json`` is the director registry: an object with a ``default``
director name and a non-empty ``directors`` list. An absent path means the
implicit registry ``{"default": "PRIMARY", "directors": ["PRIMARY"]}``; every
read succeeds, and the first mutation creates it. An existing path that is not
a regular file, malformed JSON, duplicate object keys, or a contradictory file
is a loud refusal, never a silent fallback.

Names are trimmed, non-empty, carry no control, format, line-separator, or
paragraph-separator characters (Unicode categories Cc, Cf, Zl, Zp), do not
start with '-', and are at most 64 characters. They are stored as typed;
uniqueness and lookup are case-insensitive, and lookups return the stored
spelling.

Director-owned commands resolve the director name in this order: an explicit
``--director`` value, else the ``AGENTICS_DIRECTOR`` environment variable when
set to a nonempty value (it must name a known director), else the registry
default.

Every refusal raises ``agentics.TaskError``; command-line front ends print
``ERROR: <msg>`` and exit 2.
"""

from __future__ import annotations

import json
import os
import tempfile
import unicodedata
from pathlib import Path
from typing import NoReturn

import agentics

DIRECTORS_FILE = "user/directors.json"
DEFAULT_DIRECTOR = "PRIMARY"
MAX_NAME_LENGTH = 64
DIRECTOR_ENV = "AGENTICS_DIRECTOR"
DIRECTOR_ROLE = "director"
BAD_NAME_CATEGORIES = ("Cc", "Cf", "Zl", "Zp")


def directors_path(fw_root) -> Path:
    return Path(fw_root) / DIRECTORS_FILE


def validate_name(name) -> str:
    """The trimmed director name, or a TaskError naming the violated rule."""
    if not isinstance(name, str):
        raise agentics.TaskError("director name must be text")
    value = name.strip()
    if not value:
        raise agentics.TaskError("director name must not be empty")
    if value.startswith("-"):
        raise agentics.TaskError("director name must not start with '-'")
    if any(unicodedata.category(char) in BAD_NAME_CATEGORIES for char in value):
        raise agentics.TaskError(
            "director name must not contain control or separator characters"
        )
    if len(value) > MAX_NAME_LENGTH:
        raise agentics.TaskError(
            "director name must not exceed %d characters" % MAX_NAME_LENGTH
        )
    return value


def normalize_role(role) -> str:
    """Normalized role text for Director-owned command checks (strip + lower)."""
    if not isinstance(role, str):
        return ""
    return role.strip().lower()


def is_director_role(role) -> bool:
    return normalize_role(role) == DIRECTOR_ROLE


def find_director(names, given) -> str:
    """Canonical stored spelling of ``given`` among ``names``, or TaskError."""
    value = validate_name(given)
    wanted = value.casefold()
    for name in names:
        if name.casefold() == wanted:
            return name
    raise agentics.TaskError(
        "unknown director: %s; known directors: %s" % (value, ", ".join(names))
    )


def _fail(detail) -> NoReturn:
    raise agentics.TaskError("cannot read directors.json: %s" % detail)


def _refuse(detail) -> NoReturn:
    raise agentics.TaskError(detail)


def _validate_state(default, names, fail=_fail):
    """Return canonical (default, names) or refuse a contradictory registry."""
    if not isinstance(default, str):
        fail("default must be a string")
    if not isinstance(names, list):
        fail("directors must be a list")
    if not names:
        fail("directors must not be empty")

    cleaned = []
    seen = {}
    for entry in names:
        try:
            name = validate_name(entry)
        except agentics.TaskError as exc:
            fail(str(exc))
        key = name.casefold()
        if key in seen:
            fail("duplicate director name: %s" % name)
        seen[key] = name
        cleaned.append(name)

    try:
        default_name = validate_name(default)
    except agentics.TaskError as exc:
        fail(str(exc))
    canonical_default = seen.get(default_name.casefold())
    if canonical_default is None:
        fail("default director is not a member of directors: %s" % default_name)
    return canonical_default, cleaned


def _no_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            _fail("duplicate key: %s" % key)
        result[key] = value
    return result


def load(fw_root):
    """Return (default, names) from ``user/directors.json``.

    An absent path is the implicit PRIMARY registry; an existing path that is
    not a regular file, malformed JSON, duplicate object keys, or a
    contradictory registry raises TaskError.
    """
    path = directors_path(fw_root)
    if not path.exists():
        return DEFAULT_DIRECTOR, [DEFAULT_DIRECTOR]
    if not path.is_file():
        _fail("not a regular file")
    try:
        text, _had_bom, _newline = agentics.read_preserved(path)
    except agentics.TaskError as exc:
        _fail(str(exc))
    except OSError as exc:
        _fail(exc.strerror or "unreadable file")
    try:
        data = json.loads(text, object_pairs_hook=_no_duplicate_keys)
    except json.JSONDecodeError as exc:
        _fail("invalid JSON: %s" % exc)
    if not isinstance(data, dict):
        _fail("top level must be an object")
    expected_keys = {"default", "directors"}
    extra = sorted(set(data) - expected_keys)
    if extra:
        _fail("unknown key(s): %s" % ", ".join(extra))
    missing = sorted(expected_keys - set(data))
    if missing:
        _fail("missing key(s): %s" % ", ".join(missing))
    return _validate_state(data["default"], data["directors"])


def resolve(fw_root, given):
    """Canonical stored spelling for the resolved director name.

    Resolution order: an explicit ``given`` value (trimmed; it must name a
    known director), else the ``AGENTICS_DIRECTOR`` environment variable when
    set to a nonempty value (also required to name a known director), else the
    registry default.
    """
    default, names = load(fw_root)
    if given is None:
        candidate = os.environ.get(DIRECTOR_ENV)
    elif not isinstance(given, str):
        raise agentics.TaskError("director name must be text")
    elif given.strip():
        candidate = given
    else:
        candidate = os.environ.get(DIRECTOR_ENV)
    if candidate is None:
        return default
    if not isinstance(candidate, str):
        raise agentics.TaskError("director name must be text")
    if not candidate.strip():
        return default
    return find_director(names, candidate)


def save(fw_root, default, names) -> None:
    """Validate and atomically write the registry as indent-2 JSON."""
    canonical_default, cleaned = _validate_state(default, names, fail=_refuse)
    payload = {
        "default": canonical_default,
        "directors": cleaned,
    }
    rendered = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"

    path = directors_path(fw_root)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        had_bom = False
        newline = "\n"
        if path.is_file():
            _existing, had_bom, newline = agentics.read_preserved(path)
        body = rendered
        if newline != "\n":
            body = body.replace("\n", newline)
        data = body.encode("utf-8")
        if had_bom:
            data = agentics.BOM_UTF8 + data

        temp_name = None
        try:
            handle = tempfile.NamedTemporaryFile(
                dir=str(path.parent),
                prefix=".%s-" % path.name,
                suffix=".tmp",
                delete=False,
            )
            temp_name = handle.name
            with handle:
                handle.write(data)
            os.replace(temp_name, path)
            temp_name = None
        finally:
            if temp_name is not None:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
    except agentics.TaskError:
        raise
    except OSError as exc:
        raise agentics.TaskError(
            "cannot write directors.json: %s" % (exc.strerror or str(exc))
        ) from exc
