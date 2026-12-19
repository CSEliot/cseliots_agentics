#!/usr/bin/env python3
"""Setup wizard: declare the harness, the orchestrator model, the two tiers, and
the director names.

The README promises the answers - which harness you run, which model runs your
orchestrator session, which models run your large and small tasks, and the
director names - written into `user/harness.json`, `user/tiers.json` and
`user/directors.json`. This script asks for them, prints every write with its
exact content, and touches nothing before the final yes.

  py -3 install/setup.py             the wizard
  py -3 install/setup.py --self-test its own checks, against a tempdir

`py -3` is the Windows launcher; `python3` is the same interpreter on a POSIX
host (the framework's engine commands are spelled `python engine/...`).

The prompts, in order: the harness name (default: the existing declaration, else
"hermes"), the orchestrator model for the Orchestrator session (default: the current
`hermes config get delegation.model` answer when reachable), the large tier's
model, provider, reasoning and use_when, the small tier's four, the default
director name (default: the existing `user/directors.json` default, else PRIMARY)
and additional director names until a blank answer (existing additional names are
kept; entered names are added). The director-name rules and the registry document
validation come from `engine/agentics_directors.py`, imported as the single source
of truth. A harness file that does not exist under `engine/harness/` is a warning, not
a refusal: the engine refuses every command until it exists, and the make-harness
guide walks an AI through writing one.

The wizard writes exactly three files, all under `user/`, with LF line endings:
harness.json is `{"name": "<harness_name>"}`; tiers.json is `{"tiers": [...]}`
with the fixed names `large` and `small`, largest row first because the first row
is the review floor. Rows are `tier`, `use_when`, `model`, `provider`,
`reasoning`, `state` (`live`) — exactly the six keys the tiers backend
accepts, nothing else. directors.json is `{"default": "<name>", "directors":
["<name>", ...]}` with the default first and always a member, names unique
case-insensitively (casefold). The wizard validates the whole existing registry
with the engine's load rules, warns and replaces an unreadable or invalid one,
and keeps existing additional names on a rerun unless new names are entered. The only command it may run is
`hermes config set delegation.model <value>`, and only when the harness is
`hermes`, an orchestrator model was answered, and the value differs from the
current one; the read, the set and the read-back go through the same injected
runner the sibling installer uses, so a test run never invokes a real Hermes. On
any other harness the orchestrator model lives in that harness's own
configuration, and the wizard prints instructions instead of inventing a command.

It never touches `.humans-only/`, `tasks/`, `archive/`, `run/` or
`session-latest.md`: those are the Director's space and live parallel-session
state, and a path guard refuses a write into any of them even if a future edit
tried. `--self-test` scripts the answers through a monkeypatched `input()` in a
tempdir framework root and never touches a real file.

Nothing is written before the final yes; declining prints "nothing written" and
exits 0.
"""

from __future__ import annotations

import argparse
import builtins
import io
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, Mapping, Optional, Sequence

# --------------------------------------------------------------- constants

HARNESS_REL = Path("user") / "harness.json"
TIERS_REL = Path("user") / "tiers.json"
DIRECTORS_REL = Path("user") / "directors.json"
HARNESS_DIR_REL = Path("engine") / "harness"

DEFAULT_DIRECTOR_LABEL = "Default Director Name When None Given (currently: %s)"
ADDITIONAL_DIRECTOR_LABEL = "Additional director name (blank to finish)"

#: The Hermes setting the Orchestrator session's model lives in.
MODEL_SETTING = "delegation.model"
MODEL_GET_ARGV = ("hermes", "config", "get", MODEL_SETTING)

#: How long one `hermes` invocation may take before it is abandoned.
COMMAND_TIMEOUT = 180

#: The harness the README's Hermes section assumes, and the wizard's default.
DEFAULT_HARNESS = "hermes"

#: The two tier names are fixed: the engine's rows are the framework's contract.
TIER_NAMES = ("large", "small")

DEFAULT_REASONING = "high"
DEFAULT_LARGE_USE_WHEN = "large or complicated work needing the strongest model"
DEFAULT_SMALL_USE_WHEN = "small or simple work a cheaper model handles well"

#: A prompt that keeps getting an unusable answer is abandoned, not looped.
MAX_ATTEMPTS = 5

#: Paths this wizard may never write under, whatever a caller passes.
FORBIDDEN_REL = (
    Path(".humans-only"),
    Path("tasks"),
    Path("archive"),
    Path("run"),
    Path("session-latest.md"),
)

#: The keys a tier row carries, in the order they are written: the six the
#: tiers backend accepts (extra keys are refused by the backend, so the wizard
#: writes exactly these).
ROW_KEYS = ("tier", "use_when", "model", "provider", "reasoning", "state")

#: The line the engine prints when the declared harness's mechanics file is absent.
MISSING_HARNESS_TEXT = (
    "harness file missing: %s does not exist; refusing to continue until the "
    "declared harness has its mechanics file"
)

MAKE_HARNESS_NOTE = (
    "The engine will refuse every command until that file exists; the make-harness "
    "guide walks an AI through writing one. Continuing: the declaration is yours to "
    "make, and the file can follow."
)


class Refusal(Exception):
    """A step refused: the reason is the answer, the exit is 2."""


class SelfTestFailure(Exception):
    """One self-test check failed; the message names it."""


# ----------------------------------------------------------------- helpers


def render_json(data: object) -> str:
    """The canonical file text: indent-2 JSON, one trailing newline, UTF-8."""
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def plural(count: int, word: str) -> str:
    return "%d %s%s" % (count, word, "" if count == 1 else "s")


def harness_declaration(name: str) -> dict:
    """The harness.json content, exactly one key."""
    return {"name": name}


def tier_row(name: str, use_when: str, model: str, provider: str, reasoning: str) -> dict:
    """One tier row, in the order the file carries: tier, use_when, model,
    provider, reasoning, state. New rows start live; suspending is the
    Director's later call on the data."""
    return {
        "tier": name,
        "use_when": use_when,
        "model": model,
        "provider": provider,
        "reasoning": reasoning,
        "state": "live",
    }


def tiers_document(rows: Sequence[Mapping]) -> dict:
    """The tiers.json content; array order is semantic, so it is preserved as given."""
    return {"tiers": list(rows)}


def directors_engine():
    """Import the framework's own ``engine/agentics_directors.py``.

    The engine module is the single source of truth for director-name rules
    (validation, the implicit default, the length limit, casefold uniqueness,
    and the registry document shape). The wizard imports it from
    ``<framework>/engine`` rather than keeping a duplicate copy of the rules.
    """
    engine_dir = str(Path(__file__).resolve().parent.parent / "engine")
    if engine_dir not in sys.path:
        sys.path.insert(0, engine_dir)
    import agentics_directors

    return agentics_directors


def directors_document(default: str, extras: Sequence[str]) -> dict:
    """The directors.json content: the default first and always a member,
    names deduped case-insensitively (casefold, as the engine does), extras
    in entered order."""
    names = []
    seen = set()
    for value in [default] + list(extras):
        key = value.casefold()
        if key in seen:
            continue
        seen.add(key)
        names.append(value)
    return {"default": default, "directors": names}


def harness_path(root: Path) -> Path:
    return Path(root) / HARNESS_REL


def tiers_path(root: Path) -> Path:
    return Path(root) / TIERS_REL


def directors_path(root: Path) -> Path:
    return Path(root) / DIRECTORS_REL


def harness_file(root: Path, name: str) -> Path:
    return Path(root) / HARNESS_DIR_REL / (name + ".md")


def harness_names(root: Path) -> list:
    """Every mechanics file's name under engine/harness/, sorted, without its suffix."""
    folder = Path(root) / HARNESS_DIR_REL
    if not folder.is_dir():
        return []
    try:
        entries = sorted(folder.iterdir())
    except OSError:
        return []
    return [entry.stem for entry in entries if entry.is_file() and entry.suffix == ".md"]


def read_declaration(root: Path) -> Optional[str]:
    """The declared harness name, or None when absent, unreadable, or not a name."""
    path = harness_path(root)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    name = data.get("name") if isinstance(data, dict) else None
    if isinstance(name, str) and name.strip() and not any(c.isspace() for c in name):
        return name.strip()
    return None


def read_rows(root: Path) -> tuple:
    """``(rows, status)``: the existing tier rows and one of absent/ok/invalid."""
    path = tiers_path(root)
    if not path.is_file():
        return [], "absent"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeDecodeError):
        return [], "invalid"
    rows = data.get("tiers") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return [], "invalid"
    return [row for row in rows if isinstance(row, dict)], "ok"


def row_tier_name(row: Mapping) -> str:
    """A row's tier name; an older/plugin-shaped row carries it as `tier`."""
    for key in ("name", "tier"):
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def existing_row(rows: Sequence[Mapping], name: str) -> Optional[Mapping]:
    for row in rows:
        if row_tier_name(row) == name:
            return row
    return None


