#!/usr/bin/env python3
"""archive_task.py TASK_NAME --role director [--director NAME]

Sign a finished task off in ## Director Sign-off and move its folder to
archive/tasks/.
"""

from __future__ import annotations

import re
import shutil
import sys

import agentics
import agentics_directors

DIRECTOR = "director"
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")


def _sign_off_heading_levels(text):
    """Heading levels of every heading titled 'Director Sign-off' (any level)."""
    levels = []
    for line in agentics.normalize_text(text).split("\n"):
        match = HEADING_RE.match(line)
        if not match:
            continue
        title = re.sub(r"\s+", " ", match.group(2).rstrip(":").strip()).lower()
        if title == "director sign-off":
            levels.append(len(match.group(1)))
    return levels


def run(argv=None) -> int:
    parser = agentics.ProtocolParser(
        prog="archive_task.py",
        usage="%(prog)s TASK_NAME --role director [--director NAME]",
        description="Sign off and archive a task whose DONE? flag is YES! or FAILED!.",
    )
    parser.add_argument("task_name")
    parser.add_argument("--role", required=True)
    parser.add_argument("--director", default=None, help="director name; default director when omitted")
    args = parser.parse_args(argv)

    if agentics_directors.normalize_role(args.role) != DIRECTOR:
        raise agentics.TaskError("archive requires --role director")

    fw = agentics.framework_root(__file__)
    agentics.ensure_harness(fw)
    director = agentics_directors.resolve(fw, args.director)

    task = agentics.find_task_dir(fw, args.task_name)
    fields = agentics.read_header(task)
    done = fields["DONE?"]
    if done not in ("YES!", "FAILED!"):
        raise agentics.TaskError(
            f"DONE? must be YES! or FAILED! to archive (current {done})"
        )

    task_md = agentics.task_md_path(task)
    text, _bom, _newline = agentics.read_preserved(task_md)
    levels = _sign_off_heading_levels(text)
    if len(levels) > 1:
        raise agentics.TaskError(
            "task.md has %d Director Sign-off headings; refusing to stamp an "
            "ambiguous sign-off section" % len(levels)
        )
    if levels and levels[0] != 2:
        raise agentics.TaskError(
            "task.md has a level-%d Director Sign-off heading; it must be an "
            "H2 heading" % levels[0]
        )
    if (agentics.section_body(task, "sign-off") or "").strip():
        raise agentics.TaskError("task.md already carries a Director Sign-off entry")

    destination = fw / "archive" / "tasks" / task.name
    if destination.exists():
        raise agentics.TaskError(f"archive destination already exists: {destination}")

    original_bytes = task_md.read_bytes()
    stamp = agentics.now_stamp()
    agentics.append_section(task, "sign-off", f"{stamp} - Sign-off: {director}", dated=False)

    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(task), str(destination))
    except Exception as exc:
        try:
            task_md.write_bytes(original_bytes)
        except OSError as restore_exc:
            raise agentics.TaskError(
                "archive failed: %s; sign-off stamp rollback failed: %s"
                % (exc, restore_exc)
            ) from exc
        raise agentics.TaskError(
            "archive failed: %s; sign-off stamp rolled back" % exc
        ) from exc

    print(f"archived {task.name} -> {destination}")
    print(f"signed off: {director} ({stamp})")
    return 0


def main() -> int:
    try:
        return run()
    except agentics.TaskError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:  # unexpected
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
