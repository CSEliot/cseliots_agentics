#!/usr/bin/env python3
"""Hermes install: the any-harness short steps, automated.

The protocol already runs on Hermes by hand (engine/harness/hermes.md); this
installer does the rows a script can do, and prints every action before
performing it.

  py -3 install/hermes.py --profile NAME             perform the plan (this is the install)
  py -3 install/hermes.py --profile NAME --dry-run   the plan only, nothing written

The profile is required: --profile NAME selects which Hermes profile's config
the backend switch is written to, and there is no default (say 'default' for
the default profile).

`py -3` is the Windows launcher; `python3` is the same interpreter on a POSIX
host (the framework's engine commands are spelled `python engine/...`).

Steps, in order: resolve the framework root, resolve the Hermes install tree
from the `hermes` launcher on PATH (seam-first: only a tree carrying
plugins/delegation/default qualifies, never a Hermes home that merely has a
plugins/ folder), copy the tiers backend into
<hermes-root>/plugins/delegation/tiers with its DEFAULT_TIERS_FILE line
rewritten to this framework root's absolute user/tiers.json, read the
delegation backend and set it only when it is not already `tiers`, declare this
harness in user/harness.json, seed the notification channel template into an
untouched user/channels.json, and print the verification summary. The manual
step afterwards is a session restart: the delegation backend is read at session
start.

The one writing `hermes` command is `--profile NAME config set delegation.backend tiers`, and
it runs unless `--dry-run` is set; `config get` is read-only and runs in both modes,
so a rerun proposes nothing and sets nothing. --self-test injects a fake runner
in their place, so a test run never touches a real Hermes. Every file mutation
goes through Actions, so a dry run cannot write and the plan and the run cannot
diverge.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping, Optional, Sequence

# --------------------------------------------------------------- constants

SEAM_GUIDE_URL = (
    "https://hermes-agent.nousresearch.com/docs/developer-guide/delegation-provider-plugin"
)

BACKEND_SETTING = "delegation.backend"
BACKEND_NAME = "tiers"

#: The exact refusal printed (stderr) when no --profile is given.
PROFILE_REQUIRED_LINE = "profile name required, if default say 'default'"


def validate_profile(profile):
    """A legal profile name: a non-empty string with no whitespace."""
    if not isinstance(profile, str) or not profile or any(ch.isspace() for ch in profile):
        raise Refusal(
            "invalid --profile %r: the profile name must be non-empty with no whitespace"
            % (profile,)
        )
    return profile


def config_get_argv(profile):
    """The read-only config-get argv for one profile."""
    return ("hermes", "--profile", profile, "config", "get", BACKEND_SETTING)


def config_set_argv(profile):
    """The writing config-set argv for one profile."""
    return ("hermes", "--profile", profile, "config", "set", BACKEND_SETTING, BACKEND_NAME)

HARNESS_NAME = "hermes"

PAYLOAD_REL = Path("install") / "plugins" / "delegation" / "tiers"
PLUGIN_REL = Path("plugins") / "delegation" / "tiers"
SEAM_REL = Path("plugins") / "delegation" / "default"
HARNESS_REL = Path("user") / "harness.json"
CHANNELS_REL = Path("user") / "channels.json"
TIERS_DATA_REL = Path("user") / "tiers.json"

EMPTY_SCAFFOLD = {"channels": []}

#: The channel entry contract (engine/agentics_notify.py): nothing else is allowed.
CHANNEL_KEYS = frozenset({"name", "driver", "params", "priority", "state", "note"})

#: The plugin module and the tier-path line the install rewrites.
TIERS_MODULE = "__init__.py"
TIERS_PLACEHOLDER = "__AGENTICS_TIERS_FILE__"
TIERS_PATH_PREFIX = "DEFAULT_TIERS_FILE = Path("

#: How long one `hermes` invocation may take before it is abandoned.
COMMAND_TIMEOUT = 180

#: A UTF-8 byte-order mark, preserved when a file already carries one.
BOM = b"\xef\xbb\xbf"

#: How far up from a launcher path the install tree may sit.
MAX_PARENT_HOPS = 6

#: Launcher file names tried on PATH, in order (PATHEXT applies on Windows).
LAUNCHER_NAMES = ("hermes", "hermes.exe", "hermes.cmd", "hermes.bat", "hermes.sh")

#: Cache and VCS noise, never part of a plugin payload or a drift verdict.
IGNORED_DIRS = frozenset({"__pycache__"})
IGNORED_SUFFIXES = frozenset({".pyc", ".pyo"})

STEP_COUNT = 8


class Refusal(Exception):
    """A step refused: the plan stops, the reason is the answer, the exit is 2."""


class SelfTestFailure(Exception):
    """One self-test check failed; the message names it."""


# ----------------------------------------------------------------- helpers


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def render_json(data: object) -> str:
    """The canonical file text: indent-2 JSON, one trailing newline, UTF-8."""
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def newline_of(data: bytes) -> str:
    """The newline style of a text file, so a rewrite keeps it."""
    return "\r\n" if b"\r\n" in data else "\n"


def render_text(text: str, like: Optional[bytes] = None) -> bytes:
    """The canonical text, adapted to an existing file's BOM and newline style.

    Preserving both byte-exactly is the point: a CRLF file stays CRLF and a BOM
    stays a BOM, because a rewrite must not be the reason a file's style moves.
    With no existing file there is nothing to preserve.
    """
    if like and newline_of(like) == "\r\n":
        text = text.replace("\n", "\r\n")
    data = text.encode("utf-8")
    if like and like.startswith(BOM):
        data = BOM + data
    return data


def plural(count: int, word: str) -> str:
    return "%d %s%s" % (count, word, "" if count == 1 else "s")


def channel_template() -> dict:
    """The Hermes notification channels a fresh install starts from.

    Signal is live at priority 1 because a Hermes install sends it through its
    own CLI. ntfy is suspended at priority 2 with a placeholder conf path: a
    live ntfy row without a real topic would fail every relay, so the row
    stays inert until the Director points it at a conf and flips it.
    """
    return {
        "channels": [
            {
                "name": "signal",
                "driver": "argv",
                "params": {"template": ["hermes", "send", "--to", "signal", "{message}"]},
                "priority": 1,
                "state": "live",
            },
            {
                "name": "ntfy",
                "driver": "http_post",
                "params": {
                    "server": "https://ntfy.sh",
                    "topic_source": "<your-ntfy-conf-path>",
                },
                "priority": 2,
                "state": "suspended",
                "note": "set topic_source to your conf path, then set_channel ntfy live",
            },
        ]
    }


def payload_files(directory: Path) -> dict:
    """Every file of a plugin folder as ``{relative posix path: bytes}``.

    Caches and VCS noise are skipped: they are neither payload nor drift.
    """
    files = {}
    for path in sorted(directory.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(directory)
        if any(part in IGNORED_DIRS or part.startswith(".") for part in relative.parts):
            continue
        if relative.suffix in IGNORED_SUFFIXES:
            continue
        files[relative.as_posix()] = path.read_bytes()
    return files


def tiers_data_path(framework_root: Path) -> Path:
    """The tiers file the installed backend must name: ``<framework-root>/user/tiers.json``."""
    return Path(framework_root) / TIERS_DATA_REL


def tier_line(framework_root: Path) -> str:
    """The installed form of the plugin's DEFAULT_TIERS_FILE assignment."""
    return '%s"%s")' % (TIERS_PATH_PREFIX, tiers_data_path(framework_root).as_posix())


def install_tier_line(text: str, framework_root: Path) -> tuple:
    """``(text, previous)``: the module text with its tier path line installed.

    ``previous`` is the assignment line that was replaced, or None when the
    module carries no ``DEFAULT_TIERS_FILE`` assignment at all.
    """
    wanted = tier_line(framework_root)
    lines = text.splitlines(keepends=True)
    for index, line in enumerate(lines):
        body = line.rstrip("\r\n")
        if not body.startswith(TIERS_PATH_PREFIX):
            continue
        lines[index] = wanted + line[len(body):]
        return "".join(lines), body
    return text, None


def installed_form(payload: Mapping[str, bytes], framework_root: Path) -> tuple:
    """The canonical installed form: the payload with its tier path line installed.

    Returns ``(files, rewrites)``. Every idempotency and drift comparison is made
    against this form, never against the shipped bytes, because the shipped
    bytes carry the placeholder and the installed copy must not.
    """
    files = dict(payload)
    module = files.get(TIERS_MODULE)
    if module is None:
        raise Refusal(
            "the installer payload carries no %s, so the plugin cannot hold its tier path."
            % TIERS_MODULE
        )
    try:
        text = module.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise Refusal("the payload's %s is not valid UTF-8: %s" % (TIERS_MODULE, exc))
    rewritten, previous = install_tier_line(text, Path(framework_root))
    if previous is None:
        raise Refusal(
            "the payload's %s carries no `%s...` line, so the install cannot point it at %s; "
            "this payload is broken."
            % (TIERS_MODULE, TIERS_PATH_PREFIX, tiers_data_path(framework_root))
        )
    if TIERS_PLACEHOLDER not in previous:
        # A payload that already names a concrete path installs that checkout's
        # path on every other machine: the shipped tree must carry the placeholder.
        raise Refusal(
            "the payload's %s names a concrete tier path (%s) instead of the %s placeholder; "
            "the shipped payload must carry no machine path. Restore the placeholder line."
            % (TIERS_MODULE, previous.strip(), TIERS_PLACEHOLDER)
        )
    files[TIERS_MODULE] = rewritten.encode("utf-8")
    rewrites = ["%s: %s -> %s" % (TIERS_MODULE, previous.strip(), tier_line(framework_root))]
    return files, rewrites


def _existing_ancestor(path: Path) -> Path:
    """The nearest existing ancestor of ``path`` (``path`` itself when it exists)."""
    target = Path(path)
    while not target.exists() and target != target.parent:
        target = target.parent
    return target


def ensure_dir_target(path: Path) -> None:
    """Refuse when a directory cannot exist at ``path``: a file is in the way."""
    ancestor = _existing_ancestor(path)
    if ancestor.exists() and not ancestor.is_dir():
        raise Refusal(
            "cannot create %s: %s is a file, so it cannot also hold a folder. Move it "
            "aside and re-run." % (path, ancestor)
        )


def ensure_file_target(path: Path) -> None:
    """Refuse when a file cannot be written at ``path``: a directory is in the way."""
    target = Path(path)
    if target.exists() and not target.is_file():
        raise Refusal(
            "cannot write %s: a %s sits at that path, and a file belongs there. Move it "
            "aside and re-run."
            % (target, "directory" if target.is_dir() else "special file")
        )
    ancestor = _existing_ancestor(target.parent)
    if ancestor.exists() and not ancestor.is_dir():
        raise Refusal(
            "cannot write %s: %s is a file, so it cannot also hold a folder."
            % (target, ancestor)
        )


def explicit_root(value: str, flag: str) -> Path:
    """An explicitly passed root: absolute, not a filesystem root, normalized."""
    if value is None or not str(value).strip():
        raise Refusal("%s needs a path." % flag)
    raw = Path(str(value).strip()).expanduser()
    if not raw.is_absolute():
        raise Refusal(
            "%s %r is not an absolute path: a relative or drive-relative path resolves "
            "against the current directory, which is how a typo silently targets another "
            "tree. Pass an absolute path, for example %s."
            % (flag, value, "C:/path/to/tree" if os.name == "nt" else "/path/to/tree")
        )
    root = _normalize(raw)
    if len(root.parts) <= 1:
        raise Refusal(
            "%s %r is a filesystem root, not a tree to install into." % (flag, value)
        )
    return root


# ----------------------------------------------------------------- actions


@dataclass
class CommandResult:
    """One finished ``hermes`` invocation."""

    argv: tuple
    returncode: int
    stdout: str = ""
    stderr: str = ""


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
            "`%s` did not finish within %d seconds, so it was abandoned; the backend "
            "setting was not applied." % (said, COMMAND_TIMEOUT)
        )
    except OSError as exc:
        raise Refusal("cannot run `%s`: %s; the backend setting was not applied." % (said, exc))
    return CommandResult(
        tuple(argv), completed.returncode, completed.stdout or "", completed.stderr or ""
    )


