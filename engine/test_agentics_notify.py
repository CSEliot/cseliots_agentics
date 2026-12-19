"""Tests for the notify-channel layer and its commands.

Every fixture tree is built in a temporary directory. No network call and no
subprocess is ever made: the drivers are replaced at module scope.
"""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ENGINE = Path(__file__).resolve().parent
FRAMEWORK = ENGINE.parent
TEMPLATE = FRAMEWORK / ".task_template"

sys.path.insert(0, str(ENGINE))

import agentics  # noqa: E402
import agentics_notify  # noqa: E402
import notify  # noqa: E402
import set_channel  # noqa: E402

OWNED_SCRIPTS = ("agentics.py", "agentics_notify.py", "agentics_directors.py", "notify.py", "set_channel.py")

BASE_CONFIG = {
    "channels": [
        {
            "name": "signal",
            "driver": "argv",
            "params": {"template": ["hermes", "send", "--to", "signal", "{message}"]},
            "priority": 1,
            "state": "live",
            "note": "unbanned 2026-12-03",
        },
        {
            "name": "ntfy",
            "driver": "http_post",
            "params": {
                "server": "https://ntfy.example",
                "topic_source": "C:/nowhere/hermes-ntfy.conf",
            },
            "priority": 2,
            "state": "live",
        },
    ]
}

# A hand-formatted channels.json (inline template array, not the indent-2
# dump): set_channel must preserve every byte outside the changed entry.
HAND_FORMATTED_CHANNELS = """{
  "channels": [
    {
      "name": "signal",
      "driver": "argv",
      "params": {
        "template": ["hermes", "send", "--to", "signal", "{message}"]
      },
      "priority": 1,
      "state": "live",
      "note": "unbanned 2026-12-03"
    },
    {
      "name": "ntfy",
      "driver": "http_post",
      "params": {
        "server": "https://ntfy.example",
        "topic_source": "C:/nowhere/hermes-ntfy.conf"
      },
      "priority": 2,
      "state": "live"
    }
  ]
}
"""


def argv_channel(name="signal", priority=1, state="live", template=None):
    return {
        "name": name,
        "driver": "argv",
        "params": {
            "template": ["ch-" + name, "{message}"]
            if template is None
            else template
        },
        "priority": priority,
        "state": state,
    }


def http_channel(topic_source, name="ntfy", priority=2, state="live"):
    return {
        "name": name,
        "driver": "http_post",
        "params": {"server": "https://ntfy.example", "topic_source": str(topic_source)},
        "priority": priority,
        "state": state,
    }


class ArgvStub:
    """Stand-in for agentics_notify.run_argv."""

    def __init__(self, returncode=0, raises=None):
        self.returncode = returncode
        self.raises = raises
        self.calls = []

    def __call__(self, argv, timeout):
        self.calls.append((list(argv), timeout))
        if self.raises is not None:
            raise self.raises
        return SimpleNamespace(returncode=self.returncode)


class HttpStub:
    """Stand-in for agentics_notify.http_post_send."""

    def __init__(self, raises=None):
        self.raises = raises
        self.calls = []

    def __call__(self, url, data, headers, timeout):
        self.calls.append({"url": url, "data": data, "headers": dict(headers), "timeout": timeout})
        if self.raises is not None:
            raise self.raises
        return 200


