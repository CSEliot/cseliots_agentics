"""Stage a task's reviewed files for commit.

Dry-run by default: prints the exact git add command and the path list.
--execute runs that same add inside the project root.
"""

from __future__ import annotations

import sys

import agentics
import agentics_flow


def build_parser():
    parser = agentics.ProtocolParser(
        prog="stage_task.py",
        description="stage_task.py TASK_NAME [--execute]",
    )
    parser.add_argument("task_name", help="task folder name under tasks/")
    parser.add_argument("--execute", action="store_true", help="run the git add")
    return parser


def command_line(paths):
    return "git add -- %s" % " ".join(agentics_flow.quote_arg(path) for path in paths)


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

        paths, advisories = agentics_flow.collect_stage_paths(task_path, project)
        for advisory in advisories:
            print("advisory: %s" % advisory)

        if not agentics_flow.git_repo(project):
            raise agentics.TaskError("no git repo at %s" % project)

        if not paths:
            raise agentics.TaskError("nothing to stage for %s" % args.task_name)

        print('staging for "%s" (%d paths)' % (args.task_name, len(paths)))
        for path in paths:
            print("  %s" % path)
        print(command_line(paths))

        if not args.execute:
            print("dry-run: git index untouched (use --execute)")
            return 0

        result = agentics_flow.run_git(["add", "--", *paths], project)
        if result is None:
            raise agentics.TaskError("git unavailable")
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            raise agentics.TaskError("git add failed: %s" % detail)
        print("executed: %s" % command_line(paths))
        missing = agentics_flow.unstaged_paths(paths, project)
        if missing:
            for path in missing:
                print("ERROR: not staged: %s" % path, file=sys.stderr)
            return 2
        return 0
    except agentics.TaskError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2
    except Exception as exc:  # unexpected
        print("ERROR: unexpected failure: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
