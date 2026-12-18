#!/usr/bin/env python3
"""update_status.py TASK_NAME FIELD VALUE --role ROLE

Apply one guarded field transition to the task status header.
"""

from __future__ import annotations

import re
import sys

import agentics
import agentics_flow

PLACEHOLDER_RE = re.compile(r"\{[^{}]*\}")


def run(argv=None) -> int:
    parser = agentics.ProtocolParser(
        prog="update_status.py",
        usage="%(prog)s TASK_NAME FIELD VALUE --role ROLE",
        description="Update one status field under the ownership matrix.",
    )
    parser.add_argument("task_name")
    parser.add_argument("field")
    parser.add_argument("value")
    parser.add_argument("--role", required=True, choices=list(agentics.ROLES))
    parser.add_argument("--prev", default=None)
    args = parser.parse_args(argv)

    fw = agentics.framework_root(__file__)
    agentics.ensure_harness(fw)
    task = agentics.find_task_dir(fw, args.task_name)
    fields = agentics.read_header(task)

    field = agentics.normalize_field(args.field)
    agentics.validate_update(args.role, field, fields, args.value)

    new_fields = dict(fields)
    new_fields[field] = args.value.strip()

    if args.prev is not None:
        if field != "WORKER:":
            raise agentics.TaskError("--prev requires FIELD WORKER:")
        previous = (args.prev or "").strip()
        if previous and not PLACEHOLDER_RE.fullmatch(previous):
            previous_other = (new_fields["OTHER:"] or "").strip()
            replacement = f"replaced worker: {previous}"
            if previous_other in ("", "{state_here}"):
                new_fields["OTHER:"] = replacement
            else:
                new_fields["OTHER:"] = f"{previous_other}; {replacement}"

    agentics.write_header(task, new_fields)
    print(agentics.format_header(new_fields))
    agentics_flow.auto_sweep_session_notes(fw, args.role)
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
