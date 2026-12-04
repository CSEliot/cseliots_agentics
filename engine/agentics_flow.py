"""Flow layer of the task-state protocol.

This module owns everything above the core primitives: reading the latest
verdict entry out of a review section, describing and verifying the reviewed
file manifest, deriving the header from on-disk evidence, assembling the gate
board, computing the staging set, and parsing the session notes file.

Header values are machine-owned. Every write of task state goes through the
core primitives; nothing here hand-edits a status line except a structural
repair of a malformed or missing header, which the core cannot parse.
"""

from __future__ import annotations

import os
import re
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import agentics

STAMP_FORMAT = "%Y-%m-%d %H:%M"

WORK_VERDICT_NO_CHANGES = "no further changes"
WORK_VERDICT_CHANGES = "changes required"
CLOSURE_VERDICT_CANNOT = "cannot be done"
CLOSURE_VERDICT_NOT_CONFIRMED = "failure not confirmed"

WORK_VERDICTS = (WORK_VERDICT_NO_CHANGES, WORK_VERDICT_CHANGES)
CLOSURE_VERDICTS = (CLOSURE_VERDICT_CANNOT, CLOSURE_VERDICT_NOT_CONFIRMED)

GATE_ORDER = ("HISTORY?", "CLARIFIED?", "STARTED?", "REVIEWED?", "DONE?")

TASK_FOLDER_FILES = ("status.md", "task.md")

FORBIDDEN_SEGMENTS = (".humans-only", ".obsidian")

STAMP_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}) - Verdict:\s*(.*)$")
TREE_RE = re.compile(r"^Tree:\s*(.+)$")
SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
DATED_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}\s*[-:]\s*")
ANSWER_RE = re.compile(r"^(?:an\s*\(|answered\b|answer\b)", re.I)

NOTE_RE = re.compile(r"^##(?!#)\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2})\b(.*)$")
H2_RE = re.compile(r"^##(?!#)\s*(.*)$")

STALE_AFTER = timedelta(hours=1)


# ---------------------------------------------------------------------------
# verdict vocabulary
# ---------------------------------------------------------------------------


def normalize_verdict(text):
    """Lowercase, dash/underscore-free, single-spaced form of a verdict."""
    value = (text or "").strip().lower()
    value = value.replace("-", " ").replace("_", " ")
    return re.sub(r"\s+", " ", value).strip()


def canonical_work_verdict(text):
    value = normalize_verdict(text)
    if value in WORK_VERDICTS:
        return value
    return None


def canonical_closure_verdict(text):
    value = normalize_verdict(text)
    if value in CLOSURE_VERDICTS:
        return value
    return None


# ---------------------------------------------------------------------------
# entries
# ---------------------------------------------------------------------------


class Entry:
    """One dated verdict entry inside a review section."""

    __slots__ = ("stamp", "when", "verdict_text", "verdict", "trees", "lines", "body_lines")

    def __init__(self, stamp, when, verdict_text, verdict, trees, lines, body_lines):
        self.stamp = stamp
        self.when = when
        self.verdict_text = verdict_text
        self.verdict = verdict
        self.trees = trees
        self.lines = lines
        self.body_lines = body_lines

    def render(self):
        return "\n".join(self.lines)

    @property
    def tree_paths(self):
        return [given for given, _recorded in self.trees]


def parse_tree_line(value):
    """Split a Tree payload into (path, recorded) where recorded is a hash or 'gone'."""
    body = value.strip()
    if body.lower().endswith(" gone") or body.lower() == "gone":
        return body[: -len("gone")].strip(), "gone"
    head, _, tail = body.rpartition(" ")
    if head and SHA_RE.match(tail):
        return head.strip(), tail
    return body, None


def parse_entries(text):
    """All dated verdict entries in a section body, in file order."""
    if not text:
        return []
    raw_lines = text.splitlines()
    starts = []
    for index, line in enumerate(raw_lines):
        match = STAMP_RE.match(line)
        if match:
            starts.append((index, match))
    entries = []
    for position, (index, match) in enumerate(starts):
        end = starts[position + 1][0] if position + 1 < len(starts) else len(raw_lines)
        block = list(raw_lines[index:end])
        while block and not block[-1].strip():
            block.pop()
        stamp = match.group(1)
        verdict_text = match.group(2).strip()
        try:
            when = datetime.strptime(stamp, STAMP_FORMAT)
        except ValueError:
            when = None
        trees = []
        body_lines = []
        for line in block[1:]:
            tree_match = TREE_RE.match(line)
            if tree_match:
                trees.append(parse_tree_line(tree_match.group(1)))
            else:
                body_lines.append(line)
        entries.append(
            Entry(
                stamp,
                when,
                verdict_text,
                normalize_verdict(verdict_text),
                trees,
                tuple(block),
                tuple(body_lines),
            )
        )
    return entries