def require_ok(result: CommandResult) -> CommandResult:
    """Refuse when a command failed, quoting the CLI's own last line of detail."""
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip().splitlines()
        raise Refusal(
            "`%s` exited %d%s; the backend setting was not applied."
            % (
                " ".join(result.argv),
                result.returncode,
                (": " + detail[-1]) if detail else "",
            )
        )
    return result


class Actions:
    """The single guarded choke point for every mutation this installer makes.

    A dry run records what it would do and writes nothing. The command runner is
    injectable so a caller can capture a command instead of running it.

    Every file write is refused unless it sits under a root registered with
    ``allow``, so no write can wander out of the framework root or the Hermes
    root. The backend-setting step is deliberately outside that model and is the
    one exception: it delegates to the supported ``hermes`` CLI, whose write
    target is the Hermes profile's own config file by design. It never writes
    directly, and its mutating form (``run``) is skipped under ``--dry-run``;
    its read-only form (``query``) runs in both modes.
    """

    def __init__(
        self,
        execute: bool,
        runner: Optional[Callable[[Sequence[str]], Optional[CommandResult]]] = None,
        out: Optional[io.TextIOBase] = None,
    ) -> None:
        self.execute = execute
        self.runner = runner or run_command
        self.out = out if out is not None else sys.stdout
        self.roots: list = []
        self.log: list = []
        self.commands: list = []
        self.reads: list = []

    def allow(self, *roots: object) -> None:
        for root in roots:
            self.roots.append(Path(root).resolve())

    def _guard(self, path: object) -> Path:
        target = Path(path).resolve()
        if not self.roots:
            raise Refusal("refusing to write before the install roots are known")
        for root in self.roots:
            if target == root or root in target.parents:
                return target
        raise Refusal("refusing to write outside the install roots: %s" % target)

    def write_bytes(self, path: object, data: bytes) -> None:
        target = self._guard(path)
        ensure_file_target(target)
        self.log.append("write %s" % target)
        if not self.execute:
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def run(self, argv: Sequence[str]) -> Optional[CommandResult]:
        """A mutating command: recorded always, skipped under --dry-run."""
        argv = tuple(argv)
        self.commands.append(argv)
        self.log.append("run %s" % " ".join(argv))
        if not self.execute:
            return None
        return self.runner(argv)

    def query(self, argv: Sequence[str]) -> Optional[CommandResult]:
        """A read-only command: runs in a dry run too, because it cannot write."""
        argv = tuple(argv)
        self.reads.append(argv)
        self.log.append("read %s" % " ".join(argv))
        return self.runner(argv)


# ---------------------------------------------------- launcher resolution


@dataclass
class Resolution:
    """What the launcher chain said: the install tree, or what it tried."""

    root: Optional[Path] = None
    kind: str = "unknown"
    origin: str = ""
    notes: list = field(default_factory=list)
    tried: list = field(default_factory=list)


_QUOTED = re.compile(r"\"([^\"\n]{2,})\"|'([^'\n]{2,})'")
_BARE_PATH = re.compile(r"(?:[A-Za-z]:[\\/]|\\\\|//|/)[^\s'\"`;,)<>|]+")
_DP0 = re.compile(r"%~dp0([^\s\"'>|&;]*)")
_ASCII_RUNS = re.compile(rb"[\x20-\x7e]{5,}")
_UTF16_RUNS = re.compile(rb"(?:[\x20-\x7e]\x00){5,}")


def find_launchers() -> list:
    """Every ``hermes`` launcher on PATH, in PATH order, de-duplicated.

    Every PATH entry is tried rather than just the first: one stale entry must
    not block a machine whose later entry is the real install.
    """
    found = []
    seen = set()
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        entry = entry.strip().strip('"')
        if not entry:
            continue
        folder = Path(entry)
        for name in LAUNCHER_NAMES:
            candidate = folder / name
            try:
                if not candidate.is_file():
                    continue
            except OSError:
                continue
            key = os.path.normcase(str(_normalize(candidate)))
            if key in seen:
                continue
            seen.add(key)
            found.append(candidate)
    for name in LAUNCHER_NAMES:
        hit = shutil.which(name)
        if not hit:
            continue
        candidate = Path(hit)
        key = os.path.normcase(str(_normalize(candidate)))
        if key in seen:
            continue
        seen.add(key)
        found.append(candidate)
    return found


def launcher_text(path: Path) -> tuple:
    """``(kind, text)`` for a launcher: a script, a zipapp or an opaque binary.

    A bash shim and a .cmd shim read as text. A zipapp launcher (a PE or script
    stub with a ``__main__.py`` zip appended) reads as its entry module, which
    is where the exec line lives. Anything else yields its printable strings, so
    an embedded path is still found when the file is a plain executable.
    """
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise Refusal("cannot read the launcher %s: %s" % (path, exc))

    if data.startswith(b"PK\x03\x04"):
        main = _zipapp_main(data)
        if main is not None:
            return "zipapp", main
    if not data.startswith(b"MZ") and b"\x00" not in data[:2048]:
        try:
            return "script", data.decode("utf-8-sig")
        except UnicodeDecodeError:
            pass
    main = _zipapp_main(data)
    if main is not None:
        return "zipapp", main
    return "binary", "\n".join(_printable_runs(data))


def _zipapp_main(data: bytes) -> Optional[str]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError, ValueError):
        return None
    with archive:
        try:
            return archive.read("__main__.py").decode("utf-8", "replace")
        except KeyError:
            return None


def _printable_runs(data: bytes) -> list:
    runs = [match.group(0).decode("ascii", "replace") for match in _ASCII_RUNS.finditer(data)]
    runs += [match.group(0).decode("utf-16-le", "replace") for match in _UTF16_RUNS.finditer(data)]
    return runs


def _looks_absolute(value: str) -> bool:
    """True for a drive path, a POSIX path or a UNC path; false for ``C:``."""
    value = value.strip()
    if not value:
        return False
    if re.match(r"^[A-Za-z]:[\\/]", value):
        return True
    if value.startswith("\\\\") or value.startswith("//"):
        return bool(re.match(r"^[\\/]{2}[^\\/\s]+[\\/][^\\/\s]+", value))
    return value.startswith("/") or value.startswith("\\")


def _normalize(path: Path) -> Path:
    """An absolute, normalized path: ``..`` folded, symlinks followed."""
    try:
        return path.resolve()
    except OSError:
        return path


def _seed_values(text: str) -> list:
    """``(value, origin)`` pairs the launcher text points at, in reading order."""
    seeds = []
    for match in _QUOTED.finditer(text):
        body = match.group(1) or match.group(2) or ""
        body = body.replace("\\\\", "\\")
        if body and _looks_absolute(body):
            seeds.append((body, 'the path "%s" in the launcher' % body))
    for match in _BARE_PATH.finditer(text):
        body = match.group(0)
        body = body.replace("\\\\", "\\")
        if _looks_absolute(body) or body.startswith("$"):
            seeds.append((body, 'the path "%s" in the launcher' % body))
    return seeds


def _relative_targets(text: str) -> list:
    """Relative exec targets a shim points at, resolved beside the launcher.

    Understands the two shim shapes that exist in the wild: a POSIX shell shim's
    ``exec``/``cd``/``VAR=`` lines, and a Windows ``.cmd`` launcher that builds
    its target from ``%~dp0`` (the batch file's own directory).
    """
    targets = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.lower().startswith("rem "):
            continue
        for match in _DP0.finditer(stripped):
            body = match.group(1).strip().strip('"').strip("'").strip()
            if body and not _looks_absolute(body):
                targets.append(
                    (body, 'the relative target "%%~dp0%s" beside the launcher' % body)
                )
        if not re.match(r"^(?:exec\s|cd\s|\"?\$?\w+\"?\s*=)", stripped):
            continue
        for match in _QUOTED.finditer(stripped):
            body = (match.group(1) or match.group(2) or "").strip()
            if not body or _looks_absolute(body):
                continue
            if body.startswith("$") or body.startswith("../") or body.startswith("./"):
                rest = body.split("/", 1)[1] if body.startswith("$") and "/" in body else body
                if rest and not _looks_absolute(rest):
                    targets.append((rest, 'the relative target "%s" beside the launcher' % rest))
    return targets


def _plugins_level(folder: Path) -> Optional[int]:
    """0 when the folder carries the seam, 1 when it only carries ``plugins/``.

    Only 0 is an install tree. A Hermes *home* (a profile directory, a data
    root) carries ``plugins/`` with no ``delegation/default`` inside it, and
    must never be mistaken for the tree the delegation provider lives in.
    """
    plugins = folder / "plugins"
    if not plugins.is_dir():
        return None
    return 0 if (folder / SEAM_REL).is_dir() else 1


def resolve_launcher(launcher: Path) -> Resolution:
    """Follow a launcher to a Hermes install tree that carries the seam.

    Strategies, most specific first: absolute paths the launcher text carries
    (a zipapp's sys.path entry, a shebang, an embedded path), relative exec
    targets beside the launcher, the launcher's own folder, and a venv's
    site-packages.

    Ranking is seam-first: a tree holding ``plugins/delegation/default`` beats
    every tree that merely holds ``plugins/``, and among seam-bearing trees the
    one nearest the seed wins. A profile-style tree is therefore never chosen
    while a seam-bearing one exists anywhere in the chain, and with no
    seam-bearing candidate the resolution fails and lists what it tried.
    """
    try:
        launcher = launcher.resolve()
    except OSError:
        launcher = launcher
    kind, text = launcher_text(launcher)
    resolution = Resolution(kind=kind)
    resolution.notes.append(
        "read the launcher as a %s"
        % {"script": "script", "zipapp": "zipapp (its __main__.py)", "binary": "binary"}.get(
            kind, kind
        )
    )

    seeds = []
    for value, origin in _seed_values(text):
        path = Path(value)
        if not path.is_absolute():
            path = launcher.parent / path
        seeds.append((_normalize(path), origin))
    for value, origin in _relative_targets(text):
        seeds.append((_normalize(launcher.parent / value), origin))
    seeds.append((launcher.parent, "the launcher's own folder"))
    if launcher.parent.name.lower() in ("scripts", "bin"):
        venv = launcher.parent.parent
        for pattern in ("Lib/site-packages", "lib/python*/site-packages"):
            for folder in sorted(venv.glob(pattern)):
                seeds.append((_normalize(folder), "the launcher venv's site-packages"))

    ranked = []
    seen = set()
    for seed_index, (seed, origin) in enumerate(seeds):
        base = seed if seed.is_dir() else seed.parent
        for depth, folder in enumerate([base, *list(base.parents)[:MAX_PARENT_HOPS]]):
            key = os.path.normcase(str(folder))
            if key in seen:
                continue
            seen.add(key)
            level = _plugins_level(folder)
            if level is None:
                continue
            resolution.tried.append(
                "%s (%s; %s)"
                % (
                    folder,
                    "seam" if level == 0 else "plugins/ without delegation/default",
                    origin,
                )
            )
            if level != 0:
                continue
            ranked.append((depth, seed_index, -len(str(folder)), str(folder), folder, origin))
    if not ranked:
        return resolution
    ranked.sort(key=lambda item: item[:4])
    _depth, _seed, _length, _key, folder, origin = ranked[0]
    resolution.root = folder
    resolution.origin = origin
    return resolution


# --------------------------------------------------------------- installer


