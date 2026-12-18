#!/usr/bin/env python3
"""update_task.py TASK_NAME SECTION TEXT [--role ROLE] [--journal NAME]

Append free-form text to a task.md section, or to a named journal file.
"""

from __future__ import annotations

import re
import sys

import agentics
import agentics_flow

PERMISSIONS = {
    "description": ("orchestrator",),
    "history": ("worker",),
    "qa": ("worker", "orchestrator"),
    "reply": ("worker",),
}


def _journal_name(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9._-]+", name or ""):
        raise agentics.TaskError(f"invalid journal name: {name}")
    if ".." in name:
        raise agentics.TaskError(f"invalid journal name: {name}")
    return name


def _write_journal(task, name: str, text: str) -> str:
    journal_dir = task / "task_journal"
    journal_dir.mkdir(parents=True, exist_ok=True)
    path = journal_dir / f"{name}.md"
    body = agentics.normalize_text(text).strip("\n")
    if not body.strip():
        raise agentics.TaskError("text must not be empty")

    if path.is_file():
        current, had_bom, newline = agentics.read_preserved(path)
        raw = agentics.normalize_text(current)
        if not raw.strip():
            raw = f"# {name}\n\n{body}\n"
        else:
            if not raw.endswith("\n"):
                raw += "\n"
            raw += f"\n{body}\n"
        agentics.write_preserved(path, raw, had_bom, newline)
    else:
        agentics.write_preserved(path, f"# {name}\n\n{body}\n", False, "\n")
    return str(path)


def run(argv=None) -> int:
    parser = agentics.ProtocolParser(
        prog="update_task.py",
        usage="%(prog)s TASK_NAME SECTION TEXT [--role ROLE] [--journal NAME]",
        description="Append text to a task section or journal file.",
    )
    parser.add_argument("task_name")
    parser.add_argument("section")
    parser.add_argument("text")
    parser.add_argument("--role", default=None)
    parser.add_argument("--journal", default=None)
    args = parser.parse_args(argv)

    fw = agentics.framework_root(__file__)
    agentics.ensure_harness(fw)
    task = agentics.find_task_dir(fw, args.task_name)

    role = (args.role or "").strip().lower()
    if role and role not in agentics.ROLES:
        raise agentics.TaskError(f"unknown role: {args.role}")

    if args.journal is not None:
        name = _journal_name(args.journal)
        path = _write_journal(task, name, args.text)
        print(f"appended {path}")
        agentics_flow.auto_sweep_session_notes(fw, role)
        return 0

    if not role:
        raise agentics.TaskError("--role is required for section appends")

    key = agentics.normalize_section(args.section)
    if key in ("work-review", "closure-review"):
        raise agentics.TaskError(
            "work-review and closure-review entries are written by "
            "record_review.py / record_closure.py"
        )
    allowed = PERMISSIONS.get(key)
    if allowed is None:
        raise agentics.TaskError(f"section is not appendable: {args.section}")
    if role not in allowed:
        raise agentics.TaskError(
            f"{key} may only be written by: " + "/".join(allowed)
        )

    agentics.append_section(task, key, args.text)
    if key == "reply":
        heading = "### Work Review"
    else:
        heading = agentics.SECTION_HEADINGS[key][0]
    print(f"appended to {heading} in {task / 'task.md'}")
    agentics_flow.auto_sweep_session_notes(fw, role)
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
