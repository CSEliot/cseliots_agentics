"""Record a closer's verdict on a task.

cannot-be-done marks the task DONE? FAILED!, which is terminal: no further
closure round is accepted. failure-not-confirmed writes no flag and hands the
task back to the worker.
"""

from __future__ import annotations

import sys
from datetime import datetime

import agentics
import agentics_flow


def build_parser():
    parser = agentics.ProtocolParser(
        prog="record_closure.py",
        description="record_closure.py TASK_NAME VERDICT --reasoning TEXT",
    )
    parser.add_argument("task_name", help="task folder name under tasks/")
    parser.add_argument("verdict", help="cannot-be-done or failure-not-confirmed")
    parser.add_argument("--reasoning", required=True, help="closer reasoning, written verbatim")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        framework = agentics.framework_root(__file__)
        agentics.ensure_harness(framework)
        task_path = agentics.task_dir(framework, args.task_name)
        if not task_path.is_dir():
            raise agentics.TaskError("task folder not found: %s" % args.task_name)

        fields = agentics.read_header(task_path)
        if fields.get("DONE?") == "FAILED!":
            raise agentics.TaskError("DONE? FAILED! is terminal")

        verdict = agentics_flow.canonical_closure_verdict(args.verdict)
        if verdict is None:
            raise agentics.TaskError(
                "unknown closure verdict: %s (expected cannot-be-done or failure-not-confirmed)" % args.verdict
            )

        reasoning = (args.reasoning or "").rstrip("\r\n")
        if not reasoning.strip():
            raise agentics.TaskError("--reasoning must not be empty")

        stamp = datetime.now().strftime(agentics_flow.STAMP_FORMAT)
        entry = "\n".join(["%s - Verdict: %s" % (stamp, verdict), reasoning])
        agentics.append_section(task_path, "closure-review", entry, dated=False)

        print('recorded closure for "%s":' % args.task_name)
        print(entry)

        if verdict == agentics_flow.CLOSURE_VERDICT_CANNOT:
            fields = agentics.write_header_field(task_path, "DONE?", "FAILED!")
            print("DONE? %s" % fields["DONE?"])
            print("terminal: DONE? FAILED! (no further closure rounds)")
        else:
            print("DONE? %s (unchanged)" % fields["DONE?"])
            print(
                "re-engage the worker; if your re-run changed reviewed files, run "
                "update_status.py TASK REVIEWED? NO! --role closer"
            )
            print(
                "next: python engine/update_status.py %s REVIEWED NO! --role closer"
                % (agentics_flow.quote_arg(args.task_name),)
            )
        return 0
    except agentics.TaskError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2
    except Exception as exc:  # unexpected
        print("ERROR: unexpected failure: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