def row_default(row: Optional[Mapping], key: str) -> str:
    """A collectable default from an existing row, normalized, or "" when unusable."""
    if not row:
        return ""
    value = row.get(key)
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if not value or "\n" in value or "\r" in value:
        return ""
    return value


def validate_harness_name(name: str) -> Optional[str]:
    """Why `name` cannot be a harness name, or None when it can.

    The engine joins the name into `engine/harness/<name>.md`, so whitespace (which
    would name a file no one can type) and path separators (which would leave the
    harness folder) are both refused here rather than discovered by a refusal later.
    """
    if not name:
        return "a harness name is required."
    if any(char.isspace() for char in name):
        return "a harness name cannot contain whitespace: %r." % name
    if "/" in name or "\\" in name:
        return "a harness name cannot contain a path separator: %r." % name
    if name in (".", ".."):
        return "a harness name cannot be %r." % name
    return None


def validate_director_name(name: str) -> Optional[str]:
    """Why `name` cannot be a director name, or None when it can.

    Delegates to the engine's own ``validate_name`` (trimmed non-empty, no
    control or separator characters, no leading '-', at most 64 characters),
    so the wizard and the engine can never disagree about a name.
    """
    engine = directors_engine()
    try:
        engine.validate_name(name)
    except engine.agentics.TaskError as exc:
        return str(exc) + "."
    return None


def validate_directors_document(default: str, extras: Sequence[str]) -> Optional[str]:
    """Why the assembled registry would be refused by the engine, or None.

    Runs the engine's own full-document state validation over the exact
    default and names the wizard is about to write.
    """
    engine = directors_engine()
    document = directors_document(default, extras)
    validate_state = getattr(engine, "validate_state", None) or getattr(
        engine, "_validate_state", None
    )
    if validate_state is not None:
        try:
            validate_state(document["default"], document["directors"])
        except engine.agentics.TaskError as exc:
            return str(exc)
        return None
    # Fall back to the engine's public load() against a scratch copy.
    with tempfile.TemporaryDirectory(prefix="agentics-setup-directors-") as tmp:
        target = Path(tmp) / DIRECTORS_REL
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(render_json(document), encoding="utf-8")
        try:
            engine.load(tmp)
        except engine.agentics.TaskError as exc:
            return str(exc)
    return None


def read_directors_registry(root: Path) -> tuple:
    """``(default, extras, status)`` from the whole existing registry.

    The whole document is validated with the engine's own ``load()``, so
    anything the engine would refuse is ``invalid``: unreadable, malformed
    JSON, a missing or extra key, a default that is not a member, duplicate
    names, or an invalid name. An absent file is the implicit PRIMARY
    registry (``absent``). ``ok`` means the engine's load accepts the file.
    """
    engine = directors_engine()
    path = directors_path(root)
    if not path.is_file():
        return engine.DEFAULT_DIRECTOR, [], "absent"
    try:
        default, names = engine.load(root)
    except Exception:
        return engine.DEFAULT_DIRECTOR, [], "invalid"
    extras = [name for name in names if name.casefold() != default.casefold()]
    return default, extras, "ok"


def validate_field(label: str, value: str) -> Optional[str]:
    """A non-empty single-line value, which is what every tier field is."""
    if not value:
        return "%s is required." % label
    if "\n" in value or "\r" in value:
        return "%s must be a single line." % label
    return None


def sentence_count(text: str) -> int:
    """How many sentences a use_when clause reads as, counting terminal marks."""
    return len([part for part in re.split(r"[.!?]+\s|[.!?]+$", text.strip()) if part.strip()])


def model_value(result: Optional["CommandResult"]) -> Optional[str]:
    """The model the CLI reported, or None when the answer cannot be read.

    Accepts every shape a `hermes config get` answer takes: a bare `hy4`, or
    `delegation.model = hy4`, or `delegation.model: hy4`.
    """
    if result is None or result.returncode != 0:
        return None
    text = ((result.stdout or "") + "\n" + (result.stderr or "")).strip()
    if not text:
        return None
    line = text.splitlines()[-1].strip()
    match = re.match(r"^[\w.]+\s*[=:]\s*(.+)$", line)
    if match:
        line = match.group(1).strip()
    return line.strip().strip("'\"") or None


# ----------------------------------------------------------------- actions


class CommandResult:
    """One finished `hermes` invocation."""

    def __init__(self, argv: Sequence[str], returncode: int, stdout: str = "", stderr: str = "") -> None:
        self.argv = tuple(argv)
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr

    def __repr__(self) -> str:  # keeps a failed check's message readable
        return "CommandResult(%r, %d)" % (" ".join(self.argv), self.returncode)


def run_command(argv: Sequence[str]) -> CommandResult:
    """Run one argv list, capture its text, and never wait on it for ever."""
    said = " ".join(argv)
    try:
        completed = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=COMMAND_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise Refusal(
            "`%s` did not finish within %d seconds, so it was abandoned; the "
            "orchestrator model was not set." % (said, COMMAND_TIMEOUT)
        )
    except OSError as exc:
        raise Refusal(
            "cannot run `%s`: %s; the orchestrator model was not set." % (said, exc)
        )
    return CommandResult(tuple(argv), completed.returncode, completed.stdout or "", completed.stderr or "")


def require_ok(result: CommandResult, effect: str) -> CommandResult:
    """Refuse when a command failed, quoting the CLI's own last line of detail."""
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip().splitlines()
        raise Refusal(
            "`%s` exited %d%s; %s."
            % (
                " ".join(result.argv),
                result.returncode,
                (": " + detail[-1]) if detail else "",
                effect,
            )
        )
    return result


def _existing_ancestor(path: Path) -> Path:
    target = Path(path)
    while not target.exists() and target != target.parent:
        target = target.parent
    return target


def ensure_file_target(path: Path) -> None:
    """Refuse when a file cannot be written at `path`: a directory is in the way."""
    target = Path(path)
    if target.exists() and not target.is_file():
        raise Refusal(
            "cannot write %s: a directory sits at that path, and a file belongs there. "
            "Move it aside and re-run." % target
        )
    ancestor = _existing_ancestor(target.parent)
    if ancestor.exists() and not ancestor.is_dir():
        raise Refusal(
            "cannot write %s: %s is a file, so it cannot also hold a folder."
            % (target, ancestor)
        )


class Actions:
    """The single guarded choke point for every mutation this wizard makes.

    Nothing is written until `confirmed` is true, and only under a root registered
    with `allow`. The command runner is injectable, so a self-test captures the
    argv instead of running it. Both halves matter: the confirmation is the plan's
    final yes, and the path guard is what keeps the two files the only two files.
    """

    def __init__(
        self,
        confirmed: bool = False,
        runner: Optional[Callable[[Sequence[str]], Optional[CommandResult]]] = None,
        out: Optional[io.TextIOBase] = None,
    ) -> None:
        self.confirmed = confirmed
        self.runner = runner or run_command
        self.out = out if out is not None else sys.stdout
        self.roots: list = []
        self.log: list = []
        self.commands: list = []
        self.reads: list = []

    def allow(self, *roots: Path) -> None:
        for root in roots:
            self.roots.append(Path(root).resolve())

    def _guard(self, path: Path) -> Path:
        target = Path(path).resolve()
        if not self.roots:
            raise Refusal("refusing to write before the framework root is known")
        for root in self.roots:
            if target == root or root in target.parents:
                relative = target.relative_to(root)
                for forbidden in FORBIDDEN_REL:
                    if relative == forbidden or forbidden in relative.parents:
                        raise Refusal(
                            "refusing to write %s: %s is the Director's space or live "
                            "parallel-session state, never the wizard's." % (target, forbidden)
                        )
                return target
        raise Refusal("refusing to write outside the framework root: %s" % target)

    def write_bytes(self, path: Path, data: bytes) -> Path:
        """Record the write always; land it only when confirmed. Returns the target."""
        target = self._guard(path)
        ensure_file_target(target)
        self.log.append("write %s" % target)
        if not self.confirmed:
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        if target.read_bytes() != data:
            raise Refusal("the write of %s did not land byte-identical." % target)
        return target

    def run(self, argv: Sequence[str]) -> Optional[CommandResult]:
        """A mutating command: recorded always, executed only when confirmed."""
        argv = tuple(argv)
        self.commands.append(argv)
        self.log.append("run %s" % " ".join(argv))
        if not self.confirmed:
            return None
        return self.runner(argv)

    def query(self, argv: Sequence[str]) -> Optional[CommandResult]:
        """A read-only command: always runs, because it cannot write."""
        argv = tuple(argv)
        self.reads.append(argv)
        self.log.append("read %s" % " ".join(argv))
        return self.runner(argv)


# ------------------------------------------------------------------ wizard