def latest_entry(text):
    entries = parse_entries(text)
    return entries[-1] if entries else None


def latest_work_entry(task_dir):
    return latest_entry(agentics.section_body(task_dir, "work-review"))


def latest_closure_entry(task_dir):
    return latest_entry(agentics.section_body(task_dir, "closure-review"))


def header_landed(task_dir, work_verdict):
    """True when the written header carries the flags the verdict demands."""
    try:
        fields = agentics.read_header(task_dir)
    except (agentics.TaskError, FileNotFoundError, OSError):
        return False
    if fields.get("REVIEWED?") != "YES!":
        return False
    if work_verdict == WORK_VERDICT_NO_CHANGES and fields.get("DONE?") != "YES!":
        return False
    return True


# ---------------------------------------------------------------------------
# manifest
# ---------------------------------------------------------------------------


def resolve_recorded_path(raw, task_dir, project_root):
    """Resolve a recorded manifest path without depending on the cwd."""
    from pathlib import Path

    path = Path(raw)
    if path.is_absolute():
        return path
    for base in (project_root, task_dir):
        candidate = Path(base) / raw
        if candidate.exists():
            return candidate
    return Path(project_root) / raw


def build_tree_lines(paths, task_dir, project_root):
    lines = []
    for raw in paths:
        resolved = resolve_recorded_path(raw, task_dir, project_root)
        if resolved.is_file():
            lines.append("Tree: %s %s" % (raw, agentics.git_blob_hash(resolved)))
        else:
            lines.append("Tree: %s gone" % raw)
    return lines


def verify_trees(entry, task_dir, project_root):
    """[(given, recorded, actual|None, ok)] for every Tree: line of an entry."""
    results = []
    for given, recorded in entry.trees:
        resolved = resolve_recorded_path(given, task_dir, project_root)
        if recorded == "gone":
            results.append((given, recorded, None, not resolved.exists()))
            continue
        if recorded is None or not resolved.is_file():
            results.append((given, recorded, None, False))
            continue
        actual = agentics.git_blob_hash(resolved)
        if len(recorded) >= 40:
            ok = actual == recorded
        else:
            ok = actual.startswith(recorded)
        results.append((given, recorded, actual, ok))
    return results


def trees_match(entry, task_dir, project_root):
    return all(result[3] for result in verify_trees(entry, task_dir, project_root))


def first_mismatch(entry, task_dir, project_root):
    for given, recorded, actual, ok in verify_trees(entry, task_dir, project_root):
        if ok:
            continue
        if recorded == "gone":
            return "%s: recorded gone but the file exists" % given
        if actual is None:
            return "%s: recorded %s but the file is missing" % (given, recorded)
        return "%s: recorded %s, on disk %s" % (given, recorded, actual)
    return None


def git_stage_path(resolved, project_root):
    """The path to hand git for a resolved manifest path: project-relative
    inside the project, the native absolute path outside it."""
    path = Path(resolved).resolve()
    try:
        return path.relative_to(Path(project_root).resolve()).as_posix()
    except ValueError:
        return str(path)


def _path_within(path, base):
    try:
        Path(path).resolve().relative_to(Path(base).resolve())
    except (ValueError, OSError):
        return False
    return True


def check_review_path(raw, task_dir, project_root, framework_root):
    """Refuse a --paths entry that is not reviewable code."""
    if has_forbidden_segment(raw):
        raise agentics.TaskError("forbidden path: %s" % raw)
    resolved = resolve_recorded_path(raw, task_dir, project_root)
    if resolved.is_dir():
        raise agentics.TaskError("not a regular file: %s" % raw)
    for folder in ("tasks", "archive"):
        if _path_within(resolved, Path(framework_root) / folder):
            raise agentics.TaskError(
                "task board paths are protocol state, not reviewed code: %s" % raw
            )


# ---------------------------------------------------------------------------
# git, degrading
# ---------------------------------------------------------------------------


def git_repo(root):
    try:
        return bool(agentics.is_git_repo(root))
    except Exception:
        return False


