"""Record a critic's verdict on a task.

Critic act: appends one dated verdict entry to ### Work Review with the
reviewed manifest, then sets REVIEWED?, and DONE? for a clean verdict.
"""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

import agentics
import agentics_flow


def build_parser():
    parser = agentics.ProtocolParser(
        prog="record_review.py",
        description="record_review.py TASK_NAME VERDICT [--findings TEXT] [--findings-file PATH] [--paths PATH ...]",
    )
    parser.add_argument("task_name", help="task folder name under tasks/")
    parser.add_argument(
        "verdict",
        help="no-further-changes or changes-required",
    )
    parser.add_argument("--findings", default=None, help="findings text, written indented")
    parser.add_argument("--findings-file", default=None, help="read the findings text from this file")
    parser.add_argument(
        "--paths",
        nargs="+",
        default=[],
        metavar="PATH",
        help="reviewed paths; each becomes a Tree: line, missing paths record gone",
    )
    return parser


def read_findings(args):
    if args.findings is not None and args.findings_file is not None:
        raise agentics.TaskError("use either --findings or --findings-file, not both")
    if args.findings_file is not None:
        path = Path(args.findings_file)
        if not path.is_file():
            raise agentics.TaskError("findings file not found: %s" % args.findings_file)
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise agentics.TaskError("cannot read findings file: %s" % exc)
        try:
            return data.decode("utf-8-sig").rstrip("\r\n")
        except UnicodeDecodeError as exc:
            raise agentics.TaskError(
                "findings file is not valid UTF-8: %s" % args.findings_file
            ) from exc
    return (args.findings or "").rstrip("\r\n")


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

        fields = agentics.read_header(task_path)
        if fields.get("DONE?") == "FAILED!":
            raise agentics.TaskError("DONE? FAILED! is terminal")

        verdict = agentics_flow.canonical_work_verdict(args.verdict)
        if verdict is None:
            raise agentics.TaskError(
                "unknown review verdict: %s (expected no-further-changes or changes-required)" % args.verdict
            )

        for raw in args.paths:
            agentics_flow.check_review_path(raw, task_path, project, framework)

        if verdict == agentics_flow.WORK_VERDICT_NO_CHANGES and not args.paths:
            raise agentics.TaskError(
                "a no-further-changes verdict needs at least one reviewed path: "
                "a verdict on nothing is not a verdict"
            )

        findings = read_findings(args)
        stamp = datetime.now().strftime(agentics_flow.STAMP_FORMAT)
        lines = ["%s - Verdict: %s" % (stamp, verdict)]
        lines.extend(agentics_flow.build_tree_lines(args.paths, task_path, project))
        if findings:
            lines.extend(agentics.indent_text(findings))
        entry = "\n".join(lines)

        agentics.append_section(task_path, "work-review", entry, dated=False)
        fields = agentics.write_header_field(task_path, "REVIEWED?", "YES!")
        if verdict == agentics_flow.WORK_VERDICT_NO_CHANGES:
            fields = agentics.write_header_field(task_path, "DONE?", "YES!")
        elif fields.get("DONE?") == "YES!":
            # A changes-required verdict contradicts DONE? YES!: clear the flag
            # so the header never claims a finished task the critic reopened.
            fields = agentics.write_header_field(task_path, "DONE?", "NO!")

        if not agentics_flow.header_landed(task_path, verdict):
            print("ERROR: header write did not land", file=sys.stderr)
            return 1

        print('recorded review for "%s":' % args.task_name)
        print(entry)
        print("REVIEWED? %s" % fields["REVIEWED?"])
        print("DONE? %s" % fields["DONE?"])
        for raw in args.paths:
            resolved = agentics_flow.resolve_recorded_path(raw, task_path, project)
            if not resolved.is_file():
                print("advisory: path not found, recording gone: %s" % raw)
        if not args.paths:
            print("advisory: no --paths given; the reviewed manifest is empty")
        return 0
    except agentics.TaskError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2
    except Exception as exc:  # unexpected
        print("ERROR: unexpected failure: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