class Wizard:
    """The prompts, the plan, and the two writes, in that order."""

    def __init__(
        self,
        framework_root: Optional[str] = None,
        runner: Optional[Callable[[Sequence[str]], Optional[CommandResult]]] = None,
        confirmed: bool = False,
        input_fn: Optional[Callable[[str], str]] = None,
        out: Optional[io.TextIOBase] = None,
        err: Optional[io.TextIOBase] = None,
    ) -> None:
        self.framework_arg = framework_root
        self.out = out if out is not None else sys.stdout
        self.err = err if err is not None else sys.stderr
        self.input_fn = input_fn
        self.actions = Actions(confirmed, runner, self.out)
        self.current_model: Optional[str] = None
        self.model_reachable = False
        self.pending_model: Optional[str] = None
        self.warnings: list = []
        self.missing_harness_file = False
        self.declined = False

    # -- output --------------------------------------------------------

    def say(self, text: str = "") -> None:
        print(text, file=self.out)

    def detail(self, text: str) -> None:
        self.say("     " + text)

    def warn(self, text: str) -> None:
        self.warnings.append(text)
        self.say("     warning: " + text)

    def refuse_line(self, text: str) -> None:
        try:
            self.out.flush()
        except (AttributeError, ValueError):
            pass
        print("ERROR: " + text, file=self.err)

    # -- input ---------------------------------------------------------

    def ask(self, label: str, default: Optional[str] = None) -> str:
        """One prompt line: the label, the default in brackets, then a colon."""
        prompt = label + ((" [%s]" % default) if default else "") + ": "
        raw = (self.input_fn or builtins.input)(prompt)
        return "" if raw is None else raw.strip()

    def ask_exact(self, prompt: str) -> str:
        """One prompt line with the prompt text exactly as given, trimmed answer."""
        raw = (self.input_fn or builtins.input)(prompt)
        return "" if raw is None else raw.strip()

    def ask_valid(
        self,
        label: str,
        validate: Callable[[str], Optional[str]],
        default: Optional[str] = None,
        required: bool = True,
    ) -> str:
        """Ask until the answer is usable; an empty answer takes the default."""
        for _attempt in range(MAX_ATTEMPTS):
            value = self.ask(label, default)
            if not value:
                if default:
                    value = default
                elif required:
                    self.detail("a value is required: %s" % label)
                    continue
                else:
                    return ""
            problem = validate(value)
            if problem:
                self.detail(problem)
                continue
            return value
        raise Refusal("%s: no usable answer after %d attempts." % (label, MAX_ATTEMPTS))

    def confirm(self) -> bool:
        raw = (self.input_fn or builtins.input)("write these files [y/N]: ")
        return (raw or "").strip().lower() in ("y", "yes")

    # -- run -----------------------------------------------------------

    def run(self) -> int:
        self.say("agentics: setup")
        try:
            root = self.step_root()
            self.actions.allow(root)
            name = self.step_harness(root)
            model = self.step_orchestrator(root, name)
            rows = self.step_tiers(root)
            directors = self.step_directors(root)
            self.step_plan(root, name, rows, model, directors)
            if not self.confirm():
                self.say("")
                self.say("nothing written")
                self.declined = True
                return 0
            self.apply(root, name, rows, model, directors)
        except Refusal as exc:
            self.refuse_line(str(exc))
            return 2
        except (KeyboardInterrupt, EOFError):
            self.refuse_line("interrupted; nothing written")
            return 2
        except Exception as exc:  # unexpected
            self.refuse_line("unexpected failure: %s" % exc)
            return 1
        return 0

    # -- 1. framework root ---------------------------------------------

    def step_root(self) -> Path:
        if self.framework_arg:
            raw = Path(str(self.framework_arg).strip()).expanduser()
            if not raw.is_absolute():
                raise Refusal(
                    "--framework-root %r is not an absolute path: a relative path resolves "
                    "against the current directory, which is how a typo silently targets "
                    "another tree." % self.framework_arg
                )
            root = raw.resolve()
        else:
            root = Path(__file__).resolve().parent.parent
        missing = [name + "/" for name in ("engine", "user") if not (root / name).is_dir()]
        if missing:
            raise Refusal(
                "%s is not an agentics framework root (%s missing); pass --framework-root "
                "PATH naming the folder that holds engine/ and user/."
                % (root, " and ".join(missing))
            )
        self.say("")
        self.detail("framework root: %s" % root)
        return root

    # -- 2. harness name -----------------------------------------------

    def step_harness(self, root: Path) -> str:
        declared = read_declaration(root)
        available = harness_names(root)
        self.say("")
        self.say("1/4  harness")
        self.detail(
            "current declaration: %s"
            % (
                "user/harness.json names %r" % declared
                if declared
                else "none (no user/harness.json, or it names no harness)"
            )
        )
        self.detail(
            "available mechanics: %s"
            % (", ".join(available) if available else "none (engine/harness/ holds no .md file)")
        )
        name = self.ask_valid(
            "harness name", validate_harness_name, default=declared or DEFAULT_HARNESS
        )
        target = harness_file(root, name)
        if not target.is_file():
            self.missing_harness_file = True
            self.warn(
                MISSING_HARNESS_TEXT % ("engine/harness/%s.md" % name) + ". " + MAKE_HARNESS_NOTE
            )
        else:
            self.detail("mechanics file: engine/harness/%s.md" % name)
        return name

    # -- 3. orchestrator model -----------------------------------------

    def step_orchestrator(self, root: Path, name: str) -> str:
        self.say("")
        self.say("2/4  orchestrator model (the Orchestrator session)")
        default = None
        if name == DEFAULT_HARNESS:
            try:
                result = self.actions.query(MODEL_GET_ARGV)
            except Refusal as exc:
                # A `hermes` that is not installed cannot answer: that is "no default",
                # not a reason to abandon the whole wizard before any question.
                self.detail("no default: %s" % exc)
                result = None
            self.current_model = model_value(result)
            self.model_reachable = self.current_model is not None
            if self.model_reachable:
                self.detail(
                    "current %s: %s (from `%s`)"
                    % (MODEL_SETTING, self.current_model, " ".join(MODEL_GET_ARGV))
                )
                default = self.current_model
            else:
                self.detail("`%s` reported no value, so there is no default" % " ".join(MODEL_GET_ARGV))
        else:
            self.detail(
                "harness is %r, so the Hermes setting %s does not apply" % (name, MODEL_SETTING)
            )
        self.detail("blank keeps the orchestrator where it is")
        model = self.ask_valid(
            "orchestrator model", lambda value: None, default=default, required=False
        )
        if not model:
            self.detail("no orchestrator model answered; nothing will be set")
            return ""
        if name != DEFAULT_HARNESS:
            self.detail(
                "this framework cannot set the orchestrator model for %r: that setting lives "
                "in %s's own configuration, which this wizard does not write. Set it there "
                "yourself; nothing here will try." % (name, name)
            )
            return ""
        self.pending_model = model
        if self.current_model == model:
            self.detail(
                "no change: %s is already %r, so no command will run" % (MODEL_SETTING, model)
            )
            self.pending_model = None
        else:
            self.detail(
                "pending command: hermes config set %s %s" % (MODEL_SETTING, model)
            )
        return model

    # -- 4. tiers ------------------------------------------------------

    def step_tiers(self, root: Path) -> list:
        self.say("")
        self.say("3/4  task tiers")
        rows, status = read_rows(root)
        if status == "invalid":
            self.warn(
                "user/tiers.json is not a {tiers: [...]} document; it will be REPLACED by "
                "this wizard's two rows."
            )
        elif rows:
            self.warn(
                "user/tiers.json already lists %s; this wizard REPLACES them, it does not "
                "merge. The first row written is the review floor, so 'large' is written "
                "first." % plural(len(rows), "row")
            )

        collected = []
        for name in TIER_NAMES:
            prior = existing_row(rows, name)
            if prior:
                self.detail(
                    "seeding %s defaults from the existing row: model %r, provider %r"
                    % (name, row_default(prior, "model"), row_default(prior, "provider"))
                )
            self.say("")
            self.say("     %s tier" % name)
            model = self.ask_valid(
                "%s tier model" % name,
                lambda value: validate_field("%s tier model" % name, value),
                default=row_default(prior, "model") or None,
            )
            provider = self.ask_valid(
                "%s tier provider" % name,
                lambda value: validate_field("%s tier provider" % name, value),
                default=row_default(prior, "provider") or None,
            )
            reasoning = self.ask_valid(
                "%s tier reasoning" % name,
                lambda value: validate_field("%s tier reasoning" % name, value),
                default=row_default(prior, "reasoning") or DEFAULT_REASONING,
            )
            use_when = self.ask_valid(
                "%s tier use_when" % name,
                lambda value: validate_field("%s tier use_when" % name, value),
                default=(DEFAULT_LARGE_USE_WHEN if name == "large" else DEFAULT_SMALL_USE_WHEN),
            )
            if sentence_count(use_when) > 1:
                self.warn(
                    "%s tier use_when reads as %d sentences; one short sentence is the "
                    "classification contract the Orchestrator reads." % (name, sentence_count(use_when))
                )
            collected.append(tier_row(name, use_when, model, provider, reasoning))
        return collected

    # -- 4. directors --------------------------------------------------

    def step_directors(self, root: Path) -> tuple:
        self.say("")
        self.say("4/4  directors")
        current, current_extras, status = read_directors_registry(root)
        if status == "invalid":
            self.warn(
                "user/directors.json is unreadable or malformed (or not a registry "
                "the engine accepts); PRIMARY is shown as the current default and "
                "the file will be REPLACED if you confirm."
            )
        elif status == "ok":
            self.detail(
                "existing registry: default %r, %s"
                % (
                    current,
                    (
                        "additional names: " + ", ".join(current_extras)
                        if current_extras
                        else "no additional names"
                    ),
                )
            )
        self.detail("blank keeps the current default director name")

        default = None
        for _attempt in range(MAX_ATTEMPTS):
            raw = self.ask_exact(DEFAULT_DIRECTOR_LABEL % current + ": ")
            if not raw:
                default = current
                break
            problem = validate_director_name(raw)
            if problem:
                self.detail(problem)
                continue
            default = raw
            break
        if default is None:
            raise Refusal(
                "default director name: no usable answer after %d attempts." % MAX_ATTEMPTS
            )

        self.detail(
            "currently: %s; blank keeps these, names you enter are added"
            % (", ".join(current_extras) if current_extras else "none")
        )
        self.detail(
            "removing a director is not done here; use `python engine/directors.py remove` "
            "after install and a blank answer finishes"
        )
        extras: list = list(current_extras)
        invalid_attempts = 0
        while True:
            raw = self.ask_exact(ADDITIONAL_DIRECTOR_LABEL + ": ")
            if not raw:
                break
            problem = validate_director_name(raw)
            if problem is None and raw.casefold() == default.casefold():
                problem = (
                    "director %r is already the default name; names are case-insensitive." % raw
                )
            if problem is None:
                for existing in extras:
                    if existing.casefold() == raw.casefold():
                        problem = (
                            "director %r is already listed; names are case-insensitive." % raw
                        )
                        break
            if problem:
                invalid_attempts += 1
                self.detail(problem)
                if invalid_attempts >= MAX_ATTEMPTS:
                    raise Refusal(
                        "additional director names: no usable answer after %d attempts."
                        % MAX_ATTEMPTS
                    )
                continue
            invalid_attempts = 0
            extras.append(raw)
        problem = validate_directors_document(default, extras)
        if problem:
            raise Refusal(
                "the directors registry assembled from these answers would be refused "
                "by the engine: %s" % problem
            )
        self.detail(
            "directors: default %r, %s"
            % (default, plural(len(directors_document(default, extras)["directors"]) - 1, "additional name"))
        )
        return default, extras

    # -- 5. the plan ---------------------------------------------------

    def step_plan(
        self,
        root: Path,
        name: str,
        rows: Sequence[Mapping],
        model: str,
        directors: tuple,
    ) -> None:
        self.say("")
        self.say("plan")
        harness_text = render_json(harness_declaration(name))
        tiers_text = render_json(tiers_document(rows))
        directors_text = render_json(directors_document(directors[0], directors[1]))
        self.detail("write %s" % harness_path(root))
        for line in harness_text.rstrip("\n").splitlines():
            self.say("       " + line)
        self.detail("write %s" % tiers_path(root))
        for line in tiers_text.rstrip("\n").splitlines():
            self.say("       " + line)
        self.detail("write %s" % directors_path(root))
        for line in directors_text.rstrip("\n").splitlines():
            self.say("       " + line)
        if name == DEFAULT_HARNESS and model and self.pending_model:
            self.detail(
                "run hermes config set %s %s" % (MODEL_SETTING, model)
            )
            self.detail(
                "     after reading the current value, then read back to prove it took"
            )
        elif name == DEFAULT_HARNESS and model:
            self.detail("no command: %s is already %r" % (MODEL_SETTING, model))
        else:
            self.detail("no command: nothing here sets an orchestrator model")
        self.detail("first tier row: %s (the review floor)" % rows[0]["tier"])
        self.detail("nothing else is written: not .humans-only/, tasks/, archive/, run/, or")
        self.say("                session-latest.md.")
        self.say("")

    # -- 6. apply ------------------------------------------------------

    def apply(
        self,
        root: Path,
        name: str,
        rows: Sequence[Mapping],
        model: str,
        directors: tuple,
    ) -> None:
        self.actions.confirmed = True
        harness_text = render_json(harness_declaration(name))
        tiers_text = render_json(tiers_document(rows))
        directive = directors_document(directors[0], directors[1])
        directors_text = render_json(directive)
        harness_target = self.actions.write_bytes(root / HARNESS_REL, harness_text.encode("utf-8"))
        tiers_target = self.actions.write_bytes(root / TIERS_REL, tiers_text.encode("utf-8"))
        directors_target = self.actions.write_bytes(
            root / DIRECTORS_REL, directors_text.encode("utf-8")
        )
        self.say("")
        self.detail('wrote %s: {"name": "%s"}' % (harness_target, name))
        self.detail("wrote %s: %s" % (tiers_target, plural(len(rows), "tier")))
        self.detail(
            "wrote %s: default %s, %s"
            % (
                directors_target,
                directive["default"],
                plural(len(directive["directors"]), "director"),
            )
        )
        if not (name == DEFAULT_HARNESS and model and self.pending_model):
            if name == DEFAULT_HARNESS and model:
                self.detail("no command run: %s is already %r" % (MODEL_SETTING, model))
            self.detail("done")
            return
        try:
            self.set_model(model)
        except Refusal as exc:
            raise Refusal(
                "%s The three files were written, so only the orchestrator setting is "
                "outstanding." % exc
            )
        self.detail("done: restart the session so the Orchestrator picks the setting up")

    def set_model(self, model: str) -> None:
        """Get-then-set with a read-back, through the injected runner."""
        argv = ("hermes", "config", "set", MODEL_SETTING, model)
        self.detail("running: %s" % " ".join(argv))
        result = self.actions.run(argv)
        if result is None:
            raise Refusal("the config command was not run after confirmation.")
        require_ok(result, "the orchestrator model was not set")
        check = self.actions.query(MODEL_GET_ARGV)
        confirmed = model_value(check)
        if confirmed != model:
            raise Refusal(
                "`%s` ran and exited 0, but the read-back `%s` says %r instead of %r; the "
                "setting did not take effect."
                % (" ".join(argv), " ".join(MODEL_GET_ARGV), confirmed, model)
            )
        self.detail("verified by a second read: %s = %s" % (MODEL_SETTING, model))


