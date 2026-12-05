"""Print the read-only gate board for a task."""

from __future__ import annotations

import sys

import agentics
import agentics_flow


def build_parser():
    parser = agentics.ProtocolParser(
        prog="gates.py",
        description="gates.py TASK_NAME",
    )
    parser.add_argument("task_name", help="task folder name under tasks/")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        framework = agentics.framework_root(__file__)
        agentics.ensure_harness(framework)
        project = framework.parent
        task_path = agentics.task_dir(framework, args.task_name)
        if not task_path.is_dir():
            raise agentics.TaskError("task folder not found: %s" % args.task_name)
        lines, _next_field, _terminal = agentics_flow.gate_report(task_path, args.task_name, project)
        for line in lines:
            print(line)
        return 0
    except agentics.TaskError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2
    except Exception as exc:  # unexpected
        print("ERROR: unexpected failure: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
