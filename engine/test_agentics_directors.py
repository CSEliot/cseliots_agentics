"""Tests for director storage and the directors.py command."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ENGINE = Path(__file__).resolve().parent
sys.path.insert(0, str(ENGINE))

import agentics  # noqa: E402
import agentics_directors  # noqa: E402

OWNED_SCRIPTS = ("agentics.py", "agentics_directors.py", "directors.py")


class DirectorsCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.fw = self.base / "framework"
        (self.fw / "engine" / "harness").mkdir(parents=True)
        (self.fw / "user").mkdir()
        for name in OWNED_SCRIPTS:
            shutil.copy2(ENGINE / name, self.fw / "engine" / name)
        (self.fw / "user" / "harness.json").write_bytes(b'{"name": "test"}\n')
        (self.fw / "engine" / "harness" / "test.md").write_bytes(b"# test harness\n")
        self.path = self.fw / "user" / "directors.json"

    def write_directors(self, text):
        self.path.write_bytes(text.encode("utf-8"))

    def write_model(self, default="PRIMARY", names=("PRIMARY",)):
        self.write_directors(
            json.dumps({"default": default, "directors": list(names)}, indent=2) + "\n"
        )

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(self.fw / "engine" / "directors.py"), *args],
            cwd=str(self.base),
            capture_output=True,
            text=True,
            encoding="utf-8",
        )

    def model(self):
        return agentics_directors.load(self.fw)


class StorageTests(DirectorsCase):
    def test_absent_file_is_implicit_primary(self):
        self.assertFalse(self.path.exists())
        self.assertEqual(self.model(), ("PRIMARY", ["PRIMARY"]))
        self.assertEqual(agentics_directors.resolve(self.fw, None), "PRIMARY")
        self.assertEqual(agentics_directors.resolve(self.fw, "   "), "PRIMARY")
        self.assertEqual(agentics_directors.resolve(self.fw, "primary"), "PRIMARY")
        self.assertFalse(self.path.exists())

    def test_malformed_and_contradictory_files_are_loud(self):
        cases = {
            "bad json": "{ not json",
            "top level list": "[]\n",
            "missing key": json.dumps({"default": "PRIMARY"}) + "\n",
            "extra key": json.dumps(
                {"default": "PRIMARY", "directors": ["PRIMARY"], "x": 1}
            )
            + "\n",
            "empty directors": json.dumps({"default": "PRIMARY", "directors": []}) + "\n",
            "default not member": json.dumps(
                {"default": "Boss", "directors": ["PRIMARY"]}
            )
            + "\n",
            "duplicate case-insensitive": json.dumps(
                {"default": "Alice", "directors": ["Alice", "alice"]}
            )
            + "\n",
            "invalid name": json.dumps(
                {"default": "PRIMARY", "directors": ["PRIMARY", "a\nb"]}
            )
            + "\n",
            "non-string name": json.dumps(
                {"default": "PRIMARY", "directors": ["PRIMARY", 7]}
            )
            + "\n",
            "default wrong type": json.dumps(
                {"default": 1, "directors": ["PRIMARY"]}
            )
            + "\n",
        }
        for label, text in cases.items():
            with self.subTest(label=label):
                self.write_directors(text)
                with self.assertRaises(agentics.TaskError) as caught:
                    agentics_directors.load(self.fw)
                self.assertIn("cannot read directors.json", str(caught.exception))
                proc = self.run_cli("list")
                self.assertEqual(proc.returncode, 2)
                self.assertIn("ERROR: cannot read directors.json", proc.stderr)

    def test_validate_name_rules(self):
        self.assertEqual(agentics_directors.validate_name("  Alice  "), "Alice")
        self.assertEqual(agentics_directors.validate_name("x" * 64), "x" * 64)
        bad = (
            "",
            "   ",
            "a\nb",
            "a\rb",
            "a\tb",
            "a\x01b",
            "x" * 65,
            7,
            "a\x85b",
            "\u2028",
            "a\u2029b",
            "a\ufeffb",
            "-x",
            " -x ",
        )
        for name in bad:
            with self.subTest(name=name):
                with self.assertRaises(agentics.TaskError):
                    agentics_directors.validate_name(name)

    def test_directory_at_registry_path_is_loud(self):
        self.path.mkdir()
        with self.assertRaises(agentics.TaskError) as caught:
            agentics_directors.load(self.fw)
        self.assertIn(
            "cannot read directors.json: not a regular file", str(caught.exception)
        )
        proc = self.run_cli("list")
        self.assertEqual(proc.returncode, 2)
        self.assertIn(
            "ERROR: cannot read directors.json: not a regular file", proc.stderr
        )

    def test_duplicate_json_keys_are_refused(self):
        self.write_directors(
            '{"default": "PRIMARY", "default": "PRIMARY", "directors": ["PRIMARY"]}\n'
        )
        with self.assertRaises(agentics.TaskError) as caught:
            agentics_directors.load(self.fw)
        self.assertIn("cannot read directors.json: duplicate key", str(caught.exception))
        proc = self.run_cli("list")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("ERROR: cannot read directors.json: duplicate key", proc.stderr)

    def test_save_preserves_bom_and_crlf(self):
        original = json.dumps(
            {"default": "PRIMARY", "directors": ["PRIMARY"]}, indent=2
        )
        original = original.replace("\n", "\r\n") + "\r\n"
        self.path.write_bytes(agentics.BOM_UTF8 + original.encode("utf-8"))
        agentics_directors.save(self.fw, "PRIMARY", ["PRIMARY", "Alice"])
        raw = self.path.read_bytes()
        self.assertTrue(raw.startswith(agentics.BOM_UTF8))
        self.assertEqual(raw.count(agentics.BOM_UTF8), 1)
        self.assertIn(b"\r\n", raw)
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        self.assertEqual(self.model(), ("PRIMARY", ["PRIMARY", "Alice"]))

    def test_save_failure_is_task_error_and_leaves_original_intact(self):
        self.write_model("PRIMARY", ("PRIMARY", "Alice"))
        before = self.path.read_bytes()
        with mock.patch(
            "agentics_directors.os.replace", side_effect=OSError("disk full")
        ):
            with self.assertRaises(agentics.TaskError) as caught:
                agentics_directors.save(self.fw, "PRIMARY", ["PRIMARY", "Alice", "Bob"])
        self.assertIn("cannot write directors.json", str(caught.exception))
        self.assertEqual(self.path.read_bytes(), before)
        leftovers = [p.name for p in self.path.parent.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [])

    def test_resolve_returns_canonical_spelling_or_names_known_directors(self):
        self.write_model("Alice", ("Alice", "Bob"))
        self.assertEqual(agentics_directors.resolve(self.fw, "alice"), "Alice")
        self.assertEqual(agentics_directors.resolve(self.fw, "BOB"), "Bob")
        self.assertEqual(agentics_directors.resolve(self.fw, ""), "Alice")
        with self.assertRaises(agentics.TaskError) as caught:
            agentics_directors.resolve(self.fw, "Ghost")
        self.assertIn("unknown director: Ghost", str(caught.exception))
        self.assertIn("Alice", str(caught.exception))
        self.assertIn("Bob", str(caught.exception))
        with self.assertRaises(agentics.TaskError) as caught:
            agentics_directors.resolve(self.fw, " Ghost ")
        self.assertIn("unknown director: Ghost;", str(caught.exception))
        self.assertNotIn("unknown director:  Ghost", str(caught.exception))

    def test_resolve_uses_agentics_director_env_when_no_explicit_value(self):
        self.write_model("Alice", ("Alice", "Bob"))
        with mock.patch.dict(os.environ, {"AGENTICS_DIRECTOR": " bob "}):
            self.assertEqual(agentics_directors.resolve(self.fw, None), "Bob")
            self.assertEqual(agentics_directors.resolve(self.fw, ""), "Bob")
            self.assertEqual(agentics_directors.resolve(self.fw, "   "), "Bob")
            self.assertEqual(agentics_directors.resolve(self.fw, "alice"), "Alice")
        with mock.patch.dict(os.environ, {"AGENTICS_DIRECTOR": "Ghost"}):
            with self.assertRaises(agentics.TaskError) as caught:
                agentics_directors.resolve(self.fw, None)
            self.assertIn("unknown director: Ghost", str(caught.exception))
            self.assertIn("Alice", str(caught.exception))
            self.assertIn("Bob", str(caught.exception))
        with mock.patch.dict(os.environ, {"AGENTICS_DIRECTOR": "   "}):
            self.assertEqual(agentics_directors.resolve(self.fw, None), "Alice")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(agentics_directors.resolve(self.fw, None), "Alice")

    def test_default_is_canonical_member_spelling(self):
        self.write_model("alice", ("Alice", "Bob"))
        self.assertEqual(self.model(), ("Alice", ["Alice", "Bob"]))

    def test_save_writes_indent_two_lf_and_atomically(self):
        agentics_directors.save(self.fw, "PRIMARY", ["PRIMARY", "Alice"])
        raw = self.path.read_bytes()
        self.assertEqual(
            raw,
            b'{\n  "default": "PRIMARY",\n  "directors": [\n    "PRIMARY",\n    "Alice"\n  ]\n}\n',
        )
        self.assertEqual(self.model(), ("PRIMARY", ["PRIMARY", "Alice"]))
        leftovers = [p.name for p in self.path.parent.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [])


class CliTests(DirectorsCase):
    def test_list_absent_file_needs_no_role(self):
        proc = self.run_cli("list")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "directors: PRIMARY (default)\n")

    def test_add_list_remove_happy_path(self):
        proc = self.run_cli("add", "Alice", "--role", "director")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(proc.stdout.strip().splitlines()), 1)
        self.assertEqual(self.model(), ("PRIMARY", ["PRIMARY", "Alice"]))
        self.assertEqual(
            json.loads(self.path.read_text(encoding="utf-8")),
            {"default": "PRIMARY", "directors": ["PRIMARY", "Alice"]},
        )

        proc = self.run_cli("list")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "directors: PRIMARY (default), Alice\n")

        proc = self.run_cli("remove", "alice", "--role", "director")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(len(proc.stdout.strip().splitlines()), 1)
        self.assertEqual(self.model(), ("PRIMARY", ["PRIMARY"]))

    def test_add_refuses_duplicate_case_insensitively(self):
        self.write_model("PRIMARY", ("PRIMARY", "Alice"))
        proc = self.run_cli("add", "alice", "--role", "director")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("ERROR: director already exists: Alice", proc.stderr)

    def test_remove_refuses_unknown_and_default(self):
        self.write_model("PRIMARY", ("PRIMARY", "Alice"))
        proc = self.run_cli("remove", "Ghost", "--role", "director")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("ERROR: unknown director: Ghost", proc.stderr)

        before = self.path.read_bytes()
        proc = self.run_cli("remove", "primary", "--role", "director")
        self.assertEqual(proc.returncode, 2)
        self.assertIn(
            "ERROR: the default director cannot be removed; rename it or make "
            "another name the default first",
            proc.stderr,
        )
        self.assertEqual(self.path.read_bytes(), before)

    def test_rename_refuses_unknown_and_other_existing_name(self):
        self.write_model("PRIMARY", ("PRIMARY", "Alice"))
        proc = self.run_cli("rename", "Ghost", "X", "--role", "director")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("ERROR: unknown director: Ghost", proc.stderr)

        proc = self.run_cli("rename", "Alice", "primary", "--role", "director")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("ERROR: director already exists: PRIMARY", proc.stderr)
        self.assertEqual(self.model(), ("PRIMARY", ["PRIMARY", "Alice"]))

    def test_rename_moves_default_and_allows_case_only(self):
        self.write_model("PRIMARY", ("PRIMARY", "Alice"))
        proc = self.run_cli("rename", "PRIMARY", "Boss", "--role", "director")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.model(), ("Boss", ["Boss", "Alice"]))

        proc = self.run_cli("rename", "boss", "BOSS", "--role", "director")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.model(), ("BOSS", ["BOSS", "Alice"]))

        proc = self.run_cli("rename", "alice", "Alicia", "--role", "director")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.model(), ("BOSS", ["BOSS", "Alicia"]))

    def test_default_refuses_unknown_and_unchanged(self):
        self.write_model("PRIMARY", ("PRIMARY", "Alice"))
        proc = self.run_cli("default", "Ghost", "--role", "director")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("ERROR: unknown director: Ghost", proc.stderr)

        proc = self.run_cli("default", "primary", "--role", "director")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("ERROR: no change: default director is already PRIMARY", proc.stderr)

        proc = self.run_cli("default", "Alice", "--role", "director")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.model(), ("Alice", ["PRIMARY", "Alice"]))

        proc = self.run_cli("remove", "Alice", "--role", "director")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("the default director cannot be removed", proc.stderr)

    def test_rename_exact_noop_refused_and_case_only_allowed(self):
        self.write_model("PRIMARY", ("PRIMARY", "Alice"))
        before = self.path.read_bytes()
        proc = self.run_cli("rename", "Alice", "Alice", "--role", "director")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("ERROR: no change:", proc.stderr)
        self.assertEqual(self.path.read_bytes(), before)

        self.write_model("PRIMARY", ("PRIMARY", "alice"))
        proc = self.run_cli("rename", "alice", "Alice", "--role", "director")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.model(), ("PRIMARY", ["PRIMARY", "Alice"]))

    def test_add_refuses_leading_hyphen_name(self):
        proc = self.run_cli("add", "--role", "director", "--", "-x")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("ERROR: director name must not start with '-'", proc.stderr)
        self.assertFalse(self.path.exists())
        proc = self.run_cli("add", " -y ", "--role", "director")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("ERROR: director name must not start with '-'", proc.stderr)
        self.assertFalse(self.path.exists())

    def test_role_is_trimmed_and_case_insensitive(self):
        for role in ("Director", " director ", "DIRECTOR"):
            with self.subTest(role=role):
                proc = self.run_cli("add", "Alice", "--role", role)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(self.model(), ("PRIMARY", ["PRIMARY", "Alice"]))
                self.path.unlink()

    def test_unknown_director_message_reports_trimmed_name(self):
        self.write_model("PRIMARY", ("PRIMARY", "Alice"))
        proc = self.run_cli("remove", " Ghost ", "--role", "director")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("ERROR: unknown director: Ghost; known directors: PRIMARY, Alice", proc.stderr)

    def test_help_shows_grammar_and_subcommand_prog(self):
        top = subprocess.run(
            [sys.executable, str(self.fw / "engine" / "directors.py"), "--help"],
            cwd=str(self.base),
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(top.returncode, 0, top.stderr)
        self.assertIn("usage: directors.py list", top.stdout)
        self.assertIn("directors.py add NAME --role director", top.stdout)
        self.assertIn("directors.py rename OLD NEW --role director", top.stdout)
        add = subprocess.run(
            [sys.executable, str(self.fw / "engine" / "directors.py"), "add", "--help"],
            cwd=str(self.base),
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(add.returncode, 0, add.stderr)
        self.assertIn("usage: directors.py add", add.stdout)
        self.assertIn("NAME", add.stdout)
        self.assertIn("--role", add.stdout)

    def test_mutations_require_director_role(self):
        invocations = (
            ("add", "Alice", "--role", "worker"),
            ("add", "Alice"),
            ("remove", "PRIMARY", "--role", "worker"),
            ("remove", "PRIMARY"),
            ("rename", "PRIMARY", "Boss", "--role", "worker"),
            ("rename", "PRIMARY", "Boss"),
            ("default", "PRIMARY", "--role", "worker"),
            ("default", "PRIMARY"),
        )
        for invocation in invocations:
            with self.subTest(invocation=invocation):
                proc = self.run_cli(*invocation)
                self.assertEqual(proc.returncode, 2)
                self.assertIn("ERROR:", proc.stderr)
                self.assertFalse(self.path.exists())
        self.assertEqual(
            self.run_cli("add", "Alice", "--role", "director").returncode, 0
        )
        before = self.path.read_bytes()
        self.assertEqual(self.run_cli("add", "Bob", "--role", "worker").returncode, 2)
        self.assertEqual(self.path.read_bytes(), before)


class DocsTests(unittest.TestCase):
    def test_docs_claim_the_new_flags_and_stamp(self):
        framework = ENGINE.parent
        common = (framework / "engine" / "common.md").read_text(encoding="utf-8")
        readme = (framework / "engine" / "README.md").read_text(encoding="utf-8")
        template = (framework / ".task_template" / "task.md").read_text(encoding="utf-8")
        self.assertIn("archive_task.py TASK_NAME --role director [--director NAME]", common)
        self.assertIn("set_channel.py NAME live", common)
        self.assertIn("[--director NAME]", common)
        self.assertIn("changed_by", common)
        self.assertIn("directors.py list", common)
        self.assertIn("directors.py add NAME --role director", common)
        self.assertIn("directors.py remove NAME --role director", common)
        self.assertIn("directors.py rename OLD NEW --role director", common)
        self.assertIn("directors.py default NAME --role director", common)
        self.assertIn("AGENTICS_DIRECTOR", common)
        self.assertIn("### directors.py list|add|remove|rename|default [--role director]", readme)
        self.assertIn("### archive_task.py TASK_NAME --role director [--director NAME]", readme)
        self.assertIn("### set_channel.py NAME live|suspended --role director [--note TEXT] [--director NAME]", readme)
        self.assertIn("Sign-off: <NAME>", readme)
        self.assertIn("user/directors.json", readme)
        self.assertIn("at most 64 characters", readme)
        self.assertIn("do not start with `-`", readme)
        self.assertIn("Cc", readme)
        self.assertIn("Cf", readme)
        self.assertIn("Zl", readme)
        self.assertIn("Zp", readme)
        self.assertIn("AGENTICS_DIRECTOR", readme)
        self.assertIn("`agentics_directors.py`", readme)
        self.assertIn("written only by `archive_task.py`", readme)
        self.assertIn("`changed_by` written by `set_channel.py` as", readme)
        self.assertIn("every other field and every other entry is left as it was", readme)
        self.assertIn("sign-off stamp is rolled back", readme)
        self.assertEqual(template.count("## Director Sign-off"), 1)


if __name__ == "__main__":
    unittest.main()
