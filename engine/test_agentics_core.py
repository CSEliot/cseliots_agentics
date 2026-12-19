"""Tests for the engine core: header model, file preservation, section edits,
the ownership matrix, and the create/update/archive commands.

Fixtures are built only inside temporary directories.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import agentics  # noqa: E402

REAL_FW = HERE.parent
REAL_TEMPLATE = REAL_FW / ".task_template"

ENGINE_FILES = (
    "agentics.py",
    "agentics_directors.py",
    "create_task.py",
    "update_status.py",
    "update_task.py",
    "archive_task.py",
    "mods.py",
)

TEMPLATE_STATUS = (
    "## Status: STARTED? NO! CLARIFIED? NO! HISTORY? NO! REVIEWED? NO! "
    "DONE? NO! WORKER: {subagent_id} OTHER: {state_here}\n"
)

TEMPLATE_TASK = (
    "## Task\n"
    "\n"
    "\n"
    "### Description\n"
    "\n"
    "\n"
    "### Work Review\n"
    "\n"
    "\n"
    "### Closure Review\n"
    "\n"
    "\n"
    "## Clarification Q&A\n"
    "\n"
    "\n"
    "## Relevant History\n"
    "\n"
    "\n"
    "## Stylistic Task Notes:\n"
    "References to variables like X and Y automatically imply that these are "
    "to be exposed properties for developer tweaking.\n"
    "When programming, portability and DRY are a priority.\n"
    "\n"
    "## Director Sign-off\n"
)

OLD_SHAPE_TASK = (
    "## Task\n"
    "\n"
    "\n"
    "### Description\n"
    "\n"
    "Existing description.\n"
    "\n"
    "\n"
    "### Work Review\n"
    "\n"
    "\n"
    "## Clarification Q&A\n"
    "\n"
    "\n"
    "## Relevant History\n"
    "\n"
    "\n"
    "## Post-Task Follow Ups\n"
    "None yet.\n"
)

REPLY_TASK = (
    "## Task\n"
    "\n"
    "\n"
    "### Description\n"
    "\n"
    "Do the work.\n"
    "\n"
    "\n"
    "### Work Review\n"
    "\n"
    "2026-01-01 10:00 - Verdict: changes required\n"
    "Tree: src/a.txt 0000000000000000000000000000000000000000\n"
    "First finding.\n"
    "\n"
    "2026-01-02 11:00 - Verdict: no further changes\n"
    "Tree: src/a.txt 0000000000000000000000000000000000000000\n"
    "Second finding.\n"
    "\n"
    "\n"
    "### Closure Review\n"
    "\n"
    "\n"
    "## Clarification Q&A\n"
    "\n"
    "\n"
    "## Relevant History\n"
    "\n"
)


def _encode(text, newline="\n", bom=False):
    body = text.replace("\r\n", "\n")
    if newline != "\n":
        body = body.replace("\n", newline)
    data = body.encode("utf-8")
    return (agentics.BOM_UTF8 if bom else b"") + data


def _fields(**overrides):
    base = agentics.parse_header(TEMPLATE_STATUS)
    base.update(overrides)
    return base


class FixtureCase(unittest.TestCase):
    newline = "\n"
    bom = False

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.fw = self.base / "fw"
        (self.fw / "engine").mkdir(parents=True)
        for name in ENGINE_FILES:
            shutil.copy2(HERE / name, self.fw / "engine" / name)
        shutil.copy2(HERE / "agentics_flow.py", self.fw / "engine" / "agentics_flow.py")
        (self.fw / "tasks").mkdir()
        (self.fw / "archive" / "tasks").mkdir(parents=True)
        self._build_harness()
        self._build_template()

    def _build_harness(self):
        """Declare the running harness and ship its mechanics file."""
        (self.fw / "user").mkdir()
        (self.fw / "user" / "harness.json").write_bytes(b'{"name": "test"}\n')
        (self.fw / "engine" / "harness").mkdir()
        (self.fw / "engine" / "harness" / "test.md").write_bytes(b"# test harness\n")

    def _build_template(self):
        tpl = self.fw / ".task_template"
        tpl.mkdir()
        if REAL_TEMPLATE.is_dir():
            for item in sorted(REAL_TEMPLATE.iterdir()):
                if item.is_file():
                    text, _bom, _nl = agentics.read_preserved(item)
                    (tpl / item.name).write_bytes(
                        _encode(text, self.newline, self.bom)
                    )
                elif item.is_dir():
                    (tpl / item.name).mkdir()
                    for sub in sorted(item.iterdir()):
                        if sub.is_file():
                            (tpl / item.name / sub.name).write_bytes(sub.read_bytes())
        else:
            (tpl / "status.md").write_bytes(
                _encode(TEMPLATE_STATUS, self.newline, self.bom)
            )
            (tpl / "task.md").write_bytes(
                _encode(TEMPLATE_TASK, self.newline, self.bom)
            )
            (tpl / "task_journal").mkdir()
            (tpl / "task_journal" / ".gitkeep").write_bytes(b"")

    def make_task(self, name="Test Task", task_md=None, status=None):
        task = self.fw / "tasks" / name
        task.mkdir(parents=True)
        (task / "status.md").write_bytes(
            _encode(status or TEMPLATE_STATUS, self.newline, self.bom)
        )
        (task / "task.md").write_bytes(
            _encode(task_md or TEMPLATE_TASK, self.newline, self.bom)
        )
        (task / "task_journal").mkdir()
        return task

    def run_cli(self, script, *args, env=None):
        if env is None:
            env = {
                key: value
                for key, value in os.environ.items()
                if key != "AGENTICS_DIRECTOR"
            }
        return subprocess.run(
            [sys.executable, str(self.fw / "engine" / script), *args],
            cwd=str(self.base),
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
        )


class HeaderTests(unittest.TestCase):
    def test_parse_and_format_round_trip(self):
        fields = agentics.parse_header(TEMPLATE_STATUS)
        self.assertEqual(fields["STARTED?"], "NO!")
        self.assertEqual(fields["WORKER:"], "{subagent_id}")
        self.assertEqual(fields["OTHER:"], "{state_here}")
        self.assertEqual(agentics.format_header(fields), TEMPLATE_STATUS.strip())

    def test_bare_field_names_normalize(self):
        self.assertEqual(agentics.normalize_field("REVIEWED"), "REVIEWED?")
        self.assertEqual(agentics.normalize_field("reviewed?"), "REVIEWED?")
        self.assertEqual(agentics.normalize_field("WORKER"), "WORKER:")
        with self.assertRaises(agentics.TaskError):
            agentics.normalize_field("NOPE")

    def test_missing_field_is_malformed(self):
        with self.assertRaises(agentics.TaskError) as caught:
            agentics.parse_header("## Status: STARTED? NO!\n")
        self.assertIn("missing field", str(caught.exception))

    def test_bad_value_is_malformed(self):
        broken = TEMPLATE_STATUS.replace("STARTED? NO!", "STARTED? MAYBE!")
        with self.assertRaises(agentics.TaskError):
            agentics.parse_header(broken)

    def test_duplicate_field_is_malformed(self):
        broken = TEMPLATE_STATUS.replace(
            "STARTED? NO!", "STARTED? NO! STARTED? YES!"
        )
        with self.assertRaises(agentics.TaskError):
            agentics.parse_header(broken)

    def test_duplicate_token_in_field_value_is_malformed(self):
        broken = TEMPLATE_STATUS.replace(
            "WORKER: {subagent_id}", "WORKER: a WORKER: b"
        )
        with self.assertRaises(agentics.TaskError) as caught:
            agentics.parse_header(broken)
        self.assertIn(
            "duplicate or misplaced WORKER: in WORKER: value", str(caught.exception)
        )

    def test_misplaced_token_in_field_value_is_malformed(self):
        broken = TEMPLATE_STATUS.replace("STARTED? NO!", "STARTED? NO! OTHER: x")
        with self.assertRaises(agentics.TaskError) as caught:
            agentics.parse_header(broken)
        self.assertIn(
            "duplicate or misplaced OTHER: in STARTED? value", str(caught.exception)
        )

    def test_empty_value_serializes_with_single_spaces(self):
        fields = _fields(**{"WORKER:": ""})
        line = agentics.format_header(fields)
        self.assertIn("WORKER: OTHER: {state_here}", line)
        self.assertNotIn("  ", line)
        self.assertEqual(fields, agentics.parse_header(line))

    def test_missing_prefix_is_malformed(self):
        with self.assertRaises(agentics.TaskError):
            agentics.parse_header("Status: all good\n")

    def test_format_refuses_worker_other_token(self):
        fields = _fields(**{"WORKER:": "someone OTHER: else"})
        with self.assertRaises(agentics.TaskError):
            agentics.format_header(fields)

    def test_format_refuses_multiline_value(self):
        fields = _fields(**{"OTHER:": "line one\nline two"})
        with self.assertRaises(agentics.TaskError):
            agentics.format_header(fields)


class PreservationTests(unittest.TestCase):
    def test_round_trip_is_byte_identical(self):
        payloads = (
            b"plain\nlines\n",
            b"crlf\r\nlines\r\n",
            agentics.BOM_UTF8 + b"bom\r\nlines\r\n",
            b"no trailing newline",
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.md"
            for payload in payloads:
                path.write_bytes(payload)
                text, had_bom, newline = agentics.read_preserved(path)
                agentics.write_preserved(path, text, had_bom, newline)
                self.assertEqual(path.read_bytes(), payload)


class CRLFPreservationTests(FixtureCase):
    newline = "\r\n"

    def test_header_rewrite_keeps_crlf(self):
        task = self.make_task()
        proc = self.run_cli(
            "update_status.py", "Test Task", "STARTED?", "YES!", "--role", "worker"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        raw = (task / "status.md").read_bytes()
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        self.assertEqual(agentics.read_header(task)["STARTED?"], "YES!")

    def test_only_line_one_changes(self):
        task = self.make_task(status=TEMPLATE_STATUS + "\nmanual note\n")
        proc = self.run_cli(
            "update_status.py", "Test Task", "HISTORY?", "YES!", "--role", "worker"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        text = (task / "status.md").read_text(encoding="utf-8")
        lines = text.split("\n")
        self.assertTrue(lines[0].startswith("## Status: STARTED? NO!"))
        self.assertIn("HISTORY? YES!", lines[0])
        self.assertIn("manual note", text)


class BOMPreservationTests(FixtureCase):
    bom = True

    def test_bom_survives_header_write(self):
        task = self.make_task()
        self.assertTrue((task / "status.md").read_bytes().startswith(agentics.BOM_UTF8))
        proc = self.run_cli(
            "update_status.py", "Test Task", "CLARIFIED?", "YES!", "--role", "worker"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        raw = (task / "status.md").read_bytes()
        self.assertTrue(raw.startswith(agentics.BOM_UTF8))
        self.assertEqual(raw.count(agentics.BOM_UTF8), 1)
        self.assertEqual(agentics.read_header(task)["CLARIFIED?"], "YES!")


class TaskNameTests(unittest.TestCase):
    def test_bad_names_are_refused(self):
        bad = (
            "",
            "   ",
            "a/b",
            "a\\b",
            "..",
            "..hidden",
            "x..y",
            ".humans-only",
            ".obsidian",
            "a/../b",
        )
        for name in bad:
            with self.subTest(name=name):
                with self.assertRaises(agentics.TaskError):
                    agentics.check_task_name(name)

    def test_good_names_pass(self):
        for name in ("48 - Finish Shader Support", "v1.2 Task", "plain_task"):
            agentics.check_task_name(name)

    def test_reserved_names_are_refused(self):
        bad = (
            "a<b",
            "a>b",
            "a:b",
            'a"b',
            "a|b",
            "a?b",
            "a*b",
            "name.",
            "CON",
            "con.txt",
            "LPT1",
            "Com9",
            "bad\x01name",
        )
        for name in bad:
            with self.subTest(name=name):
                with self.assertRaises(agentics.TaskError):
                    agentics.check_task_name(name)

    def test_names_that_only_resemble_reserved_ones_pass(self):
        for name in ("CONSOLE", "COM10", "LPT10", "template task"):
            agentics.check_task_name(name)

    def test_task_dir_returns_framework_tasks_path(self):
        root = Path("C:/example/fw")
        self.assertEqual(agentics.task_dir(root, "A Task"), root / "tasks" / "A Task")
        with self.assertRaises(agentics.TaskError):
            agentics.task_dir(root, "../escape")


class HarnessGuardTests(unittest.TestCase):
    """The declared harness must have its mechanics file before any work runs."""

    NO_DECLARATION = (
        "no harness declared: set the AGENTICS_HARNESS environment variable or "
        'write {"name": "<harness_name>"} into user/harness.json, then create '
        "engine/harness/<harness_name>.md describing how your harness dispatches, "
        "re-engages, and replaces instances; refusing to continue until it exists"
    )
    MISSING_FILE = (
        "harness file missing: engine/harness/%s.md does not exist; refusing to "
        "continue until the declared harness has its mechanics file"
    )

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fw = Path(self._tmp.name) / "fw"
        (self.fw / "user").mkdir(parents=True)
        (self.fw / "engine" / "harness").mkdir(parents=True)
        self._saved = os.environ.pop("AGENTICS_HARNESS", None)
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        os.environ.pop("AGENTICS_HARNESS", None)
        if self._saved is not None:
            os.environ["AGENTICS_HARNESS"] = self._saved

    def declare(self, name="test"):
        path = self.fw / "user" / "harness.json"
        path.write_bytes(json.dumps({"name": name}).encode("utf-8"))
        return path

    def ship(self, name="test"):
        path = self.fw / "engine" / "harness" / (name + ".md")
        path.write_bytes(b"# mechanics\n")
        return path

    def test_no_declaration_refused(self):
        self.assertIsNone(agentics.harness_name(self.fw))
        with self.assertRaises(agentics.TaskError) as caught:
            agentics.ensure_harness(self.fw)
        self.assertEqual(self.NO_DECLARATION, str(caught.exception))
        self.assertIn("user/harness.json", str(caught.exception))

    def test_declared_name_without_its_file_refused(self):
        self.declare("hermes")
        self.assertEqual("hermes", agentics.harness_name(self.fw))
        with self.assertRaises(agentics.TaskError) as caught:
            agentics.ensure_harness(self.fw)
        self.assertEqual(self.MISSING_FILE % "hermes", str(caught.exception))
        self.assertIn("engine/harness/hermes.md", str(caught.exception))

    def test_declared_name_with_its_file_passes(self):
        self.declare("test")
        self.ship("test")
        self.assertEqual("test", agentics.harness_name(self.fw))
        self.assertIsNone(agentics.ensure_harness(self.fw))

    def test_environment_overrides_the_declaration(self):
        self.declare("from-json")
        self.ship("test")
        os.environ["AGENTICS_HARNESS"] = "test"
        self.assertEqual("test", agentics.harness_name(self.fw))
        self.assertIsNone(agentics.ensure_harness(self.fw))

        os.environ["AGENTICS_HARNESS"] = "absent"
        with self.assertRaises(agentics.TaskError) as caught:
            agentics.ensure_harness(self.fw)
        self.assertEqual(self.MISSING_FILE % "absent", str(caught.exception))


class MatrixTests(unittest.TestCase):
    def test_allowed_transitions(self):
        cases = (
            ("worker", "STARTED?", "YES!", {}),
            ("worker", "CLARIFIED?", "YES!", {}),
            ("worker", "HISTORY?", "YES!", {}),
            ("orchestrator", "REVIEWED?", "IN-PROCESS!", {}),
            ("worker", "REVIEWED?", "NO!", {"REVIEWED?": "YES!"}),
            ("closer", "REVIEWED?", "NO!", {"REVIEWED?": "IN-PROCESS!"}),
            ("orchestrator", "WORKER:", "sa-1", {}),
            ("orchestrator", "OTHER:", "waiting on review", {}),
        )
        for role, field, value, overrides in cases:
            with self.subTest(role=role, field=field, value=value):
                agentics.validate_update(role, field, _fields(**overrides), value)

    def test_refused_transitions(self):
        cases = (
            ("orchestrator", "STARTED?", "YES!", {}),
            ("worker", "STARTED?", "NO!", {}),
            ("worker", "REVIEWED?", "IN-PROCESS!", {}),
            ("orchestrator", "REVIEWED?", "NO!", {"REVIEWED?": "YES!"}),
            ("critic", "REVIEWED?", "NO!", {"REVIEWED?": "YES!"}),
            ("worker", "REVIEWED?", "YES!", {}),
            ("closer", "REVIEWED?", "IN-PROCESS!", {}),
            ("orchestrator", "DONE?", "YES!", {}),
            ("closer", "DONE?", "FAILED!", {}),
            ("worker", "WORKER:", "sa-1", {}),
            ("orchestrator", "WORKER:", "x OTHER: y", {}),
            ("worker", "STARTED?", "MAYBE!", {}),
            ("worker", "STARTED?", "YES!", {"STARTED?": "YES!"}),
            ("closer", "STARTED?", "YES!", {}),
            ("nobody", "STARTED?", "YES!", {}),
            ("orchestrator", "OTHER:", "{state_here}", {}),
        )
        for role, field, value, overrides in cases:
            with self.subTest(role=role, field=field, value=value):
                with self.assertRaises(agentics.TaskError):
                    agentics.validate_update(role, field, _fields(**overrides), value)

    def test_refusal_messages_name_the_alternative(self):
        with self.assertRaises(agentics.TaskError) as caught:
            agentics.validate_update("orchestrator", "DONE?", _fields(), "YES!")
        self.assertIn("record_review.py", str(caught.exception))
        with self.assertRaises(agentics.TaskError) as caught:
            agentics.validate_update("worker", "REVIEWED?", _fields(), "YES!")
        self.assertIn("record_review.py", str(caught.exception))
        with self.assertRaises(agentics.TaskError) as caught:
            agentics.validate_update(
                "worker", "STARTED?", _fields(**{"STARTED?": "YES!"}), "YES!"
            )
        self.assertIn("already YES!", str(caught.exception))


class SectionTests(FixtureCase):
    def test_template_sections_are_empty_strings(self):
        task = self.make_task()
        self.assertEqual(agentics.section_body(task, "description"), "")
        self.assertEqual(agentics.section_body(task, "history"), "")
        self.assertEqual(agentics.section_body(task, "sign-off"), "")

    def test_template_carries_empty_sign_off_heading(self):
        text = (REAL_TEMPLATE / "task.md").read_text(encoding="utf-8")
        self.assertEqual(1, text.count("## Director Sign-off"))
        self.assertTrue(text.rstrip().endswith("## Director Sign-off"))
        task = self.make_task()
        copied = (task / "task.md").read_text(encoding="utf-8")
        self.assertEqual(1, copied.count("## Director Sign-off"))
        self.assertTrue(copied.rstrip().endswith("## Director Sign-off"))

    def test_missing_section_returns_none(self):
        task = self.make_task(task_md="## Task\n\nOnly a task.\n")
        self.assertIsNone(agentics.section_body(task, "closure-review"))

    def test_append_separates_with_one_blank_line(self):
        task = self.make_task()
        agentics.append_section(task, "history", "line one")
        agentics.append_section(task, "history", "line two")
        self.assertEqual(agentics.section_body(task, "history"), "line one\n\nline two")

    def test_empty_body_is_refused(self):
        task = self.make_task()
        with self.assertRaises(agentics.TaskError):
            agentics.append_section(task, "history", "   ")

    def test_missing_section_created_before_later_section(self):
        task = self.make_task(
            task_md="## Task\n\nTask body\n\n## Clarification Q&A\n\n\n"
            "## Relevant History\n\n"
        )
        agentics.append_section(task, "description", "A description")
        text = (task / "task.md").read_text(encoding="utf-8")
        self.assertLess(
            text.index("### Description"), text.index("## Clarification Q&A")
        )
        self.assertGreater(
            text.index("### Description"), text.index("## Task")
        )
        self.assertIn("A description", agentics.section_body(task, "description"))

    def test_missing_closure_section_created_in_old_shape(self):
        task = self.make_task(task_md=OLD_SHAPE_TASK)
        agentics.append_section(task, "closure-review", "Closure notes")
        text = (task / "task.md").read_text(encoding="utf-8")
        self.assertLess(text.index("### Work Review"), text.index("### Closure Review"))
        self.assertLess(
            text.index("### Closure Review"), text.index("## Clarification Q&A")
        )
        self.assertIn("## Post-Task Follow Ups", text)
        self.assertIn("Closure notes", agentics.section_body(task, "closure-review"))

    def test_missing_anchor_is_refused(self):
        task = self.make_task(task_md="# Notes\n\nNo protocol headings.\n")
        with self.assertRaises(agentics.TaskError) as caught:
            agentics.append_section(task, "description", "text")
        self.assertIn("## Task", str(caught.exception))

    def test_deeper_heading_does_not_satisfy_section(self):
        task = self.make_task(
            task_md="## Task\n\nTask body\n\n#### Description\n\nNot the section.\n"
        )
        agentics.append_section(task, "description", "Real description")
        text = (task / "task.md").read_text(encoding="utf-8")
        self.assertEqual(1, len(re.findall(r"^### Description$", text, re.M)))
        self.assertEqual("Real description", agentics.section_body(task, "description"))
        self.assertIn("#### Description", text)


class CreateTaskTests(FixtureCase):
    def test_happy_path(self):
        proc = self.run_cli("create_task.py", "New Task", "Do the thing")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        task = self.fw / "tasks" / "New Task"
        self.assertTrue((task / "status.md").is_file())
        self.assertTrue((task / "task.md").is_file())
        self.assertTrue((task / "task_journal").is_dir())
        self.assertIn("created", proc.stdout)

        fields = agentics.read_header(task)
        self.assertEqual(fields["DONE?"], "NO!")
        self.assertEqual(fields["WORKER:"], "{subagent_id}")
        body = agentics.section_body(task, "description")
        self.assertRegex(body, r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2} - Do the thing$")

    def test_existing_task_refused(self):
        self.assertEqual(
            self.run_cli("create_task.py", "New Task", "first").returncode, 0
        )
        proc = self.run_cli("create_task.py", "New Task", "second")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("ERROR:", proc.stderr)
        self.assertIn("already exists", proc.stderr)

    def test_case_insensitive_existing_task_refused(self):
        self.assertEqual(
            self.run_cli("create_task.py", "Case Task", "first").returncode, 0
        )
        proc = self.run_cli("create_task.py", "case task", "second")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("already exists", proc.stderr)

    def test_bad_name_refused(self):
        proc = self.run_cli("create_task.py", "bad/name", "text")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("path separators", proc.stderr)

    def test_missing_template_refused(self):
        (self.fw / ".task_template" / "status.md").unlink()
        proc = self.run_cli("create_task.py", "New Task", "text")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("status.md", proc.stderr)

    def test_no_placeholder_tokens_written(self):
        self.assertEqual(
            self.run_cli("create_task.py", "Plain Task", "nothing fancy").returncode, 0
        )
        task = self.fw / "tasks" / "Plain Task"
        task_md = (task / "task.md").read_text(encoding="utf-8")
        self.assertNotIn("{", task_md)
        status_text = (task / "status.md").read_text(encoding="utf-8")
        tokens = set(re.findall(r"\{[^}]*\}", status_text))
        self.assertEqual(tokens, {"{subagent_id}", "{state_here}"})


class UpdateStatusTests(FixtureCase):
    def test_worker_sets_started(self):
        task = self.make_task()
        proc = self.run_cli(
            "update_status.py", "Test Task", "STARTED?", "YES!", "--role", "worker"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("## Status:", proc.stdout)
        self.assertEqual(agentics.read_header(task)["STARTED?"], "YES!")

    def test_bare_field_name_accepted(self):
        task = self.make_task()
        proc = self.run_cli(
            "update_status.py", "Test Task", "REVIEWED", "IN-PROCESS!", "--role", "orchestrator"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(agentics.read_header(task)["REVIEWED?"], "IN-PROCESS!")

    def test_missing_role_refused(self):
        self.make_task()
        proc = self.run_cli("update_status.py", "Test Task", "STARTED?", "YES!")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("--role", proc.stderr)

    def test_done_refused(self):
        self.make_task()
        proc = self.run_cli(
            "update_status.py", "Test Task", "DONE?", "YES!", "--role", "orchestrator"
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("record_review.py", proc.stderr)

    def test_reviewed_yes_refused(self):
        self.make_task()
        proc = self.run_cli(
            "update_status.py", "Test Task", "REVIEWED?", "YES!", "--role", "orchestrator"
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("record_review.py", proc.stderr)

    def test_noop_refused(self):
        self.make_task()
        first = self.run_cli(
            "update_status.py", "Test Task", "STARTED?", "YES!", "--role", "worker"
        )
        self.assertEqual(first.returncode, 0, first.stderr)
        second = self.run_cli(
            "update_status.py", "Test Task", "STARTED?", "YES!", "--role", "worker"
        )
        self.assertEqual(second.returncode, 2)
        self.assertIn("already YES!", second.stderr)

    def test_orchestrator_cannot_set_worker_gate(self):
        self.make_task()
        proc = self.run_cli(
            "update_status.py", "Test Task", "STARTED?", "YES!", "--role", "orchestrator"
        )
        self.assertEqual(proc.returncode, 2)

    def test_worker_reset_after_review(self):
        task = self.make_task()
        agentics.write_header_field(task, "REVIEWED", "YES!")
        proc = self.run_cli(
            "update_status.py", "Test Task", "REVIEWED?", "NO!", "--role", "worker"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(agentics.read_header(task)["REVIEWED?"], "NO!")

    def test_prev_moves_worker_label_into_other(self):
        task = self.make_task()
        first = self.run_cli(
            "update_status.py",
            "Test Task",
            "WORKER:",
            "sa-9",
            "--role",
            "orchestrator",
            "--prev",
            "sa-0-6e72aacb",
        )
        self.assertEqual(first.returncode, 0, first.stderr)
        fields = agentics.read_header(task)
        self.assertEqual(fields["WORKER:"], "sa-9")
        self.assertEqual(fields["OTHER:"], "replaced worker: sa-0-6e72aacb")

        second = self.run_cli(
            "update_status.py",
            "Test Task",
            "WORKER:",
            "sa-10",
            "--role",
            "orchestrator",
            "--prev",
            "sa-9",
        )
        self.assertEqual(second.returncode, 0, second.stderr)
        fields = agentics.read_header(task)
        self.assertEqual(
            fields["OTHER:"],
            "replaced worker: sa-0-6e72aacb; replaced worker: sa-9",
        )

    def test_prev_placeholder_is_skipped(self):
        task = self.make_task(status=TEMPLATE_STATUS.replace("OTHER: {state_here}", "OTHER: idle"))
        for index, previous in enumerate(("", "{subagent_id}", "   ")):
            with self.subTest(previous=previous):
                proc = self.run_cli(
                    "update_status.py",
                    "Test Task",
                    "WORKER:",
                    "sa-%d" % index,
                    "--role",
                    "orchestrator",
                    "--prev",
                    previous,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual("idle", agentics.read_header(task)["OTHER:"])

    def test_usage_error_is_a_protocol_refusal(self):
        proc = self.run_cli("create_task.py")
        self.assertEqual(proc.returncode, 2)
        self.assertTrue(proc.stderr.startswith("ERROR:"), proc.stderr)
        self.assertNotIn("usage:", proc.stderr)

    def test_worker_value_with_other_token_refused(self):
        self.make_task()
        proc = self.run_cli(
            "update_status.py",
            "Test Task",
            "WORKER:",
            "x OTHER: y",
            "--role",
            "orchestrator",
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("OTHER:", proc.stderr)


class UpdateTaskTests(FixtureCase):
    def test_history_append(self):
        task = self.make_task()
        proc = self.run_cli(
            "update_task.py", "Test Task", "history", "Prior work.", "--role", "worker"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(agentics.section_body(task, "history"), "Prior work.")

    def test_history_requires_worker(self):
        self.make_task()
        proc = self.run_cli(
            "update_task.py", "Test Task", "history", "Prior work.", "--role", "orchestrator"
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("worker", proc.stderr)

    def test_description_requires_orchestrator(self):
        self.make_task()
        proc = self.run_cli(
            "update_task.py", "Test Task", "description", "Words.", "--role", "worker"
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("orchestrator", proc.stderr)

    def test_qa_accepts_orchestrator(self):
        task = self.make_task()
        proc = self.run_cli(
            "update_task.py", "Test Task", "qa", "An (answered).", "--role", "orchestrator"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("An (answered).", agentics.section_body(task, "qa"))

    def test_role_required_for_sections(self):
        self.make_task()
        proc = self.run_cli("update_task.py", "Test Task", "qa", "An (answered).")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("--role", proc.stderr)

    def test_sign_off_not_appendable_by_update_task(self):
        task = self.make_task()
        before = (task / "task.md").read_bytes()
        proc = self.run_cli(
            "update_task.py", "Test Task", "sign-off", "forged", "--role", "worker"
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("not appendable", proc.stderr)
        self.assertEqual((task / "task.md").read_bytes(), before)

    def test_work_review_refused(self):
        self.make_task()
        proc = self.run_cli(
            "update_task.py", "Test Task", "work-review", "text", "--role", "critic"
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("record_review.py", proc.stderr)

    def test_reply_appended_under_latest_verdict(self):
        task = self.make_task(task_md=REPLY_TASK)
        proc = self.run_cli(
            "update_task.py", "Test Task", "reply", "answered the review", "--role", "worker"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        text = (task / "task.md").read_text(encoding="utf-8")
        latest = text.index("2026-01-02 11:00 - Verdict: no further changes")
        reply = text.index("answered the review")
        closure = text.index("### Closure Review")
        self.assertLess(latest, reply)
        self.assertLess(reply, closure)
        self.assertRegex(
            text, r"\d{4}-\d{2}-\d{2} \d{2}:\d{2} - answered the review"
        )

    def test_reply_without_verdict_refused(self):
        self.make_task()
        proc = self.run_cli(
            "update_task.py", "Test Task", "reply", "text", "--role", "worker"
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("Verdict", proc.stderr)

    def test_journal_create_and_append(self):
        task = self.make_task()
        first = self.run_cli(
            "update_task.py", "Test Task", "notes", "first entry", "--journal", "notes"
        )
        self.assertEqual(first.returncode, 0, first.stderr)
        path = task / "task_journal" / "notes.md"
        self.assertTrue(path.is_file())
        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# notes"))
        self.assertIn("first entry", text)

        second = self.run_cli(
            "update_task.py", "Test Task", "notes", "second entry", "--journal", "notes"
        )
        self.assertEqual(second.returncode, 0, second.stderr)
        text = path.read_text(encoding="utf-8")
        self.assertIn("first entry", text)
        self.assertIn("second entry", text)
        self.assertLess(text.index("first entry"), text.index("second entry"))

    def test_journal_name_traversal_refused(self):
        self.make_task()
        for name in ("../escape", "a/b", "bad name", ".."):
            with self.subTest(name=name):
                proc = self.run_cli(
                    "update_task.py", "Test Task", "notes", "text", "--journal", name
                )
                self.assertEqual(proc.returncode, 2)
                self.assertIn("ERROR:", proc.stderr)

    def test_missing_description_section_created(self):
        task = self.make_task(
            task_md="## Task\n\nTask body\n\n## Clarification Q&A\n\n"
        )
        proc = self.run_cli(
            "update_task.py", "Test Task", "description", "Words.", "--role", "orchestrator"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        text = (task / "task.md").read_text(encoding="utf-8")
        self.assertLess(text.index("### Description"), text.index("## Clarification Q&A"))
        self.assertIn("Words.", agentics.section_body(task, "description"))

    def test_missing_anchor_refused(self):
        self.make_task(task_md="# Notes\n\nNothing.\n")
        proc = self.run_cli(
            "update_task.py", "Test Task", "description", "Words.", "--role", "orchestrator"
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("## Task", proc.stderr)


class ArchiveTaskTests(FixtureCase):
    def write_directors(self, default="PRIMARY", names=("PRIMARY",)):
        path = self.fw / "user" / "directors.json"
        path.write_bytes(
            (json.dumps({"default": default, "directors": list(names)}, indent=2) + "\n").encode("utf-8")
        )

    def test_requires_director(self):
        self.make_task()
        proc = self.run_cli("archive_task.py", "Test Task", "--role", "worker")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("director", proc.stderr)

    def test_requires_final_status(self):
        task = self.make_task()
        before = (task / "task.md").read_bytes()
        proc = self.run_cli("archive_task.py", "Test Task", "--role", "director")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("DONE?", proc.stderr)
        self.assertEqual((task / "task.md").read_bytes(), before)
        self.assertNotIn(" - Sign-off: ", (task / "task.md").read_text(encoding="utf-8"))

    def test_archives_done_task(self):
        task = self.make_task()
        agentics.write_header_field(task, "DONE", "YES!")
        proc = self.run_cli("archive_task.py", "Test Task", "--role", "director")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertFalse(task.exists())
        self.assertTrue((self.fw / "archive" / "tasks" / "Test Task").is_dir())
        self.assertIn("archived Test Task ->", proc.stdout)
        self.assertRegex(proc.stdout, r"signed off: PRIMARY \(\d{4}-\d{2}-\d{2} \d{2}:\d{2}\)")
        archived = self.fw / "archive" / "tasks" / "Test Task" / "task.md"
        body = archived.read_text(encoding="utf-8")
        self.assertRegex(
            body, r"\d{4}-\d{2}-\d{2} \d{2}:\d{2} - Sign-off: PRIMARY"
        )

    def test_archives_failed_task(self):
        task = self.make_task()
        agentics.write_header_field(task, "DONE", "FAILED!")
        proc = self.run_cli("archive_task.py", "Test Task", "--role", "director")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue((self.fw / "archive" / "tasks" / "Test Task").is_dir())

    def test_destination_exists_refused(self):
        task = self.make_task()
        agentics.write_header_field(task, "DONE", "YES!")
        before = (task / "task.md").read_bytes()
        destination = self.fw / "archive" / "tasks" / "Test Task"
        destination.mkdir(parents=True)
        proc = self.run_cli("archive_task.py", "Test Task", "--role", "director")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("already exists", proc.stderr)
        self.assertTrue(task.is_dir())
        self.assertEqual((task / "task.md").read_bytes(), before)

    def test_director_flag_stamps_canonical_spelling(self):
        self.write_directors("PRIMARY", ("PRIMARY", "Alice"))
        task = self.make_task()
        agentics.write_header_field(task, "DONE", "YES!")
        proc = self.run_cli(
            "archive_task.py", "Test Task", "--role", "director", "--director", "alice"
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("signed off: Alice (", proc.stdout)
        body = (self.fw / "archive" / "tasks" / "Test Task" / "task.md").read_text(
            encoding="utf-8"
        )
        self.assertRegex(body, r"\d{4}-\d{2}-\d{2} \d{2}:\d{2} - Sign-off: Alice")
        self.assertNotIn("Sign-off: alice", body)

    def test_unknown_director_refused_without_stamp_or_move(self):
        self.write_directors("PRIMARY", ("PRIMARY", "Alice"))
        task = self.make_task()
        agentics.write_header_field(task, "DONE", "YES!")
        before = (task / "task.md").read_bytes()
        proc = self.run_cli(
            "archive_task.py", "Test Task", "--role", "director", "--director", "Ghost"
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("unknown director: Ghost", proc.stderr)
        self.assertIn("PRIMARY", proc.stderr)
        self.assertTrue(task.is_dir())
        self.assertEqual((task / "task.md").read_bytes(), before)
        self.assertFalse((self.fw / "archive" / "tasks" / "Test Task").exists())

    def test_old_task_without_heading_gets_sign_off_at_end(self):
        task = self.make_task(task_md=OLD_SHAPE_TASK)
        agentics.write_header_field(task, "DONE", "YES!")
        proc = self.run_cli("archive_task.py", "Test Task", "--role", "director")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        archived = self.fw / "archive" / "tasks" / "Test Task"
        body = (archived / "task.md").read_text(encoding="utf-8")
        self.assertEqual(1, body.count("## Director Sign-off"))
        self.assertLess(body.index("## Post-Task Follow Ups"), body.index("## Director Sign-off"))
        self.assertTrue(body.rstrip().endswith("Sign-off: PRIMARY"))
        sign_off_body = agentics.section_body(archived, "sign-off") or ""
        self.assertRegex(
            sign_off_body,
            r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2} - Sign-off: PRIMARY$",
        )

    def test_preexisting_sign_off_entry_refused_without_change(self):
        task_md = TEMPLATE_TASK + "2026-01-01 10:00 - Sign-off: PRIMARY\n"
        task = self.make_task(task_md=task_md)
        agentics.write_header_field(task, "DONE", "YES!")
        before = (task / "task.md").read_bytes()
        proc = self.run_cli("archive_task.py", "Test Task", "--role", "director")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("ERROR: task.md already carries a Director Sign-off entry", proc.stderr)
        self.assertTrue(task.is_dir())
        self.assertEqual((task / "task.md").read_bytes(), before)
        self.assertFalse((self.fw / "archive" / "tasks" / "Test Task").exists())

    def test_wrong_level_sign_off_heading_refused_without_change(self):
        task_md = TEMPLATE_TASK.replace("## Director Sign-off", "### Director Sign-off")
        task = self.make_task(task_md=task_md)
        agentics.write_header_field(task, "DONE", "YES!")
        before = (task / "task.md").read_bytes()
        proc = self.run_cli("archive_task.py", "Test Task", "--role", "director")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("ERROR:", proc.stderr)
        self.assertIn("H2", proc.stderr)
        self.assertTrue(task.is_dir())
        self.assertEqual((task / "task.md").read_bytes(), before)
        self.assertFalse((self.fw / "archive" / "tasks" / "Test Task").exists())

    def test_two_sign_off_headings_refused_without_change(self):
        task_md = TEMPLATE_TASK + "\n## Director Sign-off\n"
        task = self.make_task(task_md=task_md)
        agentics.write_header_field(task, "DONE", "YES!")
        before = (task / "task.md").read_bytes()
        proc = self.run_cli("archive_task.py", "Test Task", "--role", "director")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("ERROR:", proc.stderr)
        self.assertIn("Director Sign-off headings", proc.stderr)
        self.assertTrue(task.is_dir())
        self.assertEqual((task / "task.md").read_bytes(), before)
        self.assertFalse((self.fw / "archive" / "tasks" / "Test Task").exists())

    def test_move_failure_rolls_back_stamp_and_retry_stamps_once(self):
        task = self.make_task()
        agentics.write_header_field(task, "DONE", "YES!")
        before = (task / "task.md").read_bytes()
        blocker = self.fw / "archive" / "tasks"
        shutil.rmtree(blocker)
        blocker.write_bytes(b"blocker file\n")
        proc = self.run_cli("archive_task.py", "Test Task", "--role", "director")
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("ERROR: archive failed:", proc.stderr)
        self.assertIn("sign-off stamp rolled back", proc.stderr)
        self.assertTrue(task.is_dir())
        self.assertEqual((task / "task.md").read_bytes(), before)
        self.assertFalse((self.fw / "archive" / "tasks" / "Test Task").exists())

        blocker.unlink()
        blocker.mkdir()
        retry = self.run_cli("archive_task.py", "Test Task", "--role", "director")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        archived = self.fw / "archive" / "tasks" / "Test Task"
        self.assertTrue(archived.is_dir())
        body = (archived / "task.md").read_text(encoding="utf-8")
        self.assertEqual(body.count(" - Sign-off: PRIMARY"), 1)
        self.assertEqual(body.count("## Director Sign-off"), 1)

    def test_blocking_file_at_destination_refuses_and_retry_stamps_once(self):
        task = self.make_task()
        agentics.write_header_field(task, "DONE", "YES!")
        before = (task / "task.md").read_bytes()
        destination = self.fw / "archive" / "tasks" / "Test Task"
        destination.write_bytes(b"blocking file\n")
        proc = self.run_cli("archive_task.py", "Test Task", "--role", "director")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("ERROR:", proc.stderr)
        self.assertTrue(task.is_dir())
        self.assertEqual((task / "task.md").read_bytes(), before)

        destination.unlink()
        retry = self.run_cli("archive_task.py", "Test Task", "--role", "director")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        archived = self.fw / "archive" / "tasks" / "Test Task"
        body = (archived / "task.md").read_text(encoding="utf-8")
        self.assertEqual(body.count(" - Sign-off: PRIMARY"), 1)

    def test_env_director_stamps_known_director(self):
        self.write_directors("PRIMARY", ("PRIMARY", "Alice"))
        task = self.make_task()
        agentics.write_header_field(task, "DONE", "YES!")
        env = {
            key: value
            for key, value in os.environ.items()
            if key != "AGENTICS_DIRECTOR"
        }
        env["AGENTICS_DIRECTOR"] = " alice "
        proc = self.run_cli(
            "archive_task.py", "Test Task", "--role", "director", env=env
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("signed off: Alice (", proc.stdout)
        body = (self.fw / "archive" / "tasks" / "Test Task" / "task.md").read_text(
            encoding="utf-8"
        )
        self.assertRegex(body, r"\d{4}-\d{2}-\d{2} \d{2}:\d{2} - Sign-off: Alice")

    def test_env_director_unknown_refused_without_write(self):
        self.write_directors("PRIMARY", ("PRIMARY", "Alice"))
        task = self.make_task()
        agentics.write_header_field(task, "DONE", "YES!")
        before = (task / "task.md").read_bytes()
        env = {
            key: value
            for key, value in os.environ.items()
            if key != "AGENTICS_DIRECTOR"
        }
        env["AGENTICS_DIRECTOR"] = "Ghost"
        proc = self.run_cli(
            "archive_task.py", "Test Task", "--role", "director", env=env
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("ERROR: unknown director: Ghost", proc.stderr)
        self.assertIn("PRIMARY", proc.stderr)
        self.assertTrue(task.is_dir())
        self.assertEqual((task / "task.md").read_bytes(), before)
        self.assertFalse((self.fw / "archive" / "tasks" / "Test Task").exists())

    def test_director_flag_beats_env(self):
        self.write_directors("PRIMARY", ("PRIMARY", "Alice", "Bob"))
        task = self.make_task()
        agentics.write_header_field(task, "DONE", "YES!")
        env = {
            key: value
            for key, value in os.environ.items()
            if key != "AGENTICS_DIRECTOR"
        }
        env["AGENTICS_DIRECTOR"] = "alice"
        proc = self.run_cli(
            "archive_task.py",
            "Test Task",
            "--role",
            "director",
            "--director",
            "Bob",
            env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("signed off: Bob (", proc.stdout)
        body = (self.fw / "archive" / "tasks" / "Test Task" / "task.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("Sign-off: Bob", body)
        self.assertNotIn("Sign-off: Alice", body)

    def test_default_director_used_without_flag_or_env(self):
        self.write_directors("Dana", ("Dana", "PRIMARY"))
        task = self.make_task()
        agentics.write_header_field(task, "DONE", "YES!")
        proc = self.run_cli("archive_task.py", "Test Task", "--role", "director")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("signed off: Dana (", proc.stdout)
        body = (self.fw / "archive" / "tasks" / "Test Task" / "task.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("Sign-off: Dana", body)


class GitTests(unittest.TestCase):
    def test_framework_and_project_root(self):
        fake = HERE / "create_task.py"
        self.assertEqual(agentics.framework_root(fake), REAL_FW)
        self.assertEqual(agentics.project_root(fake), REAL_FW.parent)

    def test_is_git_repo_degrade(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(agentics.is_git_repo(tmp))

    @unittest.skipUnless(shutil.which("git"), "git is not available")
    def test_blob_hash_matches_git_hash_object(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "project"
            root.mkdir()
            sample = root / "sample.txt"
            sample.write_bytes(b"hello\r\nworld\n")
            subprocess.run(
                ["git", "init", "-q"], cwd=str(root), check=True, capture_output=True
            )
            expected = subprocess.run(
                ["git", "hash-object", "--no-filters", str(sample)],
                cwd=str(root),
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
            self.assertEqual(agentics.git_blob_hash(sample), expected)
            self.assertTrue(agentics.is_git_repo(root))


REFERENCE_MOD_JSON = """{
  "name": "sbox-automation",
  "target roles": [
\t{
\t\t"name": "critic",
\t\t"when to use": "when headfull visual confirmation is needed."
\t},
\t{
\t\t"name": "orchestrator",
\t\t"when to use": "when critic's headfull visual tests aren't completely confident."
\t}
  ],
  "Description": "Automating headfull task verification. See README.md for usage."
}
"""


def mod_document(name, roles=(("critic", "when the work needs a visual check."),), description="A demo mod."):
    return {
        "name": name,
        "target roles": [{"name": role, "when to use": clause} for role, clause in roles],
        "Description": description,
    }


class ModsTests(FixtureCase):
    """Discovery of user/mods/<name>/mod.json: listing, filtering, refusals."""

    def add_mod(self, name, payload):
        folder = self.fw / "user" / "mods" / name
        folder.mkdir(parents=True, exist_ok=True)
        text = payload if isinstance(payload, str) else json.dumps(payload)
        (folder / "mod.json").write_bytes(text.encode("utf-8"))
        return folder

    def label(self, name):
        return "user/mods/%s/mod.json" % name

    def assert_refused(self, name, payload, *needles):
        self.add_mod(name, payload)
        result = self.run_cli("mods.py")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(self.label(name), result.stderr)
        for needle in needles:
            self.assertIn(needle, result.stderr)
        return result

    def test_no_mods_directory_is_no_mods(self):
        result = self.run_cli("mods.py")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "no mods installed\n")

    def test_empty_mods_directory_is_no_mods(self):
        (self.fw / "user" / "mods").mkdir()
        result = self.run_cli("mods.py")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "no mods installed\n")

    def test_reference_mod_is_listed_with_its_role_lines(self):
        self.add_mod("sbox-automation", REFERENCE_MOD_JSON)
        result = self.run_cli("mods.py")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout,
            "mod: sbox-automation (user/mods/sbox-automation)\n"
            "  Description: Automating headfull task verification. See README.md for usage.\n"
            "  critic: when headfull visual confirmation is needed.\n"
            "  orchestrator: when critic's headfull visual tests aren't completely confident.\n",
        )

    def test_mods_are_listed_in_folder_order(self):
        self.add_mod("zeta", mod_document("zeta"))
        self.add_mod("alpha", mod_document("alpha"))
        result = self.run_cli("mods.py")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(result.stdout.index("mod: alpha"), result.stdout.index("mod: zeta"))

    def test_role_filter_keeps_only_targeted_mods(self):
        self.add_mod("alpha", mod_document("alpha", roles=[("critic", "for visual checks.")]))
        self.add_mod("beta", mod_document("beta", roles=[("worker", "for headless builds.")]))
        result = self.run_cli("mods.py", "--role", "critic")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("mod: alpha", result.stdout)
        self.assertNotIn("mod: beta", result.stdout)

    def test_role_filter_with_no_match_reports_none(self):
        self.add_mod("alpha", mod_document("alpha", roles=[("critic", "for visual checks.")]))
        result = self.run_cli("mods.py", "--role", "closer")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "no mods target role closer\n")

    def test_unknown_role_argument_is_refused(self):
        result = self.run_cli("mods.py", "--role", "reviewer")
        self.assertEqual(result.returncode, 2)
        self.assertIn("ERROR", result.stderr)

    def test_legacy_master_role_argument_is_refused(self):
        result = self.run_cli("mods.py", "--role", "master")
        self.assertEqual(result.returncode, 2)
        self.assertIn("ERROR", result.stderr)

    def test_unknown_key_is_refused(self):
        data = mod_document("demo")
        data["extra"] = "x"
        self.assert_refused("demo", data, 'unknown key "extra"')

    def test_missing_key_is_refused(self):
        data = mod_document("demo")
        del data["Description"]
        self.assert_refused("demo", data, 'missing key "Description"')

    def test_bad_role_name_is_refused(self):
        data = mod_document("demo", roles=[("reviewer", "for reviews.")])
        self.assert_refused("demo", data, '"name" must be one of')

    def test_name_folder_mismatch_is_refused(self):
        self.assert_refused("demo", mod_document("other"), 'but the folder is "demo"')

    def test_wrong_type_is_refused(self):
        data = mod_document("demo")
        data["target roles"] = "critic"
        self.assert_refused("demo", data, '"target roles" must be a list')

    def test_empty_target_roles_is_refused(self):
        self.assert_refused("demo", mod_document("demo", roles=[]), "must not be empty")

    def test_entry_without_both_keys_is_refused(self):
        data = mod_document("demo")
        data["target roles"] = [{"name": "critic"}]
        self.assert_refused("demo", data, 'is missing "when to use"')

    def test_invalid_json_is_refused(self):
        self.assert_refused("demo", "{ not json", "invalid JSON")

    def test_every_violation_is_reported(self):
        data = mod_document("demo")
        data["extra"] = "x"
        del data["name"]
        result = self.assert_refused("demo", data)
        self.assertIn('unknown key "extra"', result.stderr)
        self.assertIn('missing key "name"', result.stderr)

    def test_valid_mods_list_before_a_failure(self):
        self.add_mod("alpha", mod_document("alpha"))
        data = mod_document("beta")
        data["target roles"] = [{"name": "nobody", "when to use": "never."}]
        self.add_mod("beta", data)
        result = self.run_cli("mods.py")
        self.assertEqual(result.returncode, 2)
        self.assertIn("mod: alpha", result.stdout)
        self.assertNotIn("mod: beta", result.stdout)
        self.assertIn(self.label("beta"), result.stderr)


class HelpTests(unittest.TestCase):
    def test_each_command_answers_help(self):
        for script in ENGINE_FILES:
            if script in ("agentics.py", "agentics_directors.py"):
                continue
            with self.subTest(script=script):
                proc = subprocess.run(
                    [sys.executable, str(HERE / script), "--help"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                )
                self.assertEqual(proc.returncode, 0)
                self.assertIn("usage:", proc.stdout)

    def test_directors_and_set_channel_help_grammar(self):
        directors = subprocess.run(
            [sys.executable, str(HERE / "directors.py"), "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(directors.returncode, 0, directors.stderr)
        self.assertIn("usage: directors.py list", directors.stdout)
        self.assertIn("add NAME --role director", directors.stdout)
        self.assertIn("rename OLD NEW --role director", directors.stdout)

        add = subprocess.run(
            [sys.executable, str(HERE / "directors.py"), "add", "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(add.returncode, 0, add.stderr)
        self.assertIn("usage: directors.py add", add.stdout)

        channel = subprocess.run(
            [sys.executable, str(HERE / "set_channel.py"), "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(channel.returncode, 0, channel.stderr)
        self.assertIn("usage: set_channel.py NAME live|suspended", channel.stdout)
        self.assertIn("--role", channel.stdout)
        self.assertIn("--director", channel.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
