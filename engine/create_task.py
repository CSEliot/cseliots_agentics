#!/usr/bin/env python3
"""create_task.py TASK_NAME DESCRIPTION

Create tasks/TASK_NAME from .task_template/ and record the description.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import agentics


def _existing(tasks: Path, name: str):
    if not tasks.is_dir():
        return None
    low = name.lower()
    for entry in tasks.iterdir():
        if entry.is_dir() and entry.name.lower() == low:
            return entry
    return None


def run(argv=None) -> int:
    parser = agentics.ProtocolParser(
        prog="create_task.py",
        usage="%(prog)s TASK_NAME DESCRIPTION",
        description="Create a task folder from .task_template and append its description.",
    )
    parser.add_argument("task_name")
    parser.add_argument("description")
    args = parser.parse_args(argv)

    fw = agentics.framework_root(__file__)
    agentics.ensure_harness(fw)
    agentics.check_task_name(args.task_name)

    tasks = fw / "tasks"
    tasks.mkdir(parents=True, exist_ok=True)

    existing = _existing(tasks, args.task_name)
    if existing is not None:
        raise agentics.TaskError(f"task already exists: {existing.name}")

    template = fw / ".task_template"
    if not template.is_dir():
        raise agentics.TaskError(f"template directory missing: {template}")
    missing = [name for name in ("status.md", "task.md") if not (template / name).is_file()]
    if missing:
        raise agentics.TaskError("template files missing: " + ", ".join(missing))

    target = tasks / args.task_name
    target.mkdir(parents=True, exist_ok=False)
    try:
        for item in sorted(template.iterdir()):
            if item.name == "task_journal":
                if item.is_dir():
                    shutil.copytree(item, target / "task_journal", dirs_exist_ok=True)
                continue
            if item.is_file():
                (target / item.name).write_bytes(item.read_bytes())
        journal = target / "task_journal"
        if not journal.is_dir():
            journal.mkdir()
        agentics.append_section(target, "description", args.description, dated=True)
    except Exception:
        shutil.rmtree(target, ignore_errors=True)
        raise

    print(f"created {target}")
    print(f"status: {target / 'status.md'}")
    print(f"task: {target / 'task.md'}")
    print(f"journal: {target / 'task_journal'}")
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
