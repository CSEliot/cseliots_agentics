#!/usr/bin/env python3
"""directors.py list | add NAME | remove NAME | rename OLD NEW | default NAME

Manage the director names in user/directors.json. Mutations are Director-owned.
"""

from __future__ import annotations

import sys

import agentics
import agentics_directors

DIRECTOR = "director"


def build_parser():
    parser = agentics.ProtocolParser(
        prog="directors.py",
        usage=(
            "%(prog)s list\n"
            "       %(prog)s add NAME --role director\n"
            "       %(prog)s remove NAME --role director\n"
            "       %(prog)s rename OLD NEW --role director\n"
            "       %(prog)s default NAME --role director"
        ),
        description="List or manage the director names in user/directors.json.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", prog="directors.py list", help="list the directors in stored order")

    add = sub.add_parser("add", prog="directors.py add", help="add a director name")
    add.add_argument("name", metavar="NAME")
    add.add_argument("--role", required=True, help="must be director")

    remove = sub.add_parser("remove", prog="directors.py remove", help="remove a director name")
    remove.add_argument("name", metavar="NAME")
    remove.add_argument("--role", required=True, help="must be director")

    rename = sub.add_parser("rename", prog="directors.py rename", help="rename a director")
    rename.add_argument("old", metavar="OLD")
    rename.add_argument("new", metavar="NEW")
    rename.add_argument("--role", required=True, help="must be director")

    default = sub.add_parser("default", prog="directors.py default", help="make a director the default")
    default.add_argument("name", metavar="NAME")
    default.add_argument("--role", required=True, help="must be director")
    return parser


def _require_director(args):
    if agentics_directors.normalize_role(args.role) != DIRECTOR:
        raise agentics.TaskError("directors.py is Director-owned")


def _find(names, given):
    return agentics_directors.find_director(names, given)


def run(argv=None, fw_root=None) -> int:
    args = build_parser().parse_args(argv)
    fw = agentics.framework_root(__file__) if fw_root is None else fw_root
    agentics.ensure_harness(fw)

    if args.command == "list":
        default, names = agentics_directors.load(fw)
        rendered = []
        for name in names:
            if name.casefold() == default.casefold():
                rendered.append("%s (default)" % name)
            else:
                rendered.append(name)
        print("directors: %s" % ", ".join(rendered))
        return 0

    _require_director(args)
    default, names = agentics_directors.load(fw)

    if args.command == "add":
        name = agentics_directors.validate_name(args.name)
        existing = None
        for current in names:
            if current.casefold() == name.casefold():
                existing = current
                break
        if existing is not None:
            raise agentics.TaskError("director already exists: %s" % existing)
        names.append(name)
        agentics_directors.save(fw, default, names)
        print("director added: %s" % name)
        return 0

    if args.command == "remove":
        name = _find(names, args.name)
        if name.casefold() == default.casefold():
            raise agentics.TaskError(
                "the default director cannot be removed; rename it or make "
                "another name the default first"
            )
        names = [current for current in names if current.casefold() != name.casefold()]
        agentics_directors.save(fw, default, names)
        print("director removed: %s" % name)
        return 0

    if args.command == "rename":
        old = _find(names, args.old)
        new = agentics_directors.validate_name(args.new)
        if new == old:
            raise agentics.TaskError("no change: director is already %s" % old)
        for current in names:
            if current.casefold() != old.casefold() and current.casefold() == new.casefold():
                raise agentics.TaskError("director already exists: %s" % current)
        names = [new if current.casefold() == old.casefold() else current for current in names]
        if default.casefold() == old.casefold():
            default = new
        agentics_directors.save(fw, default, names)
        print("director renamed: %s -> %s" % (old, new))
        return 0

    if args.command == "default":
        name = _find(names, args.name)
        if name.casefold() == default.casefold():
            raise agentics.TaskError("no change: default director is already %s" % default)
        agentics_directors.save(fw, name, names)
        print("default director: %s" % name)
        return 0

    raise agentics.TaskError("unknown command: %s" % args.command)


def main(argv=None, fw_root=None) -> int:
    try:
        return run(argv, fw_root)
    except agentics.TaskError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2
    except Exception as exc:  # unexpected
        print("ERROR: unexpected failure: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
