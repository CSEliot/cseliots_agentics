"""Archive stale session notes.

A note is a level-2 heading in session-latest.md carrying a local timestamp,
except the headings inside the Notes FROM Director block. A note older than
one hour is stale. Dry-run lists them; --execute moves each note block into
archive/sessions/ and removes it, leaving the rest of the file byte-exact.
A missing session-latest.md is no notes: the sweep reports none and exits 0.
Each stale entry is tagged with its heading grammar (dated, untimestamped,
malformed); the tags are advisory and never change what moves.
"""

from __future__ import annotations

import re
import sys
from datetime import datetime
from pathlib import Path

import agentics
import agentics_flow

NOTES_FILE = "session-latest.md"
ARCHIVE_DIR = ("archive", "sessions")

STAMP_FORMAT = "%Y-%m-%d %H:%M"
NOTE_SHAPE_RE = re.compile(r"^##(?!#)\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2}) - (\S.*)$")
STAMP_SHAPE_RE = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}")
GRAMMAR_TAGS = ("dated", "untimestamped", "malformed")


def is_stamp(value):
    try:
        datetime.strptime(value, STAMP_FORMAT)
    except ValueError:
        return False
    return True


def grammar_tag(note):
    """Advisory writer-compliance tag for one stale note heading.

    dated: the heading is exactly `## YYYY-MM-DD HH:MM - <title>`;
    malformed: a parseable date and time exist, but the separator or title
    shape does not match; untimestamped: no parseable date and time at all.
    """
    heading = note.heading.rstrip("\r\n")
    match = NOTE_SHAPE_RE.match(heading)
    if match and is_stamp(match.group(1)):
        return "dated"
    if any(is_stamp(candidate) for candidate in STAMP_SHAPE_RE.findall(heading)):
        return "malformed"
    return "untimestamped"


def tag_counts(notes):
    counts = {tag: 0 for tag in GRAMMAR_TAGS}
    for note in notes:
        counts[grammar_tag(note)] += 1
    return counts


def build_parser():
    parser = agentics.ProtocolParser(
        prog="stale_notes.py",
        description="stale_notes.py [--execute]",
    )
    parser.add_argument("--execute", action="store_true", help="move the stale notes into the archive")
    return parser


def archive_target(framework, note):
    directory = framework
    for part in ARCHIVE_DIR:
        directory = directory / part
    directory.mkdir(parents=True, exist_ok=True)
    name = agentics_flow.archive_name(note)
    candidate = directory / name
    counter = 2
    while candidate.exists():
        candidate = directory / ("%s-%d.md" % (name[:-3], counter))
        counter += 1
    return candidate


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        framework = agentics.framework_root(__file__)
        notes_path = framework / NOTES_FILE
        if not notes_path.is_file():
            print("session notes: none (%s does not exist yet)" % notes_path)
            print("nothing to archive")
            return 0

        text, had_bom, newline = agentics.read_preserved(notes_path)
        notes = agentics_flow.parse_notes(text)
        stale = agentics_flow.stale_notes(notes)

        print("session notes: %s" % notes_path)
        counts = tag_counts(stale)
        print(
            "notes found: %d, stale: %d (older than 1 hour; untimestamped notes are always stale); "
            "grammar: dated %d, untimestamped %d, malformed %d"
            % (
                len(notes),
                len(stale),
                counts["dated"],
                counts["untimestamped"],
                counts["malformed"],
            )
        )
        for note in stale:
            parts = ["stale [%s]:" % grammar_tag(note)]
            if note.stamp:
                parts.append(note.stamp)
            parts.append(note.title or "(untitled)")
            print("  ".join(parts))
            first = note.first_body_line
            if first:
                print("  %s" % first)

        if not stale:
            print("nothing to archive")
            return 0

        if not args.execute:
            print("dry-run: nothing moved (use --execute)")
            return 0

        for note in stale:
            target = archive_target(framework, note)
            content = note.render()
            if not content.endswith("\n"):
                content += newline
            target.write_text(content, encoding="utf-8", newline="")
            relative = target.relative_to(framework).as_posix()
            print("moved -> %s" % relative)

        agentics.write_preserved(notes_path, agentics_flow.remove_notes(text, stale), had_bom, newline)
        print("updated: %s (%d notes archived)" % (notes_path, len(stale)))
        return 0
    except agentics.TaskError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2
    except Exception as exc:  # unexpected
        print("ERROR: unexpected failure: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
