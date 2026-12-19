#!/usr/bin/env python3
"""set_channel.py NAME live|suspended --role director [--note TEXT] [--director NAME]

Flip one notify channel's state in user/channels.json. Director-owned; the
successful change records changed_by as "<NAME> YYYY-MM-DD HH:MM".
"""

from __future__ import annotations

import sys
from pathlib import Path

import agentics
import agentics_directors
import agentics_notify

DIRECTOR = "director"
STATES = ("live", "suspended")


def build_parser():
    parser = agentics.ProtocolParser(
        prog="set_channel.py",
        usage="%(prog)s NAME live|suspended --role director [--note TEXT] [--director NAME]",
        description="Change a notify channel's live/suspended state (Director only).",
    )
    parser.add_argument("name", metavar="NAME")
    parser.add_argument("state", choices=list(STATES))
    parser.add_argument("--role", required=True, help="must be director")
    parser.add_argument("--note", default=None, help="replace the channel's note")
    parser.add_argument("--director", default=None, help="director name; default director when omitted")
    return parser


def run(argv=None, fw_root=None) -> int:
    args = build_parser().parse_args(argv)
    if agentics_directors.normalize_role(args.role) != DIRECTOR:
        raise agentics.TaskError("set_channel is Director-owned")

    fw = Path(fw_root) if fw_root is not None else agentics.framework_root(__file__)
    agentics.ensure_harness(fw)
    director = agentics_directors.resolve(fw, args.director)
    expected = agentics_notify.read_channels_text(fw)
    config = agentics_notify.load_config(fw)

    target = None
    for channel in config["channels"]:
        if channel["name"] == args.name:
            target = channel
            break
    if target is None:
        raise agentics.TaskError("unknown channel %s" % args.name)

    old = target["state"]
    if args.state == old and (args.note is None or args.note == target.get("note")):
        raise agentics.TaskError("no change: channel %s is already %s" % (args.name, old))

    target["state"] = args.state
    if args.note is not None:
        target["note"] = args.note
    target["changed_by"] = "%s %s" % (director, agentics.now_stamp())
    agentics_notify.write_config(fw, config, changed=args.name, expected_text=expected)

    print("channel %s: %s -> %s" % (args.name, old, args.state))
    print("director: %s" % director)
    return 0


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