# ---------------------------------------------------------------- self-test


class Checks:
    """A counted sequence of assertions; the first failure stops the test."""

    def __init__(self) -> None:
        self.count = 0
        self.stage = "start"

    def begin(self, name: str) -> None:
        self.stage = name

    def that(self, condition: object, message: str) -> None:
        self.count += 1
        if not condition:
            raise SelfTestFailure("[%s] %s" % (self.stage, message))


class FakeCli:
    """A stand-in ``hermes`` CLI: records every argv and keeps the model setting."""

    def __init__(self, model: str = "", fail: bool = False, ignore_set: bool = False) -> None:
        self.model = model
        self.fail = fail
        self.ignore_set = ignore_set
        self.calls: list = []

    def __call__(self, argv: Sequence[str]) -> CommandResult:
        argv = tuple(argv)
        self.calls.append(argv)
        if self.fail:
            return CommandResult(argv, 1, "", "shim: simulated hermes failure (exit 1)\n")
        if argv[:3] == ("hermes", "config", "get"):
            text = ("%s = %s\n" % (MODEL_SETTING, self.model)) if self.model else "not set\n"
            return CommandResult(argv, 0, text, "")
        if argv[:3] == ("hermes", "config", "set"):
            if not self.ignore_set:
                self.model = argv[4]
            return CommandResult(argv, 0, "Set %s in the profile config.\n" % argv[3], "")
        return CommandResult(argv, 0, "", "")

    @property
    def gets(self) -> list:
        return [call for call in self.calls if call[:3] == ("hermes", "config", "get")]

    @property
    def sets(self) -> list:
        return [call for call in self.calls if call[:3] == ("hermes", "config", "set")]


class MissingCli:
    """A machine with no ``hermes`` on PATH: every invocation refuses, as run_command does."""

    def __init__(self) -> None:
        self.calls: list = []

    def __call__(self, argv: Sequence[str]) -> CommandResult:
        argv = tuple(argv)
        self.calls.append(argv)
        raise Refusal(
            "cannot run `%s`: [WinError 2] not found; the orchestrator model was not set."
            % " ".join(argv)
        )

    @property
    def sets(self) -> list:
        return [call for call in self.calls if call[:3] == ("hermes", "config", "set")]


