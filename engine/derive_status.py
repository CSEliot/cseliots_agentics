"""Re-derive the header of a task from task.md evidence.

Dry-run by default: prints one line per field and writes nothing. --apply
rewrites the header. A well-formed header that contradicts hard evidence is a
semantic defect: report it and refuse, exit 3.
"""

from __future__ import annotations

import sys

import agentics
import agentics_flow


def build_parser():
    parser = agentics.ProtocolParser(
        prog="derive_status.py",
        description="derive_status.py TASK_NAME [--apply]",
    )
    parser.add_argument("task_name", help="task folder name under tasks/")
    parser.add_argument("--apply", action="store_true", help="write the derived header")
    return parser


def current_header(task_path):
    """(fields, well_formed); a malformed header still yields what parses."""
    try:
        return agentics.read_header(task_path), True
    except (agentics.TaskError, FileNotFoundError, OSError):
        pass
    try:
        text, _bom, _newline = agentics.read_preserved(agentics.status_path(task_path))
    except (agentics.TaskError, FileNotFoundError, OSError):
        return {}, False
    return agentics.parse_header_lenient(text), False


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

        current, structure_ok = current_header(task_path)

        derivation = agentics_flow.derive(task_path, args.task_name, project, current)
        derivation.header_ok = structure_ok

        print('derive for "%s"%s' % (args.task_name, "" if structure_ok else " (header malformed or missing)"))

        for field in agentics.FIELDS:
            current_value = current.get(field, "-")
            if field in derivation.values:
                derived = derivation.values[field]
                marker = "" if derived == current_value else "  (change)"
                print(
                    "%-10s %-10s -> %-10s %s%s"
                    % (field, current_value, derived, derivation.reasons.get(field, ""), marker)
                )
            else:
                print("%-10s %-10s     %s" % (field, current_value, "not derivable; kept"))

        for advisory in derivation.advisories:
            print("advisory: %s" % advisory)

        if derivation.defect:
            print("SEMANTIC DEFECT: %s" % derivation.defect, file=sys.stderr)
            print("stop and alert the Orchestrator", file=sys.stderr)
            print("refused: header not written")
            return 3

        if not args.apply:
            print("dry-run: header not written (use --apply)")
            return 0

        merged = {
            "STARTED?": current.get("STARTED?", "NO!"),
            "CLARIFIED?": current.get("CLARIFIED?", "NO!"),
            "HISTORY?": current.get("HISTORY?", "NO!"),
            "REVIEWED?": current.get("REVIEWED?", "NO!"),
            "DONE?": current.get("DONE?", "NO!"),
            "WORKER:": current.get("WORKER:", ""),
            "OTHER:": current.get("OTHER:", ""),
        }
        merged.update(derivation.values)
        agentics_flow.rewrite_header(task_path, merged)
        print("applied: header updated")
        return 0
    except agentics.TaskError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2
    except Exception as exc:  # unexpected
        print("ERROR: unexpected failure: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
