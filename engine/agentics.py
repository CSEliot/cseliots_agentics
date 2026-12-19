"""Core library for the task protocol engine.

The status header is machine-owned: this module parses it, serializes it,
and guards every field transition. Task files are read and written with
their original BOM state and newline style, so unedited bytes stay
byte-identical.

Every refusal raises TaskError; command-line front ends print the message
as ``ERROR: <msg>`` and exit 2.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

FIELDS = ["STARTED?", "CLARIFIED?", "HISTORY?", "REVIEWED?", "DONE?", "WORKER:", "OTHER:"]
ROLES = ("worker", "critic", "closer", "orchestrator")

# A field value may never carry a field token: the header has one of each.
TOKEN_RE = re.compile(
    r"(?<!\S)(?:" + "|".join(re.escape(name) for name in FIELDS) + r")(?=\s|$)"
)

RESERVED_NAME_CHARS = '<>:"|?*'
RESERVED_DEVICE_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + ["COM%d" % index for index in range(1, 10)]
    + ["LPT%d" % index for index in range(1, 10)]
)

ENUMS = {
    "STARTED?": ("NO!", "YES!"),
    "CLARIFIED?": ("NO!", "YES!"),
    "HISTORY?": ("NO!", "YES!"),
    "REVIEWED?": ("NO!", "IN-PROCESS!", "YES!"),
    "DONE?": ("NO!", "YES!", "FAILED!"),
}

STATUS_PREFIX = "## Status:"
BOM_UTF8 = b"\xef\xbb\xbf"

SECTION_HEADINGS = {
    "description": ("### Description", 3),
    "work-review": ("### Work Review", 3),
    "closure-review": ("### Closure Review", 3),
    "qa": ("## Clarification Q&A", 2),
    "history": ("## Relevant History", 2),
    "sign-off": ("## Director Sign-off", 2),
}
SECTION_ORDER = ["description", "work-review", "closure-review", "qa", "history", "sign-off"]

SECTION_ALIASES = {
    "description": "description",
    "desc": "description",
    "history": "history",
    "relevant-history": "history",
    "qa": "qa",
    "q&a": "qa",
    "questions": "qa",
    "clarification": "qa",
    "clarification-q&a": "qa",
    "clarification-q-a": "qa",
    "reply": "reply",
    "response": "reply",
    "work-review": "work-review",
    "workreview": "work-review",
    "review": "work-review",
    "closure-review": "closure-review",
    "closurereview": "closure-review",
    "sign-off": "sign-off",
    "signoff": "sign-off",
    "director-sign-off": "sign-off",
}

HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
VERDICT_RE = re.compile(r"^(?:\d{4}-\d{2}-\d{2} \d{2}:\d{2} - )?Verdict:\s*")


class TaskError(Exception):
    """A protocol refusal (exit code 2 at the command line)."""


class ProtocolParser(argparse.ArgumentParser):
    """Argument parser that reports a usage mistake as a protocol refusal."""

    def error(self, message):
        print("ERROR: %s" % message, file=sys.stderr)
        self.exit(2)


# ---------------------------------------------------------------- locations


def framework_root(cli_file) -> Path:
    return Path(cli_file).resolve().parent.parent


def project_root(cli_file) -> Path:
    return framework_root(cli_file).parent


# ------------------------------------------------------------ harness guard

HARNESS_ENV = "AGENTICS_HARNESS"
NO_HARNESS_MESSAGE = (
    "no harness declared: set the AGENTICS_HARNESS environment variable or "
    'write {"name": "<harness_name>"} into user/harness.json, then create '
    "engine/harness/<harness_name>.md describing how your harness dispatches, "
    "re-engages, and replaces instances; refusing to continue until it exists"
)
MISSING_HARNESS_MESSAGE = (
    "harness file missing: engine/harness/%s.md does not exist; refusing to "
    "continue until the declared harness has its mechanics file"
)


def harness_name(fw_root):
    """The running harness's name: the environment override, else the declaration.

    The environment variable wins so a host can run the engine against a
    harness whose name differs from the checked-in declaration.
    """
    override = (os.environ.get(HARNESS_ENV) or "").strip()
    if override:
        return override
    path = Path(fw_root) / "user" / "harness.json"
    try:
        declaration = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    if not isinstance(declaration, dict):
        return None
    name = declaration.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    return None


def ensure_harness(fw_root):
    """Refuse until the declared harness has its mechanics file under engine/harness/."""
    name = harness_name(fw_root)
    if name is None:
        raise TaskError(NO_HARNESS_MESSAGE)
    if not (Path(fw_root) / "engine" / "harness" / (name + ".md")).is_file():
        raise TaskError(MISSING_HARNESS_MESSAGE % name)


def check_task_name(name) -> None:
    if not isinstance(name, str):
        raise TaskError("task name must be text")
    if not name.strip():
        raise TaskError("task name must not be empty")
    if name != name.strip():
        raise TaskError("task name must not have leading or trailing whitespace")
    if any(char in RESERVED_NAME_CHARS for char in name):
        raise TaskError("task name must not contain any of %s" % RESERVED_NAME_CHARS)
    if any(ord(char) < 32 or ord(char) == 127 for char in name):
        raise TaskError("task name must not contain control characters")
    if "/" in name or "\\" in name:
        raise TaskError("task name must not contain path separators")
    if ".." in name:
        raise TaskError("task name must not contain '..'")
    if name.startswith("."):
        raise TaskError("task name must not start with '.'")
    if name.endswith("."):
        raise TaskError("task name must not end with '.'")
    base = name.split(".", 1)[0].strip()
    if base.upper() in RESERVED_DEVICE_NAMES:
        raise TaskError("task name must not be a reserved device name: %s" % base)
    for part in re.split(r"[\\/]+", name):
        if part.lower() in (".humans-only", ".obsidian"):
            raise TaskError(f"task name must not traverse into {part}")


def task_dir(fw_root, task_name) -> Path:
    check_task_name(task_name)
    return Path(fw_root) / "tasks" / task_name


def find_task_dir(fw_root, task_name) -> Path:
    """Resolve an existing task folder, matching case-insensitively."""
    check_task_name(task_name)
    base = Path(fw_root) / "tasks"
    direct = base / task_name
    if direct.is_dir():
        return direct
    if base.is_dir():
        low = task_name.lower()
        for entry in base.iterdir():
            if entry.is_dir() and entry.name.lower() == low:
                return entry
    raise TaskError(f"task not found: {task_name}")


def status_path(task_path) -> Path:
    p = Path(task_path)
    if p.is_dir():
        status = p / "status.md"
        if not status.is_file():
            raise TaskError(f"status.md missing in task folder: {p}")
        return status
    return p


def task_md_path(task_path) -> Path:
    p = Path(task_path)
    if p.is_dir():
        md = p / "task.md"
        if not md.is_file():
            raise TaskError(f"task.md missing in task folder: {p}")
        return md
    return p


# ------------------------------------------------------- preserved file I/O


def normalize_text(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def read_preserved(path):
    """Return (text, had_bom, newline); text keeps its original newlines."""
    data = Path(path).read_bytes()
    had_bom = data.startswith(BOM_UTF8)
    if had_bom:
        data = data[len(BOM_UTF8):]
    newline = "\r\n" if b"\r\n" in data else "\n"
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise TaskError(f"file is not valid UTF-8: {path}") from exc
    return text, had_bom, newline


def write_preserved(path, text, had_bom, newline):
    """Write text using the recorded BOM state and newline style."""
    body = normalize_text(text)
    if newline != "\n":
        body = body.replace("\n", newline)
    data = body.encode("utf-8")
    if had_bom:
        data = BOM_UTF8 + data
    Path(path).write_bytes(data)


def _split_text(text: str):
    raw = normalize_text(text)
    trailing = raw.endswith("\n")
    lines = raw.split("\n")
    if trailing:
        lines.pop()
    return lines, trailing


def _write_lines(path, lines, trailing, had_bom, newline):
    text = "\n".join(lines)
    if trailing:
        text += "\n"
    write_preserved(path, text, had_bom, newline)


# ------------------------------------------------------------- header model


def normalize_field(field) -> str:
    raw = str(field).strip().upper()
    if raw in FIELDS:
        return raw
    for name in FIELDS:
        if raw == name.rstrip("?:"):
            return name
    raise TaskError(f"unknown field: {field}")


def parse_header(text) -> dict:
    first = normalize_text(text).split("\n", 1)[0].strip()
    if not first.startswith(STATUS_PREFIX):
        raise TaskError("malformed header: line 1 must start with '## Status:'")
    rem = first[len(STATUS_PREFIX):]

    positions = []
    cursor = 0
    for name in FIELDS:
        pattern = re.compile(r"(?<!\S)" + re.escape(name) + r"(?=\s|$)")
        match = pattern.search(rem, cursor)
        if not match:
            raise TaskError(f"malformed header: missing field {name}")
        positions.append((name, match.start(), match.end()))
        cursor = match.end()

    fields = {}
    for index, (name, _start, end) in enumerate(positions):
        stop = positions[index + 1][1] if index + 1 < len(positions) else len(rem)
        fields[name] = rem[end:stop].strip()

    for name in FIELDS:
        stray = TOKEN_RE.search(fields[name])
        if stray:
            raise TaskError(
                "malformed header: duplicate or misplaced %s in %s value"
                % (stray.group(0), name)
            )
        if name in ENUMS and fields[name] not in ENUMS[name]:
            raise TaskError(
                f"malformed header: invalid value for {name}: {fields[name]!r}"
            )
    return fields


def parse_header_lenient(text) -> dict:
    """Per-field header values that parse, so a broken header can be repaired.

    Tokens split the line wherever they appear; a field keeps its value when
    that value is a legal single-line value for the field. Nothing else is
    invented, so a caller can preserve whatever survives the damage.
    """
    first = normalize_text(text).split("\n", 1)[0].strip()
    if not first.startswith(STATUS_PREFIX):
        return {}
    rem = first[len(STATUS_PREFIX):]
    matches = list(TOKEN_RE.finditer(rem))
    values = {}
    for index, match in enumerate(matches):
        name = match.group(0)
        if name in values:
            continue
        stop = matches[index + 1].start() if index + 1 < len(matches) else len(rem)
        values[name] = rem[match.end():stop].strip()
    fields = {}
    for name in FIELDS:
        if name not in values:
            continue
        value = values[name]
        if name in ENUMS and value not in ENUMS[name]:
            continue
        if "\n" in value or "\r" in value:
            continue
        fields[name] = value
    return fields


def format_header(fields: dict) -> str:
    missing = [name for name in FIELDS if name not in fields]
    if missing:
        raise TaskError("cannot format header: missing field(s) " + ", ".join(missing))
    parts = [STATUS_PREFIX]
    for name in FIELDS:
        value = str(fields[name]).strip()
        if "\n" in value or "\r" in value:
            raise TaskError(f"{name} value must be a single line")
        if name in ENUMS and value not in ENUMS[name]:
            raise TaskError(f"invalid value for {name}: {value}")
        stray = TOKEN_RE.search(value)
        if stray:
            raise TaskError(
                "duplicate or misplaced %s in %s value" % (stray.group(0), name)
            )
        parts.append(name)
        if value:
            parts.append(value)
    return " ".join(parts).rstrip()


def read_header(task_path) -> dict:
    text, _bom, _newline = read_preserved(status_path(task_path))
    return parse_header(text)


def write_header(task_path, fields: dict) -> dict:
    path = status_path(task_path)
    text, had_bom, newline = read_preserved(path)
    lines, trailing = _split_text(text)
    if not lines or not lines[0].strip().startswith(STATUS_PREFIX):
        raise TaskError("malformed header: line 1 must start with '## Status:'")
    lines[0] = format_header(fields)
    _write_lines(path, lines, trailing, had_bom, newline)
    return dict(fields)


def write_header_field(task_path, field, value) -> dict:
    name = normalize_field(field)
    fields = read_header(task_path)
    fields[name] = str(value).strip()
    write_header(task_path, fields)
    return fields


# ------------------------------------------------------------------ sections


def _heading_key(text: str) -> str:
    stripped = re.sub(r"^#{1,6}\s+", "", text.strip())
    return re.sub(r"\s+", " ", stripped.rstrip(":").strip()).lower()


def normalize_section(section) -> str:
    key = str(section).strip().lower().replace("_", "-")
    key = re.sub(r"\s+", "-", key).strip("-")
    key = key.replace("&", "&")
    if key in SECTION_ALIASES:
        return SECTION_ALIASES[key]
    raise TaskError(f"unknown section: {section}")


def _find_section(lines, key):
    heading, level = SECTION_HEADINGS[key]
    target = _heading_key(heading)
    for index, line in enumerate(lines):
        match = HEADING_RE.match(line)
        if (
            match
            and len(match.group(1)) == level
            and _heading_key(match.group(2)) == target
        ):
            return index, level
    return None


def _find_heading(lines, key, level=None):
    target = _heading_key(key)
    for index, line in enumerate(lines):
        match = HEADING_RE.match(line)
        if not match:
            continue
        if level is not None and len(match.group(1)) != level:
            continue
        if _heading_key(match.group(2)) == target:
            return index, len(match.group(1))
    return None


def _section_end(lines, index, level):
    for scan in range(index + 1, len(lines)):
        match = HEADING_RE.match(lines[scan])
        if match and len(match.group(1)) <= level:
            return scan
    return len(lines)


def _ensure_section(lines, key):
    found = _find_section(lines, key)
    if found:
        return found

    heading, _level = SECTION_HEADINGS[key]
    insert_at = None
    position = SECTION_ORDER.index(key)
    for later in SECTION_ORDER[position + 1:]:
        later_found = _find_section(lines, later)
        if later_found:
            insert_at = later_found[0]
            break
    if insert_at is None and position == len(SECTION_ORDER) - 1:
        # A trailing protocol section belongs at the end of the file, after any
        # non-protocol headings an older task may still carry.
        insert_at = len(lines)
    if insert_at is None:
        for previous in reversed(SECTION_ORDER[:position]):
            prev_found = _find_section(lines, previous)
            if prev_found:
                insert_at = _section_end(lines, prev_found[0], prev_found[1])
                break
    if insert_at is None:
        task = _find_heading(lines, "Task", level=2)
        if task is None:
            raise TaskError(
                f"cannot create section {heading}: anchor heading '## Task' is missing"
            )
        insert_at = _section_end(lines, task[0], task[1])

    while insert_at > 0 and not lines[insert_at - 1].strip():
        insert_at -= 1
    rebuilt = lines[:insert_at]
    if rebuilt and rebuilt[-1].strip():
        rebuilt.append("")
    rebuilt.append(heading)
    rebuilt.append("")
    rebuilt.extend(lines[insert_at:])
    lines[:] = rebuilt
    found = _find_section(lines, key)
    if not found:
        raise TaskError(f"cannot create section {heading}")
    return found


def indent_text(text, width=2):
    """Lines of text with every non-blank line indented, so prose can never
    start a new entry or carry a Tree: line."""
    pad = " " * width
    return [pad + line if line.strip() else "" for line in normalize_text(str(text)).split("\n")]


def _entry_lines(body: str, dated: bool):
    text = normalize_text(str(body)).rstrip("\n")
    if not text.strip():
        raise TaskError("text must not be empty")
    if dated:
        text = f"{now_stamp()} - {text}"
    return text.split("\n")


def _indented_entry(body: str, dated: bool):
    lines = indent_text(str(body).rstrip("\n"), width=2)
    while lines and not lines[0].strip():
        lines.pop(0)
    if not lines:
        raise TaskError("text must not be empty")
    if dated:
        lines[0] = f"{now_stamp()} - {lines[0].lstrip()}"
    return lines


def append_section(task_path, section_key, body, dated=False) -> None:
    key = normalize_section(section_key)
    path = task_md_path(task_path)
    text, had_bom, newline = read_preserved(path)
    lines, trailing = _split_text(text)

    if key == "reply":
        _append_reply(lines, _indented_entry(body, dated=True))
        _write_lines(path, lines, trailing, had_bom, newline)
        return

    entry = _entry_lines(body, dated)
    index, level = _ensure_section(lines, key)
    end = _section_end(lines, index, level)

    span = lines[index + 1:end]
    while span and not span[-1].strip():
        span.pop()
    rest = lines[end:]
    while rest and not rest[0].strip():
        rest.pop(0)

    block = span + [""] + entry
    lines[:] = lines[:index + 1] + block
    if rest:
        lines.append("")
        lines.extend(rest)
    _write_lines(path, lines, trailing, had_bom, newline)


def _append_reply(lines, entry) -> None:
    found = _find_section(lines, "work-review")
    if not found:
        raise TaskError("cannot append reply: '### Work Review' section is missing")
    index, level = found
    end = _section_end(lines, index, level)

    verdict_at = None
    for scan in range(index + 1, end):
        if VERDICT_RE.match(lines[scan]):
            verdict_at = scan
    if verdict_at is None:
        raise TaskError("cannot append reply: no Verdict: entry in '### Work Review'")

    entry_end = end
    for scan in range(verdict_at + 1, end):
        if VERDICT_RE.match(lines[scan]):
            entry_end = scan
            break

    tail = entry_end
    while tail - 1 > verdict_at and not lines[tail - 1].strip():
        tail -= 1

    rest = lines[entry_end:]
    while rest and not rest[0].strip():
        rest.pop(0)

    rebuilt = lines[:tail] + [""] + entry
    if rest:
        rebuilt.append("")
        rebuilt.extend(rest)
    lines[:] = rebuilt


def section_body(task_path, section_key):
    key = normalize_section(section_key)
    if key == "reply":
        raise TaskError("reply is not a stored section")
    text, _bom, _newline = read_preserved(task_md_path(task_path))
    lines, _trailing = _split_text(text)
    found = _find_section(lines, key)
    if not found:
        return None
    index, level = found
    end = _section_end(lines, index, level)
    return "\n".join(lines[index + 1:end]).strip()


# --------------------------------------------------------------------- clock


def now_stamp() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


# ------------------------------------------------------------------ git bits


def git_blob_hash(path) -> str:
    raw = Path(path).read_bytes()
    digest = hashlib.sha1()
    digest.update(b"blob " + str(len(raw)).encode("ascii") + b"\x00")
    digest.update(raw)
    return digest.hexdigest()


def _run_git(args, cwd):
    try:
        return subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None


def is_git_repo(root) -> bool:
    result = _run_git(["rev-parse", "--show-toplevel"], root)
    return result is not None and result.returncode == 0


# --------------------------------------------------------- ownership matrix


def validate_update(role, field, current_fields, new_value) -> None:
    role_name = str(role).strip().lower()
    if role_name not in ROLES:
        raise TaskError(f"unknown role: {role}")
    name = normalize_field(field)
    current = str(current_fields[name]).strip()
    value = str(new_value).strip()

    if name in ENUMS and value not in ENUMS[name]:
        raise TaskError(f"invalid value for {name}: {value}")

    if name in ("STARTED?", "CLARIFIED?", "HISTORY?"):
        if role_name != "worker":
            raise TaskError(f"{name} may only be set by worker")
        if value != "YES!":
            raise TaskError(f"{name} may only be set to YES!")
        if current == "YES!":
            raise TaskError(f"{name} already YES!")
        if current != "NO!":
            raise TaskError(f"{name} may only be set from NO! (current {current})")
        return

    if name == "REVIEWED?":
        if value == "YES!":
            raise TaskError("REVIEWED? YES! is written by record_review.py; use record_review.py")
        if role_name == "critic":
            raise TaskError("critic cannot set REVIEWED? via update_status; use record_review.py")
        if value == "IN-PROCESS!":
            if role_name != "orchestrator":
                raise TaskError("REVIEWED? IN-PROCESS! may only be set by orchestrator")
            if current == "IN-PROCESS!":
                raise TaskError("REVIEWED? already IN-PROCESS!")
            if current != "NO!":
                raise TaskError(f"REVIEWED? IN-PROCESS! may only be set from NO! (current {current})")
            return
        if value == "NO!":
            if role_name not in ("worker", "closer"):
                raise TaskError("REVIEWED? NO! may only be set by worker or closer")
            if current == "NO!":
                raise TaskError("REVIEWED? already NO!")
            return
        raise TaskError(f"invalid value for REVIEWED?: {value}")

    if name == "DONE?":
        raise TaskError(
            "DONE? is written by record_review.py (YES!) or record_closure.py (FAILED!)"
        )

    if name == "WORKER:":
        if role_name != "orchestrator":
            raise TaskError("WORKER: may only be set by orchestrator")
        if " OTHER:" in value:
            raise TaskError("WORKER: value may not contain ' OTHER:'")
        if current == value:
            raise TaskError(f"WORKER: already {value}")
        return

    if name == "OTHER:":
        if role_name != "orchestrator":
            raise TaskError("OTHER: may only be set by orchestrator")
        if current == value:
            raise TaskError(f"OTHER: already {value}")
        return

    raise TaskError(f"unknown field: {field}")