class NotifyCase(unittest.TestCase):
    """A throwaway framework tree carrying its own copy of the engine."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fw = Path(self._tmp.name) / "project" / "framework"
        (self.fw / "tasks").mkdir(parents=True)
        (self.fw / "user").mkdir()
        self.engine = self.fw / "engine"
        self.engine.mkdir()
        shutil.copytree(TEMPLATE, self.fw / ".task_template")
        for name in OWNED_SCRIPTS:
            shutil.copy2(ENGINE / name, self.engine / name)
        (self.fw / "user" / "harness.json").write_bytes(b'{"name": "test"}\n')
        (self.engine / "harness").mkdir()
        (self.engine / "harness" / "test.md").write_bytes(b"# test harness\n")

    # -- fixtures ---------------------------------------------------------

    def make_task(self, name="demo task"):
        task = self.fw / "tasks" / name
        shutil.copytree(self.fw / ".task_template", task)
        return task

    def write(self, path, text):
        body = str(text).replace("\r\n", "\n")
        Path(path).write_bytes(body.encode("utf-8"))

    def read(self, path):
        return Path(path).read_text(encoding="utf-8")

    def write_channels(self, channels):
        self.write(
            self.fw / "user" / "channels.json",
            json.dumps({"channels": channels}, indent=2) + "\n",
        )

    def write_conf(self, text, name="hermes-ntfy.conf"):
        path = Path(self._tmp.name) / name
        self.write(path, text)
        return path

    def journal_lines(self, task):
        path = task / "task_journal" / "notify.md"
        if not path.is_file():
            return []
        return [
            line
            for line in self.read(path).split("\n")
            if line.startswith("Sent: ")
        ]

    def records(self, task):
        return agentics_notify.read_sent_records(task)

    def run_main(self, cli, args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(args), fw_root=self.fw)
        return code, out.getvalue(), err.getvalue()

    def patch(self, module, name, value):
        original = getattr(module, name)
        setattr(module, name, value)
        self.addCleanup(setattr, module, name, original)


# ------------------------------------------------------------------ config


class ChannelConfigTests(NotifyCase):
    def test_load_channels_missing_file_raises(self):
        with self.assertRaises(agentics.TaskError) as caught:
            agentics_notify.load_channels(self.fw)
        self.assertIn("cannot read channels.json", str(caught.exception))

    def test_load_channels_schema_violations_raise(self):
        valid = argv_channel("ok")
        cases = {
            "unknown driver": dict(valid, name="x", driver="carrier-pigeon"),
            "bad priority": dict(valid, name="x", priority="1"),
            "bad state": dict(valid, name="x", state="paused"),
            "extra key": dict(valid, name="x", owner="me"),
            "duplicate name": [valid, dict(valid)],
            "entry not object": ["not an object"],
            "params not object": dict(valid, name="x", params=["template"]),
            "empty name": dict(valid, name="  "),
            "bad note": dict(valid, name="x", note=7),
        }
        for label, payload in cases.items():
            with self.subTest(label=label):
                channels = payload if isinstance(payload, list) else [payload]
                self.write_channels(channels)
                with self.assertRaises(agentics.TaskError):
                    agentics_notify.load_channels(self.fw)

    def test_channel_name_with_whitespace_refused(self):
        self.write_channels([argv_channel("my chan")])
        with self.assertRaises(agentics.TaskError) as caught:
            agentics_notify.load_channels(self.fw)
        self.assertIn(
            "cannot read channels.json: channel my chan: name must not contain whitespace",
            str(caught.exception),
        )

    def test_write_config_mismatched_expected_text_refused(self):
        self.write_channels(list(BASE_CONFIG["channels"]))
        path = self.fw / "user" / "channels.json"
        before = path.read_bytes()
        config = agentics_notify.load_config(self.fw)
        config["channels"][1]["state"] = "suspended"

        with self.assertRaises(agentics.TaskError) as caught:
            agentics_notify.write_config(
                self.fw, config, changed="ntfy", expected_text="stale text\n"
            )
        self.assertIn("channels.json changed during this run; re-run", str(caught.exception))
        self.assertEqual(path.read_bytes(), before)

        expected = agentics_notify.read_channels_text(self.fw)
        agentics_notify.write_config(self.fw, config, changed="ntfy", expected_text=expected)
        self.assertEqual(
            agentics_notify.load_config(self.fw)["channels"][1]["state"], "suspended"
        )

    def test_live_channels_suspended_skipped_and_priority_order(self):
        channels = [
            argv_channel("sleeper", priority=0, state="suspended"),
            argv_channel("last", priority=3),
            argv_channel("first-b", priority=1),
            argv_channel("first-a", priority=1),
        ]
        names = [entry["name"] for entry in agentics_notify.live_channels(channels)]
        self.assertEqual(names, ["first-b", "first-a", "last"])

    def test_message_sha1_changes_with_kind_and_is_stable(self):
        digest = agentics_notify.message_sha1("clarify", "why?")
        self.assertEqual(digest, agentics_notify.message_sha1("clarify", "why?"))
        self.assertEqual(len(digest), 12)
        self.assertNotEqual(digest, agentics_notify.message_sha1("report", "why?"))
        self.assertNotEqual(digest, agentics_notify.message_sha1("clarify", "why not?"))


# --------------------------------------------------------------- notify CLI


class NotifyCliTests(NotifyCase):
    def test_notify_missing_task_folder_refused(self):
        self.write_channels([argv_channel()])
        with self.assertRaises(agentics.TaskError):
            notify.run(["no such task", "hi", "--kind", "report"], fw_root=self.fw)
        code, _out, err = self.run_main(notify, ["no such task", "hi", "--kind", "report"])
        self.assertEqual(code, 2)
        self.assertIn("ERROR:", err)

    def test_notify_zero_live_channels_refused_and_nothing_recorded(self):
        task = self.make_task()
        self.write_channels(
            [argv_channel("signal", state="suspended"), argv_channel("backup", state="suspended")]
        )
        code, _out, err = self.run_main(notify, ["demo task", "hi", "--kind", "report"])
        self.assertEqual(code, 2)
        self.assertIn("ERROR: no live channel; record it and keep moving", err)
        self.assertFalse((task / "task_journal" / "notify.md").exists())

    def test_notify_kind_required(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as caught:
                notify.build_parser().parse_args(["demo task", "hi"])
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("--kind", err.getvalue())

    def test_notify_default_sends_top_live_channel_only(self):
        task = self.make_task()
        stub = ArgvStub(0)
        self.patch(agentics_notify, "run_argv", stub)
        self.write_channels([argv_channel("second", priority=2), argv_channel("first", priority=1)])

        code, out, _err = self.run_main(notify, ["demo task", "hello", "--kind", "report"])
        self.assertEqual(code, 0)
        self.assertEqual(len(stub.calls), 1)
        self.assertEqual(stub.calls[0][0], ["ch-first", "hello"])
        self.assertIn("notify: channel first result sent", out)
        self.assertEqual([record["channel"] for record in self.records(task)], ["first"])

    def test_root_level_channels_json_is_ignored(self):
        task = self.make_task()
        stub = ArgvStub(0)
        self.patch(agentics_notify, "run_argv", stub)
        # user/channels.json is the only channel state: a channels.json at the
        # framework root is never resolved, never a fallback.
        self.write(
            self.fw / "channels.json",
            json.dumps({"channels": [argv_channel("decoy", priority=0)]}, indent=2) + "\n",
        )
        self.write_channels([argv_channel("user-channel", priority=1)])

        code, out, err = self.run_main(notify, ["demo task", "hello", "--kind", "report"])
        self.assertEqual(code, 0, err)
        self.assertEqual(len(stub.calls), 1)
        self.assertEqual(stub.calls[0][0], ["ch-user-channel", "hello"])
        self.assertIn("notify: channel user-channel result sent", out)
        self.assertNotIn("decoy", out)
        self.assertNotIn("decoy", err)
        self.assertEqual([record["channel"] for record in self.records(task)], ["user-channel"])
        self.assertNotIn("decoy", self.read(task / "task_journal" / "notify.md"))

    def test_notify_all_sends_every_live_channel_in_priority_order(self):
        task = self.make_task()
        stub = ArgvStub(0)
        self.patch(agentics_notify, "run_argv", stub)
        self.write_channels(
            [
                argv_channel("third", priority=3),
                argv_channel("first", priority=1),
                argv_channel("second", priority=1),
                argv_channel("sleeper", priority=0, state="suspended"),
            ]
        )

        code, out, _err = self.run_main(
            notify, ["demo task", "hello", "--kind", "report", "--all"]
        )
        self.assertEqual(code, 0)
        self.assertEqual([call[0][0] for call in stub.calls], ["ch-first", "ch-second", "ch-third"])
        self.assertEqual(out.count("result sent"), 3)
        self.assertEqual(
            [record["channel"] for record in self.records(task)], ["first", "second", "third"]
        )
        self.assertEqual(len(self.journal_lines(task)), 3)

    def test_clarify_once_refuses_second_identical_relay(self):
        task = self.make_task()
        stub = ArgvStub(0)
        self.patch(agentics_notify, "run_argv", stub)
        self.write_channels([argv_channel()])

        code, _out, _err = self.run_main(notify, ["demo task", "why is it red?", "--kind", "clarify"])
        self.assertEqual(code, 0)
        self.assertEqual(len(stub.calls), 1)

        stub.calls = []
        code, _out, err = self.run_main(notify, ["demo task", "why is it red?", "--kind", "clarify"])
        self.assertEqual(code, 2)
        self.assertIn("ERROR: this clarify was already relayed once", err)
        self.assertEqual(len(stub.calls), 0)
        self.assertEqual(len(self.journal_lines(task)), 1)

    def test_clarify_once_allows_retry_after_failed_attempt(self):
        task = self.make_task()
        stub = ArgvStub(1)
        self.patch(agentics_notify, "run_argv", stub)
        self.write_channels([argv_channel()])

        code, _out, _err = self.run_main(notify, ["demo task", "why?", "--kind", "clarify"])
        self.assertEqual(code, 2)
        self.assertEqual(len(stub.calls), 1)

        stub.returncode = 0
        stub.calls = []
        code, _out, _err = self.run_main(notify, ["demo task", "why?", "--kind", "clarify"])
        self.assertEqual(code, 0)
        self.assertEqual(len(stub.calls), 1)
        results = [record["result"] for record in self.records(task)]
        self.assertEqual(results, ["failed: rc=1", "sent"])

    def test_dry_run_records_without_sending_and_leaves_once_slot(self):
        task = self.make_task()
        stub = ArgvStub(0)
        self.patch(agentics_notify, "run_argv", stub)
        self.write_channels([argv_channel()])

        code, _out, _err = self.run_main(
            notify, ["demo task", "why?", "--kind", "clarify", "--dry-run"]
        )
        self.assertEqual(code, 0)
        self.assertEqual(len(stub.calls), 0)
        self.assertEqual([record["result"] for record in self.records(task)], ["dry-run"])

        code, _out, _err = self.run_main(notify, ["demo task", "why?", "--kind", "clarify"])
        self.assertEqual(code, 0)
        self.assertEqual(len(stub.calls), 1)
        self.assertEqual(
            [record["result"] for record in self.records(task)], ["dry-run", "sent"]
        )

    def test_report_and_ping_repeat_without_once_rule(self):
        task = self.make_task()
        stub = ArgvStub(0)
        self.patch(agentics_notify, "run_argv", stub)
        self.write_channels([argv_channel()])

        codes = []
        for kind in ("report", "report", "ping", "ping"):
            code, _out, _err = self.run_main(notify, ["demo task", "status", "--kind", kind])
            codes.append(code)
        self.assertEqual(codes, [0, 0, 0, 0])
        self.assertEqual(len(stub.calls), 4)
        self.assertEqual(len(self.journal_lines(task)), 4)

    def test_record_format_parses_column_zero_lines_only(self):
        task = self.make_task()
        message = "why?"
        sha = agentics_notify.message_sha1("clarify", message)
        self.write(
            task / "task_journal" / "notify.md",
            "# notify\n"
            "\n"
            "Sent: 2026-12-03 08:00 kind=report channel=signal result=sent sha1=aaaaaaaaaaaa\n"
            "  Sent: 2026-12-03 08:01 kind=clarify channel=signal result=sent sha1=%s\n"
            "prose says Sent: 2026-12-03 08:02 kind=clarify channel=signal result=sent sha1=%s\n"
            % (sha, sha),
        )
        records = agentics_notify.read_sent_records(task)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["kind"], "report")
        self.assertEqual(records[0]["sha1"], "aaaaaaaaaaaa")
        self.assertEqual(records[0]["stamp"], "2026-12-03 08:00")

        stub = ArgvStub(0)
        self.patch(agentics_notify, "run_argv", stub)
        self.write_channels([argv_channel()])
        code, _out, _err = self.run_main(notify, ["demo task", message, "--kind", "clarify"])
        self.assertEqual(code, 0)
        self.assertEqual(len(stub.calls), 1)

    def test_notify_task_name_with_spaces_end_to_end(self):
        task = self.make_task("demo task")
        stub = ArgvStub(0)
        self.patch(agentics_notify, "run_argv", stub)
        self.write_channels(
            [{"name": "signal", "driver": "argv",
              "params": {"template": ["hermes", "send", "--to", "signal", "{message}"]},
              "priority": 1, "state": "live"}]
        )

        code, out, _err = self.run_main(
            notify, ["demo task", "ready for Director sign-off", "--kind", "report"]
        )
        self.assertEqual(code, 0)
        self.assertIn("notify: channel signal result sent", out)
        self.assertEqual(
            stub.calls[0][0],
            ["hermes", "send", "--to", "signal", "ready for Director sign-off"],
        )
        journal = task / "task_journal" / "notify.md"
        self.assertTrue(journal.is_file())
        self.assertIn("channel=signal result=sent", self.read(journal))

    def test_argv_driver_fault_recorded_as_rc_127_and_exit_2(self):
        task = self.make_task()
        stub = ArgvStub(raises=FileNotFoundError("no such binary"))
        self.patch(agentics_notify, "run_argv", stub)
        self.write_channels([argv_channel()])

        code, out, err = self.run_main(notify, ["demo task", "hello", "--kind", "report"])
        self.assertEqual(code, 2)
        self.assertNotIn("ERROR:", err)
        self.assertIn("notify: channel signal result failed: rc=127", out)
        self.assertEqual([record["result"] for record in self.records(task)], ["failed: rc=127"])
        self.assertEqual(len(self.journal_lines(task)), 1)

    def test_all_continues_past_a_faulting_channel(self):
        task = self.make_task()
        calls = []

        def stub(argv, timeout):
            calls.append((list(argv), timeout))
            if argv[0] == "ch-second":
                raise FileNotFoundError("no such binary")
            return SimpleNamespace(returncode=0)

        self.patch(agentics_notify, "run_argv", stub)
        self.write_channels([argv_channel("first", priority=1), argv_channel("second", priority=2)])

        code, _out, err = self.run_main(
            notify, ["demo task", "hello", "--kind", "report", "--all"]
        )
        self.assertEqual(code, 0)
        self.assertNotIn("ERROR:", err)
        self.assertEqual([call[0][0] for call in calls], ["ch-first", "ch-second"])
        self.assertEqual(
            [record["channel"] for record in self.records(task)], ["first", "second"]
        )
        self.assertEqual(
            [record["result"] for record in self.records(task)], ["sent", "failed: rc=127"]
        )
        self.assertEqual(len(self.journal_lines(task)), 2)

    def test_record_without_stamp_is_ignored(self):
        task = self.make_task()
        message = "why?"
        sha = agentics_notify.message_sha1("clarify", message)
        self.write(
            task / "task_journal" / "notify.md",
            "# notify\n"
            "\n"
            "Sent: kind=clarify channel=signal result=sent sha1=%s\n" % sha,
        )
        self.assertEqual(agentics_notify.read_sent_records(task), [])

        stub = ArgvStub(0)
        self.patch(agentics_notify, "run_argv", stub)
        self.write_channels([argv_channel()])
        code, _out, _err = self.run_main(notify, ["demo task", message, "--kind", "clarify"])
        self.assertEqual(code, 0)
        self.assertEqual(len(stub.calls), 1)
        self.assertEqual([record["result"] for record in self.records(task)], ["sent"])


# ------------------------------------------------------------------ drivers


class DriverTests(NotifyCase):
    def test_argv_template_substitution_and_bad_template(self):
        stub = ArgvStub(0)
        self.patch(agentics_notify, "run_argv", stub)

        token, _preview = agentics_notify.send_argv(argv_channel(), "hello there", False)
        self.assertEqual(token, "sent")
        self.assertEqual(stub.calls[0][0], ["ch-signal", "hello there"])

        stub.calls = []
        token, _preview = agentics_notify.send_argv(
            argv_channel("no-slot", template=["hermes", "send", "literal"]), "hello", False
        )
        self.assertEqual(token, "failed: bad-template")

        token, _preview = agentics_notify.send_argv(
            argv_channel("bad-type", template=["hermes", 3, "{message}"]), "hello", False
        )
        self.assertEqual(token, "failed: bad-template")
        token, _preview = agentics_notify.send_argv(
            argv_channel("two-slots", template=["{message}", "{message}"]), "hello", False
        )
        self.assertEqual(token, "failed: bad-template")
        self.assertEqual(stub.calls, [])

    def test_argv_driver_return_codes(self):
        stub = ArgvStub(0)
        self.patch(agentics_notify, "run_argv", stub)
        token, _preview = agentics_notify.send_argv(argv_channel(), "hello", False)
        self.assertEqual(token, "sent")

        stub.returncode = 3
        token, _preview = agentics_notify.send_argv(argv_channel(), "hello", False)
        self.assertEqual(token, "failed: rc=3")

        self.patch(agentics_notify, "run_argv", ArgvStub(raises=subprocess.TimeoutExpired("x", 60)))
        token, _preview = agentics_notify.send_argv(argv_channel(), "hello", False)
        self.assertEqual(token, "failed: rc-timeout")

    def test_http_post_url_title_and_no_authorization(self):
        conf = self.write_conf("# topic is secret\ntopic=topic-xyz\n")
        stub = HttpStub()
        self.patch(agentics_notify, "http_post_send", stub)
        channel = http_channel(conf)

        token, _preview = agentics_notify.send_http_post(channel, "hello", "demo task", False)
        self.assertEqual(token, "sent")
        self.assertEqual(len(stub.calls), 1)
        call = stub.calls[0]
        self.assertEqual(call["url"], "https://ntfy.example/topic-xyz")
        self.assertEqual(call["headers"]["Title"], "demo task")
        self.assertEqual(call["data"], b"hello")
        self.assertFalse(
            any(key.lower() == "authorization" for key in call["headers"])
        )

    def test_http_post_conf_failures_recorded(self):
        missing = Path(self._tmp.name) / "absent.conf"
        stub = HttpStub()
        self.patch(agentics_notify, "http_post_send", stub)

        token, _preview = agentics_notify.send_http_post(
            http_channel(missing), "hello", "demo task", False
        )
        self.assertEqual(token, "failed: conf-missing")

        no_topic = self.write_conf("# no topic here\nserver=https://ntfy.example\n")
        token, _preview = agentics_notify.send_http_post(
            http_channel(no_topic, name="ntfy2"), "hello", "demo task", False
        )
        self.assertEqual(token, "failed: no-topic")
        self.assertEqual(stub.calls, [])

        task = self.make_task()
        self.write_channels([http_channel(missing)])
        code, _out, _err = self.run_main(notify, ["demo task", "hello", "--kind", "report"])
        self.assertEqual(code, 2)
        self.assertIn("result=failed: conf-missing", self.read(task / "task_journal" / "notify.md"))
        self.assertEqual(
            [record["result"] for record in self.records(task)], ["failed: conf-missing"]
        )

        second = self.make_task("second task")
        self.write_channels([http_channel(no_topic)])
        code, _out, _err = self.run_main(notify, ["second task", "hello", "--kind", "report"])
        self.assertEqual(code, 2)
        self.assertIn("result=failed: no-topic", self.read(second / "task_journal" / "notify.md"))

    def test_http_post_dry_run_preview_redacts_topic(self):
        conf = self.write_conf("topic=super-secret-topic\n")
        stub = HttpStub()
        self.patch(agentics_notify, "http_post_send", stub)

        token, preview = agentics_notify.send_http_post(
            http_channel(conf), "hello", "demo task", True
        )
        self.assertEqual(token, "dry-run")
        self.assertIn("server=https://ntfy.example", preview)
        self.assertIn("<redacted>", preview)
        self.assertNotIn("super-secret-topic", preview)
        self.assertEqual(stub.calls, [])

        unreadable = Path(self._tmp.name) / "absent.conf"
        token, preview = agentics_notify.send_http_post(
            http_channel(unreadable), "hello", "demo task", True
        )
        self.assertEqual(token, "dry-run")
        self.assertIn("<unreadable:", preview)
        self.assertNotIn(str(unreadable), preview)

    def test_http_post_transport_fault_recorded_as_http_err(self):
        conf = self.write_conf("topic=topic-xyz\n")
        stub = HttpStub(raises=http.client.BadStatusLine(""))
        self.patch(agentics_notify, "http_post_send", stub)
        channel = http_channel(conf)

        token, preview = agentics_notify.send_http_post(channel, "hello", "demo task", False)
        self.assertEqual(token, "failed: http-err")
        self.assertNotIn("topic-xyz", preview)

        task = self.make_task()
        self.write_channels([http_channel(conf)])
        code, _out, err = self.run_main(notify, ["demo task", "hello", "--kind", "report"])
        self.assertEqual(code, 2)
        self.assertNotIn("ERROR:", err)
        self.assertIn("result=failed: http-err", self.read(task / "task_journal" / "notify.md"))
        self.assertEqual([record["result"] for record in self.records(task)], ["failed: http-err"])


# -------------------------------------------------------------- set_channel


class SetChannelTests(NotifyCase):
    def test_set_channel_worker_role_refused(self):
        self.write_channels(list(BASE_CONFIG["channels"]))
        code, _out, err = self.run_main(
            set_channel, ["signal", "suspended", "--role", "worker"]
        )
        self.assertEqual(code, 2)
        self.assertIn("ERROR: set_channel is Director-owned", err)

    def test_set_channel_unknown_name_refused_and_file_unchanged(self):
        self.write_channels(list(BASE_CONFIG["channels"]))
        path = self.fw / "user" / "channels.json"
        before = path.read_bytes()

        code, _out, err = self.run_main(
            set_channel, ["ghost", "suspended", "--role", "director"]
        )
        self.assertEqual(code, 2)
        self.assertIn("ERROR: unknown channel ghost", err)
        self.assertEqual(path.read_bytes(), before)

    def test_set_channel_noop_refused_and_file_unchanged(self):
        self.write_channels(list(BASE_CONFIG["channels"]))
        path = self.fw / "user" / "channels.json"
        before = path.read_bytes()

        code, _out, err = self.run_main(set_channel, ["signal", "live", "--role", "director"])
        self.assertEqual(code, 2)
        self.assertIn("ERROR: no change: channel signal is already live", err)
        self.assertEqual(path.read_bytes(), before)

        code, _out, err = self.run_main(
            set_channel,
            ["signal", "live", "--role", "director", "--note", "unbanned 2026-12-03"],
        )
        self.assertEqual(code, 2)
        self.assertIn("ERROR: no change: channel signal is already live", err)
        self.assertEqual(path.read_bytes(), before)

    def test_set_channel_same_state_with_new_note_writes(self):
        self.write_channels(list(BASE_CONFIG["channels"]))
        path = self.fw / "user" / "channels.json"

        code, out, _err = self.run_main(
            set_channel, ["signal", "live", "--role", "director", "--note", "403 on every POST"]
        )
        self.assertEqual(code, 0)
        self.assertIn("channel signal: live -> live", out)
        self.assertIn("director: PRIMARY", out)

        config = agentics_notify.load_config(self.fw)
        self.assertEqual(config["channels"][0]["state"], "live")
        self.assertEqual(config["channels"][0]["note"], "403 on every POST")
        self.assertRegex(
            config["channels"][0]["changed_by"], r"^PRIMARY \d{4}-\d{2}-\d{2} \d{2}:\d{2}$"
        )
        self.assertEqual(config["channels"][1], BASE_CONFIG["channels"][1])
        self.assertIn('"note": "403 on every POST"', self.read(path))

    def test_set_channel_state_round_trip_preserves_other_bytes_and_note(self):
        self.write_channels(list(BASE_CONFIG["channels"]))
        path = self.fw / "user" / "channels.json"
        before = self.read(path)
        start = before.index('    {\n      "name": "signal"')
        end = before.index('    {\n      "name": "ntfy"')
        signal_block = before[start:end]

        code, out, _err = self.run_main(
            set_channel, ["ntfy", "suspended", "--role", "director"]
        )
        self.assertEqual(code, 0)
        self.assertIn("channel ntfy: live -> suspended", out)

        after = self.read(path)
        self.assertIn(signal_block, after)
        config = agentics_notify.load_config(self.fw)
        signal, ntfy = config["channels"]
        self.assertEqual(signal["state"], "live")
        self.assertEqual(signal["note"], "unbanned 2026-12-03")
        self.assertEqual(signal["params"], BASE_CONFIG["channels"][0]["params"])
        self.assertEqual(ntfy["state"], "suspended")
        self.assertRegex(ntfy["changed_by"], r"^PRIMARY \d{4}-\d{2}-\d{2} \d{2}:\d{2}$")
        self.assertEqual(
            list(ntfy.keys()),
            ["name", "driver", "params", "priority", "state", "changed_by"],
        )

        code, out, _err = self.run_main(
            set_channel, ["ntfy", "live", "--role", "director", "--note", "restored"]
        )
        self.assertEqual(code, 0)
        self.assertIn("channel ntfy: suspended -> live", out)
        config = agentics_notify.load_config(self.fw)
        ntfy = config["channels"][1]
        self.assertEqual(ntfy["state"], "live")
        self.assertEqual(ntfy["note"], "restored")
        self.assertEqual(config["channels"][0], BASE_CONFIG["channels"][0])
        self.assertIn(signal_block, self.read(path))
        self.assertIn('      "note": "restored"\n    }', self.read(path))

        # A hand-formatted config (inline template array, not the indent-2
        # dump): flipping a state must leave every other byte of it in place.
        hand = HAND_FORMATTED_CHANNELS
        self.write(path, hand)
        start = hand.index('    {\n      "name": "signal"')
        end = hand.index('    {\n      "name": "ntfy"')
        hand_signal = hand[start:end]

        code, _out, _err = self.run_main(
            set_channel, ["ntfy", "suspended", "--role", "director"]
        )
        self.assertEqual(code, 0)
        rewritten = self.read(path)
        self.assertIn(hand_signal, rewritten)
        self.assertNotIn(chr(13), rewritten)
        self.assertTrue(rewritten.endswith("}\n"))
        parsed = json.loads(rewritten)
        changed_by = parsed["channels"][1]["changed_by"]
        self.assertRegex(changed_by, r"^PRIMARY \d{4}-\d{2}-\d{2} \d{2}:\d{2}$")
        expected = json.loads(hand)
        expected["channels"][1]["state"] = "suspended"
        expected["channels"][1]["changed_by"] = changed_by
        self.assertEqual(parsed, expected)

    def test_set_channel_known_director_uses_canonical_spelling(self):
        self.write_channels(list(BASE_CONFIG["channels"]))
        self.write(
            self.fw / "user" / "directors.json",
            json.dumps({"default": "PRIMARY", "directors": ["PRIMARY", "Alice"]}, indent=2) + "\n",
        )
        code, out, err = self.run_main(
            set_channel,
            ["ntfy", "suspended", "--role", "director", "--director", "alice"],
        )
        self.assertEqual(code, 0, err)
        self.assertIn("director: Alice", out)
        config = agentics_notify.load_config(self.fw)
        self.assertRegex(
            config["channels"][1]["changed_by"], r"^Alice \d{4}-\d{2}-\d{2} \d{2}:\d{2}$"
        )

    def test_set_channel_unknown_director_refused_without_write(self):
        self.write_channels(list(BASE_CONFIG["channels"]))
        self.write(
            self.fw / "user" / "directors.json",
            json.dumps({"default": "PRIMARY", "directors": ["PRIMARY", "Alice"]}, indent=2) + "\n",
        )
        path = self.fw / "user" / "channels.json"
        before = path.read_bytes()
        code, _out, err = self.run_main(
            set_channel,
            ["ntfy", "suspended", "--role", "director", "--director", "Ghost"],
        )
        self.assertEqual(code, 2)
        self.assertIn("ERROR: unknown director: Ghost", err)
        self.assertEqual(path.read_bytes(), before)


    def test_set_channel_role_spellings_match_other_director_commands(self):
        for role in ("Director", " director ", "DIRECTOR"):
            with self.subTest(role=role):
                self.write_channels(list(BASE_CONFIG["channels"]))
                code, out, err = self.run_main(
                    set_channel,
                    ["ntfy", "suspended", "--role", role],
                )
                self.assertEqual(code, 0, err)
                self.assertIn("channel ntfy: live -> suspended", out)
                config = agentics_notify.load_config(self.fw)
                self.assertRegex(
                    config["channels"][1]["changed_by"],
                    r"^PRIMARY \d{4}-\d{2}-\d{2} \d{2}:\d{2}$",
                )

    def test_set_channel_uses_registry_default_without_flag_or_env(self):
        self.write_channels(list(BASE_CONFIG["channels"]))
        self.write(
            self.fw / "user" / "directors.json",
            json.dumps({"default": "Dana", "directors": ["Dana", "PRIMARY"]}, indent=2) + "\n",
        )
        env = {key: value for key, value in os.environ.items() if key != "AGENTICS_DIRECTOR"}
        with mock.patch.dict(os.environ, env, clear=True):
            code, out, err = self.run_main(
                set_channel, ["ntfy", "suspended", "--role", "director"]
            )
        self.assertEqual(code, 0, err)
        self.assertIn("director: Dana", out)
        config = agentics_notify.load_config(self.fw)
        self.assertRegex(
            config["channels"][1]["changed_by"],
            r"^Dana \d{4}-\d{2}-\d{2} \d{2}:\d{2}$",
        )

    def test_set_channel_uses_agentics_director_env(self):
        self.write_channels(list(BASE_CONFIG["channels"]))
        self.write(
            self.fw / "user" / "directors.json",
            json.dumps({"default": "PRIMARY", "directors": ["PRIMARY", "Alice"]}, indent=2) + "\n",
        )
        env = {key: value for key, value in os.environ.items() if key != "AGENTICS_DIRECTOR"}
        env["AGENTICS_DIRECTOR"] = "alice"
        with mock.patch.dict(os.environ, env, clear=True):
            code, out, err = self.run_main(
                set_channel, ["ntfy", "suspended", "--role", "director"]
            )
        self.assertEqual(code, 0, err)
        self.assertIn("director: Alice", out)
        config = agentics_notify.load_config(self.fw)
        self.assertRegex(
            config["channels"][1]["changed_by"],
            r"^Alice \d{4}-\d{2}-\d{2} \d{2}:\d{2}$",
        )


if __name__ == "__main__":
    unittest.main()