def run_git(args, cwd):
    try:
        return subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def commit_mention(task_name, project_root):
    if not git_repo(project_root):
        return "unavailable (no git repo)"
    result = run_git(["log", "--oneline", "-1", "--grep=%s" % task_name, "-i"], project_root)
    if result is None or result.returncode != 0:
        return "unavailable (git failed)"
    return "found" if result.stdout.strip() else "not found"


def status_clean(paths, project_root):
    if not paths:
        return "n/a (no paths recorded)"
    if not git_repo(project_root):
        return "unavailable (no git repo)"
    result = run_git(["status", "--short", "--", *paths], project_root)
    if result is None or result.returncode != 0:
        return "unavailable (git failed)"
    return "yes" if not result.stdout.strip() else "no"


def _stage_key(path, project_root):
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = Path(project_root) / candidate
    try:
        resolved = str(candidate.resolve())
    except OSError:
        resolved = str(candidate)
    return os.path.normcase(os.path.normpath(resolved))


def _porcelain_entries(paths, project_root):
    """{path key: two-character status} for the given paths.

    Uses -z output: entries are NUL-terminated and never quoted, so paths
    containing spaces match their keys. A rename or copy entry is followed
    by its NUL-separated original path, which must be skipped.
    """
    result = run_git(["status", "--porcelain", "-z", "--", *paths], project_root)
    if result is None or result.returncode != 0:
        raise agentics.TaskError("cannot read the staged set: git status failed")
    entries = {}
    chunks = result.stdout.split("\0")
    index = 0
    while index < len(chunks):
        chunk = chunks[index]
        index += 1
        if not chunk or len(chunk) < 4:
            continue
        entries[_stage_key(chunk[3:], project_root)] = chunk[:2]
        if chunk[0] in ("R", "C"):
            index += 1
    return entries


def unstaged_paths(paths, project_root):
    """Paths the index does not carry as staged.

    A path is staged when git reports no difference for it at all (tracked and
    unchanged since HEAD, so the add was a no-op) or an index change with a
    clean worktree column ("A  X"). An untracked entry ("?? X") or a worktree
    modification (" M X") means the add did not land.
    """
    entries = _porcelain_entries(paths, project_root)
    missing = []
    for path in paths:
        status = entries.get(_stage_key(path, project_root))
        if status is None:
            continue
        if status.startswith("??") or status[1:2] != " ":
            missing.append(path)
    return missing


# ---------------------------------------------------------------------------
# derivation
# ---------------------------------------------------------------------------


class Derivation:
    __slots__ = ("values", "reasons", "advisories", "defect", "header_ok", "current", "work", "closure")

    def __init__(self):
        self.values = {}
        self.reasons = {}
        self.advisories = []
        self.defect = None
        self.header_ok = True
        self.current = {}
        self.work = None
        self.closure = None


def _qa_has_answer(text):
    if not text:
        return False
    for line in text.splitlines():
        value = DATED_PREFIX_RE.sub("", line.strip())
        if ANSWER_RE.match(value):
            return True
    return False


