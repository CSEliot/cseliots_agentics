"""Deterministic notify channels for the protocol's relay steps.

Channel state is data: ``user/channels.json`` lists each channel with a
driver, its params, a numeric priority, and a live/suspended state. This
module validates that file, orders the live channels, reads and
appends the relay records in a task's ``task_journal/notify.md``, and runs the
two drivers (an argv template and an HTTP POST).

A relay record carries the message hash, never the message text. The HTTP
driver reads its topic from the configured conf file at send time and never
echoes it.

Every refusal raises ``agentics.TaskError``; command-line front ends print
``ERROR: <msg>`` and exit 2.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

import agentics

CHANNELS_FILE = "user/channels.json"
JOURNAL_DIR = "task_journal"
RECORD_FILE = "notify.md"

DRIVERS = ("http_post", "argv")
STATES = ("live", "suspended")
ALLOWED_KEYS = frozenset({"name", "driver", "params", "priority", "state", "note", "changed_by"})

MESSAGE_TOKEN = "{message}"
HTTP_TIMEOUT = 30
ARGV_TIMEOUT = 60

# A record is only a record when the whole line matches and it starts at
# column 0: prose in the journal can never counterfeit one.
RECORD_RE = re.compile(
    r"^Sent: (?P<stamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}) "
    r"kind=(?P<kind>\S+) "
    r"channel=(?P<channel>\S+) "
    r"result=(?P<result>.+?) "
    r"sha1=(?P<sha1>[0-9a-f]{12})$"
)


class ConfError(Exception):
    """A channel conf file that cannot supply a topic (never carries the value)."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


# ------------------------------------------------------------------- config


def channels_path(fw_root) -> Path:
    return Path(fw_root) / CHANNELS_FILE


def _fail(detail):
    raise agentics.TaskError("cannot read channels.json: %s" % detail)


def _read_text(path):
    if not path.is_file():
        _fail("file not found: %s" % path)
    try:
        text, _had_bom, _newline = agentics.read_preserved(path)
    except agentics.TaskError as exc:
        _fail(str(exc))
    except OSError as exc:
        _fail(exc.strerror or "unreadable file")
    return text


def _read_json(path):
    text = _read_text(path)
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        _fail("invalid JSON: %s" % exc)


def _validate_entry(index, entry, seen):
    if not isinstance(entry, dict):
        _fail("entry %d is not an object" % index)
    extra = sorted(set(entry) - ALLOWED_KEYS)
    if extra:
        _fail("entry %d has unknown key(s): %s" % (index, ", ".join(extra)))

    name = entry.get("name")
    if not isinstance(name, str) or not name.strip():
        _fail("entry %d: name must be a nonempty string" % index)
    if re.search(r"\s", name):
        # A spaced name would make its own record lines unparseable, which
        # would silently disable the clarify once-rule.
        _fail("channel %s: name must not contain whitespace" % name)
    if name in seen:
        _fail("duplicate channel name: %s" % name)
    seen.add(name)

    driver = entry.get("driver")
    if driver not in DRIVERS:
        _fail("channel %s: driver must be one of %s" % (name, ", ".join(DRIVERS)))
    if not isinstance(entry.get("params"), dict):
        _fail("channel %s: params must be an object" % name)

    priority = entry.get("priority")
    if isinstance(priority, bool) or not isinstance(priority, int):
        _fail("channel %s: priority must be an integer" % name)

    state = entry.get("state")
    if state not in STATES:
        _fail("channel %s: state must be one of %s" % (name, ", ".join(STATES)))

    if "note" in entry and not isinstance(entry["note"], str):
        _fail("channel %s: note must be a string" % name)

    if "changed_by" in entry:
        changed_by = entry["changed_by"]
        if not isinstance(changed_by, str) or not changed_by.strip():
            _fail("channel %s: changed_by must be a nonempty string" % name)


def load_config(fw_root) -> dict:
    """The validated top-level object of ``<fw_root>/user/channels.json``."""
    path = channels_path(fw_root)
    data = _read_json(path)
    if not isinstance(data, dict) or not isinstance(data.get("channels"), list):
        _fail("top level must be an object with a channels list")
    seen = set()
    for index, entry in enumerate(data["channels"]):
        _validate_entry(index, entry, seen)
    return data


def load_channels(fw_root) -> list:
    """The validated channel entries, in config order."""
    return load_config(fw_root)["channels"]