EXPECTED_HARNESS_TEXT = '{\n  "name": "hermes"\n}\n'
EXPECTED_DIRECTORS_TEXT = (
    "{\n"
    '  "default": "PRIMARY",\n'
    '  "directors": [\n'
    '    "PRIMARY"\n'
    "  ]\n"
    "}\n"
)
EXPECTED_TIERS_TEXT = (
    "{\n"
    '  "tiers": [\n'
    "    {\n"
    '      "tier": "large",\n'
    '      "use_when": "large or complicated work needing the strongest model",\n'
    '      "model": "hy4",\n'
    '      "provider": "opencode-go",\n'
    '      "reasoning": "high",\n'
    '      "state": "live"\n'
    "    },\n"
    "    {\n"
    '      "tier": "small",\n'
    '      "use_when": "small or simple work a cheaper model handles well",\n'
    '      "model": "hy4-flash",\n'
    '      "provider": "opencode-go",\n'
    '      "reasoning": "high",\n'
    '      "state": "live"\n'
    "    }\n"
    "  ]\n"
    "}\n"
)

#: The exact prompt labels the happy path asks, in order.
EXPECTED_PROMPTS = [
    "harness name",
    "orchestrator model",
    "large tier model",
    "large tier provider",
    "large tier reasoning",
    "large tier use_when",
    "small tier model",
    "small tier provider",
    "small tier reasoning",
    "small tier use_when",
    "Default Director Name When None Given (currently: PRIMARY)",
    "Additional director name (blank to finish)",
    "write these files",
]


def _snapshot(root: Path) -> dict:
    """Every file under the root, by bytes, to prove a run wrote nothing."""
    snapshot = {}
    for path in sorted(Path(root).rglob("*")):
        if path.is_file():
            snapshot[str(path)] = path.read_bytes()
    return snapshot


def _fake_framework(root: Path, mechanics: Sequence[str] = ("hermes",), harness: Optional[str] = None, tiers: Optional[str] = None, directors: Optional[str] = None) -> Path:
    """A framework root with the engine/ and user/ shape the wizard insists on."""
    (root / HARNESS_DIR_REL).mkdir(parents=True, exist_ok=True)
    for name in mechanics:
        (root / HARNESS_DIR_REL / (name + ".md")).write_text("# %s\n" % name, encoding="utf-8")
    (root / "user").mkdir(parents=True, exist_ok=True)
    if harness is not None:
        (root / HARNESS_REL).write_text(harness, encoding="utf-8")
    if tiers is not None:
        (root / TIERS_REL).write_text(tiers, encoding="utf-8")
    if directors is not None:
        (root / DIRECTORS_REL).write_text(directors, encoding="utf-8")
    return root


class ScriptedInput:
    """Answers a prompt from a fixed list, and records every prompt asked."""

    def __init__(self, answers: Sequence[str]) -> None:
        self.queue = list(answers)
        self.prompts: list = []
        self.raw_prompts: list = []

    def __call__(self, prompt: str = "") -> str:
        self.raw_prompts.append(prompt)
        label = prompt.split(" [", 1)[0].rstrip(": ").strip()
        self.prompts.append(label)
        if not self.queue:
            raise SelfTestFailure("the wizard asked %r with no scripted answer left" % prompt)
        return self.queue.pop(0)


def _scripted_run(
    root: Path,
    answers: Sequence[str],
    cli: Optional[Callable[[Sequence[str]], CommandResult]] = None,
    confirmed: bool = False,
) -> tuple:
    """Run the wizard in-process with a fake CLI and a monkeypatched input()."""
    out, err = io.StringIO(), io.StringIO()
    fake = cli if cli is not None else FakeCli()
    script = ScriptedInput(answers)
    saved = builtins.input
    builtins.input = script
    try:
        wizard = Wizard(
            framework_root=str(root),
            runner=fake,
            confirmed=confirmed,
            out=out,
            err=err,
        )
        code = wizard.run()
    finally:
        builtins.input = saved
    return code, out.getvalue(), err.getvalue(), fake, script.prompts, script.raw_prompts


def self_test(out: Optional[io.TextIOBase] = None) -> int:
    """Prove every path against fake roots in a tempdir; exit 0 or 1."""
    stream = out if out is not None else sys.stdout
    checks = Checks()
    try:
        _self_test_body(checks)
    except SelfTestFailure as exc:
        print("SELF-TEST FAIL: %s" % exc, file=stream)
        return 1
    except KeyboardInterrupt:
        print("SELF-TEST FAIL: [%s] interrupted" % checks.stage, file=stream)
        return 1
    except Exception as exc:  # a crash is a failed check, never a traceback
        print("SELF-TEST FAIL: [%s] %s: %s" % (checks.stage, type(exc).__name__, exc), file=stream)
        return 1
    print("SELF-TEST PASS (%d checks)" % checks.count, file=stream)
    return 0