def derive(task_dir, task_name, project_root, current=None):
    """Re-derive the header from task.md evidence plus the git advisories."""
    result = Derivation()
    if current is None:
        try:
            result.current = agentics.read_header(task_dir)
        except (agentics.TaskError, FileNotFoundError, OSError):
            result.current = {}
            result.header_ok = False
    else:
        result.current = dict(current)
    current = result.current or {}

    history = agentics.section_body(task_dir, "history")
    qa = agentics.section_body(task_dir, "qa")
    work = latest_entry(agentics.section_body(task_dir, "work-review"))
    closure = latest_entry(agentics.section_body(task_dir, "closure-review"))
    result.work = work
    result.closure = closure

    if history and history.strip():
        result.values["HISTORY?"] = "YES!"
        result.reasons["HISTORY?"] = "## Relevant History has content"
    else:
        result.values["HISTORY?"] = "NO!"
        result.reasons["HISTORY?"] = "## Relevant History is empty"

    if _qa_has_answer(qa):
        result.values["CLARIFIED?"] = "YES!"
        result.reasons["CLARIFIED?"] = "Clarification Q&A contains an answer line"
    else:
        result.values["CLARIFIED?"] = "NO!"
        result.reasons["CLARIFIED?"] = "no `An (` line in Clarification Q&A"

    work_ok = bool(work) and work.verdict in WORK_VERDICTS
    manifest_ok = bool(work) and trees_match(work, task_dir, project_root)
    if not work:
        result.values["REVIEWED?"] = "NO!"
        result.reasons["REVIEWED?"] = "no Verdict: entry in ### Work Review"
    elif not work_ok:
        result.values["REVIEWED?"] = "NO!"
        result.reasons["REVIEWED?"] = "latest verdict `%s` is not a review verdict" % work.verdict_text
    elif not manifest_ok:
        result.values["REVIEWED?"] = "NO!"
        result.reasons["REVIEWED?"] = "Tree manifest differs from disk: %s" % first_mismatch(
            work, task_dir, project_root
        )
    else:
        result.values["REVIEWED?"] = "YES!"
        result.reasons["REVIEWED?"] = "latest verdict `%s`, every Tree: line matches disk" % work.verdict

    current_done = current.get("DONE?")
    if current_done == "FAILED!":
        result.values["DONE?"] = "FAILED!"
        result.reasons["DONE?"] = "DONE? FAILED! is terminal"
    elif closure and closure.verdict == CLOSURE_VERDICT_CANNOT:
        result.values["DONE?"] = "FAILED!"
        result.reasons["DONE?"] = "latest Closure Review verdict is cannot be done"
    elif work and work.verdict == WORK_VERDICT_NO_CHANGES and manifest_ok:
        result.values["DONE?"] = "YES!"
        result.reasons["DONE?"] = "latest Work Review verdict is no further changes and its Tree: lines match disk"
    else:
        result.values["DONE?"] = "NO!"
        if work and work.verdict == WORK_VERDICT_CHANGES:
            result.reasons["DONE?"] = "latest Work Review verdict is changes required"
        elif work and work.verdict == WORK_VERDICT_NO_CHANGES and not manifest_ok:
            result.reasons["DONE?"] = "latest Work Review Tree manifest differs from disk"
        else:
            result.reasons["DONE?"] = "no qualifying Work Review verdict"

    if work and work.verdict == WORK_VERDICT_NO_CHANGES:
        result.advisories.append("commit mentioning task: %s" % commit_mention(task_name, project_root))
        result.advisories.append(
            "git status clean for Tree paths: %s" % status_clean(work.tree_paths, project_root)
        )

    if result.header_ok:
        review_yes = current.get("REVIEWED?") == "YES!"
        done_yes = current.get("DONE?") == "YES!"
        if review_yes and work and not manifest_ok:
            result.defect = "REVIEWED? YES! but the latest Tree manifest does not match disk"
        elif done_yes and work and work.verdict == WORK_VERDICT_CHANGES:
            result.defect = "DONE? YES! but the latest Work Review verdict is changes required"
        elif done_yes and closure and closure.verdict == CLOSURE_VERDICT_CANNOT:
            result.defect = "DONE? YES! but the latest Closure Review verdict is cannot be done"

    return result


def rewrite_header(task_dir, fields):
    """Structural rewrite of the header line; used only to apply a derivation."""
    from pathlib import Path

    complete = {
        "STARTED?": "NO!",
        "CLARIFIED?": "NO!",
        "HISTORY?": "NO!",
        "REVIEWED?": "NO!",
        "DONE?": "NO!",
        "WORKER:": "",
        "OTHER:": "",
    }
    for field in agentics.FIELDS:
        if field in fields:
            complete[field] = fields[field]
    new_line = agentics.format_header(complete)
    status_path = Path(task_dir) / "status.md"
    if not status_path.exists():
        agentics.write_preserved(status_path, new_line + "\n", False, "\n")
        return complete
    try:
        return agentics.write_header(task_dir, complete)
    except agentics.TaskError:
        pass
    text, had_bom, newline = agentics.read_preserved(status_path)
    lines = text.splitlines(keepends=True)
    written = False
    for index, line in enumerate(lines):
        if line.startswith("## Status:"):
            ending = line[len(line.rstrip("\r\n")):]
            lines[index] = new_line + ending
            written = True
            break
    if not written:
        lines.insert(0, new_line + newline)
    agentics.write_preserved(status_path, "".join(lines), had_bom, newline)
    return complete


# ---------------------------------------------------------------------------
# gates
# ---------------------------------------------------------------------------


def quote_arg(value):
    if not value or re.search(r"\s", value) or '"' in value:
        return '"%s"' % value.replace('"', '\\"')
    return value


def engine_dir():
    return Path(agentics.__file__).resolve().parent


def _command(script, *parts):
    script_path = (engine_dir() / script).as_posix()
    return "python %s %s" % (
        quote_arg(script_path),
        " ".join(quote_arg(str(part)) for part in parts),
    )


