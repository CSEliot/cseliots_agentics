#!/usr/bin/env python3
"""archive_task.py TASK_NAME --role director

Move a finished task folder to archive/tasks/.
"""

from __future__ import annotations

import shutil
import sys

import agentics


def run(argv=None) -> int:
    parser = agentics.ProtocolParser(
        prog="archive_task.py",
        usage="%(prog)s TASK_NAME --role director",
        description="Archive a task whose DONE? flag is YES! or FAILED!.",
    )
    parser.add_argument("task_name")
    parser.add_argument("--role", required=True)
    args = parser.parse_args(argv)

    role = args.role.strip().lower()
    if role != "director":
        raise agentics.TaskError("archive requires --role director")

    fw = agentics.framework_root(__file__)
    agentics.ensure_harness(fw)
    task = agentics.find_task_dir(fw, args.task_name)
    fields = agentics.read_header(task)
    done = fields["DONE?"]
    if done not in ("YES!", "FAILED!"):
        raise agentics.TaskError(
            f"DONE? must be YES! or FAILED! to archive (current {done})"
        )

    destination = fw / "archive" / "tasks" / task.name
    if destination.exists():
        raise agentics.TaskError(f"archive destination already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(task), str(destination))

    print(f"archived {task.name} -> {destination}")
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