def _self_test_body(checks: Checks) -> Checks:
    with tempfile.TemporaryDirectory(prefix="agentics-setup-selftest-") as tmp:
        base = Path(tmp)

        # 1. A fresh Hermes framework: the files land with the promised contents,
        #    the config set is get-then-set, and the prompt order is fixed.
        checks.begin("fresh install")
        root_a = _fake_framework(base / "a")
        cli_a = FakeCli()
        code, said, err, cli_a, prompts_a, raw_a = _scripted_run(
            root_a,
            ["", "hy4", "hy4", "opencode-go", "", "", "hy4-flash", "opencode-go", "", "", "", "", "y"],
            cli=cli_a,
        )
        checks.that(code == 0, "the wizard exited %d: %s" % (code, err.strip() or said[-400:]))
        harness_a = (root_a / HARNESS_REL).read_bytes()
        tiers_a = (root_a / TIERS_REL).read_bytes()
        directors_a = (root_a / DIRECTORS_REL).read_bytes()
        checks.that(
            harness_a == EXPECTED_HARNESS_TEXT.encode("utf-8"),
            "user/harness.json is not the promised content: %r" % harness_a,
        )
        checks.that(
            tiers_a == EXPECTED_TIERS_TEXT.encode("utf-8"),
            "user/tiers.json is not the promised content: %r" % tiers_a,
        )
        checks.that(
            directors_a == EXPECTED_DIRECTORS_TEXT.encode("utf-8"),
            "user/directors.json is not the promised content: %r" % directors_a,
        )
        checks.that(
            b"\r\n" not in harness_a and b"\r\n" not in tiers_a and b"\r\n" not in directors_a,
            "a write is not LF-only",
        )
        checks.that(
            not tiers_a.startswith(b"\xef\xbb\xbf") and not directors_a.startswith(b"\xef\xbb\xbf"),
            "a write carries a BOM",
        )
        checks.that(
            json.loads(tiers_a.decode("utf-8"))["tiers"][0]["tier"] == "large"
            and json.loads(tiers_a.decode("utf-8"))["tiers"][1]["tier"] == "small",
            "the tier rows are not large first, small second",
        )
        checks.that(prompts_a == EXPECTED_PROMPTS, "the prompt sequence was %r" % (prompts_a,))
        checks.that(
            "Default Director Name When None Given (currently: PRIMARY): " in raw_a,
            "the default director prompt is not the exact promised text: %r" % (raw_a,),
        )
        checks.that(
            raw_a.count("Default Director Name When None Given (currently: PRIMARY): ") == 1,
            "the fresh run did not show (currently: PRIMARY) exactly once",
        )
        checks.that(
            [call[:3] for call in cli_a.calls]
            == [
                ("hermes", "config", "get"),
                ("hermes", "config", "set"),
                ("hermes", "config", "get"),
            ],
            "the config step was not get, set, read-back: %r" % (cli_a.calls,),
        )
        checks.that(
            cli_a.sets == [("hermes", "config", "set", MODEL_SETTING, "hy4")],
            "the set command was %r" % (cli_a.sets,),
        )
        checks.that("verified by a second read" in said, "the read-back is not reported")
        checks.that(cli_a.model == "hy4", "the fake profile does not carry the model")
        checks.that("pending command: hermes config set delegation.model hy4" in said, "the pending command is not printed")
        checks.that(
            json.loads((root_a / TIERS_REL).read_text(encoding="utf-8"))["tiers"][0]["use_when"]
            == "large or complicated work needing the strongest model",
            "the large use_when default is not the promised sentence",
        )
        checks.that(
            json.loads((root_a / TIERS_REL).read_text(encoding="utf-8"))["tiers"][1]["reasoning"]
            == "high",
            "the small reasoning default is not high",
        )

        # 2. An existing declaration is the default, a missing mechanics file
        #    warns in the engine's words, and rows already there are reported as
        #    replaced - with the new rows still landed, large first.
        checks.begin("existing rows and missing file")
        root_b = _fake_framework(
            base / "b",
            mechanics=("hermes",),
            harness=render_json({"name": "other"}),
            tiers=render_json(
                {"tiers": [{"tier": "large", "use_when": "old", "model": "m0", "provider": "p0", "reasoning": "low", "state": "live"}]}
            ),
        )
        cli_b = FakeCli()
        code, said_b, err_b, cli_b, prompts_b, _raw_b = _scripted_run(
            root_b,
            ["", "hy4", "m1", "p1", "", "u one", "m2", "p2", "", "u two", "", "", "y"],
            cli=cli_b,
        )
        checks.that(code == 0, "the second run exited %d: %s" % (code, err_b.strip()))
        checks.that("current declaration: user/harness.json names 'other'" in said_b, "the existing declaration is not shown")
        checks.that(
            json.loads((root_b / HARNESS_REL).read_text(encoding="utf-8")) == {"name": "other"},
            "a blank answer did not take the existing declaration as its default",
        )
        checks.that(
            "harness file missing: engine/harness/other.md does not exist" in said_b,
            "the missing mechanics file is not warned about in the engine's words: %r" % said_b[-800:],
        )
        checks.that(
            "the make-harness guide walks an AI through writing one" in said_b,
            "the missing-file warning does not point at the make-harness guide",
        )
        checks.that(
            "already lists 1 row" in said_b and "REPLACES" in said_b,
            "existing rows are not reported as replaced: %r" % said_b[-800:],
        )
        checks.that(
            "The first row written is the review floor" in said_b,
            "the replace warning does not say the first row is the review floor",
        )
        rows_b = json.loads((root_b / TIERS_REL).read_text(encoding="utf-8"))["tiers"]
        checks.that(len(rows_b) == 2, "the old rows were merged instead of replaced: %r" % (rows_b,))
        checks.that(
            [row["tier"] for row in rows_b] == ["large", "small"] and rows_b[0]["model"] == "m1",
            "the replacement rows are not the answered ones, large first: %r" % (rows_b,),
        )
        checks.that(
            all(row["use_when"] != "old" for row in rows_b), "the replaced row's content survived"
        )
        checks.that(cli_b.calls == [], "a non-Hermes harness still ran a hermes command")
        checks.that(
            "that setting lives in other's own configuration" in said_b,
            "the non-Hermes answer is not reported as the harness's own setting: %r" % said_b[-600:],
        )

        # 3. Declining writes nothing, leaves no file, runs no command.
        checks.begin("decline")
        root_c = _fake_framework(base / "c")
        before = _snapshot(root_c)
        cli_c = FakeCli()
        code, said_c, err_c, cli_c, prompts_c, _raw_c = _scripted_run(
            root_c,
            ["", "hy4", "hy4", "opencode-go", "", "", "hy4-flash", "opencode-go", "", "", "", "", "n"],
            cli=cli_c,
        )
        checks.that(code == 0, "declining must exit 0, got %d: %s" % (code, err_c.strip()))
        checks.that(_snapshot(root_c) == before, "declining wrote a file")
        checks.that(
            not (root_c / HARNESS_REL).exists()
            and not (root_c / TIERS_REL).exists()
            and not (root_c / DIRECTORS_REL).exists(),
            "declining created user/harness.json, user/tiers.json or user/directors.json",
        )
        checks.that("nothing written" in said_c, "declining does not say 'nothing written': %r" % said_c[-200:])
        checks.that(cli_c.sets == [], "declining still ran `hermes config set`")
        checks.that(
            prompts_c[-1] == "write these files",
            "the last prompt is not the promised yes/no: %r" % (prompts_c[-1:],),
        )

        # 4. An unusable answer is asked again; a required field with no default
        #    is asked again rather than defaulted silently.
        checks.begin("validation")
        root_d = _fake_framework(base / "d")
        code, said_d, err_d, cli_d, _prompts, _raw_d = _scripted_run(
            root_d,
            ["two words", "hermes", "", "", "m1", "p1", "", "u one", "m2", "p2", "", "u two", "", "", "y"],
            cli=FakeCli(),
        )
        checks.that(code == 0, "the validation run exited %d: %s" % (code, err_d.strip()))
        checks.that(
            "a harness name cannot contain whitespace" in said_d, "a whitespace name was accepted"
        )
        checks.that(
            "a value is required: large tier model" in said_d,
            "a blank required field was not asked again: %r" % said_d[-600:],
        )
        checks.that(
            json.loads((root_d / HARNESS_REL).read_text(encoding="utf-8")) == {"name": "hermes"},
            "the accepted harness name did not land",
        )
        checks.that(
            json.loads((root_d / TIERS_REL).read_text(encoding="utf-8"))["tiers"][0]["use_when"] == "u one",
            "the re-asked fields did not land in the tiers file",
        )
        checks.that(cli_d.sets == [], "a blank orchestrator answer still ran a set")

        # 5. A disposed wizard (confirmation not given) cannot write, even when a
        #    caller asks it to; the path guard refuses the Director's paths.
        checks.begin("guards")
        root_e = _fake_framework(base / "e")
        actions = Actions(confirmed=False)
        actions.allow(root_e)
        target = actions.write_bytes(root_e / HARNESS_REL, b"x")
        checks.that(not target.exists(), "an unconfirmed write landed")
        refused = ""
        try:
            actions.write_bytes(root_e / "tasks" / "x.md", b"x")
        except Refusal as exc:
            refused = str(exc)
        checks.that("never the wizard's" in refused, "the guard allowed a write into tasks/: %r" % refused)
        refused = ""
        try:
            actions.write_bytes(base / "outside" / "x.md", b"x")
        except Refusal as exc:
            refused = str(exc)
        checks.that("outside the framework root" in refused, "the guard allowed a write outside the root: %r" % refused)

        # 6. A failing `hermes` is one refusal naming the command and the exit code.
        checks.begin("command failure")
        root_f = _fake_framework(base / "f")
        code, said_f, err_f, cli_f, _prompts, _raw_f = _scripted_run(
            root_f,
            ["", "hy4", "hy4", "opencode-go", "", "", "hy4-flash", "opencode-go", "", "", "", "", "y"],
            cli=FakeCli(fail=True),
        )
        checks.that(code == 2, "a failing hermes must exit 2, got %d" % code)
        checks.that(err_f.startswith("ERROR: "), "the failure is not one ERROR line: %r" % err_f[:80])
        checks.that("exited 1" in err_f, "the refusal does not name the exit code: %r" % err_f.strip())
        checks.that("simulated hermes failure" in err_f, "the CLI's own detail is dropped")
        checks.that("The three files were written" in err_f, "the refusal does not say the files were written")
        checks.that("Traceback" not in err_f, "a failing command produced a traceback")

        # 7. A read-back that disagrees is a refusal, not a success report.
        checks.begin("read-back")
        root_g = _fake_framework(base / "g")
        cli_g = FakeCli(ignore_set=True)
        code, said_g, err_g, cli_g, _prompts, _raw_g = _scripted_run(
            root_g,
            ["", "hy4", "hy4", "opencode-go", "", "", "hy4-flash", "opencode-go", "", "", "", "", "y"],
            cli=cli_g,
        )
        checks.that(code == 2, "a stale read-back must exit 2, got %d" % code)
        checks.that(
            "read-back" in err_g and "did not take effect" in err_g,
            "the stale read-back is not reported: %r" % err_g.strip(),
        )

        # 8. A model already set is reported as no change and no command runs.
        checks.begin("already set")
        root_h = _fake_framework(base / "h")
        cli_h = FakeCli(model="hy4")
        code, said_h, err_h, cli_h, _prompts, _raw_h = _scripted_run(
            root_h,
            ["", "", "hy4", "opencode-go", "", "", "hy4-flash", "opencode-go", "", "", "", "", "y"],
            cli=cli_h,
        )
        checks.that(code == 0, "the already-set run exited %d: %s" % (code, err_h.strip()))
        checks.that(
            "no change: delegation.model is already 'hy4'" in said_h,
            "an already-set model is not reported as no change: %r" % said_h[-600:],
        )
        checks.that(cli_h.sets == [], "an already-set model still ran `hermes config set`")
        checks.that(
            json.loads((root_h / HARNESS_REL).read_text(encoding="utf-8")) == {"name": "hermes"},
            "the already-set run did not write the declaration",
        )

        # 9. A machine with no `hermes` on PATH is "no default", not an abandoned wizard.
        checks.begin("no hermes on PATH")
        root_i = _fake_framework(base / "i")
        missing_cli = MissingCli()
        code, said_i, err_i, missing_cli, _prompts, _raw_i = _scripted_run(
            root_i,
            ["", "", "m1", "p1", "", "", "m2", "p2", "", "", "", "", "y"],
            cli=missing_cli,
        )
        checks.that(code == 0, "an unreachable hermes exited %d: %s" % (code, err_i.strip()))
        checks.that(
            "no default: cannot run `hermes config get delegation.model`" in said_i,
            "an unreachable hermes is not reported as no default: %r" % said_i[:600],
        )
        checks.that(missing_cli.sets == [], "an unreachable hermes still attempted a set")
        checks.that(
            json.loads((root_i / HARNESS_REL).read_text(encoding="utf-8")) == {"name": "hermes"}
            and len(json.loads((root_i / TIERS_REL).read_text(encoding="utf-8"))["tiers"]) == 2,
            "the wizard did not finish writing when hermes was unreachable",
        )

        # 10. Directors: an existing default is shown in the exact prompt and kept
        #     by a blank answer, extras are collected until blank, duplicates are
        #     refused and re-asked, and the file is default-first and deduped.
        checks.begin("directors rerun and extras")
        root_j = _fake_framework(
            base / "j",
            directors=render_json({"default": "Dana", "directors": ["Dana", "Eli"]}),
        )
        code, said_j, err_j, _cli_j, _prompts_j, raw_j = _scripted_run(
            root_j,
            ["", "", "m1", "p1", "", "u one", "m2", "p2", "", "u two", "", "Eli", "eli", "Alex", "", "y"],
            cli=FakeCli(),
        )
        checks.that(code == 0, "the directors rerun exited %d: %s" % (code, err_j.strip()))
        checks.that(
            "Default Director Name When None Given (currently: Dana): " in raw_j,
            "an existing custom default is not shown in the exact prompt: %r" % (raw_j,),
        )
        checks.that(
            raw_j.count("Additional director name (blank to finish): ") == 4,
            "the additional-name loop did not ask once per entry plus the blank: %r" % (raw_j,),
        )
        checks.that(
            "is already listed" in said_j,
            "a duplicate extra was not refused with a message: %r" % said_j,
        )
        checks.that(
            "currently: Eli; blank keeps these, names you enter are added" in said_j,
            "the rerun does not say the existing extras are kept and entered names added: %r"
            % said_j,
        )
        checks.that(
            "write %s" % directors_path(root_j) in said_j,
            "the plan does not mention user/directors.json",
        )
        directors_j = json.loads((root_j / DIRECTORS_REL).read_text(encoding="utf-8"))
        checks.that(
            directors_j == {"default": "Dana", "directors": ["Dana", "Eli", "Alex"]},
            "directors.json is not default-first with extras in order: %r" % (directors_j,),
        )
        checks.that(
            "Eli" in directors_j["directors"] and "Alex" in directors_j["directors"],
            "the existing extra Eli was dropped or the new name Alex was not added: %r"
            % (directors_j,),
        )
        checks.that(
            directors_j["default"] in directors_j["directors"]
            and directors_j["directors"][0] == directors_j["default"],
            "the default is not the first member of directors",
        )
        checks.that(
            len({name.casefold() for name in directors_j["directors"]}) == len(directors_j["directors"]),
            "directors.json carries a case-insensitive duplicate",
        )
        checks.that(
            directors_engine().load(root_j) == ("Dana", ["Dana", "Eli", "Alex"]),
            "the written directors.json is not accepted by engine/agentics_directors.load",
        )

        # 10b. Blank answers on a rerun preserve every existing additional name
        #      and rewrite the same set.
        checks.begin("directors preserve extras")
        root_j2 = _fake_framework(
            base / "j2",
            directors=render_json({"default": "Dana", "directors": ["Dana", "Eli"]}),
        )
        code, said_j2, err_j2, _cli_j2, _prompts_j2, raw_j2 = _scripted_run(
            root_j2,
            ["", "", "m1", "p1", "", "u one", "m2", "p2", "", "u two", "", "", "y"],
            cli=FakeCli(),
        )
        checks.that(code == 0, "the preserve-extras rerun exited %d: %s" % (code, err_j2.strip()))
        checks.that(
            raw_j2.count("Default Director Name When None Given (currently: Dana): ") == 1,
            "the rerun default prompt is not the exact expected text: %r" % (raw_j2,),
        )
        checks.that(
            raw_j2.count("Additional director name (blank to finish): ") == 1,
            "a blank answer did not finish the additional-names loop at once: %r" % (raw_j2,),
        )
        checks.that(
            "currently: Eli; blank keeps these, names you enter are added" in said_j2,
            "the preserve rerun does not state what is kept: %r" % said_j2,
        )
        directors_j2 = json.loads((root_j2 / DIRECTORS_REL).read_text(encoding="utf-8"))
        checks.that(
            directors_j2 == {"default": "Dana", "directors": ["Dana", "Eli"]},
            "blank answers dropped or changed the existing additional names: %r" % (directors_j2,),
        )
        checks.that(
            directors_engine().load(root_j2) == ("Dana", ["Dana", "Eli"]),
            "the preserved directors.json is not accepted by the engine",
        )

        # 10c. A Straße/Strasse pair is a casefold duplicate: refused as the
        #      default's duplicate and as an extra duplicate; the file written
        #      loads under the engine's rules.
        checks.begin("directors casefold duplicates")
        root_n = _fake_framework(base / "n")
        code, said_n, err_n, _cli_n, _prompts_n, raw_n = _scripted_run(
            root_n,
            [
                "", "", "m1", "p1", "", "u one", "m2", "p2", "", "u two",
                "Straße", "Strasse", "", "y",
            ],
            cli=FakeCli(),
        )
        checks.that(code == 0, "the Straße default run exited %d: %s" % (code, err_n.strip()))
        checks.that(
            "already the default name" in said_n and "Strasse" in said_n,
            "Strasse was not refused as a casefold duplicate of the default Straße: %r"
            % said_n,
        )
        directors_n = json.loads((root_n / DIRECTORS_REL).read_text(encoding="utf-8"))
        checks.that(
            directors_n == {"default": "Straße", "directors": ["Straße"]},
            "the casefold duplicate was written: %r" % (directors_n,),
        )
        checks.that(
            directors_engine().load(root_n) == ("Straße", ["Straße"]),
            "the written Straße registry is refused by the engine",
        )

        root_n2 = _fake_framework(base / "n2")
        code, said_n2, err_n2, _cli_n2, _prompts_n2, raw_n2 = _scripted_run(
            root_n2,
            [
                "", "", "m1", "p1", "", "u one", "m2", "p2", "", "u two",
                "", "Straße", "Strasse", "Eli", "", "y",
            ],
            cli=FakeCli(),
        )
        checks.that(code == 0, "the Straße extra run exited %d: %s" % (code, err_n2.strip()))
        checks.that(
            "is already listed" in said_n2 and "Strasse" in said_n2,
            "Strasse was not refused as a casefold duplicate extra of Straße: %r"
            % said_n2,
        )
        directors_n2 = json.loads((root_n2 / DIRECTORS_REL).read_text(encoding="utf-8"))
        checks.that(
            directors_n2 == {"default": "PRIMARY", "directors": ["PRIMARY", "Straße", "Eli"]},
            "the casefold duplicate extra was written: %r" % (directors_n2,),
        )
        checks.that(
            directors_engine().load(root_n2)
            == ("PRIMARY", ["PRIMARY", "Straße", "Eli"]),
            "the written Straße extras registry is refused by the engine",
        )

        # 11. An invalid default is re-asked (control character, then too long),
        #     the accepted name is trimmed, and an extra matching the default
        #     case-insensitively is refused and re-asked.
        checks.begin("directors validation")
        root_k = _fake_framework(base / "k")
        code, said_k, err_k, _cli_k, _prompts_k, raw_k = _scripted_run(
            root_k,
            [
                "",
                "",
                "m1",
                "p1",
                "",
                "u one",
                "m2",
                "p2",
                "",
                "u two",
                "bad\x07name",
                "x" * 65,
                " Dana ",
                "dana",
                "",
                "y",
            ],
            cli=FakeCli(),
        )
        checks.that(code == 0, "the directors validation run exited %d: %s" % (code, err_k.strip()))
        checks.that(
            raw_k.count("Default Director Name When None Given (currently: PRIMARY): ") == 3,
            "an invalid default was not re-asked twice: %r" % (raw_k,),
        )
        checks.that(
            "control" in said_k and "characters" in said_k,
            "a control character in a default was accepted: %r" % said_k,
        )
        checks.that(
            "64 characters" in said_k,
            "a 65-character default was accepted: %r" % said_k,
        )
        checks.that(
            "already the default name" in said_k,
            "an extra matching the default was not refused: %r" % said_k,
        )
        directors_k = json.loads((root_k / DIRECTORS_REL).read_text(encoding="utf-8"))
        checks.that(
            directors_k == {"default": "Dana", "directors": ["Dana"]},
            "the trimmed default or refused extra did not land as promised: %r" % (directors_k,),
        )

        # 12. An unreadable directors.json is warned about, shown as PRIMARY, and
        #     replaced; it never crashes the wizard.
        checks.begin("directors unreadable")
        root_l = _fake_framework(base / "l", directors="{not json")
        code, said_l, err_l, _cli_l, _prompts_l, raw_l = _scripted_run(
            root_l,
            ["", "", "m1", "p1", "", "u one", "m2", "p2", "", "u two", "", "", "y"],
            cli=FakeCli(),
        )
        checks.that(code == 0, "an unreadable directors.json exited %d: %s" % (code, err_l.strip()))
        checks.that(
            "Default Director Name When None Given (currently: PRIMARY): " in raw_l,
            "an unreadable directors.json did not show PRIMARY: %r" % (raw_l,),
        )
        checks.that(
            "unreadable or malformed" in said_l,
            "an unreadable directors.json is not warned about: %r" % said_l,
        )
        checks.that(
            json.loads((root_l / DIRECTORS_REL).read_text(encoding="utf-8"))
            == {"default": "PRIMARY", "directors": ["PRIMARY"]},
            "an unreadable directors.json was not replaced with the answer",
        )

        # 12b. Any registry the engine would refuse (a missing 'directors' key,
        #      duplicates, a default that is not a member, an unknown key) is
        #      reported invalid: warned about, shown as PRIMARY, and replaced.
        checks.begin("directors invalid registry")
        malformed_documents = [
            render_json({"default": "Dana"}),
            render_json({"default": "Dana", "directors": ["Dana", "Dana"]}),
            render_json({"default": "Zed", "directors": ["Dana"]}),
            render_json({"default": "Dana", "directors": ["Dana"], "extra": 1}),
        ]
        for index, text in enumerate(malformed_documents):
            root_bad = _fake_framework(base / ("bad%d" % index), directors=text)
            code, said_bad, err_bad, _cli_bad, _prompts_bad, raw_bad = _scripted_run(
                root_bad,
                ["", "", "m1", "p1", "", "u one", "m2", "p2", "", "u two", "", "", "y"],
                cli=FakeCli(),
            )
            checks.that(
                code == 0,
                "malformed registry %d exited %d: %s" % (index, code, err_bad.strip()),
            )
            checks.that(
                "Default Director Name When None Given (currently: PRIMARY): " in raw_bad,
                "malformed registry %d was not shown as PRIMARY: %r" % (index, raw_bad),
            )
            checks.that(
                "unreadable or malformed" in said_bad,
                "malformed registry %d is not warned about: %r" % (index, said_bad),
            )
            checks.that(
                "currently: none; blank keeps these, names you enter are added" in said_bad,
                "malformed registry %d does not say no extras are kept: %r"
                % (index, said_bad),
            )
            checks.that(
                json.loads((root_bad / DIRECTORS_REL).read_text(encoding="utf-8"))
                == {"default": "PRIMARY", "directors": ["PRIMARY"]},
                "malformed registry %d was not replaced with the accepted answer" % index,
            )

        # 12c. Five consecutive invalid answers for the default, and separately
        #      for additional names, exit 2 and write nothing.
        checks.begin("directors attempts exhausted")
        root_o = _fake_framework(base / "o")
        before_o = _snapshot(root_o)
        code, said_o, err_o, _cli_o, _prompts_o, raw_o = _scripted_run(
            root_o,
            [
                "", "", "m1", "p1", "", "u one", "m2", "p2", "", "u two",
                "bad\x07name", "bad\x07name", "bad\x07name", "bad\x07name", "bad\x07name",
            ],
            cli=FakeCli(),
        )
        checks.that(code == 2, "five invalid default answers must exit 2, got %d" % code)
        checks.that(
            "default director name: no usable answer after 5 attempts" in err_o,
            "the exhausted-default refusal is missing: %r" % err_o.strip(),
        )
        checks.that(
            raw_o.count("Default Director Name When None Given (currently: PRIMARY): ") == 5,
            "the default prompt was not asked exactly five times: %r" % (raw_o,),
        )
        checks.that(_snapshot(root_o) == before_o, "exhausted default answers wrote a file")

        root_p = _fake_framework(base / "p")
        before_p = _snapshot(root_p)
        code, said_p, err_p, _cli_p, _prompts_p, raw_p = _scripted_run(
            root_p,
            [
                "", "", "m1", "p1", "", "u one", "m2", "p2", "", "u two",
                "", "bad\x07name", "bad\x07name", "bad\x07name", "bad\x07name", "bad\x07name",
            ],
            cli=FakeCli(),
        )
        checks.that(code == 2, "five invalid extra answers must exit 2, got %d" % code)
        checks.that(
            "additional director names: no usable answer after 5 attempts" in err_p,
            "the exhausted-extras refusal is missing: %r" % err_p.strip(),
        )
        checks.that(
            raw_p.count("Additional director name (blank to finish): ") == 5,
            "the additional-name prompt was not asked exactly five times: %r" % (raw_p,),
        )
        checks.that(_snapshot(root_p) == before_p, "exhausted extra answers wrote a file")

        # 13. The self-test reports a crash as a named failure, never a traceback.
        checks.begin("self-test catch-all")
        saved_body = globals()["_self_test_body"]

        def _boom(_checks: Checks) -> Checks:
            raise OSError("simulated tempdir failure")

        globals()["_self_test_body"] = _boom
        try:
            buffer = io.StringIO()
            crashed = self_test(buffer)
            crash_text = buffer.getvalue()
        finally:
            globals()["_self_test_body"] = saved_body
        checks.that(crashed == 1, "a crashing self-test exited %d, expected 1" % crashed)
        checks.that(crash_text.startswith("SELF-TEST FAIL"), "a crash was not reported as FAIL")
        checks.that("simulated tempdir failure" in crash_text, "the crash message was dropped")
        checks.that("Traceback" not in crash_text, "the crashing self-test printed a traceback")
    return checks


