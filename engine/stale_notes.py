"""Archive stale session notes.

A note is a level-2 heading in session-latest.md outside the Notes FROM
Director block. A dated note older than one hour is stale; a malformed or
untimestamped note is always stale, so a heading the grammar cannot read never
sits in the sweep untouchable. Dry-run lists them; --execute moves each note
block into archive/sessions/ and removes it, leaving the rest of the file
byte-exact. A missing session-latest.md is no notes: the sweep reports none
and exits 0. Each stale entry is tagged with the heading grammar the engine
classified it by (dated, untimestamped, malformed).
"""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

import agentics
import agentics_flow

NOTES_FILE = agentics_flow.NOTES_FILE
ARCHIVE_DIR = agentics_flow.ARCHIVE_DIR


def tag_counts(notes):
    counts = {tag: 0 for tag in agentics_flow.NOTE_KINDS}
    for note in notes:
        counts[note.kind] += 1
    return counts


def build_parser():
    parser = agentics.ProtocolParser(
        prog="stale_notes.py",
        description="stale_notes.py [--execute]",
    )
    parser.add_argument("--execute", action="store_true", help="move the stale notes into the archive")
    return parser


def archive_target(framework, note):
    return agentics_flow.archive_target(framework, note)


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        framework = agentics.framework_root(__file__)
        agentics.ensure_harness(framework)
        notes_path = framework / NOTES_FILE
        if not notes_path.is_file():
            print("session notes: none (%s does not exist yet)" % notes_path)
            print("nothing to archive")
            return 0

        now = datetime.now()
        text, had_bom, newline = agentics.read_preserved(notes_path)
        notes = agentics_flow.parse_notes(text)
        stale = agentics_flow.stale_notes(notes, now=now)

        print("session notes: %s" % notes_path)
        counts = tag_counts(stale)
        print(
            "notes found: %d, stale: %d (older than 1 hour; malformed and untimestamped notes are always stale); "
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
            parts = ["stale [%s]:" % note.kind]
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

        archived = agentics_flow.sweep_stale_notes(framework, now=now)
        for name in archived:
            relative = "/".join((*ARCHIVE_DIR, name))
            print("moved -> %s" % relative)

        print("updated: %s (%d notes archived)" % (notes_path, len(archived)))
        return 0
    except agentics.TaskError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2
    except Exception as exc:  # unexpected
        print("ERROR: unexpected failure: %s" % exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
