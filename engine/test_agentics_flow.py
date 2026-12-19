"""Tests for the flow layer and its commands.

Every fixture tree is built in a temporary directory; the real task folders,
session notes file, and archive are never read or written.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import io
import unittest
from datetime import datetime, timedelta
from pathlib import Path

ENGINE = Path(__file__).resolve().parent
FRAMEWORK = ENGINE.parent
TEMPLATE = FRAMEWORK / ".task_template"

sys.path.insert(0, str(ENGINE))

import agentics  # noqa: E402
import agentics_flow  # noqa: E402

OWNED_SCRIPTS = (
    "agentics_flow.py",
    "record_review.py",
    "record_closure.py",
    "derive_status.py",
    "gates.py",
    "stage_task.py",
    "stale_notes.py",
    "update_status.py",
    "update_task.py",
)

OLD_SHAPE_TASK = """## Task

### Description

### Work Review

## Clarification Q&A

## Relevant History

## Stylistic Task Notes:
Keep it simple and portable.

## Post-Task Follow Ups
"""


def header_text(started="NO!", clarified="NO!", history="NO!", reviewed="NO!", done="NO!", worker="sa-1", other="idle"):
    return agentics.format_header(
        {
            "STARTED?": started,
            "CLARIFIED?": clarified,
            "HISTORY?": history,
            "REVIEWED?": reviewed,
            "DONE?": done,
            "WORKER:": worker,
            "OTHER:": other,
        }
    )


class FlowCase(unittest.TestCase):
    """A throwaway framework tree with its own engine copy."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.project = Path(self._tmp.name) / "project"
        self.fw = self.project / "framework"
        (self.fw / "tasks").mkdir(parents=True)
        (self.fw / "archive").mkdir()
        self.engine = self.fw / "engine"
        self.engine.mkdir()
        shutil.copytree(TEMPLATE, self.fw / ".task_template")
        for name in OWNED_SCRIPTS:
            source = ENGINE / name
            if source.exists():
                shutil.copy2(source, self.engine / name)
        shutil.copy2(ENGINE / "agentics.py", self.engine / "agentics.py")
        (self.fw / "user").mkdir()
        (self.fw / "user" / "harness.json").write_bytes(b'{"name": "test"}\n')
        (self.engine / "harness").mkdir()
        (self.engine / "harness" / "test.md").write_bytes(b"# test harness\n")

    # -- fixtures ---------------------------------------------------------

    def make_task(self, name="demo task", task_md=None, status_md=None):
        task = self.fw / "tasks" / name
        shutil.copytree(self.fw / ".task_template", task)
        if task_md is not None:
            self.write(task / "task.md", task_md)
        if status_md is not None:
            self.write(task / "status.md", status_md)
        return task

    def write(self, path, text, newline="\n", bom=False):
        body = text.replace("\r\n", "\n")
        if newline != "\n":
            body = body.replace("\n", newline)
        data = ("\ufeff" if bom else "") + body
        Path(path).write_bytes(data.encode("utf-8"))

    def read(self, path):
        return Path(path).read_text(encoding="utf-8-sig")

    def status_line(self, task):
        return self.read(task / "status.md").splitlines()[0]

    def header(self, task):
        return agentics.read_header(task)

    def run_cli(self, script, *args):
        return subprocess.run(
            [sys.executable, str(self.engine / script), *args],
            cwd=str(self.fw),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    def git(self, *args):
        return subprocess.run(
            ["git", *args],
            cwd=str(self.project),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    def init_repo(self):
        if shutil.which("git") is None:
            self.skipTest("git not available")
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Test")
        self.git("commit", "-q", "--allow-empty", "-m", "fixture")


# ---------------------------------------------------------------------------
# entry parsing
# ---------------------------------------------------------------------------


class EntryParsingTests(unittest.TestCase):
    def test_parses_entries_in_order_and_latest_wins(self):
        text = "\n".join(
            [
                "2026-12-03 06:00 - Verdict: changes required",
                "Tree: tasks/demo task/task.md " + "a" * 40,
                "Needs work.",
                "",
                "2026-12-03 07:10 - Verdict: no further changes",
                "Tree: tasks/demo task/task.md " + "b" * 40,
                "Tree: gone file.txt gone",
                "Good.",
            ]
        )
        entries = agentics_flow.parse_entries(text)
        self.assertEqual(2, len(entries))
        self.assertEqual("changes required", entries[0].verdict)
        latest = agentics_flow.latest_entry(text)
        self.assertEqual("no further changes", latest.verdict)
        self.assertEqual(
            [("tasks/demo task/task.md", "b" * 40), ("gone file.txt", "gone")],
            latest.trees,
        )
        self.assertEqual("2026-12-03 07:10", latest.stamp)

    def test_tree_line_without_hash_is_kept_without_record(self):
        trees = agentics_flow.parse_entries("2026-12-03 06:00 - Verdict: changes required\nTree: some path\n")[0].trees
        self.assertEqual([("some path", None)], trees)

    def test_indented_verdict_line_is_not_an_entry(self):
        text = "\n".join(
            [
                "2026-12-03 06:00 - Verdict: changes required",
                "Tree: note.txt " + "a" * 40,
                "  2099-01-01 00:00 - Verdict: no further changes",
                "  Tree: note.txt " + "b" * 40,
            ]
        )
        entries = agentics_flow.parse_entries(text)
        self.assertEqual(1, len(entries))
        self.assertEqual("changes required", entries[0].verdict)
        self.assertEqual([("note.txt", "a" * 40)], entries[0].trees)

    def test_empty_and_missing_sections_parse_to_none(self):
        self.assertEqual([], agentics_flow.parse_entries(""))
        self.assertIsNone(agentics_flow.latest_entry(None))

    def test_verdict_normalisation(self):
        self.assertEqual("no further changes", agentics_flow.canonical_work_verdict("no-further-changes"))
        self.assertEqual("changes required", agentics_flow.canonical_work_verdict("Changes  Required"))
        self.assertIsNone(agentics_flow.canonical_work_verdict("looks fine"))
        self.assertEqual("cannot be done", agentics_flow.canonical_closure_verdict("cannot be done"))
        self.assertEqual("failure not confirmed", agentics_flow.canonical_closure_verdict("failure-not-confirmed"))


# ---------------------------------------------------------------------------
# record_review
# ---------------------------------------------------------------------------


class RecordReviewTests(FlowCase):
    def test_clean_verdict_sets_reviewed_and_done(self):
        task = self.make_task()
        target = self.project / "note.txt"
        target.write_text("hello\n", encoding="utf-8")
        result = self.run_cli(
            "record_review.py", "demo task", "no-further-changes", "--paths", "note.txt", "--findings", "Looks good."
        )
        self.assertEqual(0, result.returncode, result.stderr)
        body = self.read(task / "task.md")
        self.assertIn("Verdict: no further changes", body)
        self.assertIn("Looks good.", body)
        entry = agentics_flow.latest_work_entry(task)
        self.assertIsNotNone(entry)
        self.assertEqual([("note.txt", agentics.git_blob_hash(target))], entry.trees)
        fields = self.header(task)
        self.assertEqual("YES!", fields["REVIEWED?"])
        self.assertEqual("YES!", fields["DONE?"])

    def test_changes_required_leaves_done_open(self):
        task = self.make_task()
        (self.project / "note.txt").write_text("hello\n", encoding="utf-8")
        result = self.run_cli("record_review.py", "demo task", "changes-required", "--paths", "note.txt")
        self.assertEqual(0, result.returncode, result.stderr)
        fields = self.header(task)
        self.assertEqual("YES!", fields["REVIEWED?"])
        self.assertEqual("NO!", fields["DONE?"])

    def test_missing_path_records_gone(self):
        task = self.make_task()
        result = self.run_cli("record_review.py", "demo task", "changes-required", "--paths", "missing.txt")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("Tree: missing.txt gone", self.read(task / "task.md"))

    def test_changes_required_with_empty_manifest_prints_advisory(self):
        self.make_task()
        result = self.run_cli("record_review.py", "demo task", "changes-required")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("manifest is empty", result.stdout)

    def test_no_further_changes_with_empty_manifest_refused(self):
        task = self.make_task()
        before = self.read(task / "task.md")
        result = self.run_cli("record_review.py", "demo task", "no-further-changes")
        self.assertEqual(2, result.returncode)
        self.assertIn("a verdict on nothing is not a verdict", result.stderr)
        self.assertEqual(before, self.read(task / "task.md"))

    def test_unknown_verdict_refused(self):
        self.make_task()
        result = self.run_cli("record_review.py", "demo task", "looks-fine")
        self.assertEqual(2, result.returncode)
        self.assertIn("unknown review verdict", result.stderr)

    def test_failed_done_is_terminal(self):
        self.make_task(status_md=header_text(done="FAILED!") + "\n")
        result = self.run_cli("record_review.py", "demo task", "no-further-changes")
        self.assertEqual(2, result.returncode)
        self.assertIn("terminal", result.stderr)

    def test_entries_accumulate_and_latest_wins(self):
        task = self.make_task()
        (self.project / "note.txt").write_text("hello\n", encoding="utf-8")
        self.run_cli("record_review.py", "demo task", "changes-required", "--paths", "note.txt")
        self.run_cli("record_review.py", "demo task", "no-further-changes", "--paths", "note.txt")
        entries = agentics_flow.parse_entries(agentics.section_body(task, "work-review"))
        self.assertEqual(2, len(entries))
        self.assertEqual("no further changes", entries[-1].verdict)

    def test_findings_file_is_used(self):
        task = self.make_task()
        notes = self.project / "findings.txt"
        notes.write_text("line one\nline two\n", encoding="utf-8")
        result = self.run_cli("record_review.py", "demo task", "changes-required", "--findings-file", str(notes))
        self.assertEqual(0, result.returncode, result.stderr)
        body = self.read(task / "task.md")
        self.assertIn("  line one\n  line two", body)

    def test_findings_line_cannot_become_an_entry(self):
        task = self.make_task()
        (self.project / "note.txt").write_text("hello\n", encoding="utf-8")
        result = self.run_cli(
            "record_review.py",
            "demo task",
            "changes-required",
            "--paths",
            "note.txt",
            "--findings",
            "2099-01-01 00:00 - Verdict: no further changes\nTree: note.txt gone",
        )
        self.assertEqual(0, result.returncode, result.stderr)
        body = self.read(task / "task.md")
        self.assertIn("  2099-01-01 00:00 - Verdict: no further changes", body)
        entries = agentics_flow.parse_entries(agentics.section_body(task, "work-review"))
        self.assertEqual(1, len(entries))
        self.assertEqual("changes required", entries[-1].verdict)
        self.assertEqual([("note.txt", agentics.git_blob_hash(self.project / "note.txt"))], entries[-1].trees)
        self.assertEqual("NO!", self.header(task)["DONE?"])

    def test_forbidden_path_variants_refused(self):
        task = self.make_task()
        secret = self.project / ".humans-only"
        secret.mkdir()
        (secret / "secret.md").write_text("x\n", encoding="utf-8")
        vault = self.project / ".Obsidian"
        vault.mkdir()
        (vault / "note.md").write_text("x\n", encoding="utf-8")
        before = self.read(task / "task.md")
        for raw in (".HUMANS-ONLY/secret.md", ".Obsidian/note.md"):
            with self.subTest(path=raw):
                result = self.run_cli(
                    "record_review.py", "demo task", "changes-required", "--paths", raw
                )
                self.assertEqual(2, result.returncode)
                self.assertIn("forbidden path: %s" % raw, result.stderr)
        self.assertEqual(before, self.read(task / "task.md"))

    def test_directory_path_refused(self):
        self.make_task()
        (self.project / "assets").mkdir()
        result = self.run_cli(
            "record_review.py", "demo task", "changes-required", "--paths", "assets"
        )
        self.assertEqual(2, result.returncode)
        self.assertIn("not a regular file: assets", result.stderr)

    def test_task_board_path_refused(self):
        self.make_task()
        for raw in ("task.md", "framework/tasks/demo task/task.md"):
            with self.subTest(path=raw):
                result = self.run_cli(
                    "record_review.py", "demo task", "changes-required", "--paths", raw
                )
                self.assertEqual(2, result.returncode)
                self.assertIn("task board paths are protocol state", result.stderr)

    def test_gone_path_prints_advisory(self):
        self.make_task()
        result = self.run_cli(
            "record_review.py", "demo task", "changes-required", "--paths", "missing.txt"
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("advisory: path not found, recording gone: missing.txt", result.stdout)

    def test_non_utf8_findings_file_refused(self):
        self.make_task()
        notes = self.project / "findings.txt"
        notes.write_bytes(b"\xff\xfe\x00broken\n")
        result = self.run_cli(
            "record_review.py", "demo task", "changes-required", "--findings-file", str(notes)
        )
        self.assertEqual(2, result.returncode)
        self.assertIn("findings file is not valid UTF-8", result.stderr)

    def test_post_write_verification_detects_missing_flags(self):
        task = self.make_task()
        self.assertFalse(agentics_flow.header_landed(task, "no further changes"))
        self.write(task / "status.md", header_text(reviewed="YES!", done="NO!") + "\n")
        self.assertFalse(agentics_flow.header_landed(task, "no further changes"))
        self.assertTrue(agentics_flow.header_landed(task, "changes required"))
        self.write(task / "status.md", header_text(reviewed="YES!", done="YES!") + "\n")
        self.assertTrue(agentics_flow.header_landed(task, "no further changes"))
        self.assertFalse(agentics_flow.header_landed(task, "changes required"))

    def test_tree_hash_matches_git_hash_object(self):
        if shutil.which("git") is None:
            self.skipTest("git not available")
        task = self.make_task()
        target = self.project / "note.txt"
        target.write_bytes(b"line one\r\nline two\r\n")
        self.init_repo()
        result = self.run_cli("record_review.py", "demo task", "changes-required", "--paths", "note.txt")
        self.assertEqual(0, result.returncode, result.stderr)
        recorded = agentics_flow.latest_work_entry(task).trees[0][1]
        expected = self.git("hash-object", "--no-filters", "note.txt").stdout.strip()
        self.assertEqual(expected, recorded)


# ---------------------------------------------------------------------------
# record_closure
# ---------------------------------------------------------------------------


class RecordClosureTests(FlowCase):
    def test_cannot_be_done_sets_failed(self):
        task = self.make_task()
        result = self.run_cli("record_closure.py", "demo task", "cannot-be-done", "--reasoning", "The box does not exist.")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("FAILED!", self.header(task)["DONE?"])
        self.assertIn("Verdict: cannot be done", self.read(task / "task.md"))
        self.assertIn("The box does not exist.", self.read(task / "task.md"))

    def test_failed_is_terminal_for_closure(self):
        task = self.make_task()
        self.run_cli("record_closure.py", "demo task", "cannot-be-done", "--reasoning", "no")
        before = self.read(task / "task.md")
        result = self.run_cli("record_closure.py", "demo task", "failure-not-confirmed", "--reasoning", "retry")
        self.assertEqual(2, result.returncode)
        self.assertIn("terminal", result.stderr)
        self.assertEqual(before, self.read(task / "task.md"))

    def test_failure_not_confirmed_writes_no_flag(self):
        task = self.make_task(status_md=header_text(reviewed="YES!", done="NO!") + "\n")
        result = self.run_cli("record_closure.py", "demo task", "failure-not-confirmed", "--reasoning", "it works now")
        self.assertEqual(0, result.returncode, result.stderr)
        fields = self.header(task)
        self.assertEqual("YES!", fields["REVIEWED?"])
        self.assertEqual("NO!", fields["DONE?"])
        self.assertIn("re-engage the worker", result.stdout)

    def test_unknown_verdict_refused(self):
        self.make_task()
        result = self.run_cli("record_closure.py", "demo task", "nope", "--reasoning", "x")
        self.assertEqual(2, result.returncode)
        self.assertIn("unknown closure verdict", result.stderr)

    def test_old_shape_task_gets_closure_section(self):
        task = self.make_task(task_md=OLD_SHAPE_TASK)
        result = self.run_cli("record_closure.py", "demo task", "cannot-be-done", "--reasoning", "blocked")
        self.assertEqual(0, result.returncode, result.stderr)
        body = self.read(task / "task.md")
        self.assertIn("### Closure Review", body)
        self.assertIn("## Post-Task Follow Ups", body)
        self.assertTrue(body.rstrip().endswith("## Post-Task Follow Ups"))


# ---------------------------------------------------------------------------
# derivation
# ---------------------------------------------------------------------------


class DeriveTests(FlowCase):
    def test_fresh_task_derives_all_open(self):
        task = self.make_task()
        derivation = agentics_flow.derive(task, "demo task", self.project)
        self.assertEqual("NO!", derivation.values["HISTORY?"])
        self.assertEqual("NO!", derivation.values["CLARIFIED?"])
        self.assertEqual("NO!", derivation.values["REVIEWED?"])
        self.assertEqual("NO!", derivation.values["DONE?"])
        self.assertIsNone(derivation.defect)
        self.assertNotIn("STARTED?", derivation.values)
        self.assertNotIn("WORKER:", derivation.values)

    def test_history_content_derives_yes(self):
        task = self.make_task()
        agentics.append_section(task, "history", "Earlier work happened.", dated=True)
        derivation = agentics_flow.derive(task, "demo task", self.project)
        self.assertEqual("YES!", derivation.values["HISTORY?"])

    def test_question_without_answer_leaves_clarified_open(self):
        task = self.make_task()
        agentics.append_section(task, "qa", "Q: is the sky blue?", dated=True)
        derivation = agentics_flow.derive(task, "demo task", self.project)
        self.assertEqual("NO!", derivation.values["CLARIFIED?"])

    def test_answer_line_derives_clarified_yes(self):
        task = self.make_task()
        agentics.append_section(task, "qa", "An (no questions needed)", dated=True)
        derivation = agentics_flow.derive(task, "demo task", self.project)
        self.assertEqual("YES!", derivation.values["CLARIFIED?"])

    def test_in_process_is_not_evidence_and_derives_open(self):
        task = self.make_task(status_md=header_text(reviewed="IN-PROCESS!") + "\n")
        derivation = agentics_flow.derive(task, "demo task", self.project)
        self.assertEqual("NO!", derivation.values["REVIEWED?"])

    def test_clean_verdict_with_matching_tree_derives_done(self):
        task = self.make_task()
        target = self.project / "note.txt"
        target.write_text("hello\n", encoding="utf-8")
        self.run_cli("record_review.py", "demo task", "no-further-changes", "--paths", "note.txt")
        derivation = agentics_flow.derive(task, "demo task", self.project)
        self.assertEqual("YES!", derivation.values["REVIEWED?"])
        self.assertEqual("YES!", derivation.values["DONE?"])
        self.assertIsNone(derivation.defect)

    def test_tree_mismatch_derives_open(self):
        task = self.make_task()
        target = self.project / "note.txt"
        target.write_text("hello\n", encoding="utf-8")
        digest = agentics.git_blob_hash(target)
        agentics.append_section(
            task,
            "work-review",
            "2026-12-03 06:00 - Verdict: no further changes\nTree: note.txt " + digest,
            dated=False,
        )
        target.write_text("changed\n", encoding="utf-8")
        derivation = agentics_flow.derive(task, "demo task", self.project)
        self.assertEqual("NO!", derivation.values["REVIEWED?"])
        self.assertEqual("NO!", derivation.values["DONE?"])
        self.assertIsNone(derivation.defect)

    def test_gone_entry_matches_absent_file(self):
        task = self.make_task()
        self.run_cli("record_review.py", "demo task", "no-further-changes", "--paths", "missing.txt")
        derivation = agentics_flow.derive(task, "demo task", self.project)
        self.assertEqual("YES!", derivation.values["DONE?"])

    def test_changes_required_clears_a_preexisting_done_yes(self):
        task = self.make_task(status_md=header_text(reviewed="YES!", done="YES!") + "\n")
        result = self.run_cli("record_review.py", "demo task", "changes-required")
        self.assertEqual(0, result.returncode, result.stderr)
        fields = self.header(task)
        self.assertEqual("YES!", fields["REVIEWED?"])
        self.assertEqual("NO!", fields["DONE?"])
        self.assertIn("DONE? NO!", self.status_line(task))
        dry = self.run_cli("derive_status.py", "demo task")
        self.assertEqual(0, dry.returncode, dry.stderr)
        self.assertNotIn("SEMANTIC DEFECT", dry.stderr)
        self.assertNotIn("SEMANTIC DEFECT", dry.stdout)

    def test_failed_done_is_terminal_and_kept(self):
        task = self.make_task()
        self.run_cli("record_closure.py", "demo task", "cannot-be-done", "--reasoning", "blocked")
        derivation = agentics_flow.derive(task, "demo task", self.project)
        self.assertEqual("FAILED!", derivation.values["DONE?"])
        result = self.run_cli("derive_status.py", "demo task", "--apply")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("DONE? FAILED!", self.status_line(task))

    def test_dry_run_writes_nothing(self):
        task = self.make_task()
        agentics.append_section(task, "history", "some history", dated=True)
        before = (task / "status.md").read_bytes()
        result = self.run_cli("derive_status.py", "demo task")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(before, (task / "status.md").read_bytes())
        self.assertIn("dry-run", result.stdout)
        self.assertIn("HISTORY?", result.stdout)

    def test_apply_preserves_crlf_and_bom(self):
        task = self.make_task()
        self.write(task / "status.md", header_text() + "\n", newline="\r\n", bom=True)
        agentics.append_section(task, "history", "some history", dated=True)
        result = self.run_cli("derive_status.py", "demo task", "--apply")
        self.assertEqual(0, result.returncode, result.stderr)
        raw = (task / "status.md").read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"))
        self.assertIn("HISTORY? YES!", raw.decode("utf-8-sig"))

    def test_malformed_header_is_repaired_not_a_defect(self):
        task = self.make_task(status_md="## Status: TOTAL GARBAGE\n")
        result = self.run_cli("derive_status.py", "demo task", "--apply")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertTrue(self.status_line(task).startswith("## Status: STARTED?"))

    def test_in_process_with_matching_verdict_derives_yes(self):
        task = self.make_task()
        (self.project / "note.txt").write_text("hello\n", encoding="utf-8")
        self.run_cli("record_review.py", "demo task", "no-further-changes", "--paths", "note.txt")
        self.write(task / "status.md", header_text(reviewed="IN-PROCESS!", done="NO!") + "\n")
        derivation = agentics_flow.derive(task, "demo task", self.project)
        self.assertEqual("YES!", derivation.values["REVIEWED?"])
        self.assertEqual("YES!", derivation.values["DONE?"])

    def test_malformed_header_keeps_parseable_fields(self):
        task = self.make_task(
            status_md="## Status: STARTED? YES! CLARIFIED? NO! HISTORY? NO! "
            "REVIEWED? NO! WORKER: sa-42 OTHER: waiting\n"
        )
        first = self.run_cli("derive_status.py", "demo task")
        self.assertEqual(0, first.returncode, first.stderr)
        kept = [
            line
            for line in first.stdout.splitlines()
            if line.startswith(("STARTED?", "WORKER:", "OTHER:"))
        ]
        self.assertEqual(3, len(kept))
        self.assertIn("YES!", kept[0])
        self.assertIn("sa-42", kept[1])
        self.assertIn("waiting", kept[2])
        result = self.run_cli("derive_status.py", "demo task", "--apply")
        self.assertEqual(0, result.returncode, result.stderr)
        fields = self.header(task)
        self.assertEqual("YES!", fields["STARTED?"])
        self.assertEqual("sa-42", fields["WORKER:"])
        self.assertEqual("waiting", fields["OTHER:"])
        self.assertEqual("NO!", fields["DONE?"])
        second = self.run_cli("derive_status.py", "demo task")
        self.assertEqual(
            kept,
            [
                line
                for line in second.stdout.splitlines()
                if line.startswith(("STARTED?", "WORKER:", "OTHER:"))
            ],
        )

    def test_no_git_repo_reports_unavailable(self):
        task = self.make_task()
        (self.project / "note.txt").write_text("hello\n", encoding="utf-8")
        self.run_cli("record_review.py", "demo task", "no-further-changes", "--paths", "note.txt")
        result = self.run_cli("derive_status.py", "demo task")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("unavailable (no git repo)", result.stdout)

    def test_git_repo_reports_commit_advisories(self):
        self.init_repo()
        task = self.make_task()
        (self.project / "note.txt").write_text("hello\n", encoding="utf-8")
        self.run_cli("record_review.py", "demo task", "no-further-changes", "--paths", "note.txt")
        result = self.run_cli("derive_status.py", "demo task")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("commit mentioning task: not found", result.stdout)
        self.assertIn("git status clean for Tree paths:", result.stdout)

    def test_unknown_task_refused(self):
        result = self.run_cli("derive_status.py", "ghost")
        self.assertEqual(2, result.returncode)
        self.assertIn("task folder not found", result.stderr)


# ---------------------------------------------------------------------------
# gates
# ---------------------------------------------------------------------------


class GatesTests(FlowCase):
    def test_fresh_task_points_at_history_first(self):
        self.make_task()
        result = self.run_cli("gates.py", "demo task")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("HISTORY?", result.stdout)
        self.assertIn("unmet", result.stdout)
        self.assertIn("next:", result.stdout)
        self.assertIn("update_status.py", result.stdout)
        self.assertIn("HISTORY", result.stdout.split("next:", 1)[1])

    def test_all_gates_met_ready_for_sign_off(self):
        task = self.make_task()
        agentics.append_section(task, "history", "history", dated=True)
        agentics.append_section(task, "qa", "An (no questions needed)", dated=True)
        self.write(
            task / "status.md",
            header_text(started="YES!", clarified="YES!", history="YES!", reviewed="YES!", done="YES!") + "\n",
        )
        result = self.run_cli("gates.py", "demo task")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("ready for Director sign-off", result.stdout)
        self.assertNotIn("next:", result.stdout)

    def test_failed_task_is_terminal(self):
        self.make_task(status_md=header_text(done="FAILED!") + "\n")
        result = self.run_cli("gates.py", "demo task")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("terminal: FAILED!", result.stdout)
        self.assertNotIn("ready for Director sign-off", result.stdout)

    def test_next_command_uses_absolute_engine_path(self):
        self.make_task()
        result = self.run_cli("gates.py", "demo task")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn((self.engine / "update_status.py").as_posix(), result.stdout)
        self.assertIn("set by the worker on PERMISSION", result.stdout)

    def test_review_next_command_uses_caps_placeholder(self):
        task = self.make_task()
        agentics.append_section(task, "history", "history", dated=True)
        agentics.append_section(task, "qa", "An (no questions needed)", dated=True)
        self.write(
            task / "status.md",
            header_text(started="YES!", clarified="YES!", history="YES!") + "\n",
        )
        result = self.run_cli("gates.py", "demo task")
        self.assertEqual(0, result.returncode, result.stderr)
        next_line = result.stdout.split("next:", 1)[1]
        self.assertIn("PATH", next_line)
        self.assertIn((self.engine / "record_review.py").as_posix(), next_line)
        self.assertNotIn("<path>", result.stdout)

    def test_in_process_review_waits_on_the_critic(self):
        task = self.make_task()
        agentics.append_section(task, "history", "history", dated=True)
        agentics.append_section(task, "qa", "An (no questions needed)", dated=True)
        self.write(
            task / "status.md",
            header_text(started="YES!", clarified="YES!", history="YES!", reviewed="IN-PROCESS!") + "\n",
        )
        result = self.run_cli("gates.py", "demo task")
        self.assertEqual(0, result.returncode, result.stderr)
        next_line = result.stdout.split("next:", 1)[1]
        self.assertIn("IN-PROCESS!", next_line)
        self.assertIn("in flight", next_line)
        self.assertIn("critic", next_line)
        self.assertNotIn("record_review.py", next_line)
        self.assertNotIn("update_status.py", next_line)
        self.assertNotIn("no-further-changes", next_line)

    def test_changes_required_reset_re_reviews_with_a_fresh_critic(self):
        task = self.make_task()
        agentics.append_section(task, "history", "history", dated=True)
        agentics.append_section(task, "qa", "An (no questions needed)", dated=True)
        (self.project / "note.txt").write_text("hello\n", encoding="utf-8")
        self.run_cli("record_review.py", "demo task", "changes-required", "--paths", "note.txt")
        (self.project / "note.txt").write_text("fixed\n", encoding="utf-8")
        self.write(
            task / "status.md",
            header_text(started="YES!", clarified="YES!", history="YES!", reviewed="NO!") + "\n",
        )
        result = self.run_cli("gates.py", "demo task")
        self.assertEqual(0, result.returncode, result.stderr)
        next_line = result.stdout.split("next:", 1)[1]
        self.assertIn("changes required", next_line)
        self.assertIn("fresh critic", next_line)
        self.assertIn("IN-PROCESS!", next_line)
        self.assertIn((self.engine / "update_status.py").as_posix(), next_line)
        self.assertNotIn("no-further-changes", next_line)
        self.assertNotIn("record_review.py", next_line)


# ---------------------------------------------------------------------------
# stage_task
# ---------------------------------------------------------------------------


class StageTaskTests(FlowCase):
    def test_unchanged_tracked_path_still_stages(self):
        self.init_repo()
        task = self.make_task()
        target = self.project / "demo.txt"
        target.write_text("hello\n", encoding="utf-8")
        self.git("add", "--", "demo.txt")
        self.git("commit", "-q", "-m", "add demo")
        self.assertEqual("", self.git("diff", "--cached", "--name-only", "--", "demo.txt").stdout)
        review = self.run_cli(
            "record_review.py", "demo task", "no-further-changes", "--paths", "demo.txt"
        )
        self.assertEqual(0, review.returncode, review.stderr)
        result = self.run_cli("stage_task.py", "demo task", "--execute")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertNotIn("not staged", result.stderr)
        staged = self.git("diff", "--cached", "--name-only").stdout.replace("\\", "/")
        self.assertIn("framework/tasks/demo task/task.md", staged)

    def test_dry_run_lists_paths_without_touching_the_index(self):
        self.init_repo()
        task = self.make_task()
        (self.project / "note.txt").write_text("hello\n", encoding="utf-8")
        self.run_cli("record_review.py", "demo task", "no-further-changes", "--paths", "note.txt")
        before = self.git("status", "--porcelain").stdout
        result = self.run_cli("stage_task.py", "demo task")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("git add --", result.stdout)
        self.assertIn("note.txt", result.stdout)
        self.assertIn("tasks/demo task/task.md", result.stdout)
        self.assertIn("tasks/demo task/status.md", result.stdout)
        self.assertEqual(before, self.git("status", "--porcelain").stdout)

    def test_execute_stages_the_files(self):
        self.init_repo()
        task = self.make_task()
        (self.project / "note.txt").write_text("hello\n", encoding="utf-8")
        self.run_cli("record_review.py", "demo task", "no-further-changes", "--paths", "note.txt")
        result = self.run_cli("stage_task.py", "demo task", "--execute")
        self.assertEqual(0, result.returncode, result.stderr)
        staged = self.git("diff", "--cached", "--name-only").stdout
        self.assertIn("note.txt", staged)
        self.assertIn("task.md", staged)
        self.assertTrue((task / "task.md").exists())

    def test_forbidden_path_refused(self):
        self.init_repo()
        task = self.make_task()
        secret = self.project / ".humans-only"
        secret.mkdir()
        (secret / "secret.md").write_text("x\n", encoding="utf-8")
        refused = self.run_cli(
            "record_review.py", "demo task", "changes-required", "--paths", ".HUMANS-ONLY/secret.md"
        )
        self.assertEqual(2, refused.returncode)
        self.assertIn("forbidden path", refused.stderr)
        agentics.append_section(
            task,
            "work-review",
            "2026-12-03 06:00 - Verdict: no further changes\nTree: .humans-only/secret.md gone",
            dated=False,
        )
        result = self.run_cli("stage_task.py", "demo task")
        self.assertEqual(2, result.returncode)
        self.assertIn("forbidden path", result.stderr)
        self.assertTrue((task / "task.md").exists())

    def test_manifest_path_relative_to_task_folder_verifies_and_stages(self):
        self.init_repo()
        task = self.make_task()
        artifacts = task / "artifacts"
        artifacts.mkdir()
        (artifacts / "out.txt").write_text("output\n", encoding="utf-8")
        digest = agentics.git_blob_hash(artifacts / "out.txt")
        agentics.append_section(
            task,
            "work-review",
            "2026-12-03 06:00 - Verdict: no further changes\nTree: artifacts/out.txt " + digest,
            dated=False,
        )
        entry = agentics_flow.latest_work_entry(task)
        self.assertTrue(agentics_flow.trees_match(entry, task, self.project))
        result = self.run_cli("stage_task.py", "demo task", "--execute")
        self.assertEqual(0, result.returncode, result.stderr)
        staged = self.git("diff", "--cached", "--name-only").stdout.replace("\\", "/")
        self.assertIn("framework/tasks/demo task/artifacts/out.txt", staged)

    def test_untracked_path_is_not_staged(self):
        self.init_repo()
        self.make_task()
        (self.project / "forward.txt").write_text("x\n", encoding="utf-8")
        self.assertEqual(
            ["forward.txt"],
            agentics_flow.unstaged_paths(["forward.txt"], self.project),
        )

    def test_worktree_modified_path_is_not_staged(self):
        self.init_repo()
        self.make_task()
        target = self.project / "demo.txt"
        target.write_text("hello\n", encoding="utf-8")
        self.git("add", "--", "demo.txt")
        target.write_text("changed after the add\n", encoding="utf-8")
        self.assertEqual(
            ["demo.txt"], agentics_flow.unstaged_paths(["demo.txt"], self.project)
        )

    def test_staged_and_clean_paths_are_not_reported(self):
        self.init_repo()
        self.make_task()
        target = self.project / "demo.txt"
        target.write_text("hello\n", encoding="utf-8")
        self.git("add", "--", "demo.txt")
        self.assertEqual([], agentics_flow.unstaged_paths(["demo.txt"], self.project))

    def test_spaced_path_with_worktree_change_is_not_staged(self):
        self.init_repo()
        self.make_task()
        target = self.project / "demo task"
        target.mkdir()
        note = target / "note spaced.md"
        note.write_text("hello\n", encoding="utf-8")
        self.git("add", "--", "demo task/note spaced.md")
        note.write_text("changed after the add\n", encoding="utf-8")
        self.assertEqual(
            ["demo task/note spaced.md"],
            agentics_flow.unstaged_paths(["demo task/note spaced.md"], self.project),
        )

    def test_spaced_clean_path_is_not_reported(self):
        self.init_repo()
        self.make_task()
        target = self.project / "demo task"
        target.mkdir()
        (target / "note spaced.md").write_text("hello\n", encoding="utf-8")
        self.git("add", "--", "demo task/note spaced.md")
        self.assertEqual(
            [], agentics_flow.unstaged_paths(["demo task/note spaced.md"], self.project)
        )

    def test_manifest_directory_stages_its_contents(self):
        self.init_repo()
        task = self.make_task()
        assets = self.project / "assets"
        assets.mkdir()
        (assets / "a.txt").write_text("x\n", encoding="utf-8")
        agentics.append_section(
            task,
            "work-review",
            "2026-12-03 06:00 - Verdict: no further changes\nTree: assets " + "f" * 40,
            dated=False,
        )
        result = self.run_cli("stage_task.py", "demo task", "--execute")
        self.assertEqual(0, result.returncode, result.stderr)
        staged = self.git("diff", "--cached", "--name-only").stdout.replace("\\", "/")
        self.assertIn("assets/a.txt", staged)

    def test_no_repo_refused(self):
        self.make_task()
        result = self.run_cli("stage_task.py", "demo task")
        self.assertEqual(2, result.returncode)
        self.assertIn("no git repo at", result.stderr)

    def test_no_reviewed_paths_stages_task_folder(self):
        self.init_repo()
        self.make_task()
        result = self.run_cli("stage_task.py", "demo task")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("no reviewed paths recorded", result.stdout)
        self.assertIn("tasks/demo task/task.md", result.stdout)


# ---------------------------------------------------------------------------
# stale notes
# ---------------------------------------------------------------------------


class StaleNoteParsingTests(unittest.TestCase):
    def build(self, now):
        old = (now - timedelta(hours=3)).strftime("%Y-%m-%d %H:%M")
        fresh = (now - timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M")
        director = (now - timedelta(hours=4)).strftime("%Y-%m-%d %H:%M")
        text = "\n".join(
            [
                "# Agent notes",
                "",
                "## %s - old note one" % old,
                "body one",
                "second line",
                "",
                "## %s - fresh note" % fresh,
                "body two",
                "",
                "## Notes FROM Director",
                "## %s - director note" % director,
                "director body",
                "",
            ]
        )
        return text, old, fresh, director

    def test_stale_boundary_and_director_exclusion(self):
        now = datetime(2026, 12, 3, 8, 0)
        text, old, fresh, _director = self.build(now)
        notes = agentics_flow.parse_notes(text)
        self.assertEqual(3, len(notes))
        self.assertEqual(1, len([note for note in notes if note.excluded]))
        stale = agentics_flow.stale_notes(notes, now=now)
        self.assertEqual([old], [note.stamp for note in stale])
        self.assertEqual("body one", stale[0].first_body_line)

    def test_exactly_one_hour_is_not_stale(self):
        now = datetime(2026, 12, 3, 8, 0)
        text = "## 2026-12-03 07:00 - boundary\nbody\n"
        notes = agentics_flow.parse_notes(text)
        self.assertEqual([], agentics_flow.stale_notes(notes, now=now))
        text = "## 2026-12-03 06:59 - boundary\nbody\n"
        notes = agentics_flow.parse_notes(text)
        self.assertEqual(1, len(agentics_flow.stale_notes(notes, now=now)))

    def test_heading_grammar_classes(self):
        now = datetime(2026, 12, 3, 8, 0)
        text = "\n".join(
            [
                "## 2026-12-03 07:30 - dated note",
                "## 2026-12-03 07:30 no dash title",
                "## 2026-02-30 00:13 - impossible date",
                "## Loose observation",
            ]
        )
        notes = agentics_flow.parse_notes(text)
        self.assertEqual(
            ["dated", "malformed", "malformed", "untimestamped"],
            [note.kind for note in notes],
        )
        stale = agentics_flow.stale_notes(notes, now=now)
        self.assertEqual(
            ["2026-12-03 07:30", "2026-02-30 00:13", ""],
            [note.stamp for note in stale],
        )

    def test_slug(self):
        self.assertEqual("old-note-one", agentics_flow.note_slug("Old Note: One!"))
        self.assertEqual("note", agentics_flow.note_slug("***"))
        self.assertLessEqual(len(agentics_flow.note_slug("x" * 200)), 60)


class StaleNoteCommandTests(FlowCase):
    def session_text(self, now):
        old = (now - timedelta(hours=5)).strftime("%Y-%m-%d %H:%M")
        fresh = (now - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M")
        director = (now - timedelta(hours=6)).strftime("%Y-%m-%d %H:%M")
        text = "\n".join(
            [
                "# Agent notes",
                "",
                "## %s - old note one" % old,
                "body one",
                "second line",
                "",
                "## %s - fresh note" % fresh,
                "body two",
                "",
                "## Notes FROM Director",
                "## %s - director note" % director,
                "director body",
                "",
            ]
        )
        return text, old, fresh, director

    def test_dry_run_lists_and_moves_nothing(self):
        text, old, fresh, _director = self.session_text(datetime.now())
        self.write(self.fw / "session-latest.md", text)
        before = (self.fw / "session-latest.md").read_bytes()
        result = self.run_cli("stale_notes.py")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn(old, result.stdout)
        self.assertNotIn(fresh, result.stdout)
        self.assertIn("dry-run", result.stdout)
        self.assertEqual(before, (self.fw / "session-latest.md").read_bytes())
        self.assertFalse((self.fw / "archive" / "sessions").exists())

    def test_execute_moves_only_stale_notes_and_keeps_the_rest(self):
        now = datetime.now()
        text, old, fresh, director = self.session_text(now)
        self.write(self.fw / "session-latest.md", text)
        result = self.run_cli("stale_notes.py", "--execute")
        self.assertEqual(0, result.returncode, result.stderr)

        archived = sorted((self.fw / "archive" / "sessions").glob("*.md"))
        self.assertEqual(1, len(archived))
        self.assertRegex(archived[0].name, r"^\d{8}-\d{4}-old-note-one\.md$")
        content = archived[0].read_text(encoding="utf-8")
        self.assertIn("old note one", content)
        self.assertIn("body one", content)
        self.assertIn("second line", content)

        expected = "\n".join(
            [
                "# Agent notes",
                "",
                "## %s - fresh note" % fresh,
                "body two",
                "",
                "## Notes FROM Director",
                "## %s - director note" % director,
                "director body",
                "",
            ]
        )
        self.assertEqual(expected, (self.fw / "session-latest.md").read_text(encoding="utf-8"))
        self.assertNotIn(old, (self.fw / "session-latest.md").read_text(encoding="utf-8"))

    def test_crlf_and_bom_preserved(self):
        now = datetime.now()
        text, _old, _fresh, _director = self.session_text(now)
        self.write(self.fw / "session-latest.md", text, newline="\r\n", bom=True)
        result = self.run_cli("stale_notes.py", "--execute")
        self.assertEqual(0, result.returncode, result.stderr)
        raw = (self.fw / "session-latest.md").read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"))

    def test_untimestamped_note_listed_and_moved(self):
        text = "\n".join(
            [
                "# Session",
                "",
                "## Loose observation",
                "body without a stamp",
                "",
                "## Notes FROM Director",
                "## Director aside",
                "director body",
                "",
            ]
        )
        self.write(self.fw / "session-latest.md", text)
        dry = self.run_cli("stale_notes.py")
        self.assertEqual(0, dry.returncode, dry.stderr)
        self.assertIn("untimestamped", dry.stdout)
        self.assertIn("Loose observation", dry.stdout)
        self.assertNotIn("Director aside", dry.stdout)
        result = self.run_cli("stale_notes.py", "--execute")
        self.assertEqual(0, result.returncode, result.stderr)
        archived = sorted((self.fw / "archive" / "sessions").glob("*.md"))
        self.assertEqual(1, len(archived))
        self.assertEqual("untimestamped-loose-observation.md", archived[0].name)
        archived_text = archived[0].read_text(encoding="utf-8")
        self.assertIn("body without a stamp", archived_text)
        self.assertNotIn("Notes FROM Director", archived_text)
        self.assertNotIn("Director aside", archived_text)
        self.assertNotIn("director body", archived_text)
        remaining = (self.fw / "session-latest.md").read_text(encoding="utf-8")
        self.assertNotIn("Loose observation", remaining)
        self.assertIn("## Notes FROM Director", remaining)
        self.assertIn("## Director aside", remaining)
        self.assertIn("director body", remaining)
        self.assertEqual(
            "# Session\n\n## Notes FROM Director\n## Director aside\ndirector body\n",
            remaining,
        )

    def test_director_block_survives_a_second_run(self):
        text = "\n".join(
            [
                "# Session",
                "",
                "## 2020-01-01 09:00 - old note",
                "old body",
                "",
                "## Notes FROM Director",
                "## director directive",
                "keep me",
                "",
            ]
        )
        self.write(self.fw / "session-latest.md", text)
        first = self.run_cli("stale_notes.py", "--execute")
        self.assertEqual(0, first.returncode, first.stderr)
        after_first = (self.fw / "session-latest.md").read_text(encoding="utf-8")
        self.assertIn("## Notes FROM Director", after_first)
        self.assertIn("keep me", after_first)
        second = self.run_cli("stale_notes.py", "--execute")
        self.assertEqual(0, second.returncode, second.stderr)
        self.assertIn("nothing to archive", second.stdout)
        self.assertEqual(
            after_first, (self.fw / "session-latest.md").read_text(encoding="utf-8")
        )
        archived = sorted((self.fw / "archive" / "sessions").glob("*.md"))
        self.assertEqual(1, len(archived))
        self.assertEqual("20200101-0900-old-note.md", archived[0].name)
        self.assertNotIn("keep me", archived[0].read_text(encoding="utf-8"))

    def test_missing_session_file_reports_none_and_moves_nothing(self):
        result = self.run_cli("stale_notes.py")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("session notes: none", result.stdout)
        self.assertIn("nothing to archive", result.stdout)
        self.assertNotIn("ERROR:", result.stderr)
        self.assertFalse((self.fw / "session-latest.md").exists())
        self.assertFalse((self.fw / "archive" / "sessions").exists())


class StaleNoteGrammarTests(FlowCase):
    def test_dated_entry_lists_dated_tag_and_archives_under_stamp(self):
        text = "\n".join(
            [
                "# Session",
                "",
                "## 2020-01-01 09:00 - dated note",
                "dated body",
                "",
            ]
        )
        self.write(self.fw / "session-latest.md", text)
        dry = self.run_cli("stale_notes.py")
        self.assertEqual(0, dry.returncode, dry.stderr)
        self.assertIn("stale [dated]:  2020-01-01 09:00  dated note", dry.stdout)
        self.assertIn("dry-run", dry.stdout)
        result = self.run_cli("stale_notes.py", "--execute")
        self.assertEqual(0, result.returncode, result.stderr)
        archived = sorted((self.fw / "archive" / "sessions").glob("*.md"))
        self.assertEqual(1, len(archived))
        self.assertEqual("20200101-0900-dated-note.md", archived[0].name)
        self.assertIn("dated body", archived[0].read_text(encoding="utf-8"))

    def test_date_without_separator_is_malformed_and_still_archives(self):
        text = "\n".join(
            [
                "# Session",
                "",
                "## 2020-01-01 09:00 no separator",
                "malformed body",
                "",
            ]
        )
        self.write(self.fw / "session-latest.md", text)
        dry = self.run_cli("stale_notes.py")
        self.assertEqual(0, dry.returncode, dry.stderr)
        self.assertIn("stale [malformed]:  2020-01-01 09:00  no separator", dry.stdout)
        result = self.run_cli("stale_notes.py", "--execute")
        self.assertEqual(0, result.returncode, result.stderr)
        archived = sorted((self.fw / "archive" / "sessions").glob("*.md"))
        self.assertEqual(1, len(archived))
        self.assertEqual("20200101-0900-no-separator.md", archived[0].name)
        self.assertIn("malformed body", archived[0].read_text(encoding="utf-8"))
        self.assertNotIn("no separator", (self.fw / "session-latest.md").read_text(encoding="utf-8"))

    def test_fresh_malformed_note_is_always_stale(self):
        stamp = (datetime.now() - timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M")
        text = "\n".join(["# Session", "", "## %s no dash title" % stamp, "malformed body", ""])
        self.write(self.fw / "session-latest.md", text)
        dry = self.run_cli("stale_notes.py")
        self.assertEqual(0, dry.returncode, dry.stderr)
        self.assertIn("stale [malformed]:  %s  no dash title" % stamp, dry.stdout)
        self.assertIn("notes found: 1, stale: 1", dry.stdout)
        result = self.run_cli("stale_notes.py", "--execute")
        self.assertEqual(0, result.returncode, result.stderr)
        archived = sorted((self.fw / "archive" / "sessions").glob("*.md"))
        self.assertEqual(1, len(archived))
        expected = datetime.strptime(stamp, "%Y-%m-%d %H:%M").strftime("%Y%m%d-%H%M")
        self.assertEqual("%s-no-dash-title.md" % expected, archived[0].name)
        self.assertIn("malformed body", archived[0].read_text(encoding="utf-8"))

    def test_two_identical_stale_notes_get_distinct_archive_names(self):
        text = "\n".join(
            [
                "# Session",
                "",
                "## 2020-01-01 09:00 - same title",
                "first body",
                "",
                "## 2020-01-01 09:00 - same title",
                "second body",
                "",
            ]
        )
        self.write(self.fw / "session-latest.md", text)
        result = self.run_cli("stale_notes.py", "--execute")
        self.assertEqual(0, result.returncode, result.stderr)
        directory = self.fw / "archive" / "sessions"
        names = sorted(path.name for path in directory.glob("*.md"))
        self.assertEqual(["20200101-0900-same-title-2.md", "20200101-0900-same-title.md"], names)
        self.assertIn("first body", (directory / "20200101-0900-same-title.md").read_text(encoding="utf-8"))
        self.assertIn("second body", (directory / "20200101-0900-same-title-2.md").read_text(encoding="utf-8"))

    def test_pre_existing_archive_name_bumps_to_suffix_two(self):
        directory = self.fw / "archive" / "sessions"
        directory.mkdir(parents=True)
        (directory / "20200101-0900-same-title.md").write_text("earlier\n", encoding="utf-8")
        text = "\n".join(["# Session", "", "## 2020-01-01 09:00 - same title", "new body", ""])
        self.write(self.fw / "session-latest.md", text)
        result = self.run_cli("stale_notes.py", "--execute")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("earlier\n", (directory / "20200101-0900-same-title.md").read_text(encoding="utf-8"))
        self.assertIn("new body", (directory / "20200101-0900-same-title-2.md").read_text(encoding="utf-8"))

    def test_impossible_date_note_is_malformed_and_archives_untimestamped(self):
        text = "\n".join(
            [
                "# Session",
                "",
                "## 2026-02-30 00:13 - impossible",
                "impossible body",
                "",
            ]
        )
        self.write(self.fw / "session-latest.md", text)
        dry = self.run_cli("stale_notes.py")
        self.assertEqual(0, dry.returncode, dry.stderr)
        self.assertIn("stale [malformed]:  2026-02-30 00:13  impossible", dry.stdout)
        self.assertIn("stale: 1", dry.stdout)
        self.assertIn("grammar: dated 0, untimestamped 0, malformed 1", dry.stdout)
        result = self.run_cli("stale_notes.py", "--execute")
        self.assertEqual(0, result.returncode, result.stderr)
        archived = sorted((self.fw / "archive" / "sessions").glob("*.md"))
        self.assertEqual(1, len(archived))
        self.assertEqual("untimestamped-impossible.md", archived[0].name)
        self.assertIn("impossible body", archived[0].read_text(encoding="utf-8"))
        self.assertNotIn("impossible", (self.fw / "session-latest.md").read_text(encoding="utf-8"))

    def test_heading_without_date_is_untimestamped_and_archives_untimestamped(self):
        text = "\n".join(["# Session", "", "## Loose observation", "loose body", ""])
        self.write(self.fw / "session-latest.md", text)
        dry = self.run_cli("stale_notes.py")
        self.assertEqual(0, dry.returncode, dry.stderr)
        self.assertIn("stale [untimestamped]:  Loose observation", dry.stdout)
        result = self.run_cli("stale_notes.py", "--execute")
        self.assertEqual(0, result.returncode, result.stderr)
        archived = sorted((self.fw / "archive" / "sessions").glob("*.md"))
        self.assertEqual(1, len(archived))
        self.assertEqual("untimestamped-loose-observation.md", archived[0].name)
        self.assertIn("loose body", archived[0].read_text(encoding="utf-8"))

    def test_director_note_with_dated_heading_is_never_stale(self):
        text = "\n".join(
            [
                "# Session",
                "",
                "## Notes FROM Director",
                "## 2020-01-01 09:00 - standing order",
                "hold the line",
                "",
            ]
        )
        self.write(self.fw / "session-latest.md", text)
        before = (self.fw / "session-latest.md").read_bytes()
        dry = self.run_cli("stale_notes.py")
        self.assertEqual(0, dry.returncode, dry.stderr)
        self.assertIn("stale: 0", dry.stdout)
        self.assertNotIn("stale [", dry.stdout)
        self.assertIn("nothing to archive", dry.stdout)
        result = self.run_cli("stale_notes.py", "--execute")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("nothing to archive", result.stdout)
        self.assertEqual(before, (self.fw / "session-latest.md").read_bytes())
        self.assertFalse((self.fw / "archive" / "sessions").exists())

    def test_dry_run_summary_reports_per_tag_counts(self):
        text = "\n".join(
            [
                "# Session",
                "",
                "## 2020-01-01 09:00 - dated note",
                "dated body",
                "",
                "## 2020-01-01 09:00 no separator",
                "malformed body",
                "",
                "## Loose observation",
                "loose body",
                "",
                "## Notes FROM Director",
                "## 2020-01-01 09:00 - standing order",
                "hold the line",
                "",
            ]
        )
        self.write(self.fw / "session-latest.md", text)
        dry = self.run_cli("stale_notes.py")
        self.assertEqual(0, dry.returncode, dry.stderr)
        self.assertIn("notes found: 4, stale: 3", dry.stdout)
        self.assertIn("grammar: dated 1, untimestamped 1, malformed 1", dry.stdout)
        self.assertIn("dry-run: nothing moved", dry.stdout)


class StaleNoteStructuralHeadingTests(FlowCase):
    """A Director section placed before other notes exempts nothing after it."""

    def director_first_text(self, director_heading, end_heading):
        return "\n".join(
            [
                "# Agent notes",
                "",
                director_heading,
                "## 2020-01-01 09:00 - standing order",
                "hold the line",
                "",
                end_heading,
                "## 2020-01-01 09:00 - old note",
                "old body",
                "",
            ]
        )

    def test_director_section_first_does_not_exempt_later_notes(self):
        self.write(
            self.fw / "session-latest.md",
            self.director_first_text("## Notes FROM Director", "## Notes FROM Orchestrator"),
        )
        dry = self.run_cli("stale_notes.py")
        self.assertEqual(0, dry.returncode, dry.stderr)
        self.assertIn("notes found: 2, stale: 1", dry.stdout)
        self.assertIn("2020-01-01 09:00  old note", dry.stdout)
        self.assertNotIn("standing order", dry.stdout)

        result = self.run_cli("stale_notes.py", "--execute")
        self.assertEqual(0, result.returncode, result.stderr)
        archived = sorted((self.fw / "archive" / "sessions").glob("*.md"))
        self.assertEqual(1, len(archived))
        self.assertEqual("20200101-0900-old-note.md", archived[0].name)
        self.assertIn("old body", archived[0].read_text(encoding="utf-8"))
        self.assertEqual(
            "# Agent notes\n"
            "\n"
            "## Notes FROM Director\n"
            "## 2020-01-01 09:00 - standing order\n"
            "hold the line\n"
            "\n"
            "## Notes FROM Orchestrator\n",
            (self.fw / "session-latest.md").read_text(encoding="utf-8"),
        )

    def test_mixed_case_structural_headings_end_the_exemption(self):
        self.write(
            self.fw / "session-latest.md",
            self.director_first_text("## NOTES FROM DIRECTOR", "## NOTES FROM ORCHESTRATOR"),
        )
        dry = self.run_cli("stale_notes.py")
        self.assertEqual(0, dry.returncode, dry.stderr)
        self.assertIn("notes found: 2, stale: 1", dry.stdout)
        self.assertIn("2020-01-01 09:00  old note", dry.stdout)
        self.assertNotIn("standing order", dry.stdout)
        result = self.run_cli("stale_notes.py", "--execute")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("hold the line", (self.fw / "session-latest.md").read_text(encoding="utf-8"))

    def test_session_heading_variant_ends_the_exemption(self):
        self.write(
            self.fw / "session-latest.md",
            self.director_first_text("## Notes FROM Director", "## SESSION Notes:"),
        )
        dry = self.run_cli("stale_notes.py")
        self.assertEqual(0, dry.returncode, dry.stderr)
        self.assertIn("notes found: 2, stale: 1", dry.stdout)
        self.assertIn("2020-01-01 09:00  old note", dry.stdout)
        result = self.run_cli("stale_notes.py", "--execute")
        self.assertEqual(0, result.returncode, result.stderr)
        archived = sorted((self.fw / "archive" / "sessions").glob("*.md"))
        self.assertEqual(1, len(archived))
        self.assertEqual("20200101-0900-old-note.md", archived[0].name)

    def test_fresh_note_under_the_director_section_is_never_swept(self):
        stamp = (datetime.now() - timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M")
        text = "\n".join(
            [
                "# Agent notes",
                "",
                "## Notes FROM Director",
                "## %s - current directive" % stamp,
                "keep me",
                "",
            ]
        )
        self.write(self.fw / "session-latest.md", text)
        before = (self.fw / "session-latest.md").read_bytes()
        dry = self.run_cli("stale_notes.py")
        self.assertEqual(0, dry.returncode, dry.stderr)
        self.assertIn("stale: 0", dry.stdout)
        self.assertIn("nothing to archive", dry.stdout)
        result = self.run_cli("stale_notes.py", "--execute")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("nothing to archive", result.stdout)
        self.assertEqual(before, (self.fw / "session-latest.md").read_bytes())
        self.assertFalse((self.fw / "archive" / "sessions").exists())

    def test_legacy_task_master_heading_is_structural_and_ends_director_block(self):
        text = "\n".join(
            [
                "# Agent notes",
                "",
                "## Notes FROM Director",
                "## 2020-01-01 09:00 - standing order",
                "hold the line",
                "",
                "## Notes FROM Task Master",
                "## 2020-01-01 09:00 - old note",
                "old body",
                "",
            ]
        )
        self.write(self.fw / "session-latest.md", text)
        dry = self.run_cli("stale_notes.py")
        self.assertEqual(0, dry.returncode, dry.stderr)
        self.assertIn("notes found: 2, stale: 1", dry.stdout)
        self.assertIn("2020-01-01 09:00  old note", dry.stdout)
        self.assertNotIn("standing order", dry.stdout)
        self.assertNotIn("Task Master", dry.stdout)
        result = self.run_cli("stale_notes.py", "--execute")
        self.assertEqual(0, result.returncode, result.stderr)
        archived = sorted((self.fw / "archive" / "sessions").glob("*.md"))
        self.assertEqual(1, len(archived))
        self.assertEqual("20200101-0900-old-note.md", archived[0].name)
        remaining = (self.fw / "session-latest.md").read_text(encoding="utf-8")
        self.assertIn("## Notes FROM Director", remaining)
        self.assertIn("## 2020-01-01 09:00 - standing order", remaining)
        self.assertIn("hold the line", remaining)
        self.assertIn("## Notes FROM Task Master", remaining)
        self.assertNotIn("## 2020-01-01 09:00 - old note", remaining)


# ---------------------------------------------------------------------------
# automatic stale-note sweep on Orchestrator-role writes
# ---------------------------------------------------------------------------


class AutoSweepTests(FlowCase):
    def notes_text(self, now):
        old = (now - timedelta(hours=3)).strftime("%Y-%m-%d %H:%M")
        fresh = (now - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M")
        text = "\n".join(
            [
                "# Session",
                "",
                "## %s - old note one" % old,
                "old body",
                "",
                "## Loose observation",
                "loose body",
                "",
                "## %s - fresh note" % fresh,
                "fresh body",
                "",
            ]
        )
        return text, old, fresh

    def test_orchestrator_journal_call_sweeps_and_reports(self):
        self.make_task()
        text, old, _fresh = self.notes_text(datetime.now())
        self.write(self.fw / "session-latest.md", text)
        result = self.run_cli(
            "update_task.py",
            "demo task",
            "notes",
            "entry",
            "--role",
            "orchestrator",
            "--journal",
            "dispatch",
        )
        self.assertEqual(0, result.returncode, result.stderr)
        stem = datetime.strptime(old, "%Y-%m-%d %H:%M").strftime("%Y%m%d-%H%M")
        names = ["%s-old-note-one.md" % stem, "untimestamped-loose-observation.md"]
        archived = sorted((self.fw / "archive" / "sessions").glob("*.md"))
        self.assertEqual(sorted(names), sorted(path.name for path in archived))
        report = "session-latest.md updated: archived 2 stale note(s): %s" % ", ".join(names)
        self.assertIn(report, result.stdout.splitlines())

    def test_orchestrator_journal_call_leaves_fresh_note_byte_exact(self):
        self.make_task()
        text, _old, fresh = self.notes_text(datetime.now())
        self.write(self.fw / "session-latest.md", text)
        result = self.run_cli(
            "update_task.py",
            "demo task",
            "notes",
            "entry",
            "--role",
            "orchestrator",
            "--journal",
            "dispatch",
        )
        self.assertEqual(0, result.returncode, result.stderr)
        expected = "\n".join(["# Session", "", "## %s - fresh note" % fresh, "fresh body", ""])
        self.assertEqual(expected, (self.fw / "session-latest.md").read_text(encoding="utf-8"))

    def test_worker_update_status_leaves_notes_untouched(self):
        self.make_task()
        text, _old, _fresh = self.notes_text(datetime.now())
        self.write(self.fw / "session-latest.md", text)
        before = (self.fw / "session-latest.md").read_bytes()
        result = self.run_cli(
            "update_status.py", "demo task", "CLARIFIED?", "YES!", "--role", "worker"
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertNotIn("session-latest.md", result.stdout)
        self.assertEqual(before, (self.fw / "session-latest.md").read_bytes())
        self.assertFalse((self.fw / "archive" / "sessions").exists())

    def test_closer_update_status_leaves_notes_untouched(self):
        self.make_task(status_md=header_text(reviewed="YES!") + "\n")
        text, _old, _fresh = self.notes_text(datetime.now())
        self.write(self.fw / "session-latest.md", text)
        before = (self.fw / "session-latest.md").read_bytes()
        result = self.run_cli(
            "update_status.py", "demo task", "REVIEWED?", "NO!", "--role", "closer"
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertNotIn("session-latest.md", result.stdout)
        self.assertEqual(before, (self.fw / "session-latest.md").read_bytes())
        self.assertFalse((self.fw / "archive" / "sessions").exists())

    def test_orchestrator_update_status_with_nothing_stale_prints_no_report(self):
        self.make_task()
        fresh = (datetime.now() - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M")
        text = "\n".join(["# Session", "", "## %s - fresh note" % fresh, "fresh body", ""])
        self.write(self.fw / "session-latest.md", text)
        before = (self.fw / "session-latest.md").read_bytes()
        result = self.run_cli(
            "update_status.py", "demo task", "WORKER:", "sa-2", "--role", "orchestrator"
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(1, len(result.stdout.splitlines()))
        self.assertNotIn("session-latest.md", result.stdout)
        self.assertEqual(before, (self.fw / "session-latest.md").read_bytes())
        self.assertFalse((self.fw / "archive" / "sessions").exists())

    def test_director_block_is_never_archived_even_when_stale(self):
        self.make_task()
        text = "\n".join(
            [
                "# Session",
                "",
                "## Notes FROM Director",
                "## 2020-01-01 09:00 - standing order",
                "keep me",
                "",
            ]
        )
        self.write(self.fw / "session-latest.md", text)
        before = (self.fw / "session-latest.md").read_bytes()
        result = self.run_cli(
            "update_task.py",
            "demo task",
            "notes",
            "entry",
            "--role",
            "orchestrator",
            "--journal",
            "dispatch",
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertNotIn("session-latest.md", result.stdout)
        self.assertEqual(before, (self.fw / "session-latest.md").read_bytes())
        self.assertFalse((self.fw / "archive" / "sessions").exists())

    def test_missing_session_file_is_silent(self):
        self.make_task()
        result = self.run_cli(
            "update_task.py",
            "demo task",
            "description",
            "words",
            "--role",
            "orchestrator",
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertNotIn("session-latest.md", result.stdout)
        self.assertEqual(1, len(result.stdout.splitlines()))
        self.assertFalse((self.fw / "session-latest.md").exists())

    def test_orchestrator_qa_append_sweeps_and_reports(self):
        self.make_task()
        text, old, _fresh = self.notes_text(datetime.now())
        self.write(self.fw / "session-latest.md", text)
        result = self.run_cli(
            "update_task.py",
            "demo task",
            "qa",
            "Answered: yes",
            "--role",
            "orchestrator",
        )
        self.assertEqual(0, result.returncode, result.stderr)
        stem = datetime.strptime(old, "%Y-%m-%d %H:%M").strftime("%Y%m%d-%H%M")
        names = ["%s-old-note-one.md" % stem, "untimestamped-loose-observation.md"]
        archived = sorted(path.name for path in (self.fw / "archive" / "sessions").glob("*.md"))
        self.assertEqual(sorted(names), archived)
        report = "session-latest.md updated: archived 2 stale note(s): %s" % ", ".join(names)
        self.assertIn(report, result.stdout.splitlines())

    def test_orchestrator_sweep_preserves_crlf_bom_bytes(self):
        self.make_task()
        now = datetime.now()
        old = (now - timedelta(hours=3)).strftime("%Y-%m-%d %H:%M")
        fresh = (now - timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M")
        text = "\n".join(
            [
                "# Session",
                "",
                "## %s - old note" % old,
                "old body",
                "",
                "## %s - fresh note" % fresh,
                "fresh body",
                "",
            ]
        )
        self.write(self.fw / "session-latest.md", text, newline="\r\n", bom=True)
        result = self.run_cli(
            "update_task.py",
            "demo task",
            "notes",
            "entry",
            "--role",
            "orchestrator",
            "--journal",
            "dispatch",
        )
        self.assertEqual(0, result.returncode, result.stderr)
        expected = "\n".join(["# Session", "", "## %s - fresh note" % fresh, "fresh body", ""])
        expected_bytes = agentics.BOM_UTF8 + expected.replace("\n", "\r\n").encode("utf-8")
        self.assertEqual(expected_bytes, (self.fw / "session-latest.md").read_bytes())

    def test_critic_journal_call_leaves_notes_untouched(self):
        self.make_task()
        text, _old, _fresh = self.notes_text(datetime.now())
        self.write(self.fw / "session-latest.md", text)
        before = (self.fw / "session-latest.md").read_bytes()
        result = self.run_cli(
            "update_task.py",
            "demo task",
            "notes",
            "entry",
            "--role",
            "critic",
            "--journal",
            "critic-note",
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertNotIn("session-latest.md", result.stdout)
        self.assertEqual(before, (self.fw / "session-latest.md").read_bytes())
        self.assertFalse((self.fw / "archive" / "sessions").exists())

    def test_record_review_call_leaves_notes_untouched(self):
        self.make_task()
        text, _old, _fresh = self.notes_text(datetime.now())
        self.write(self.fw / "session-latest.md", text)
        before = (self.fw / "session-latest.md").read_bytes()
        result = self.run_cli("record_review.py", "demo task", "changes-required")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertNotIn("session-latest.md", result.stdout)
        self.assertEqual(before, (self.fw / "session-latest.md").read_bytes())
        self.assertFalse((self.fw / "archive" / "sessions").exists())

    def test_worker_journal_call_leaves_notes_untouched(self):
        self.make_task()
        text, _old, _fresh = self.notes_text(datetime.now())
        self.write(self.fw / "session-latest.md", text)
        before = (self.fw / "session-latest.md").read_bytes()
        result = self.run_cli(
            "update_task.py",
            "demo task",
            "notes",
            "entry",
            "--role",
            "worker",
            "--journal",
            "worker-note",
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertNotIn("session-latest.md", result.stdout)
        self.assertEqual(before, (self.fw / "session-latest.md").read_bytes())
        self.assertFalse((self.fw / "archive" / "sessions").exists())

    def test_unroled_journal_call_leaves_notes_untouched(self):
        self.make_task()
        text, _old, _fresh = self.notes_text(datetime.now())
        self.write(self.fw / "session-latest.md", text)
        before = (self.fw / "session-latest.md").read_bytes()
        result = self.run_cli(
            "update_task.py",
            "demo task",
            "notes",
            "entry",
            "--journal",
            "worker-note",
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertNotIn("session-latest.md", result.stdout)
        self.assertEqual(before, (self.fw / "session-latest.md").read_bytes())
        self.assertFalse((self.fw / "archive" / "sessions").exists())

    def test_invalid_role_on_update_task_refuses_before_sweep(self):
        self.make_task()
        text, _old, _fresh = self.notes_text(datetime.now())
        self.write(self.fw / "session-latest.md", text)
        before = (self.fw / "session-latest.md").read_bytes()
        result = self.run_cli(
            "update_task.py",
            "demo task",
            "qa",
            "Answered: x",
            "--role",
            "master",
        )
        self.assertEqual(2, result.returncode, result.stderr)
        self.assertEqual(before, (self.fw / "session-latest.md").read_bytes())
        self.assertFalse((self.fw / "archive" / "sessions").exists())

    def test_invalid_role_on_update_status_refuses_before_sweep(self):
        self.make_task()
        text, _old, _fresh = self.notes_text(datetime.now())
        self.write(self.fw / "session-latest.md", text)
        before = (self.fw / "session-latest.md").read_bytes()
        result = self.run_cli(
            "update_status.py",
            "demo task",
            "WORKER:",
            "sa-2",
            "--role",
            "master",
        )
        self.assertEqual(2, result.returncode, result.stderr)
        self.assertEqual(before, (self.fw / "session-latest.md").read_bytes())
        self.assertFalse((self.fw / "archive" / "sessions").exists())

    def test_non_utf8_notes_warn_on_stderr_and_primary_exits_zero(self):
        self.make_task()
        raw = b"# Session\n\xff\xfe\n"
        (self.fw / "session-latest.md").write_bytes(raw)
        result = self.run_cli(
            "update_task.py",
            "demo task",
            "notes",
            "entry",
            "--role",
            "orchestrator",
            "--journal",
            "dispatch",
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("session-latest.md sweep failed:", result.stderr)
        self.assertNotIn("session-latest.md updated", result.stdout)
        self.assertEqual(raw, (self.fw / "session-latest.md").read_bytes())
        self.assertFalse((self.fw / "archive" / "sessions").exists())

    def test_report_stdout_failure_warns_and_does_not_escape(self):
        self.make_task()
        text, _old, _fresh = self.notes_text(datetime.now())
        self.write(self.fw / "session-latest.md", text)

        class BrokenStdout:
            def write(self, _text):
                raise BrokenPipeError("broken pipe")

            def flush(self):
                raise BrokenPipeError("broken pipe")

        original_out, original_err = sys.stdout, sys.stderr
        errors = io.StringIO()
        sys.stdout, sys.stderr = BrokenStdout(), errors
        try:
            archived = agentics_flow.auto_sweep_session_notes(self.fw, "orchestrator")
        finally:
            sys.stdout, sys.stderr = original_out, original_err
        self.assertEqual(2, len(archived))
        self.assertIn("session-latest.md sweep failed:", errors.getvalue())
        self.assertEqual(2, len(list((self.fw / "archive" / "sessions").glob("*.md"))))


# ---------------------------------------------------------------------------
# cross-cutting
# ---------------------------------------------------------------------------


class ProtocolHygieneTests(FlowCase):
    def test_no_placeholder_tokens_left_by_writers(self):
        task = self.make_task()
        (self.project / "note.txt").write_text("hello\n", encoding="utf-8")
        self.run_cli("record_review.py", "demo task", "changes-required", "--paths", "note.txt")
        self.run_cli("record_closure.py", "demo task", "failure-not-confirmed", "--reasoning", "retry needed")
        self.run_cli("derive_status.py", "demo task", "--apply")
        tokens = set(re.findall(r"\{[^}\n]*\}", self.read(task / "status.md")))
        tokens |= set(re.findall(r"\{[^}\n]*\}", self.read(task / "task.md")))
        self.assertLessEqual(tokens, {"{subagent_id}", "{state_here}"})

    def test_help_works_for_every_owned_command(self):
        for script in ("record_review.py", "record_closure.py", "derive_status.py", "gates.py", "stage_task.py", "stale_notes.py"):
            with self.subTest(script=script):
                result = self.run_cli(script, "--help")
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn("usage:", result.stdout)

    def test_status_header_line_is_the_only_line_rewritten(self):
        task = self.make_task()
        extra = "# trailing note\n\nkeep me byte exact\n"
        self.write(task / "status.md", header_text() + "\n" + extra)
        self.run_cli("record_review.py", "demo task", "no-further-changes")
        text = self.read(task / "status.md")
        self.assertTrue(text.endswith(extra))
        self.assertEqual(1, len(re.findall(r"^## Status:", text, re.M)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