def next_command(field, task_name):
    if field == "HISTORY?":
        return _command("update_status.py", task_name, "HISTORY", "YES!", "--role", "worker")
    if field == "CLARIFIED?":
        return _command("update_status.py", task_name, "CLARIFIED", "YES!", "--role", "worker")
    if field == "STARTED?":
        return _command("update_status.py", task_name, "STARTED", "YES!", "--role", "worker")
    if field == "REVIEWED?":
        return _command("record_review.py", task_name, "no-further-changes", "--paths", "PATH")
    if field == "DONE?":
        return _command("record_review.py", task_name, "no-further-changes", "--paths", "PATH")
    return None


def gate_rows(task_dir, task_name, project_root):
    """[(field, value, met, evidence, derivation)] in worker gate order."""
    header = agentics.read_header(task_dir)
    derivation = derive(task_dir, task_name, project_root, header)
    rows = []
    for field in GATE_ORDER:
        value = header.get(field, "?")
        met = value == "YES!"
        evidence = derivation.reasons.get(field, "")
        if field == "STARTED?":
            evidence = "set by the worker on PERMISSION"
        rows.append((field, value, met, evidence, derivation))
    return rows


def gate_report(task_dir, task_name, project_root):
    """Lines of the gate board plus (next_field, next_command, terminal)."""
    rows = gate_rows(task_dir, task_name, project_root)
    lines = ['gates for "%s"' % task_name]
    width = max(len(row[0]) for row in rows)
    terminal = False
    next_field = None
    reviewed = None
    work = None
    for field, value, met, evidence, derivation in rows:
        status = "met  " if met else "unmet"
        lines.append("%-*s %-6s %-5s - %s" % (width, field, value, status, evidence))
        if field == "DONE?" and value == "FAILED!":
            terminal = True
        if field == "REVIEWED?":
            reviewed = value
            work = derivation.work
        if not met and next_field is None:
            next_field = field
        expected = derivation.values.get(field)
        if expected is not None and expected != value:
            lines.append(
                "  advisory: header says %s but evidence says %s (%s)"
                % (value, expected, derivation.reasons.get(field, ""))
            )
    if terminal:
        lines.append("terminal: FAILED!")
        return lines, None, True
    if next_field is None:
        lines.append("ready for Director sign-off")
        return lines, None, False
    if next_field == "REVIEWED?":
        if reviewed == "IN-PROCESS!":
            # The claimed review is in flight: only its verdict completes the
            # gate, and no engine command produces that verdict.
            lines.append(
                "next: REVIEWED? IN-PROCESS! - the claimed review is in "
                "flight; its Verdict: entry completes it; no engine command "
                "until the critic returns"
            )
            return lines, next_field, False
        if (
            reviewed == "NO!"
            and derivation.work is not None
            and derivation.work.verdict == WORK_VERDICT_CHANGES
        ):
            # A changes-required verdict is answered by the worker's fix and a
            # fresh critic round, never by recording a clean verdict now.
            lines.append(
                "next: latest verdict is changes required - the worker's fix "
                "is re-reviewed with a fresh critic; on the worker's finish "
                "report claim the review with %s"
                % _command(
                    "update_status.py", task_name, "REVIEWED", "IN-PROCESS!", "--role", "master"
                )
            )
            return lines, next_field, False
    lines.append("next: %s" % next_command(next_field, task_name))
    return lines, next_field, False


# ---------------------------------------------------------------------------
# staging
# ---------------------------------------------------------------------------


def has_forbidden_segment(path_value):
    parts = re.split(r"[\\/]+", str(path_value))
    return any(part.casefold() in FORBIDDEN_SEGMENTS for part in parts)


def relative_to_project(path, project_root):
    try:
        return Path(path).resolve().relative_to(Path(project_root).resolve()).as_posix()
    except ValueError:
        return Path(path).resolve().as_posix()


def collect_stage_paths(task_dir, project_root):
    """(git add arguments, advisories) for the latest reviewed manifest plus task files."""
    task_dir = Path(task_dir)
    args = []
    advisories = []
    work = latest_work_entry(task_dir)
    if work is None:
        advisories.append("no reviewed paths recorded; staging task folder files only")
    else:
        for given, recorded in work.trees:
            if has_forbidden_segment(given):
                raise agentics.TaskError("forbidden path: %s" % given)
            resolved = resolve_recorded_path(given, task_dir, project_root)
            if recorded == "gone" or not resolved.exists():
                advisories.append("skipped (gone): %s" % given)
                continue
            staged = git_stage_path(resolved, project_root)
            if staged not in args:
                args.append(staged)
    for name in TASK_FOLDER_FILES:
        candidate = task_dir / name
        if candidate.exists():
            relative = relative_to_project(candidate, project_root)
            if relative not in args:
                args.append(relative)
    journal = task_dir / "task_journal"
    if journal.is_dir():
        for entry in sorted(journal.glob("*.md")):
            relative = relative_to_project(entry, project_root)
            if relative not in args:
                args.append(relative)
    return args, advisories