class Installer:
    """The eight steps, in order, over one plan."""

    def __init__(
        self,
        profile: str,
        framework_root: Optional[str] = None,
        hermes_root: Optional[str] = None,
        execute: bool = False,
        skip_channels: bool = False,
        force: bool = False,
        runner: Optional[Callable[[Sequence[str]], Optional[CommandResult]]] = None,
        out: Optional[io.TextIOBase] = None,
        err: Optional[io.TextIOBase] = None,
    ) -> None:
        self.profile = validate_profile(profile)
        self.framework_arg = framework_root
        self.hermes_arg = hermes_root
        self.execute = execute
        self.skip_channels = skip_channels
        self.force = force
        self.out = out if out is not None else sys.stdout
        self.err = err if err is not None else sys.stderr
        self.actions = Actions(execute, runner, self.out)
        self.outcomes: dict = {}
        self.warnings: list = []
        self.manual_steps: list = []
        self.alerts: list = []
        self.seeded_channels = False

    # -- output --------------------------------------------------------

    def say(self, text: str = "") -> None:
        print(text, file=self.out)

    def header(self, number: int, title: str) -> None:
        self.say("")
        self.say("%d/%d  %s" % (number, STEP_COUNT, title))

    def detail(self, text: str) -> None:
        self.say("     " + text)

    def warn(self, text: str) -> None:
        self.warnings.append(text)
        self.say("     warning: " + text)

    def alert(self, text: str) -> None:
        """A finding too dangerous for the plain warning style."""
        self.alerts.append(text)
        self.warnings.append(text)
        self.say("     WARNING: " + text)

    def manual(self, text: str) -> None:
        self.manual_steps.append(text)
        self.say("     manual step: " + text)

    def refuse_line(self, text: str) -> None:
        try:
            self.out.flush()
        except (AttributeError, ValueError):
            pass
        print("ERROR: " + text, file=self.err)

    # -- run -----------------------------------------------------------

    def run(self) -> int:
        self.say("agentics: Hermes install")
        self.say(
            "mode:      %s"
            % (
                "execute"
                if self.actions.execute
                else "dry run - nothing is written; run without --dry-run to apply"
            )
        )
        self.say("profile:   %s" % self.profile)
        try:
            framework = self.step_framework()
            hermes = self.step_hermes()
            self.actions.allow(framework, hermes)
            self.step_seam(hermes)
            self.step_plugin(framework, hermes)
            self.step_config()
            self.step_declaration(framework)
            self.step_channels(framework)
            self.step_report(framework, hermes)
        except Refusal as exc:
            self.refuse_line(str(exc))
            return 2
        except Exception as exc:  # unexpected
            self.refuse_line("unexpected failure: %s" % exc)
            return 1
        return 0

    # -- a. framework root ---------------------------------------------

    def step_framework(self) -> Path:
        self.header(1, "framework root")
        if self.framework_arg:
            root = explicit_root(self.framework_arg, "--framework-root")
            source = "--framework-root"
        else:
            root = Path(__file__).resolve().parent.parent
            source = "the default (the folder above this script's folder)"
        self.detail("from %s: %s" % (source, root))
        missing = [name + "/" for name in ("engine", "user") if not (root / name).is_dir()]
        if missing:
            raise Refusal(
                "%s is not an agentics framework root (%s missing); pass --framework-root "
                "PATH naming the folder that holds engine/ and user/." % (root, " and ".join(missing))
            )
        self.detail("ok: engine/ and user/ present")
        return root

    # -- b. Hermes root ------------------------------------------------

    def step_hermes(self) -> Path:
        self.header(2, "Hermes root")
        if self.hermes_arg:
            root = explicit_root(self.hermes_arg, "--hermes-root")
            if not root.is_dir():
                raise Refusal("--hermes-root %s is not a directory." % root)
            self.detail("from --hermes-root: %s" % root)
            self.detail("ok: %s" % root)
            self._cross_check(root)
            return root

        launchers = find_launchers()
        if not launchers:
            raise Refusal(
                "no `hermes` launcher on PATH, so the install tree cannot be followed; "
                "install Hermes, or pass --hermes-root PATH naming the folder whose "
                "plugins/delegation/ holds default/."
            )
        self.detail("launchers on PATH: %s" % ", ".join(str(path) for path in launchers))
        tried = []
        for launcher in launchers:
            self.detail("launcher: %s" % launcher)
            resolution = resolve_launcher(launcher)
            for note in resolution.notes:
                self.detail("chain: %s" % note)
            tried.extend(resolution.tried)
            if resolution.root is not None:
                self.detail("chain: %s" % resolution.origin)
                self.detail("ok: %s" % resolution.root)
                return resolution.root

        listed = (
            "; ".join(tried) if tried else "no folder on the launcher's path carries plugins/"
        )
        raise Refusal(
            "could not follow %s to a Hermes install tree carrying plugins/delegation/default: "
            "tried %s, and none of them carries the seam. A Hermes whose plugins/ holds no "
            "delegation/default predates the delegation-provider plugin system (upstream "
            "guide: %s). Upgrade Hermes, or pass --hermes-root PATH naming the folder whose "
            "plugins/delegation/ holds default/."
            % (", ".join(str(path) for path in launchers), listed, SEAM_GUIDE_URL)
        )

    def _cross_check(self, root: Path) -> None:
        """An explicit --hermes-root the PATH launcher disagrees with is a trap.

        Step 5 runs the bare name `hermes`, so if that name lives in another
        install the plugin copy and the setting land in two different trees.
        """
        launchers = find_launchers()
        if not launchers:
            self.detail("cross-check: no `hermes` launcher on PATH; step 5 runs the bare name")
            return
        others = []
        for launcher in launchers:
            resolution = resolve_launcher(launcher)
            if resolution.root is None:
                others.append("%s (no seam-bearing tree behind it)" % launcher)
                continue
            if os.path.normcase(str(resolution.root)) == os.path.normcase(str(root)):
                self.detail(
                    "cross-check: the `hermes` on PATH (%s) follows to the same tree" % launcher
                )
                return
            others.append("%s -> %s" % (launcher, resolution.root))
        self.alert(
            "--hermes-root %s is not the tree the `hermes` on PATH resolves to (%s): the "
            "plugin copy lands in %s, but `hermes config set` runs from the PATH launcher. "
            "Put that tree's bin on PATH, or pass the matching --hermes-root."
            % (root, "; ".join(others), root)
        )

    # -- c. seam -------------------------------------------------------

    def step_seam(self, hermes: Path) -> None:
        self.header(3, "seam")
        seam = hermes / SEAM_REL
        self.detail("check: %s" % seam)
        if not seam.is_dir():
            raise Refusal(
                "%s does not exist: this Hermes predates the delegation-provider plugin "
                "system, and per-task tier routing needs a Hermes build that ships it "
                "(upstream guide: %s). Upgrade Hermes, or pass --hermes-root PATH "
                "pointing at a build that has it." % (seam, SEAM_GUIDE_URL)
            )
        self.detail("ok: the delegation-provider seam is present")

    # -- d. plugin copy ------------------------------------------------

    def step_plugin(self, framework: Path, hermes: Path) -> None:
        self.header(4, "plugin copy")
        source = framework / PAYLOAD_REL
        if not source.is_dir():
            raise Refusal(
                "the installer payload is missing: %s does not exist, so this framework "
                "checkout is incomplete." % source
            )
        payload = payload_files(source)
        if not payload:
            raise Refusal("%s holds no files to install." % source)
        canonical, rewrites = installed_form(payload, framework)
        destination = hermes / PLUGIN_REL
        self.detail("source: %s (%s)" % (source, plural(len(payload), "file")))
        self.detail("destination: %s" % destination)
        for rewrite in rewrites:
            self.detail("rewrite: %s" % rewrite)
        self.detail(
            "installed form: %s names the resolved absolute path, so the shipped payload "
            "carries no machine path" % TIERS_MODULE
        )

        self._check_destination(destination, canonical)

        absent: list = []
        differing: list = []
        if destination.is_dir():
            for relative in sorted(canonical):
                target = destination / relative
                if not target.is_file():
                    absent.append(relative)
                elif target.read_bytes() != canonical[relative]:
                    differing.append(relative)

        if destination.is_dir() and not absent and not differing:
            self.detail(
                "no change: already installed, %s byte-identical"
                % ", ".join(sorted(canonical))
            )
            self._note_extras(destination, canonical)
            self.outcomes["plugin"] = "already installed, byte-identical (%s)" % destination
            return

        overwrite: list = list(differing)
        action = "install"
        if differing:
            hashes = ", ".join(
                "%s installed sha256 %s / payload sha256 %s"
                % (
                    relative,
                    sha256((destination / relative).read_bytes()),
                    sha256(canonical[relative]),
                )
                for relative in differing
            )
            if self._is_previous_install(destination, canonical, differing):
                action = "refresh"
                self.detail(
                    "refresh: the installed %s is a previous form of this payload (its "
                    "plugin.yaml is byte-identical), so this is an upgrade, not a foreign "
                    "plugin; rewriting it. A local edit inside %s is replaced by this step."
                    % (TIERS_MODULE, TIERS_MODULE)
                )
                self.detail(hashes)
            elif not self.force:
                raise Refusal(
                    "%s differs from the payload (%s); refusing to overwrite. Re-run with "
                    "--force to replace it, or remove the differing file and re-run."
                    % (destination, hashes)
                )
            else:
                action = "overwrite"
                self.detail(hashes)
                self.detail("--force: overwriting %s" % ", ".join(sorted(differing)))
        if absent:
            if not differing:
                action = "complete"
            self.detail(
                "completing: %s absent from the installed plugin, so %s written"
                % (", ".join(sorted(absent)), "it is" if len(absent) == 1 else "they are")
            )

        todo = sorted(absent + overwrite) if destination.is_dir() else sorted(canonical)
        for relative in todo:
            self.actions.write_bytes(destination / relative, canonical[relative])

        tier_note = "DEFAULT_TIERS_FILE -> %s" % tiers_data_path(framework)
        done = {
            "install": "installed",
            "refresh": "refreshed (previous form rewritten)",
            "overwrite": "overwritten (--force)",
            "complete": "completed (absent file rewritten)",
        }[action]
        if self.execute:
            for relative, data in sorted(canonical.items()):
                written = destination / relative
                if not written.is_file() or written.read_bytes() != data:
                    raise Refusal("the copy of %s did not land byte-identical." % written)
            self._check_no_placeholder(destination / TIERS_MODULE)
            self.outcomes["plugin"] = "%s (%s); %s" % (done, destination, tier_note)
            self.detail("ok: %s written; %s" % (plural(len(todo), "file"), tier_note))
        else:
            self.outcomes["plugin"] = "would be %s in %s; %s" % (done, destination, tier_note)
            self.detail("would write: %s; %s" % (plural(len(todo), "file"), tier_note))

    def _check_destination(self, destination: Path, canonical: Mapping) -> None:
        """Refuse a destination that cannot hold the plugin, naming the conflict."""
        if destination.exists() and not destination.is_dir():
            raise Refusal(
                "cannot install the plugin: %s is a file, and a directory belongs there. "
                "Move it aside and re-run." % destination
            )
        ensure_dir_target(destination)
        for relative in sorted(canonical):
            ensure_file_target(destination / relative)

    def _is_previous_install(
        self, destination: Path, canonical: Mapping, differing: Sequence[str]
    ) -> bool:
        """True when the differing bytes are a previous install of this payload.

        Narrow on purpose: only ``__init__.py`` may differ, the destination's
        plugin.yaml must be byte-identical to this payload's (so the tree is this
        plugin and not a foreign one), and the installed module must still carry
        the provider class. Anything else stays a drift refusal, so a local edit
        to plugin.yaml is still protected.
        """
        if list(differing) != [TIERS_MODULE]:
            return False
        manifest = destination / "plugin.yaml"
        reference = canonical.get("plugin.yaml")
        if reference is None or not manifest.is_file():
            return False
        if manifest.read_bytes() != reference:
            return False
        try:
            text = (destination / TIERS_MODULE).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return False
        return "class TiersDelegationProvider" in text and TIERS_PATH_PREFIX in text

    def _check_no_placeholder(self, module: Path) -> None:
        """The installed module must not carry the placeholder where the path belongs."""
        try:
            text = module.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise Refusal("cannot read back %s: %s" % (module, exc))
        for line in text.splitlines():
            if line.startswith(TIERS_PATH_PREFIX) and TIERS_PLACEHOLDER in line:
                raise Refusal(
                    "%s still carries the %s placeholder; the install rewrite did not land."
                    % (module, TIERS_PLACEHOLDER)
                )

    def _note_extras(self, destination: Path, payload: Mapping) -> None:
        extras = []
        for path in sorted(destination.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(destination).as_posix()
            if relative in payload:
                continue
            if any(part in IGNORED_DIRS for part in Path(relative).parts):
                continue
            extras.append(relative)
        if extras:
            self.detail("left in place (not part of the payload): %s" % ", ".join(extras))

    # -- e. backend setting --------------------------------------------

    def step_config(self) -> None:
        self.header(5, "backend setting")
        get_argv = config_get_argv(self.profile)
        set_argv = config_set_argv(self.profile)
        get_text = " ".join(get_argv)
        set_text = " ".join(set_argv)
        self.detail("profile: %s" % self.profile)
        self.detail("read: %s (read-only, so it runs in a dry run too)" % get_text)
        result = self.actions.query(get_argv)
        current = _backend_value(result) if result is not None else ""

        if current == BACKEND_NAME:
            self.detail('no change: "%s" is already %r' % (BACKEND_SETTING, BACKEND_NAME))
            self.outcomes["backend"] = "%s = %s (profile %s; already set; no command run)" % (
                BACKEND_SETTING,
                BACKEND_NAME,
                self.profile,
            )
            return
        if current is None:
            self.detail("the read reported no value, so the setting is treated as unset")
        else:
            self.detail('the setting is currently %r' % current)

        if not self.actions.execute:
            self.detail("would run: %s" % set_text)
            self.outcomes["backend"] = "%s = %s (profile %s; would run `%s`)" % (
                BACKEND_SETTING,
                BACKEND_NAME,
                self.profile,
                set_text,
            )
            return

        set_result = self.actions.run(set_argv)
        if set_result is None:
            raise Refusal("the config command was not run in execute mode.")
        require_ok(set_result)
        self.detail("ran: %s" % set_text)
        check = self.actions.query(get_argv)
        confirmed = _backend_value(check) if check is not None else ""
        if confirmed != BACKEND_NAME:
            raise Refusal(
                "`%s` ran and exited 0, but the read-back `%s` says %r instead of %r; the "
                "setting did not take effect, so the tiers backend is not in use."
                % (set_text, get_text, confirmed, BACKEND_NAME)
            )
        self.detail("verified by a second read: %s = %s" % (BACKEND_SETTING, BACKEND_NAME))
        self.outcomes["backend"] = (
            "%s = %s (profile %s; verified by a second read; applies at the next session start)"
            % (BACKEND_SETTING, BACKEND_NAME, self.profile)
        )

    # -- f. harness declaration ----------------------------------------

    def step_declaration(self, framework: Path) -> None:
        self.header(6, "harness declaration")
        path = framework / HARNESS_REL
        self.detail("file: %s" % path)
        ensure_file_target(path)

        if not path.is_file():
            self.detail("absent: no declaration yet")
            self._write_declaration(path, None)
            return

        raw = path.read_bytes()
        try:
            data = json.loads(raw.decode("utf-8-sig"))
        except (OSError, UnicodeDecodeError, ValueError):
            data = None
        name = data.get("name") if isinstance(data, dict) else None

        if isinstance(name, str) and name.strip() == HARNESS_NAME:
            self.detail('no change: already declares "%s"' % HARNESS_NAME)
            self.outcomes["harness"] = 'user/harness.json declares "%s"' % HARNESS_NAME
            return

        if isinstance(name, str) and name.strip():
            said = 'user/harness.json declares "%s", not "%s"' % (name.strip(), HARNESS_NAME)
        else:
            said = "user/harness.json is not a {name: ...} declaration"

        if self.force:
            self.detail(said + "; --force: writing the Hermes declaration")
            self._write_declaration(path, raw)
            return

        self.warn(said + "; leaving it as it is (--force replaces it)")
        self.manual(
            "user/harness.json: %s. The engine refuses every command until it names \"%s\": "
            "edit the file yourself, or re-run with --force." % (said, HARNESS_NAME)
        )
        self.outcomes["harness"] = said + " (left as it is - manual step)"

    def _write_declaration(self, path: Path, like: Optional[bytes]) -> None:
        """Write the declaration, keeping an existing file's BOM and newline style."""
        self.actions.write_bytes(path, render_text(render_json({"name": HARNESS_NAME}), like))
        if self.execute:
            self.detail('ok: user/harness.json declares "%s"' % HARNESS_NAME)
            self.outcomes["harness"] = 'user/harness.json declares "%s"' % HARNESS_NAME
        else:
            self.detail('would write: user/harness.json declares "%s"' % HARNESS_NAME)
            self.outcomes["harness"] = (
                'would write user/harness.json declaring "%s"' % HARNESS_NAME
            )

    # -- g. channels template ------------------------------------------

    def step_channels(self, framework: Path) -> None:
        self.header(7, "channels template")
        if self.skip_channels:
            self.detail("skipped (--skip-channels)")
            self.outcomes["channels"] = "left alone (--skip-channels)"
            return

        path = framework / CHANNELS_REL
        self.detail("file: %s" % path)
        ensure_file_target(path)
        if not path.is_file():
            self.warn(
                "user/channels.json is absent; not creating it (the framework ships the "
                "empty scaffold, and a missing file is not that scaffold)"
            )
            self.outcomes["channels"] = "absent - not created"
            return

        raw = path.read_bytes()
        try:
            data = json.loads(raw.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError):
            data = None

        if data is None:
            self.warn(
                "user/channels.json is not valid JSON; left untouched, and the engine "
                "refuses to read it: fix or replace the file, then re-run"
            )
            self.outcomes["channels"] = "not valid JSON - untouched"
            return

        if data != EMPTY_SCAFFOLD:
            rows = data.get("channels") if isinstance(data, dict) else None
            held = (
                "%s of your own" % plural(len(rows), "row")
                if isinstance(rows, list)
                else "no channels list"
            )
            self.detail("no change: not the empty scaffold (%s); left untouched" % held)
            self.outcomes["channels"] = "not the empty scaffold - untouched"
            return

        self.detail("empty scaffold: seeding the Hermes template")
        self.detail('  signal: argv ["hermes", "send", "--to", "signal", "{message}"], priority 1, live')
        self.detail(
            "  ntfy: http_post https://ntfy.sh, topic_source placeholder, priority 2, suspended"
        )
        self.actions.write_bytes(path, render_text(render_json(channel_template()), raw))
        self.seeded_channels = True
        if self.execute:
            self.detail("ok: signal (live) and ntfy (suspended) written")
            self.outcomes["channels"] = "seeded signal (live, priority 1) and ntfy (suspended, priority 2)"
        else:
            self.detail("would write: signal (live) and ntfy (suspended)")
            self.outcomes["channels"] = (
                "would seed signal (live, priority 1) and ntfy (suspended, priority 2)"
            )

    # -- h. verification -----------------------------------------------

    def step_report(self, framework: Path, hermes: Path) -> None:
        self.header(8, "verification")
        if not self.execute:
            self.detail("dry run: this is the state a real run would produce")
        self.detail("profile: %s" % self.profile)
        for key in ("plugin", "backend", "harness", "channels"):
            label = (key + ":").ljust(10)
            self.say("     %s%s" % (label, self.outcomes.get(key, "(no change)")))
        self.say("")
        self.detail("manual step: restart the Hermes session - the delegation backend is")
        self.say("                  read at session start, so a running session keeps the old one.")
        if self.seeded_channels:
            self.detail("manual step: point ntfy's topic_source at your conf, then")
            self.say("                  `py -3 engine/set_channel.py ntfy live --role director`.")
        if self.alerts:
            self.say("")
            for alert in self.alerts:
                self.say("     WARNING (cross-check): " + alert)
        if self.manual_steps:
            self.say("")
            self.detail("manual steps this installer could not take:")
            for step in self.manual_steps:
                self.say("       - " + step)
        if not self.warnings and not self.manual_steps:
            self.detail("no warnings")
        if self.execute:
            self.detail("done")
        else:
            self.detail("dry run: nothing was written; re-run without --dry-run to apply")


def _backend_value(result: Optional[CommandResult]) -> Optional[str]:
    """The backend the CLI reported, or None when the answer cannot be read.

    Accepts every shape a `hermes config get` answer takes (`tiers`,
    `delegation.backend = tiers`, `delegation.backend: tiers`).
    """
    if result is None or result.returncode != 0:
        return None
    text = (result.stdout or "") + "\n" + (result.stderr or "")
    for token in re.split(r"[\s=:,\"'\[\]()]+", text):
        if token.strip().lower() == BACKEND_NAME:
            return BACKEND_NAME
    return None


# ----------------------------------------------------------------- self-test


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
    """A stand-in ``hermes`` CLI: records every argv and keeps the backend setting."""

    def __init__(
        self,
        backend: str = "",
        fail: bool = False,
        ignore_set: bool = False,
        detail: str = "shim: simulated hermes failure",
    ) -> None:
        self.backend = backend
        self.fail = fail
        self.ignore_set = ignore_set
        self.detail = detail
        self.calls: list = []

    def __call__(self, argv: Sequence[str]) -> CommandResult:
        argv = tuple(argv)
        self.calls.append(argv)
        if self.fail:
            return CommandResult(argv, 1, "", "%s (exit 1)\n" % self.detail)
        # argv shape: hermes --profile NAME config get|set ...
        if len(argv) >= 6 and argv[:2] == ("hermes", "--profile") and argv[3:5] == ("config", "get"):
            text = ("%s = %s\n" % (BACKEND_SETTING, self.backend)) if self.backend else "not set\n"
            return CommandResult(argv, 0, text, "")
        if len(argv) >= 7 and argv[:2] == ("hermes", "--profile") and argv[3:5] == ("config", "set"):
            if not self.ignore_set:
                self.backend = argv[6]
            return CommandResult(argv, 0, "Set %s in the profile config.\n" % argv[5], "")
        return CommandResult(argv, 0, "", "")

    @property
    def gets(self) -> list:
        return [
            call
            for call in self.calls
            if len(call) >= 5 and call[:2] == ("hermes", "--profile") and call[3:5] == ("config", "get")
        ]

    @property
    def sets(self) -> list:
        return [
            call
            for call in self.calls
            if len(call) >= 5 and call[:2] == ("hermes", "--profile") and call[3:5] == ("config", "set")
        ]


def _fake_framework(
    root: Path,
    payload_source: Path,
    channels: Optional[str] = None,
    harness: Optional[dict] = None,
) -> Path:
    """A minimal framework root: engine/, user/, and the real payload to install."""
    (root / "engine" / "harness").mkdir(parents=True)
    (root / "engine" / "common.md").write_text("# common\n", encoding="utf-8")
    (root / "user").mkdir()
    payload = root / PAYLOAD_REL
    payload.mkdir(parents=True)
    for name in sorted(payload_files(payload_source)):
        shutil.copyfile(payload_source / name, payload / name)
    if channels is not None:
        (root / CHANNELS_REL).write_text(channels, encoding="utf-8")
    if harness is not None:
        (root / HARNESS_REL).write_text(render_json(harness), encoding="utf-8")
    return root


def _fake_hermes(root: Path, seamed: bool = True) -> Path:
    """A minimal Hermes install tree; with the seam, or predating it."""
    delegation = root / "plugins" / "delegation"
    if seamed:
        seam = delegation / "default"
        seam.mkdir(parents=True)
        (seam / "__init__.py").write_text("DEFAULT = True\n", encoding="utf-8")
        (seam / "plugin.yaml").write_text("name: default\n", encoding="utf-8")
        cache = seam / "__pycache__"
        cache.mkdir()
        (cache / "__init__.cpython-310.pyc").write_bytes(b"\x00cached\x00")
    else:
        delegation.parent.mkdir(parents=True)
    return root


SELFTEST_PROFILE = "hermes-test"


def _self_run(
    framework_root: Optional[Path],
    hermes_root: Optional[str] = None,
    profile: str = SELFTEST_PROFILE,
    execute: bool = True,
    skip_channels: bool = False,
    force: bool = False,
    cli: Optional[FakeCli] = None,
) -> tuple:
    """Run the installer in-process with a fake CLI in place of the real one."""
    out, err = io.StringIO(), io.StringIO()
    fake = cli if cli is not None else FakeCli()
    installer = Installer(
        profile=profile,
        framework_root=str(framework_root) if framework_root else None,
        hermes_root=hermes_root,
        execute=execute,
        skip_channels=skip_channels,
        force=force,
        runner=fake,
        out=out,
        err=err,
    )
    code = installer.run()
    return code, out.getvalue(), err.getvalue(), fake


def _snapshot(*roots: Path) -> dict:
    """Every file under the roots, by sha256, to prove a run wrote nothing."""
    snapshot = {}
    for root in roots:
        for path in sorted(Path(root).rglob("*")):
            if not path.is_file():
                continue
            if any(part in IGNORED_DIRS for part in path.parts):
                continue
            snapshot[str(path)] = sha256(path.read_bytes())
    return snapshot


def _raises_refusal(action: Callable[[], object]) -> str:
    """The refusal message ``action`` raised, or "" when it did not refuse."""
    try:
        action()
    except Refusal as exc:
        return str(exc)
    return ""


def _raises_message(action: Callable[[], object]) -> str:
    """Whatever message ``action`` raised, or "" when it returned."""
    try:
        action()
    except Exception as exc:  # the payload's own error type, loaded in place
        return str(exc)
    return ""


def _engine_notify(engine_dir: Path):
    """The framework's own notify validator, imported in place, or None."""
    module_path = Path(engine_dir) / "agentics_notify.py"
    if not module_path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("agentics_notify_selftest", module_path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(engine_dir))
    try:
        spec.loader.exec_module(module)
    except Exception:
        return None
    finally:
        try:
            sys.path.remove(str(engine_dir))
        except ValueError:
            pass
    return module


def _load_payload_module(path: Path, alias: str):
    """Import the tiers payload with stub Hermes modules, to exercise it in place."""
    provider = types.ModuleType("agent.delegation_provider")

    class DelegationProvider:
        """The seam contract the payload subclasses (stub)."""

        def settings(self, config: Mapping) -> dict:
            return dict(config or {})

    class DelegationRouteError(Exception):
        """The seam's route error (stub)."""

    provider.DelegationProvider = DelegationProvider
    provider.DelegationRouteError = DelegationRouteError
    agent = types.ModuleType("agent")
    agent.delegation_provider = provider
    constants = types.ModuleType("hermes_constants")
    constants.VALID_REASONING_EFFORTS = ("low", "medium", "high")
    stubs = {
        "agent": agent,
        "agent.delegation_provider": provider,
        "hermes_constants": constants,
    }
    saved = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)
    try:
        spec = importlib.util.spec_from_file_location(alias, Path(path))
        if spec is None or spec.loader is None:
            raise SelfTestFailure("cannot load %s for the placeholder check" % path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        for name, previous in saved.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous


def self_test(out: Optional[io.TextIOBase] = None) -> int:
    """Prove every step's effect against fake roots in a tempdir; exit 0 or 1."""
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
        print(
            "SELF-TEST FAIL: [%s] %s: %s" % (checks.stage, type(exc).__name__, exc),
            file=stream,
        )
        return 1
    print("SELF-TEST PASS (%d checks)" % checks.count, file=stream)
    return 0


def _self_test_body(checks: Checks) -> Checks:
    payload_source = Path(__file__).resolve().parent / "plugins" / "delegation" / "tiers"
    framework_here = Path(__file__).resolve().parent.parent
    checks.begin("payload")
    checks.that(payload_source.is_dir(), "the installer payload is missing: %s" % payload_source)
    checks.that(
        sorted(payload_files(payload_source)) == ["__init__.py", "plugin.yaml"],
        "the installer payload must hold exactly __init__.py and plugin.yaml",
    )
    payload = payload_files(payload_source)
    module_text = payload[TIERS_MODULE].decode("utf-8")
    checks.that(
        TIERS_PLACEHOLDER in module_text,
        "the shipped %s does not carry the %s placeholder" % (TIERS_MODULE, TIERS_PLACEHOLDER),
    )
    checks.that(
        not re.search(r"[A-Za-z]:[\\/]", module_text)
        and "/home/" not in module_text
        and "/Users/" not in module_text,
        "the shipped payload carries a machine-absolute path",
    )
    checks.that(
        not re.search(r"\"/(?:[A-Za-z0-9_.-]+/)+", module_text),
        "the shipped payload carries an absolute POSIX path",
    )

    scaffold = render_json(EMPTY_SCAFFOLD)
    expected_get = config_get_argv(SELFTEST_PROFILE)
    expected_set = config_set_argv(SELFTEST_PROFILE)
    set_text = " ".join(expected_set)

    with tempfile.TemporaryDirectory(prefix="agentics-hermes-selftest-") as tmp:
        base = Path(tmp)

        # 1. A fresh framework and a Hermes that carries the seam.
        checks.begin("fresh install")
        framework = _fake_framework(base / "framework-a", payload_source, channels=scaffold)
        hermes = _fake_hermes(base / "hermes-a")
        cli = FakeCli()
        code, said, err, cli = _self_run(framework, str(hermes), cli=cli)
        checks.that(
            code == 0,
            "install on a seamed Hermes exited %d: %s" % (code, err.strip() or said.strip()[-400:]),
        )
        checks.that(
            bool(cli.calls) and cli.calls[0] == expected_get,
            "the config step did not read the setting first: %r" % (cli.calls,),
        )
        checks.that(
            bool(cli.calls)
            and all(call[1:3] == ("--profile", SELFTEST_PROFILE) for call in cli.calls),
            "not every hermes argv the fake saw carried ('--profile', %r): %r"
            % (SELFTEST_PROFILE, cli.calls),
        )
        checks.that(
            ("--profile", SELFTEST_PROFILE) in [call[1:3] for call in cli.gets]
            and ("--profile", SELFTEST_PROFILE) in [call[1:3] for call in cli.sets],
            "the fake argv does not carry ('--profile', %r) on both get and set: %r"
            % (SELFTEST_PROFILE, cli.calls),
        )
        checks.that(
            "profile:   %s" % SELFTEST_PROFILE in said,
            "the run header does not echo the profile: %r" % said[:400],
        )
        checks.that(
            cli.sets == [expected_set],
            "the set command was %r, expected exactly [%r] (`%s`)"
            % (cli.sets, expected_set, set_text),
        )
        resolved = Path(framework).resolve()
        canonical, rewrites = installed_form(payload, resolved)
        target = hermes / PLUGIN_REL
        checks.that(
            target.is_dir()
            and all(
                (target / name).is_file() and (target / name).read_bytes() == data
                for name, data in canonical.items()
            ),
            "the plugin copy did not land in the canonical installed form at %s" % target,
        )
        checks.that(
            (target / TIERS_MODULE).read_bytes() != payload[TIERS_MODULE],
            "the installed module is byte-identical to the shipped placeholder form",
        )
        installed_text = (target / TIERS_MODULE).read_text(encoding="utf-8")
        checks.that(
            tier_line(resolved) in installed_text,
            "the installed module does not carry the rewritten tier path line %r"
            % tier_line(resolved),
        )
        checks.that(
            not any(
                line.startswith(TIERS_PATH_PREFIX) and TIERS_PLACEHOLDER in line
                for line in installed_text.splitlines()
            ),
            "the installed module still carries the placeholder in its tier path line",
        )
        checks.that(
            "rewrite:" in said and tier_line(resolved) in said,
            "the plan does not report the tier path rewrite: %r" % said[-400:],
        )
        checks.that(
            "DEFAULT_TIERS_FILE ->" in said,
            "the verification summary does not report the installed tier path",
        )
        declaration = framework / HARNESS_REL
        checks.that(
            declaration.is_file()
            and json.loads(declaration.read_text(encoding="utf-8")) == {"name": HARNESS_NAME},
            "the harness declaration was not written",
        )
        seeded = json.loads((framework / CHANNELS_REL).read_text(encoding="utf-8"))
        rows = seeded.get("channels") or []
        checks.that(len(rows) == 2, "the channels scaffold was not seeded with two rows")
        signal, ntfy = rows[0], rows[1]
        checks.that(
            signal == {
                "name": "signal",
                "driver": "argv",
                "params": {"template": ["hermes", "send", "--to", "signal", "{message}"]},
                "priority": 1,
                "state": "live",
            },
            "the seeded signal row is not the template: %r" % (signal,),
        )
        checks.that(
            ntfy == {
                "name": "ntfy",
                "driver": "http_post",
                "params": {
                    "server": "https://ntfy.sh",
                    "topic_source": "<your-ntfy-conf-path>",
                },
                "priority": 2,
                "state": "suspended",
                "note": "set topic_source to your conf path, then set_channel ntfy live",
            },
            "the seeded ntfy row is not the template: %r" % (ntfy,),
        )
        checks.that(
            json.loads(render_json(channel_template())) == seeded,
            "the seeded file does not round-trip through the canonical writer",
        )

        # 1b. The seeded rows pass the engine's own validator, when the
        # framework's engine/ is importable; the inline contract is the fallback.
        checks.begin("engine validator")
        validator = _engine_notify(framework_here / "engine")
        if validator is None:
            checks.that(
                all(set(row) <= CHANNEL_KEYS for row in rows),
                "a seeded channel row carries a key the notify contract does not allow",
            )
            checks.that(
                all(isinstance(row.get("priority"), int) for row in rows),
                "a seeded channel row carries a non-integer priority",
            )
        else:
            loaded = validator.load_channels(framework)
            checks.that(
                loaded == rows,
                "the engine's own channel validator reads different rows than were seeded: %r"
                % (loaded,),
            )
            checks.that(
                [row.get("name") for row in loaded] == ["signal", "ntfy"],
                "the engine reads the seeded channels in a different order: %r" % (loaded,),
            )
            checks.that(
                all(set(row) <= CHANNEL_KEYS for row in rows),
                "a seeded channel row carries a key the notify contract does not allow",
            )

        # 2. Rerunning the same install is a true no-op: no write, no `set`.
        checks.begin("rerun")
        before = _snapshot(framework, hermes)
        sets_before = len(cli.sets)
        gets_before = len(cli.gets)
        code, said, err, cli = _self_run(framework, str(hermes), cli=cli)
        checks.that(code == 0, "the second run exited %d: %s" % (code, err.strip()))
        checks.that(_snapshot(framework, hermes) == before, "the second run changed files")
        checks.that(
            len(cli.sets) == sets_before,
            "the second run still ran `hermes config set`: %r"
            % (cli.sets[sets_before:],),
        )
        checks.that(
            len(cli.gets) == gets_before + 1,
            "the second run read the setting %d times, expected once"
            % (len(cli.gets) - gets_before),
        )
        checks.that(
            "already installed" in said, "the second run did not report already installed"
        )
        checks.that(
            'no change: "%s" is already' % BACKEND_SETTING in said,
            "the second run did not report the backend as already set: %r" % said[-500:],
        )
        checks.that(
            "differs from the payload" not in said and "--force" not in said,
            "the second run proposed overwriting the installed plugin",
        )

        # 3. A Hermes that predates the seam refuses, and writes nothing.
        checks.begin("seam refusal")
        framework_b = _fake_framework(base / "framework-b", payload_source, channels=scaffold)
        hermes_b = _fake_hermes(base / "hermes-b", seamed=False)
        code, said, err, cli_b = _self_run(framework_b, str(hermes_b))
        checks.that(code == 2, "a seamless Hermes must refuse with exit 2, got %d" % code)
        checks.that(
            "predates the delegation-provider plugin system" in err,
            "the seam refusal does not name the precondition: %r" % err.strip(),
        )
        checks.that(
            SEAM_GUIDE_URL in err,
            "the seam refusal does not cite the upstream guide URL",
        )
        checks.that(
            not (hermes_b / PLUGIN_REL).exists(),
            "the seam refusal still copied the plugin",
        )
        checks.that(
            not (framework_b / HARNESS_REL).exists(),
            "the seam refusal still wrote the harness declaration",
        )
        checks.that(cli_b.calls == [], "the seam refusal still ran the config command")

        # 4. A channels.json holding rows is never touched.
        checks.begin("owned channels")
        owned = render_json(
            {
                "channels": [
                    {
                        "name": "signal",
                        "driver": "argv",
                        "params": {"template": ["hermes", "send", "--to", "signal", "{message}"]},
                        "priority": 1,
                        "state": "live",
                    }
                ]
            }
        )
        framework_c = _fake_framework(base / "framework-c", payload_source, channels=owned)
        owned_bytes = (framework_c / CHANNELS_REL).read_bytes()
        code, said, err, cli_c = _self_run(
            framework_c, str(_fake_hermes(base / "hermes-c"))
        )
        checks.that(code == 0, "a framework with channel rows exited %d: %s" % (code, err.strip()))
        checks.that(
            (framework_c / CHANNELS_REL).read_bytes() == owned_bytes,
            "a channels.json holding rows of its own was rewritten",
        )
        checks.that(
            "not the empty scaffold" in said,
            "the run does not report leaving a non-scaffold channels.json alone",
        )

        # 5. A foreign declaration warns, is listed as a manual step, and keeps its
        #    BOM and CRLF; --force replaces it while keeping both.
        checks.begin("foreign declaration")
        framework_d = _fake_framework(
            base / "framework-d", payload_source, channels=scaffold, harness=None
        )
        foreign = framework_d / HARNESS_REL
        foreign_raw = BOM + render_json({"name": "other"}).replace("\n", "\r\n").encode("utf-8")
        foreign.write_bytes(foreign_raw)
        hermes_d = _fake_hermes(base / "hermes-d")
        code, said, err, cli_d = _self_run(framework_d, str(hermes_d))
        checks.that(code == 0, "a foreign harness declaration must not fail the run, got %d" % code)
        checks.that(
            foreign.read_bytes() == foreign_raw,
            "a foreign harness declaration was rewritten without --force",
        )
        checks.that(
            "warning:" in said and '"other"' in said, "the foreign declaration drew no warning"
        )
        checks.that(
            "manual step:" in said and "harness.json" in said,
            "the foreign declaration is not listed as a manual step: %r" % said[-500:],
        )
        checks.that(
            "no warnings" not in said,
            "a run with a manual step was still summarized as no-warnings",
        )
        code, said, err, cli_d = _self_run(framework_d, str(hermes_d), force=True)
        checks.that(code == 0, "--force on a foreign declaration exited %d" % code)
        replaced = foreign.read_bytes()
        checks.that(
            json.loads(replaced.decode("utf-8-sig")) == {"name": HARNESS_NAME},
            "--force did not replace the foreign harness declaration",
        )
        checks.that(
            replaced.startswith(BOM), "--force dropped the BOM the file already carried"
        )
        checks.that(
            b"\r\n" in replaced and b"\n" not in replaced.replace(b"\r\n", b""),
            "--force did not keep the file's CRLF newline style",
        )

        # 6. A drifted plugin refuses with both hashes; --force restores it.
        checks.begin("drift refusal")
        framework_e = _fake_framework(base / "framework-e", payload_source, channels=scaffold)
        hermes_e = _fake_hermes(base / "hermes-e")
        code, said, err, cli_e = _self_run(framework_e, str(hermes_e))
        checks.that(code == 0, "the setup install for the drift case exited %d" % code)
        installed = hermes_e / PLUGIN_REL / "plugin.yaml"
        installed.write_bytes(installed.read_bytes() + b"\n# local edit\n")
        drifted = installed.read_bytes()
        code, said, err, cli_e = _self_run(framework_e, str(hermes_e))
        checks.that(code == 2, "a drifted plugin must refuse with exit 2, got %d" % code)
        checks.that(
            sha256(drifted) in err and sha256(payload["plugin.yaml"]) in err,
            "the drift refusal does not print both file hashes: %r" % err.strip(),
        )
        checks.that(installed.read_bytes() == drifted, "the drift refusal overwrote the file")
        checks.that(cli_e.calls == [], "the drift refusal still ran the config command")
        code, said, err, cli_e = _self_run(framework_e, str(hermes_e), force=True)
        checks.that(code == 0, "--force over a drifted plugin exited %d: %s" % (code, err.strip()))
        checks.that(
            installed.read_bytes() == payload["plugin.yaml"],
            "--force did not overwrite the drifted file",
        )

        # 6b. An absent destination file is installable, not drift, so an
        #     interrupted rerun completes without --force.
        checks.begin("absent destination")
        framework_e2 = _fake_framework(base / "framework-e2", payload_source, channels=scaffold)
        hermes_e2 = _fake_hermes(base / "hermes-e2")
        code, said, err, cli_e2 = _self_run(framework_e2, str(hermes_e2))
        checks.that(code == 0, "the setup install for the absent-file case exited %d" % code)
        missing = hermes_e2 / PLUGIN_REL / "plugin.yaml"
        missing.unlink()
        code, said, err, cli_e2 = _self_run(framework_e2, str(hermes_e2))
        checks.that(
            code == 0,
            "an absent installed file must be installable, got exit %d: %s" % (code, err.strip()),
        )
        checks.that(missing.is_file(), "the absent installed file was not rewritten")
        checks.that(
            missing.read_bytes() == payload["plugin.yaml"],
            "the rewritten file is not the payload's",
        )
        checks.that(
            "completing:" in said,
            "the run does not report completing the absent file: %r" % said[-400:],
        )
        checks.that("--force" not in said, "the absent-file case still asked for --force")

        # 6c. A previous install form (a concrete path in the module) is refreshed;
        #     a module whose body was edited is still drift.
        checks.begin("refresh")
        framework_e3 = _fake_framework(base / "framework-e3", payload_source, channels=scaffold)
        hermes_e3 = _fake_hermes(base / "hermes-e3")
        code, said, err, cli_e3 = _self_run(framework_e3, str(hermes_e3))
        checks.that(code == 0, "the setup install for the refresh case exited %d" % code)
        module = hermes_e3 / PLUGIN_REL / TIERS_MODULE
        resolved_e3 = Path(framework_e3).resolve()
        canonical_e3 = installed_form(payload, resolved_e3)[0]
        stale = module.read_text(encoding="utf-8").replace(
            tier_line(resolved_e3),
            '%s"/nowhere/else/user/tiers.json")' % TIERS_PATH_PREFIX,
        )
        module.write_text(stale, encoding="utf-8")
        code, said, err, cli_e3 = _self_run(framework_e3, str(hermes_e3))
        checks.that(
            code == 0,
            "a previous install form must refresh, got exit %d: %s" % (code, err.strip()),
        )
        checks.that(
            module.read_bytes() == canonical_e3[TIERS_MODULE],
            "the refresh did not rewrite the module into the canonical installed form",
        )
        checks.that("refresh:" in said, "the refresh is not reported: %r" % said[-400:])
        checks.that(
            "A local edit inside" in said,
            "the refresh does not warn that a local edit in the module is replaced",
        )
        # A local edit next to a differing manifest is not attributable to a
        # previous install, so it stays a drift refusal.
        module.write_bytes(canonical_e3[TIERS_MODULE] + b"\n# local edit\n")
        manifest_e3 = hermes_e3 / PLUGIN_REL / "plugin.yaml"
        manifest_e3.write_bytes(manifest_e3.read_bytes() + b"\n# local edit\n")
        edited = module.read_bytes()
        code, said, err, cli_e3 = _self_run(framework_e3, str(hermes_e3))
        checks.that(
            code == 2,
            "an edited module with an edited manifest must refuse as drift, got exit %d" % code,
        )
        checks.that(module.read_bytes() == edited, "the drift refusal overwrote the module")
        checks.that(
            "differs from the payload" in err,
            "the drift refusal does not say the tree differs from the payload: %r" % err.strip(),
        )

        # 7. A dry run writes nothing anywhere, reads the setting, and sets nothing.
        checks.begin("dry run")
        framework_f = _fake_framework(base / "framework-f", payload_source, channels=scaffold)
        hermes_f = _fake_hermes(base / "hermes-f")
        before = _snapshot(framework_f, hermes_f)
        code, said, err, cli_f = _self_run(framework_f, str(hermes_f), execute=False)
        checks.that(code == 0, "the dry run exited %d: %s" % (code, err.strip()))
        checks.that(_snapshot(framework_f, hermes_f) == before, "the dry run wrote to disk")
        checks.that(cli_f.sets == [], "the dry run ran `hermes config set`")
        checks.that(
            cli_f.gets == [expected_get],
            "the dry run did not read the setting exactly once: %r" % (cli_f.calls,),
        )
        checks.that(
            ("would run: " + set_text) in said,
            "the dry run does not print the exact config command",
        )
        checks.that(
            "rewrite:" in said, "the dry run's plan does not report the tier path rewrite"
        )
        checks.that(
            not (hermes_f / PLUGIN_REL).exists() and not (framework_f / HARNESS_REL).exists(),
            "the dry run created install files",
        )

        # 8. --skip-channels leaves the scaffold alone.
        checks.begin("skip channels")
        framework_g = _fake_framework(base / "framework-g", payload_source, channels=scaffold)
        scaffold_bytes = (framework_g / CHANNELS_REL).read_bytes()
        code, said, err, cli_g = _self_run(
            framework_g, str(_fake_hermes(base / "hermes-g")), skip_channels=True
        )
        checks.that(code == 0, "--skip-channels exited %d" % code)
        checks.that(
            (framework_g / CHANNELS_REL).read_bytes() == scaffold_bytes,
            "--skip-channels still seeded the channels template",
        )
        checks.that("skipped (--skip-channels)" in said, "--skip-channels is not reported")

        # 9. A CRLF, BOM'd scaffold is seeded without losing either.
        checks.begin("scaffold style")
        framework_g2 = _fake_framework(base / "framework-g2", payload_source, channels=scaffold)
        styled = framework_g2 / CHANNELS_REL
        styled.write_bytes(BOM + scaffold.replace("\n", "\r\n").encode("utf-8"))
        code, said, err, cli_g2 = _self_run(
            framework_g2, str(_fake_hermes(base / "hermes-g2"))
        )
        checks.that(code == 0, "seeding a BOM'd CRLF scaffold exited %d" % code)
        seeded_raw = styled.read_bytes()
        checks.that(seeded_raw.startswith(BOM), "the seeded channels.json lost its BOM")
        checks.that(
            b"\r\n" in seeded_raw and b"\n" not in seeded_raw.replace(b"\r\n", b""),
            "the seeded channels.json did not keep the CRLF style",
        )

        # 10. Launcher resolution: a zipapp whose __main__.py carries the tree.
        checks.begin("zipapp launcher")
        zip_tree = base / "tree-zip"
        (zip_tree / "plugins" / "delegation" / "default").mkdir(parents=True)
        zip_launcher = base / "zip-bin" / "hermes"
        zip_launcher.parent.mkdir()
        with zipfile.ZipFile(zip_launcher, "w") as archive:
            archive.writestr(
                "__main__.py",
                "import sys\nsys.path.insert(0, %r)\n" % str(zip_tree).replace("\\", "\\\\"),
            )
        resolution = resolve_launcher(zip_launcher)
        checks.that(
            resolution.root == zip_tree.resolve(),
            "the zipapp launcher resolved to %r, expected %r" % (resolution.root, zip_tree),
        )
        checks.that(resolution.kind == "zipapp", "the zipapp launcher was not read as a zipapp")

        # 11. Launcher resolution: a bash shim execing into a tree.
        checks.begin("shim launcher")
        shim_tree = base / "tree-shim"
        (shim_tree / "plugins" / "delegation" / "default").mkdir(parents=True)
        (shim_tree / "venv" / "bin").mkdir(parents=True)
        (shim_tree / "venv" / "bin" / "python").write_text("", encoding="utf-8")
        shim = base / "shim" / "bin" / "hermes"
        shim.parent.mkdir(parents=True)
        shim.write_text(
            '#!/usr/bin/env bash\n'
            'here="$(cd "$(dirname "$0")" && pwd)"\n'
            'exec "$here/../../tree-shim/venv/bin/python" -m hermes_cli.main "$@"\n',
            encoding="utf-8",
        )
        resolution = resolve_launcher(shim)
        checks.that(
            resolution.root == shim_tree.resolve(),
            "the shim launcher resolved to %r, expected %r" % (resolution.root, shim_tree),
        )
        checks.that(resolution.kind == "script", "the shim launcher was not read as a script")

        # 12. A .cmd launcher parses its %~dp0 target, and UNC paths count as
        #     absolute.
        checks.begin("cmd launcher")
        batch = '@echo off\r\n"%~dp0..\\venv\\Scripts\\hermes.exe" %*\r\n'
        targets = [value for value, _origin in _relative_targets(batch)]
        checks.that(
            targets == ["..\\venv\\Scripts\\hermes.exe"],
            "a .cmd launcher's %%~dp0 target did not parse: %r" % (targets,),
        )
        cmd_tree = base / "tree-cmd"
        (cmd_tree / "plugins" / "delegation" / "default").mkdir(parents=True)
        (cmd_tree / "bin").mkdir()
        cmd = cmd_tree / "bin" / "hermes.cmd"
        cmd.write_text(batch, encoding="utf-8")
        resolution = resolve_launcher(cmd)
        checks.that(
            resolution.root == cmd_tree.resolve(),
            "the .cmd launcher resolved to %r, expected %r" % (resolution.root, cmd_tree),
        )
        checks.that(
            _looks_absolute("\\\\server\\share\\hermes")
            and _looks_absolute("//server/share/hermes")
            and _looks_absolute("C:\\hermes")
            and not _looks_absolute("C:")
            and not _looks_absolute("hermes/bin"),
            "the absolute-path test mishandles a UNC, drive-relative or relative value",
        )

        # 13. Seam-first ranking: a profile-style plugins/ tree never wins, and
        #     the nearest seam-bearing tree wins among equals.
        checks.begin("seam-first ranking")
        rank = base / "rank"
        (rank / "profile" / "bin").mkdir(parents=True)
        (rank / "profile" / "plugins" / "os-paths").mkdir(parents=True)
        (rank / "install" / "plugins" / "delegation" / "default").mkdir(parents=True)
        (rank / "install" / "bin").mkdir(parents=True)
        ranked_launcher = rank / "profile" / "bin" / "hermes"
        ranked_launcher.write_text(
            '#!/bin/sh\nexec "%s" -m hermes_cli.main "$@"\n'
            % (rank / "install" / "venv" / "bin" / "python").as_posix(),
            encoding="utf-8",
        )
        resolution = resolve_launcher(ranked_launcher)
        checks.that(
            resolution.root == (rank / "install").resolve(),
            "a profile-style plugins/ tree beat the seam-bearing install tree: %r"
            % (resolution.root,),
        )
        checks.that(
            any("plugins/ without delegation/default" in tried for tried in resolution.tried),
            "the ranking does not record the profile-style candidate it rejected: %r"
            % (resolution.tried,),
        )
        (rank / "deeper" / "bin").mkdir(parents=True)
        (rank / "deeper" / "plugins" / "delegation" / "default").mkdir(parents=True)
        (rank / "plugins" / "delegation" / "default").mkdir(parents=True)
        deeper_launcher = rank / "deeper" / "bin" / "hermes"
        deeper_launcher.write_text("#!/bin/sh\nexec hermes-cli \"$@\"\n", encoding="utf-8")
        resolution = resolve_launcher(deeper_launcher)
        checks.that(
            resolution.root == (rank / "deeper").resolve(),
            "the nearer seam-bearing tree did not win: %r" % (resolution.root,),
        )

        # 14. Launcher resolution refuses rather than guesses, and lists what it
        #     tried when no candidate carries the seam.
        checks.begin("blind launcher")
        blind = base / "blind" / "hermes"
        blind.parent.mkdir()
        blind.write_text('#!/bin/sh\nexec python3 -m hermes_cli.main "$@"\n', encoding="utf-8")
        checks.that(
            resolve_launcher(blind).root is None,
            "a launcher with no path in it must not resolve to a tree",
        )
        magnitude = base / "magnitude"
        (magnitude / "plugins").mkdir(parents=True)
        (magnitude / "bin").mkdir(parents=True)
        seamless = magnitude / "bin" / "hermes"
        seamless.write_text("#!/bin/sh\nexec hermes-cli \"$@\"\n", encoding="utf-8")
        resolution = resolve_launcher(seamless)
        checks.that(
            resolution.root is None,
            "a seamless tree must not be chosen as the install tree: %r" % (resolution.root,),
        )
        checks.that(
            bool(resolution.tried), "the refusing resolution lists no candidates it tried"
        )

        # 15. No launcher on PATH refuses with the --hermes-root instruction; a
        #     launcher chain without a seam refuses listing its candidates.
        checks.begin("no launcher")
        framework_h = _fake_framework(base / "framework-h", payload_source, channels=scaffold)
        empty_path = base / "empty-path"
        empty_path.mkdir()
        saved_path = os.environ.get("PATH", "")
        saved_cwd = os.getcwd()
        os.environ["PATH"] = str(empty_path)
        try:
            os.chdir(empty_path)
            code, said, err, cli_h = _self_run(framework_h, None)
        finally:
            os.chdir(saved_cwd)
            os.environ["PATH"] = saved_path
        checks.that(code == 2, "a missing launcher must refuse with exit 2, got %d" % code)
        checks.that(
            "--hermes-root" in err,
            "the missing-launcher refusal does not name --hermes-root: %r" % err.strip(),
        )

        checks.begin("seamless chain")
        world = base / "world-seamless"
        (world / "tree" / "bin").mkdir(parents=True)
        (world / "tree" / "plugins").mkdir(parents=True)
        shim_launcher = world / "tree" / "bin" / "hermes"
        shim_launcher.write_text("#!/bin/sh\nexec hermes-cli \"$@\"\n", encoding="utf-8")
        os.environ["PATH"] = str(world / "tree" / "bin")
        try:
            code, said, err, cli_h2 = _self_run(framework_h, None)
        finally:
            os.environ["PATH"] = saved_path
        checks.that(code == 2, "a seamless chain must refuse with exit 2, got %d" % code)
        checks.that(
            "predates the delegation-provider plugin system" in err,
            "the chain refusal does not name the seam precondition: %r" % err.strip(),
        )
        checks.that(
            SEAM_GUIDE_URL in err, "the chain refusal does not cite the upstream guide"
        )
        checks.that(
            str(world / "tree") in err,
            "the chain refusal does not list the candidate it tried: %r" % err.strip(),
        )
        checks.that(
            "--hermes-root" in err, "the chain refusal does not instruct --hermes-root"
        )
        checks.that(cli_h2.calls == [], "the chain refusal still ran a command")

        # 16. Explicit roots must be absolute and non-degenerate.
        checks.begin("explicit roots")
        code, said, err, cli_i = _self_run(framework_h, "hermes-relative")
        checks.that(
            code == 2, "a relative --hermes-root must refuse with exit 2, got %d" % code
        )
        checks.that(
            "--hermes-root" in err and "absolute" in err,
            "the relative-root refusal does not ask for an absolute path: %r" % err.strip(),
        )
        checks.that(cli_i.calls == [], "the relative-root refusal still ran a command")
        degenerate = _raises_refusal(
            lambda: explicit_root("C:/" if os.name == "nt" else "/", "--hermes-root")
        )
        checks.that(
            "filesystem root" in degenerate,
            "a filesystem root was accepted as an install tree: %r" % degenerate,
        )
        drive_relative = _raises_refusal(lambda: explicit_root("C:" if os.name == "nt" else "x", "--hermes-root"))
        checks.that(
            "absolute" in drive_relative,
            "a drive-relative root was not refused as non-absolute: %r" % drive_relative,
        )
        code, said, err, cli_i2 = _self_run("framework-relative", str(hermes))
        checks.that(
            code == 2, "a relative --framework-root must refuse with exit 2, got %d" % code
        )
        checks.that(
            "--framework-root" in err and "absolute" in err,
            "the relative framework refusal does not ask for an absolute path: %r"
            % err.strip(),
        )

        # 17. Destination conflicts refuse cleanly, naming the conflict.
        checks.begin("destination conflicts")
        framework_j = _fake_framework(base / "framework-j", payload_source, channels=scaffold)
        hermes_j = _fake_hermes(base / "hermes-j")
        (hermes_j / PLUGIN_REL).write_text("not a folder\n", encoding="utf-8")
        code, said, err, cli_j = _self_run(framework_j, str(hermes_j))
        checks.that(code == 2, "a file where the plugin folder belongs must refuse, got %d" % code)
        checks.that(
            "directory belongs there" in err
            and os.path.normcase(str(hermes_j / PLUGIN_REL)) in os.path.normcase(err),
            "the conflict refusal does not name the conflicting path: %r" % err.strip(),
        )
        checks.that(
            (hermes_j / PLUGIN_REL).is_file(),
            "the conflict refusal replaced the conflicting file",
        )
        checks.that(cli_j.calls == [], "the conflict refusal still ran the config command")
        framework_j2 = _fake_framework(base / "framework-j2", payload_source, channels=scaffold)
        (framework_j2 / HARNESS_REL).mkdir()
        code, said, err, cli_j2 = _self_run(
            framework_j2, str(_fake_hermes(base / "hermes-j2")), execute=False
        )
        checks.that(
            code == 2, "a directory where harness.json belongs must refuse, got %d" % code
        )
        checks.that(
            "harness.json" in err and "file belongs there" in err,
            "the harness.json conflict is not named: %r" % err.strip(),
        )
        framework_j3 = _fake_framework(base / "framework-j3", payload_source, channels=scaffold)
        (framework_j3 / CHANNELS_REL).unlink()
        (framework_j3 / CHANNELS_REL).mkdir()
        code, said, err, cli_j3 = _self_run(
            framework_j3, str(_fake_hermes(base / "hermes-j3")), execute=False
        )
        checks.that(
            code == 2,
            "a directory where channels.json belongs must refuse, got %d: %s"
            % (code, err.strip()),
        )
        checks.that(
            "channels.json" in err, "the channels.json conflict is not named: %r" % err.strip()
        )

        # 18. The path guard refuses with the clean refusal type.
        checks.begin("guard refusal")
        guard_actions = Actions(execute=False)
        guard_actions.allow(base / "guard-root")
        outside = base / "guard-outside" / "x.txt"
        guard_said = _raises_refusal(lambda: guard_actions._guard(outside))
        checks.that(
            "outside the install roots" in guard_said,
            "the path guard does not refuse with a Refusal: %r" % guard_said,
        )
        inner = _raises_refusal(lambda: guard_actions._guard(base / "guard-root" / "x.txt"))
        checks.that(inner == "", "the path guard refused a path inside its roots: %r" % inner)

        # 19. The self-test catches every exception as a named failure.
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
        checks.that(
            crash_text.startswith("SELF-TEST FAIL"),
            "a crash was not reported as SELF-TEST FAIL: %r" % crash_text[:120],
        )
        checks.that(
            "simulated tempdir failure" in crash_text,
            "the crashing self-test dropped the failure message",
        )
        checks.that("Traceback" not in crash_text, "the crashing self-test printed a traceback")

        # 20. An explicit --hermes-root is cross-checked against the PATH launcher.
        checks.begin("cross-check")
        tree_a = _fake_hermes(base / "cross" / "a")
        tree_b = _fake_hermes(base / "cross" / "b")
        (tree_a / "bin").mkdir()
        (tree_a / "venv" / "bin").mkdir(parents=True)
        (tree_b / "bin").mkdir()
        (tree_b / "venv" / "bin").mkdir(parents=True)
        (tree_a / "bin" / "hermes").write_text(
            '#!/bin/sh\nexec "%s" -m hermes_cli.main "$@"\n'
            % (tree_a / "venv" / "bin" / "python").as_posix(),
            encoding="utf-8",
        )
        (tree_b / "bin" / "hermes").write_text(
            '#!/bin/sh\nexec "%s" -m hermes_cli.main "$@"\n'
            % (tree_b / "venv" / "bin" / "python").as_posix(),
            encoding="utf-8",
        )
        framework_k = _fake_framework(base / "framework-k", payload_source, channels=scaffold)
        os.environ["PATH"] = str(tree_b / "bin")
        try:
            code, said, err, cli_k = _self_run(framework_k, str(tree_a), execute=False)
        finally:
            os.environ["PATH"] = saved_path
        checks.that(code == 0, "the cross-check dry run exited %d: %s" % (code, err.strip()))
        checks.that(
            "WARNING" in said and str(tree_a) in said,
            "the cross-check warning does not name the --hermes-root tree: %r" % said[-800:],
        )
        checks.that(
            str(Path(tree_b).resolve()) in said,
            "the cross-check warning does not name the tree the PATH launcher resolves to",
        )
        checks.that(
            said.count("WARNING") >= 2,
            "the cross-check warning is not repeated in the verification summary",
        )
        os.environ["PATH"] = str(tree_a / "bin")
        try:
            code, said, err, cli_k2 = _self_run(framework_k, str(tree_a), execute=False)
        finally:
            os.environ["PATH"] = saved_path
        checks.that(
            "WARNING" not in said,
            "an agreeing --hermes-root still raised a cross-check warning: %r" % said[-400:],
        )
        checks.that(
            "follows to the same tree" in said,
            "the cross-check does not report the agreement: %r" % said[-400:],
        )

        # 21. The config step reads, sets, and reads back.
        checks.begin("config read-back")
        framework_l = _fake_framework(base / "framework-l", payload_source, channels=scaffold)
        hermes_l = _fake_hermes(base / "hermes-l")
        cli_l = FakeCli(backend="default")
        code, said, err, cli_l = _self_run(framework_l, str(hermes_l), cli=cli_l)
        checks.that(code == 0, "an install over a different backend exited %d" % code)
        checks.that(
            [call[:5] for call in cli_l.calls]
            == [
                ("hermes", "--profile", SELFTEST_PROFILE, "config", "get"),
                ("hermes", "--profile", SELFTEST_PROFILE, "config", "set"),
                ("hermes", "--profile", SELFTEST_PROFILE, "config", "get"),
            ],
            "the config step was not get, set, read-back: %r" % (cli_l.calls,),
        )
        checks.that(
            "verified by a second read" in said,
            "the report does not say the setting was read back: %r" % said[-500:],
        )
        framework_m = _fake_framework(base / "framework-m", payload_source, channels=scaffold)
        cli_m = FakeCli(backend="default", ignore_set=True)
        code, said, err, cli_m = _self_run(
            framework_m, str(_fake_hermes(base / "hermes-m")), cli=cli_m
        )
        checks.that(
            code == 2, "a setting that did not take effect must refuse, got %d" % code
        )
        checks.that(
            "read-back" in err and "did not take effect" in err,
            "the failing read-back is not reported as such: %r" % err.strip(),
        )

        # 22. A failed `hermes` invocation is one clean refusal, no traceback.
        checks.begin("command failure")
        framework_n = _fake_framework(base / "framework-n", payload_source, channels=scaffold)
        cli_n = FakeCli(fail=True)
        code, said, err, cli_n = _self_run(
            framework_n, str(_fake_hermes(base / "hermes-n")), cli=cli_n
        )
        checks.that(code == 2, "a failing `hermes` must refuse with exit 2, got %d" % code)
        checks.that(err.startswith("ERROR: "), "the failure is not one ERROR line: %r" % err[:80])
        checks.that("exited 1" in err, "the refusal does not name the exit code: %r" % err.strip())
        checks.that(
            "simulated hermes failure" in err,
            "the refusal does not surface the CLI's own detail: %r" % err.strip(),
        )
        checks.that(
            "Traceback" not in err and "unexpected failure" not in err,
            "a failing command produced a traceback or an unexpected failure",
        )

        # 22b. The profile is required: no flag refuses with the exact line and
        #      exit 2 before anything runs; empty/whitespace profiles refuse.
        checks.begin("required profile")
        err_buf = io.StringIO()
        with contextlib.redirect_stderr(err_buf):
            no_flag_code = main([])
        checks.that(no_flag_code == 2, "no --profile must exit 2, got %d" % no_flag_code)
        checks.that(
            err_buf.getvalue() == PROFILE_REQUIRED_LINE + "\n",
            "the no-flag refusal is not exactly %r: %r"
            % (PROFILE_REQUIRED_LINE, err_buf.getvalue()),
        )
        checks.that(
            PROFILE_REQUIRED_LINE == "profile name required, if default say 'default'",
            "the required-profile line changed: %r" % PROFILE_REQUIRED_LINE,
        )
        for bad in ("", " ", "bad name", "a\tb", " lead", "trail "):
            bad_buf = io.StringIO()
            with contextlib.redirect_stderr(bad_buf):
                bad_code = main(["--profile", bad])
            checks.that(
                bad_code == 2,
                "an invalid profile %r must exit 2, got %d" % (bad, bad_code),
            )
            checks.that(
                bad_buf.getvalue().startswith("ERROR: ") and "--profile" in bad_buf.getvalue(),
                "an invalid profile %r was not refused with a clear ERROR: %r"
                % (bad, bad_buf.getvalue()),
            )
            checks.that(
                _raises_refusal(lambda bad=bad: validate_profile(bad)) != "",
                "validate_profile accepted %r" % bad,
            )
        checks.that(
            validate_profile("default") == "default",
            "'default' is not accepted as a legal profile name",
        )
        checks.that(
            validate_profile(SELFTEST_PROFILE) == SELFTEST_PROFILE,
            "the self-test profile was refused by validate_profile",
        )
        checks.that(
            _raises_refusal(lambda: Installer(profile="bad name")) != "",
            "Installer accepted a whitespace profile name",
        )

        # 23. The payload itself refuses a surviving placeholder.
        checks.begin("payload placeholder belt")
        shipped = _load_payload_module(payload_source / TIERS_MODULE, "agentics_tiers_shipped")
        belt = _raises_message(lambda: shipped.tiers_file())
        checks.that(
            TIERS_PLACEHOLDER in belt and "install/hermes.py" in belt,
            "the payload does not refuse a surviving placeholder: %r" % belt,
        )
        os.environ["AGENTICS_TIERS_FILE"] = str(base / "override.json")
        try:
            checks.that(
                shipped.tiers_file() == base / "override.json",
                "AGENTICS_TIERS_FILE does not override the placeholder",
            )
        finally:
            os.environ.pop("AGENTICS_TIERS_FILE", None)
        installed_module = _load_payload_module(target / TIERS_MODULE, "agentics_tiers_installed")
        checks.that(
            installed_module.tiers_file() == tiers_data_path(resolved),
            "the installed module routes to %r, expected %r"
            % (installed_module.tiers_file(), tiers_data_path(resolved)),
        )
        checks.that(
            _raises_message(
                lambda: shipped.TiersDelegationProvider().route_task({"tier": "nope"}, {})
            )
            != "",
            "an unknown tier did not refuse in the shipped module",
        )
    return checks


# --------------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="install/hermes.py",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Install the tiers delegation backend into Hermes, point Hermes' delegation at it,\n"
            "declare this harness, and seed the notification channel template.\n"
            "--profile NAME is required: it selects which Hermes profile's config the switch\n"
            "is written to (say 'default' for the default profile).\n"
            "Performs by default: every step prints the action it takes as it happens.\n"
            "--dry-run prints the plan and writes nothing.\n"
            "\n"
            "Run it with `py -3` (the Windows launcher); on a POSIX host `python3` is the same\n"
            "interpreter. The engine's own commands are spelled `python engine/...`."
        ),
        epilog=(
            "steps, in order:\n"
            "  1 framework root      the folder above this script's folder, or --framework-root\n"
            "  2 Hermes root         --hermes-root, else followed from the `hermes` launcher on PATH\n"
            "                        (seam-first: only a tree with plugins/delegation/default)\n"
            "  3 seam                <hermes-root>/plugins/delegation/default must exist\n"
            "  4 plugin copy         install/plugins/delegation/tiers -> <hermes-root>/plugins/delegation/tiers,\n"
            "                        with its DEFAULT_TIERS_FILE line rewritten to this framework\n"
            "                        root's absolute user/tiers.json\n"
            "  5 backend setting     `hermes --profile NAME config get delegation.backend`, then\n"
            "                        `hermes --profile NAME config set delegation.backend tiers` only when it differs\n"
            "                        (the set is skipped under --dry-run), then a read-back\n"
            "  6 declaration         user/harness.json declares \"hermes\"\n"
            "  7 channels template   seeds signal (live) and ntfy (suspended) into the empty scaffold\n"
            "  8 verification        the final state, then restart the session\n"
            "\n"
            "The backend takes effect at the next session start: restart the Hermes session after\n"
            "running the installer. Re-running after a successful install is a true no-op plan: the backend\n"
            "is read first, so no `hermes config set` runs at all.\n"
            "\n"
            "flags:\n"
            "  --profile NAME          REQUIRED Hermes profile to configure (say 'default' for the default profile)\n"
            "  --framework-root PATH   the agentics framework root (default: the folder above this script)\n"
            "  --hermes-root PATH      the Hermes install tree (default: followed from the `hermes` launcher)\n"
            "  --dry-run               print the plan only, write nothing\n"
            "  --skip-channels         leave user/channels.json alone\n"
            "  --force                 replace a differing installed plugin, and a declaration naming\n"
            "                          another harness\n"
            "  --self-test             run the installer's own checks against fake roots\n"
            "\n"
            "examples:\n"
            "  py -3 install/hermes.py --profile NAME                 # perform the install\n"
            "  py -3 install/hermes.py --profile NAME --dry-run     # plan only, nothing written\n"
            "  py -3 install/hermes.py --profile default\n"
            "  py -3 install/hermes.py --profile NAME --hermes-root \"C:/path/to/hermes\"\n"
            "  py -3 install/hermes.py --self-test\n"
        ),
    )
    parser.add_argument(
        "--profile",
        metavar="NAME",
        help="REQUIRED: the Hermes profile to configure ('default' for the default profile)",
    )
    parser.add_argument(
        "--framework-root",
        metavar="PATH",
        help="agentics framework root (default: the folder above this script's folder)",
    )
    parser.add_argument(
        "--hermes-root",
        metavar="PATH",
        help="Hermes install tree (default: resolved from the `hermes` launcher on PATH)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the plan only, write nothing (default: perform the plan)",
    )
    parser.add_argument(
        "--skip-channels",
        action="store_true",
        help="leave user/channels.json alone even when it is the empty scaffold",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="overwrite a differing installed plugin, and a harness declaration naming another harness",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="run the installer's own checks against fake roots in a tempdir, then exit",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.self_test:
        if (
            args.profile is not None
            or args.framework_root
            or args.hermes_root
            or args.dry_run
            or args.skip_channels
            or args.force
        ):
            parser.error("--self-test runs against its own fake roots; it takes no install flags")
        return self_test()
    if args.profile is None:
        print(PROFILE_REQUIRED_LINE, file=sys.stderr)
        return 2
    try:
        validate_profile(args.profile)
    except Refusal as exc:
        print("ERROR: " + str(exc), file=sys.stderr)
        return 2
    installer = Installer(
        profile=args.profile,
        framework_root=args.framework_root,
        hermes_root=args.hermes_root,
        execute=not args.dry_run,
        skip_channels=args.skip_channels,
        force=args.force,
    )
    return installer.run()


if __name__ == "__main__":
    sys.exit(main())
