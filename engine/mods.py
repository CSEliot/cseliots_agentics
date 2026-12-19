"""List the mods installed under user/mods/.

A mod is a folder user/mods/<name>/ carrying a mod.json: its name (identical to
the folder name), its Description, and the roles it targets, each with a
when-to-use clause. A target role is one of orchestrator, worker, critic, closer.

Discovery is read-only. The engine reports the mods it finds and their clauses;
it never imports, executes, or writes a mod, and the tool runs only when the
Director or a role chooses to run it. Violations are data errors: every one is
reported against its file, and the exit code is 2.
"""

from __future__ import annotations

import json
import sys
from collections import namedtuple
from pathlib import Path

import agentics

MODS_DIR = ("user", "mods")
MOD_FILE = "mod.json"
MOD_KEYS = ("name", "target roles", "Description")
ENTRY_KEYS = ("name", "when to use")
# Derived from the engine's role list; the orchestrator is listed first.
TARGET_ROLES = tuple(sorted(agentics.ROLES, key=lambda role: role != "orchestrator"))

Mod = namedtuple("Mod", "name description targets")


def build_parser():
    parser = agentics.ProtocolParser(
        prog="mods.py",
        description="mods.py [--role ROLE]",
    )
    parser.add_argument(
        "--role",
        choices=TARGET_ROLES,
        metavar="ROLE",
        help="only mods targeting this role: %s" % ", ".join(TARGET_ROLES),
    )
    return parser


def mod_paths(framework):
    """Every user/mods/<name>/mod.json, sorted by folder name; none is no mods."""
    root = Path(framework).joinpath(*MODS_DIR)
    if not root.is_dir():
        return []
    folders = [entry for entry in root.iterdir() if entry.is_dir() and (entry / MOD_FILE).is_file()]
    return [folder / MOD_FILE for folder in sorted(folders, key=lambda folder: folder.name)]


def _filled(value):
    return isinstance(value, str) and bool(value.strip())


def _label(path, framework):
    return Path(path).relative_to(framework).as_posix()


def _read_entry(entry, index, label, errors):
    """One target-roles entry as (role, clause), or None when it violates the schema."""
    slot = "target roles[%d]" % index
    if not isinstance(entry, dict):
        errors.append('%s: %s must be an object with "name" and "when to use"' % (label, slot))
        return None
    ok = True
    for key in ENTRY_KEYS:
        if key not in entry:
            errors.append('%s: %s is missing "%s"' % (label, slot, key))
            ok = False
    role = entry.get("name")
    clause = entry.get("when to use")
    if "name" in entry and not _filled(role):
        errors.append('%s: %s "name" must be a non-empty string' % (label, slot))
        ok = False
    elif "name" in entry and role not in TARGET_ROLES:
        errors.append(
            '%s: %s "name" must be one of %s, not "%s"'
            % (label, slot, ", ".join(TARGET_ROLES), role)
        )
        ok = False
    if "when to use" in entry and not _filled(clause):
        errors.append('%s: %s "when to use" must be a non-empty string' % (label, slot))
        ok = False
    if not ok:
        return None
    return (role, clause)


def read_mod(path, framework):
    """(mod, errors) for one mod.json; the mod is None when any violation stands."""
    label = _label(path, framework)
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except OSError as exc:
        return None, ["%s: unreadable: %s" % (label, exc)]
    except ValueError as exc:
        return None, ["%s: invalid JSON: %s" % (label, exc)]
    if not isinstance(data, dict):
        return None, ["%s: the document must be a JSON object" % label]

    errors = []
    folder = Path(path).parent.name
    for key in data:
        if key not in MOD_KEYS:
            errors.append('%s: unknown key "%s" (accepted: %s)' % (label, key, ", ".join(MOD_KEYS)))
    for key in MOD_KEYS:
        if key not in data:
            errors.append('%s: missing key "%s"' % (label, key))

    name = data.get("name")
    if "name" in data:
        if not isinstance(name, str):
            errors.append('%s: "name" must be a string' % label)
        elif not name.strip():
            errors.append('%s: "name" must not be empty' % label)
        elif name != folder:
            errors.append('%s: "name" is "%s" but the folder is "%s"' % (label, name, folder))

    description = data.get("Description")
    if "Description" in data:
        if not isinstance(description, str):
            errors.append('%s: "Description" must be a string' % label)
        elif not description.strip():
            errors.append('%s: "Description" must not be empty' % label)

    targets = []
    entries = data.get("target roles")
    if "target roles" in data:
        if not isinstance(entries, list):
            errors.append('%s: "target roles" must be a list of role entries' % label)
        elif not entries:
            errors.append('%s: "target roles" must not be empty' % label)
        else:
            for index, entry in enumerate(entries):
                parsed = _read_entry(entry, index, label, errors)
                if parsed is not None:
                    targets.append(parsed)

    if errors:
        return None, errors
    return Mod(name, description, targets), []


def print_mod(mod, framework):
    folder = Path(framework).joinpath(*MODS_DIR, mod.name)
    print("mod: %s (%s)" % (mod.name, folder.relative_to(framework).as_posix()))
    print("  Description: %s" % mod.description)
    for role, clause in mod.targets:
        print("  %s: %s" % (role, clause))


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        framework = agentics.framework_root(__file__)
        agentics.ensure_harness(framework)

        paths = mod_paths(framework)
        mods = []
        failures = []
        for path in paths:
            mod, errors = read_mod(path, framework)
            if mod is not None:
                mods.append(mod)
            failures.extend(errors)

        if args.role is not None:
            mods = [mod for mod in mods if any(role == args.role for role, _clause in mod.targets)]

        if not paths:
            print("no mods installed")
        elif not mods and not failures:
            print("no mods target role %s" % args.role)
        for index, mod in enumerate(mods):
            if index:
                print("")
            print_mod(mod, framework)
        sys.stdout.flush()
        for failure in failures:
            print("ERROR: %s" % failure, file=sys.stderr)
        return 2 if failures else 0
    except agentics.TaskError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2
    except Exception as exc:  # unexpected
        print("ERROR: unexpected failure: %s" % exc, file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