# --------------------------------------------------------------------- CLI


FLOW_TEXT = (
    "prompts, in order:\n"
    "  1 harness name            default: the existing user/harness.json, else \"hermes\";\n"
    "                            a name with whitespace is asked again; a missing\n"
    "                            engine/harness/<name>.md warns and continues\n"
    "  2 orchestrator model      default: `hermes config get delegation.model` when it\n"
    "                            answers, else none; blank leaves it as it is\n"
    "  3 large tier              model, provider, reasoning (default high), use_when\n"
    "  4 small tier              model, provider, reasoning (default high), use_when\n"
    "  5 default director        'Default Director Name When None Given (currently: <name>)'\n"
    "                            blank keeps the current default (PRIMARY when unset);\n"
    "                            an invalid name is asked again; a registry the engine\n"
    "                            would refuse is warned about and replaced on confirm\n"
    "  6 additional directors    'Additional director name (blank to finish)' in a loop\n"
    "                            starting from the existing additional names; blank keeps\n"
    "                            them all; names entered are added; duplicates against\n"
    "                            the default or the list are refused and re-asked\n"
    "  7 write these files       the plan above it; any answer but y/yes writes nothing\n"
    "\n"
    "writes, only after the final yes:\n"
    "  user/harness.json         {\"name\": \"<harness_name>\"}\n"
    "  user/tiers.json           {\"tiers\": [large row, small row]} - first row is the\n"
    "                            review floor, so large is written first\n"
    "  user/directors.json       {\"default\": \"<name>\", \"directors\": [<default>, ...]} -\n"
    "                            default first and always a member, names unique\n"
    "                            case-insensitively (casefold); existing additional\n"
    "                            names are kept, entered names are added\n"
    "  hermes config set         delegation.model <value>, only on the hermes harness and\n"
    "                            only when the value differs; read back to prove it took\n"
    "\n"
    "never touched: .humans-only/, tasks/, archive/, run/, session-latest.md\n"
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="install/setup.py",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Declare the harness, the orchestrator model, the two task tiers and the\n"
            "director names, written to user/harness.json, user/tiers.json and\n"
            "user/directors.json.\n"
            "Interactive: every question shows its default, every write is printed with its\n"
            "target and content, and nothing is written before the final yes.\n"
            "\n"
            "Run it with `py -3` (the Windows launcher); on a POSIX host `python3` is the\n"
            "same interpreter."
        ),
        epilog=FLOW_TEXT
        + "\n"
        + "flags:\n"
        "  --framework-root PATH   the agentics framework root (default: the folder above\n"
        "                          this script's folder)\n"
        "  --self-test             run the wizard's own checks against a tempdir, then exit\n"
        "\n"
        "examples:\n"
        "  py -3 install/setup.py\n"
        "  py -3 install/setup.py --self-test\n",
    )
    parser.add_argument(
        "--framework-root",
        metavar="PATH",
        help="agentics framework root (default: the folder above this script's folder)",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="run the wizard's own checks against a tempdir framework root, then exit",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.self_test:
        if args.framework_root:
            parser.error("--self-test runs against its own tempdir; it takes no --framework-root")
        return self_test()
    return Wizard(framework_root=args.framework_root).run()


if __name__ == "__main__":
    sys.exit(main())
