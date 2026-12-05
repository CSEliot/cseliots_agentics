#!/usr/bin/env python3
"""notify.py TASK MESSAGE --kind clarify|report|ping [--all] [--dry-run]

Relay a message through the live notify channel(s) and record the attempt in
the task's notify journal.
"""

from __future__ import annotations

import sys
from pathlib import Path

import agentics
import agentics_notify

KINDS = ("clarify", "report", "ping")


def build_parser():
    parser = agentics.ProtocolParser(
        prog="notify.py",
        usage="%(prog)s TASK MESSAGE --kind clarify|report|ping [--all] [--dry-run]",
        description="Relay a message through the live notify channel(s).",
    )
    parser.add_argument("task_name", metavar="TASK")
    parser.add_argument("message", metavar="MESSAGE")
    parser.add_argument(
        "--kind",
        required=True,
        choices=list(KINDS),
        help="clarify (missed question), report (sign-off/status), ping (voluntary)",
    )
    parser.add_argument(
        "--all",
        dest="all_channels",
        action="store_true",
        help="send through every live channel instead of the top one",
    )
    parser.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        help="record what would be sent and do not send",
    )
    return parser


def _send(channel, message, title, dry_run):
    if channel["driver"] == "argv":
        return agentics_notify.send_argv(channel, message, dry_run)
    return agentics_notify.send_http_post(channel, message, title, dry_run)


def _already_relayed(task, kind, sha):
    if kind != "clarify":
        return False
    for record in agentics_notify.read_sent_records(task):
        if (
            record["kind"] == "clarify"
            and record["result"] == "sent"
            and record["sha1"] == sha
        ):
            return True
    return False


def run(argv=None, fw_root=None) -> int:
    args = build_parser().parse_args(argv)
    fw = Path(fw_root) if fw_root is not None else agentics.framework_root(__file__)
    agentics.ensure_harness(fw)
    task = agentics.find_task_dir(fw, args.task_name)

    live = agentics_notify.live_channels(agentics_notify.load_channels(fw))
    if not live:
        raise agentics.TaskError("no live channel; record it and keep moving")

    sha = agentics_notify.message_sha1(args.kind, args.message)
    if _already_relayed(task, args.kind, sha):
        raise agentics.TaskError("this clarify was already relayed once")

    targets = live if args.all_channels else live[:1]
    sent = 0
    dry = 0
    for channel in targets:
        token, _preview = _send(channel, args.message, task.name, args.dry_run)
        print("notify: channel %s result %s" % (channel["name"], token))
        if token == "sent":
            sent += 1
        elif token == "dry-run":
            dry += 1
        agentics_notify.append_sent_record(
            task,
            "Sent: %s kind=%s channel=%s result=%s sha1=%s"
            % (agentics.now_stamp(), args.kind, channel["name"], token, sha),
        )

    if sent or (args.dry_run and dry):
        return 0
    return 2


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