# ---------------------------------------------------------------------------
# session notes
# ---------------------------------------------------------------------------


class Note:
    __slots__ = ("start", "body_end", "remove_end", "stamp", "when", "heading", "title", "excluded", "untimestamped", "lines", "body")

    def __init__(self):
        self.start = 0
        self.body_end = 0
        self.remove_end = 0
        self.stamp = ""
        self.when = None
        self.heading = ""
        self.title = ""
        self.excluded = False
        self.untimestamped = False
        self.lines = ()
        self.body = ()

    @property
    def first_body_line(self):
        for line in self.body:
            if line.strip():
                return line.strip()
        return ""

    @property
    def text(self):
        return "".join(self.lines)

    def render(self):
        return "".join(self.lines)


STRUCTURAL_NOTE_HEADINGS = ("session", "notes from director", "notes from task master")


def parse_notes(text):
    """Level-2 note headings; every heading that is not structural is a note.

    A heading without a local timestamp is an untimestamped note: old by
    definition. Headings under the Notes FROM Director block stay exempt. A
    note's span always ends at the next level-2 heading of any kind, so a
    structural heading terminates the note before it and is never archived
    with it; the last note in the file ends at EOF.
    """
    lines = text.splitlines(keepends=True)
    found = []
    headings = []
    director = False
    for index, line in enumerate(lines):
        stripped = line.rstrip("\r\n")
        h2 = H2_RE.match(stripped)
        if not h2:
            continue
        headings.append(index)
        title = h2.group(1).strip()
        lowered = re.sub(r"\s+", " ", title).strip().rstrip(":").casefold()
        if lowered.startswith("notes from director"):
            director = True
            continue
        if lowered == "session" or lowered.startswith("notes from task master"):
            director = False
            continue
        note_match = NOTE_RE.match(stripped)
        if note_match:
            found.append((index, note_match, director))
            continue
        found.append((index, None, director))
    notes = []
    for index, match, excluded in found:
        end = next((heading for heading in headings if heading > index), len(lines))
        body_end = end
        while body_end > index + 1 and not lines[body_end - 1].strip():
            body_end -= 1
        remove_end = body_end
        if remove_end < len(lines) and remove_end < end and not lines[remove_end].strip():
            remove_end += 1
        note = Note()
        note.start = index
        note.body_end = body_end
        note.remove_end = remove_end
        note.untimestamped = match is None
        if match is None:
            note.stamp = ""
            note.when = None
            note.title = H2_RE.match(lines[index].rstrip("\r\n")).group(1).strip()
        else:
            note.stamp = match.group(1)
            try:
                note.when = datetime.strptime(note.stamp, STAMP_FORMAT)
            except ValueError:
                note.when = None
            note.title = match.group(2).strip().lstrip("-:").strip()
        note.heading = lines[index]
        note.excluded = excluded
        note.lines = tuple(lines[index:body_end])
        note.body = tuple(lines[index + 1:body_end])
        notes.append(note)
    return notes


def stale_notes(notes, now=None):
    now = now or datetime.now()
    stale = []
    for note in notes:
        if note.excluded:
            continue
        if note.untimestamped:
            stale.append(note)
            continue
        if note.when is None:
            continue
        if now - note.when > STALE_AFTER:
            stale.append(note)
    return stale


def note_slug(title):
    slug = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")
    slug = slug[:60].strip("-")
    return slug or "note"


def archive_name(note):
    slug = note_slug(note.title)
    if note.untimestamped:
        return "untimestamped-%s.md" % slug
    stamp = note.when.strftime("%Y%m%d-%H%M") if note.when else "00000000-0000"
    return "%s-%s.md" % (stamp, slug)


def remove_notes(text, notes):
    """Text without the given notes; every other byte is untouched."""
    lines = text.splitlines(keepends=True)
    ranges = sorted((note.start, note.remove_end) for note in notes)
    out = []
    index = 0
    for start, end in ranges:
        if start < index:
            continue
        out.extend(lines[index:start])
        index = max(index, end)
    out.extend(lines[index:])
    return "".join(out)
