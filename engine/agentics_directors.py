"""Director account storage for the task protocol engine.

``user/directors.json`` is the director registry: an object with a ``default``
director name and a non-empty ``directors`` list. An absent file means the
implicit registry ``{"default": "PRIMARY", "directors": ["PRIMARY"]}``; every
read succeeds, and the first mutation creates it. A malformed or contradictory
file is a loud refusal, never a silent fallback.

Names are trimmed, non-empty, free of control characters, and at most 64
characters. They are stored as typed; uniqueness and lookup are
case-insensitive, and lookups return the stored spelling.

Every refusal raises ``agentics.TaskError``; command-line front ends print
``ERROR: <msg>`` and exit 2.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import NoReturn

import agentics

DIRECTORS_FILE = "user/directors.json"
DEFAULT_DIRECTOR = "PRIMARY"
MAX_NAME_LENGTH = 64


def directors_path(fw_root) -> Path:
    return Path(fw_root) / DIRECTORS_FILE


def validate_name(name) -> str:
    """The trimmed director name, or a TaskError naming the violated rule."""
    if not isinstance(name, str):
        raise agentics.TaskError("director name must be text")
    value = name.strip()
    if not value:
        raise agentics.TaskError("director name must not be empty")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise agentics.TaskError("director name must not contain control characters")
    if len(value) > MAX_NAME_LENGTH:
        raise agentics.TaskError(
            "director name must not exceed %d characters" % MAX_NAME_LENGTH
        )
    return value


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


def load(fw_root):
    """Return (default, names) from ``user/directors.json``.

    An absent file is the implicit PRIMARY registry; a malformed or
    contradictory file raises TaskError.
    """
    path = directors_path(fw_root)
    if not path.is_file():
        return DEFAULT_DIRECTOR, [DEFAULT_DIRECTOR]
    try:
        text, _had_bom, _newline = agentics.read_preserved(path)
    except agentics.TaskError as exc:
        _fail(str(exc))
    except OSError as exc:
        _fail(exc.strerror or "unreadable file")
    try:
        data = json.loads(text)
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
    """Canonical name for ``given``; absent/empty means the default director."""
    default, names = load(fw_root)
    if given is None:
        return default
    if not isinstance(given, str):
        raise agentics.TaskError("director name must be text")
    if not given.strip():
        return default
    wanted = validate_name(given).casefold()
    for name in names:
        if name.casefold() == wanted:
            return name
    raise agentics.TaskError(
        "unknown director: %s; known directors: %s" % (validate_name(given), ", ".join(names))
    )


def save(fw_root, default, names) -> None:
    """Validate and atomically write the registry as indent-2 JSON."""
    canonical_default, cleaned = _validate_state(default, names, fail=_refuse)
    payload = {
        "default": canonical_default,
        "directors": cleaned,
    }
    rendered = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"

    path = directors_path(fw_root)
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

    handle = tempfile.NamedTemporaryFile(
        dir=str(path.parent), prefix=".%s-" % path.name, suffix=".tmp", delete=False
    )
    temp_name = handle.name
    try:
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