def read_channels_text(fw_root) -> str:
    """The normalized text of ``<fw_root>/user/channels.json``.

    Taken before a load so a later write can prove nothing shifted under it.
    """
    return agentics.normalize_text(_read_text(channels_path(fw_root)))


def write_config(fw_root, config, changed=None, expected_text=None) -> None:
    """Write the config back, preserving every byte outside the changed entry.

    The file is indent-2 JSON with one trailing newline. When ``changed`` names
    one entry, only that entry's ``state``, ``note`` and ``changed_by`` values
    are rewritten in place; any other byte stays as it was. The canonical
    indent-2 dump is the fallback whenever the in-place edit does not
    round-trip exactly.

    When ``expected_text`` is given, the re-read config must still match it;
    a difference means another writer won the race and the write is refused
    rather than overwriting that change.
    """
    path = channels_path(fw_root)
    text, had_bom, newline = agentics.read_preserved(path)
    body = agentics.normalize_text(text)
    if expected_text is not None and body != expected_text:
        raise agentics.TaskError("channels.json changed during this run; re-run")
    rendered = _rewrite_entry(body, config, changed)
    if rendered is None:
        rendered = json.dumps(config, indent=2, ensure_ascii=False) + "\n"
    agentics.write_preserved(path, rendered, had_bom, newline)


def _rewrite_entry(text, config, changed):
    """Rewrite one entry's state/note in place, or return None."""
    if not changed:
        return None
    channels = config.get("channels") or []
    index = None
    for position, entry in enumerate(channels):
        if entry.get("name") == changed:
            index = position
            break
    if index is None:
        return None

    spans = _entry_spans(text)
    if spans is None or len(spans) != len(channels):
        return None

    start, stop = spans[index]
    block = text[start:stop]
    entry = channels[index]
    block = _replace_last(block, "state", json.dumps(entry["state"]))
    if "note" in entry:
        if re.search(r'"note"\s*:', block):
            block = _replace_last(block, "note", json.dumps(entry["note"]))
        else:
            block = _insert_field(block, "note", json.dumps(entry["note"]))
    if "changed_by" in entry:
        if re.search(r'"changed_by"\s*:', block):
            block = _replace_last(block, "changed_by", json.dumps(entry["changed_by"]))
        else:
            block = _insert_field(block, "changed_by", json.dumps(entry["changed_by"]))
    rendered = text[:start] + block + text[stop:]
    try:
        if json.loads(rendered) != config:
            return None
    except json.JSONDecodeError:
        return None
    return rendered


def _entry_spans(text):
    """Raw (start, stop) spans of the objects in the top-level channels list."""
    match = re.search(r'"channels"\s*:\s*\[', text)
    if not match:
        return None
    spans = []
    depth = 0
    start = None
    in_string = False
    escaped = False
    for position in range(match.end(), len(text)):
        char = text[position]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char == "{":
            if depth == 0:
                start = position
            depth += 1
        elif char == "}":
            if depth == 0:
                return None
            depth -= 1
            if depth == 0 and start is not None:
                spans.append((start, position + 1))
        elif char == "]" and depth == 0:
            return spans
    return None


def _replace_last(block, key, value_json):
    matches = list(re.finditer(r'("%s"\s*:\s*)"(?:[^"\\]|\\.)*"' % re.escape(key), block))
    if not matches:
        return block
    match = matches[-1]
    return block[: match.start()] + match.group(1) + value_json + block[match.end():]


def _insert_field(block, key, value_json):
    close = block.rfind("}")
    if close < 0:
        return block
    line_start = block.rfind("\n", 0, close) + 1
    close_indent = block[line_start:close]
    if close_indent.strip():
        close_indent = ""
    field_indent = close_indent + "  "
    body = block[:line_start].rstrip()
    separator = "\n" if body.endswith(",") else ",\n"
    return (
        body
        + separator
        + '%s"%s": %s\n' % (field_indent, key, value_json)
        + close_indent
        + block[close:]
    )


def live_channels(channels) -> list:
    """Entries in state ``live``, ordered by priority then config order."""
    indexed = [
        (entry["priority"], index, entry)
        for index, entry in enumerate(channels)
        if entry["state"] == "live"
    ]
    indexed.sort(key=lambda item: (item[0], item[1]))
    return [entry for _priority, _index, entry in indexed]


# ------------------------------------------------------------------ records


def message_sha1(kind, message) -> str:
    digest = hashlib.sha1((kind + "\n" + message).encode("utf-8")).hexdigest()
    return digest[:12]


def record_path(task_dir) -> Path:
    return Path(task_dir) / JOURNAL_DIR / RECORD_FILE


def read_sent_records(task_dir) -> list:
    """Parsed ``Sent:`` lines from the task's notify journal, in file order."""
    path = record_path(task_dir)
    if not path.is_file():
        return []
    text, _had_bom, _newline = agentics.read_preserved(path)
    records = []
    for line in text.split("\n"):
        match = RECORD_RE.match(line.rstrip("\r"))
        if not match:
            continue
        records.append(
            {
                "stamp": match.group("stamp"),
                "kind": match.group("kind"),
                "channel": match.group("channel"),
                "result": match.group("result"),
                "sha1": match.group("sha1"),
            }
        )
    return records


def append_sent_record(task_dir, text) -> None:
    """Append one record line, creating the journal with a ``# notify`` head."""
    line = agentics.normalize_text(str(text)).replace("\n", " ").strip()
    if not line:
        raise agentics.TaskError("record text must not be empty")

    path = record_path(task_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.is_file():
        agentics.write_preserved(path, "# notify\n\n%s\n" % line, False, "\n")
        return

    current, had_bom, newline = agentics.read_preserved(path)
    body = agentics.normalize_text(current)
    if not body.strip():
        body = "# notify\n\n"
    if not body.endswith("\n"):
        body += "\n"
    agentics.write_preserved(path, body + line + "\n", had_bom, newline)


# ------------------------------------------------------------------ drivers


def http_post_send(url, data, headers, timeout):
    """POST utf-8 bytes to ``url``. No Authorization header is ever added."""
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        response.read()
        return getattr(response, "status", 200)


def run_argv(argv_list, timeout):
    """Run one argv list (never a shell string) and return the completed process."""
    return subprocess.run(list(argv_list), capture_output=True, timeout=timeout)


def _read_topic(source):
    """(topic, None) or (None, reason) from a key=value conf file."""
    if not isinstance(source, str) or not source.strip():
        raise ConfError("conf-missing")
    try:
        text, _had_bom, _newline = agentics.read_preserved(Path(source))
    except (OSError, agentics.TaskError):
        raise ConfError("conf-missing")
    for raw in text.split("\n"):
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _sep, value = line.partition("=")
        if key.strip() != "topic":
            continue
        if value.strip():
            return value.strip()
        raise ConfError("no-topic")
    raise ConfError("no-topic")


def send_http_post(channel, message, title, dry_run):
    """POST a message through the http_post driver; return (result, preview)."""
    params = channel.get("params") or {}
    server = params.get("server")
    server_text = server if isinstance(server, str) else ""
    base = "http_post server=%s" % server_text

    try:
        topic = _read_topic(params.get("topic_source"))
    except ConfError as exc:
        if dry_run:
            return "dry-run", "%s topic=<unreadable: %s> (dry-run)" % (base, exc.reason)
        token = "failed: conf-missing" if exc.reason == "conf-missing" else "failed: no-topic"
        return token, "%s (%s)" % (base, exc.reason)

    if dry_run:
        return "dry-run", "%s topic=<redacted> (dry-run)" % base

    url = server_text + "/" + topic
    headers = {"Title": str(title)}
    try:
        http_post_send(url, str(message).encode("utf-8"), headers, HTTP_TIMEOUT)
    except urllib.error.HTTPError as exc:
        return "failed: http-%d" % exc.code, "%s topic=<redacted>" % base
    except Exception:
        # Any transport fault: a refused connection, a malformed status line.
        return "failed: http-err", "%s topic=<redacted>" % base
    return "sent", "%s topic=<redacted>" % base


def send_argv(channel, message, dry_run):
    """Run the argv template; return (result, preview)."""
    params = channel.get("params") or {}
    template = params.get("template")
    if (
        not isinstance(template, list)
        or not template
        or not all(isinstance(part, str) for part in template)
        or template.count(MESSAGE_TOKEN) != 1
    ):
        return "failed: bad-template", "argv (invalid template)"

    argv = [message if part == MESSAGE_TOKEN else part for part in template]
    preview = "argv " + " ".join(argv)
    if dry_run:
        return "dry-run", preview

    try:
        completed = run_argv(argv, ARGV_TIMEOUT)
    except subprocess.TimeoutExpired:
        return "failed: rc-timeout", preview
    except (OSError, ValueError, subprocess.SubprocessError):
        # Missing binary, unlaunchable template: a channel fault, not a crash.
        return "failed: rc=127", preview
    if completed.returncode == 0:
        return "sent", preview
    return "failed: rc=%d" % completed.returncode, preview
