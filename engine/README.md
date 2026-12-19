# Task protocol engine

`engine/` is the only legal writer of task state. The markdown role files keep
the judgment rules; these scripts own every deterministic mechanic: creating
task folders, editing the status header, appending task sections, recording
review and closure entries, deriving flags, staging paths, and archiving.

`engine/` holds the frozen Python plus the frozen behavioural md
(`engine/common.md`, `engine/roles/*.md`, `engine/README.md`) and is not touched
in production: changes go through the review flow. Per-harness mechanics files
are engine-built-in under `engine/harness/`, one per harness — the running
harness's file is required by the engine. `install/` at the framework root is
user-facing tooling for known harnesses, outside the frozen set. `user/` holds
host-specific data (`channels.json`, `directors.json`, `tiers.json`, `harness.json`).
`.task_template/` at the framework root is the per-task template, never edited,
only copied by `create_task.py`. `tasks/`, `archive/`, and `session-latest.md`
are live state.

Run every command with the task folder name as it appears under `tasks/`
(spaces included, quoted by the shell):

```
python engine/update_status.py "48 - Finish Shader Support" STARTED? YES! --role worker
```

## Harness guard

Every command resolves the running harness and proves its mechanics file exists
in `engine/harness/` before it does anything else. The name comes from the
`AGENTICS_HARNESS` environment variable when it is set to a nonempty value, else
from the `"name"` field of `user/harness.json` when that is a nonempty string.

`engine/harness/<harness_name>.md` must exist before the engine will proceed; it
describes how that harness dispatches, re-engages, and replaces instances. No
declaration is refused with:

```
ERROR: no harness declared: set the AGENTICS_HARNESS environment variable or write {"name": "<harness_name>"} into user/harness.json, then create engine/harness/<harness_name>.md describing how your harness dispatches, re-engages, and replaces instances; refusing to continue until it exists
```

A declaration whose file is absent is refused with:

```
ERROR: harness file missing: engine/harness/<harness_name>.md does not exist; refusing to continue until the declared harness has its mechanics file
```

Both are protocol refusals: exit 2, nothing written.

## Shared behavior

- Scripts locate the framework from their own file path: the framework root is
  the parent of `engine/`. State paths never depend on the working directory.
- Results go to stdout. Refusals print `ERROR: <reason>` to stderr.
- Exit codes: `0` success, `2` protocol refusal, `3` semantic defect,
  `1` unexpected exception.
- Every file is read and written with its original UTF-8 BOM state and newline
  style; a header edit replaces only the `## Status:` line.
- Task names may not contain path separators, `..`, a leading `.`, a trailing
  dot, any of `<>:"|?*`, control characters, a Windows reserved device name
  (`CON`, `PRN`, `AUX`, `NUL`, `COM1`..`COM9`, `LPT1`..`LPT9`, compared before
  the first dot), or any path component equal to `.humans-only` or `.obsidian`.
  Task-folder lookup is case-insensitive on every filesystem (names are
  lowercased before comparison); on a case-sensitive filesystem two tasks whose
  names differ only in case are ambiguous, so give each a distinct name.
- Timestamps are local time in `YYYY-MM-DD HH:MM`.
- `{project}` is the parent of the framework root. Git checks run there; with
  no repository the advisory checks in `derive_status.py` report `unavailable`
  instead of failing, `gates.py` and `record_review.py`'s `Tree:` hashes need
  no repository, and `stage_task.py` refuses with `ERROR: no git repo at {project}` (exit 2).
- Unsubstituted `{...}` tokens are never written by a script. The only such
  tokens allowed on disk come from the template header (`{subagent_id}`,
  `{state_here}`) until a role replaces them.

## Status header

```
## Status: STARTED? NO! CLARIFIED? NO! HISTORY? NO! REVIEWED? NO! DONE? NO! WORKER: {subagent_id} OTHER: {state_here}
```

Field order is fixed. Values: `STARTED?`, `CLARIFIED?`, `HISTORY?` are `NO!` or
`YES!`; `REVIEWED?` is `NO!`, `IN-PROCESS!` or `YES!`; `DONE?` is `NO!`, `YES!`
or `FAILED!`; `WORKER:` and `OTHER:` are free-form single-line text.

Ownership (enforced by `update_status.py`):

| Field | Who writes it | Values |
| --- | --- | --- |
| `STARTED?` | worker | `YES!` from `NO!` |
| `CLARIFIED?` | worker | `YES!` from `NO!` |
| `HISTORY?` | worker | `YES!` from `NO!` |
| `REVIEWED?` | worker, closer | `NO!` from `YES!` or `IN-PROCESS!` |
| `REVIEWED?` | orchestrator | `IN-PROCESS!` from `NO!` |
| `REVIEWED?` | critic | never here; `record_review.py` |
| `DONE?` | nobody here | `record_review.py` / `record_closure.py` only |
| `WORKER:` | orchestrator | free text, no ` OTHER:` substring |
| `OTHER:` | orchestrator | free text |

`DONE? FAILED!` is terminal: no command changes it again.

## Commands

### create_task.py TASK_NAME DESCRIPTION

Creates `tasks/TASK_NAME` from `.task_template/` (`status.md`, `task.md`,
`task_journal/`), then appends the description under `### Description` as
`YYYY-MM-DD HH:MM - DESCRIPTION`.

```
python engine/create_task.py TASK_NAME DESCRIPTION
```

Refuses when the folder exists in any casing, when the name is invalid, or when
template files are missing (they are named in the error).

### update_status.py TASK_NAME FIELD VALUE --role ROLE

A header writer outside the review and closure commands; `derive_status.py --apply` rewrites the header too. `FIELD` accepts
both `REVIEWED?` and bare `REVIEWED` forms; `--role` is required
(`worker`, `critic`, `closer`, `orchestrator`).

```
python engine/update_status.py TASK_NAME FIELD VALUE --role ROLE
```

`--prev OLD` (orchestrator, `WORKER:`) records the replaced worker label in `OTHER:`
as `replaced worker: OLD`, separated from existing `OTHER:` text by `; `.
Same-value writes are refused as no-ops.

### update_task.py TASK_NAME SECTION TEXT [--role ROLE] [--journal NAME]

Appends into `tasks/TASK_NAME/task.md` or into a journal file.

```
python engine/update_task.py TASK_NAME SECTION TEXT [--role ROLE] [--journal NAME]
```

| `SECTION` | Heading | Allowed roles |
| --- | --- | --- |
| `description` | `### Description` | orchestrator |
| `history` | `## Relevant History` | worker |
| `qa` | `## Clarification Q&A` | worker, orchestrator |
| `reply` | latest `Verdict:` entry in `### Work Review` | worker |
| `work-review` | refused: use `record_review.py` | none |
| `closure-review` | refused: use `record_closure.py` | none |
| `sign-off` | refused: written only by `archive_task.py` | none |

`description`, `history`, `qa` and `reply` require `--role`; `reply` entries get
a `YYYY-MM-DD HH:MM - ` prefix. A missing section is created at its template
position; if the anchor headings are also missing the command refuses.

With `--journal NAME` the text goes to `task_journal/NAME.md` instead (any
role; `NAME` limited to `[A-Za-z0-9._-]+`, no traversal). An absent journal file
is created with an `# NAME` heading; an existing one receives a blank line and
the text verbatim.

### record_review.py TASK_NAME VERDICT [--findings TEXT] [--findings-file PATH] [--paths PATH ...]

Critic's review entry in `### Work Review` with a `Tree:` line per path (git
blob hash, or `gone`), then sets `REVIEWED? YES!` and, for
`no-further-changes`, `DONE? YES!`.

```
python engine/record_review.py TASK_NAME VERDICT [--findings TEXT] [--findings-file PATH] [--paths PATH ...]
```

### record_closure.py TASK_NAME VERDICT --reasoning TEXT

Closer's entry in `### Closure Review`. `cannot-be-done` sets `DONE? FAILED!`
(terminal); `failure-not-confirmed` writes no flags.

```
python engine/record_closure.py TASK_NAME VERDICT --reasoning TEXT
```

### derive_status.py TASK_NAME [--apply]

Re-derives every derivable field from `task.md` evidence. Dry-run by default;
`--apply` writes the derived header. Contradictions between a well-formed
header and the evidence stop with `SEMANTIC DEFECT` (exit 3).

```
python engine/derive_status.py TASK_NAME [--apply]
```

### gates.py TASK_NAME

Read-only board view: each gate with `met`/`unmet`, its evidence line, and the
next command to run.

```
python engine/gates.py TASK_NAME
```

### stage_task.py TASK_NAME [--execute]

Dry-run by default; prints the `git add -- <paths>` command for the latest
reviewed paths plus the task folder files. `--execute` runs it in `{project}`.
Requires a git repository at `{project}`: with no repository it refuses with
`ERROR: no git repo at {project}` and exit 2, the dry run included.
Refuses paths under `.humans-only/` or `.obsidian/`.

```
python engine/stage_task.py TASK_NAME [--execute]
```

### stale_notes.py [--execute]

Reports stale notes in `session-latest.md`: a dated heading is stale when
older than one hour, while an untimestamped or malformed heading is always
stale. (`malformed` means a parseable date and time in a wrong shape, or an
invalid calendar date; a malformed note archives as `<stamp>-<slug>.md` when
its stamp is a valid date, else as `untimestamped-<slug>.md`.) `--execute`
moves each stale note into `archive/sessions/` as `YYYYMMDD-HHMM-<slug>.md`
(or `untimestamped-<slug>.md`) and leaves the rest byte-exact; a filename
collision silently becomes `<stamp>-<slug>-2.md`. Any `## Notes FROM ...`
heading (any capitalization) and `## Session` are structural headings,
never treated as notes and ending the note before them; notes under
`## Notes FROM Director` are never archived, while the notes beneath
other Notes sections are ordinary notes. A missing
`session-latest.md` is no notes: the sweep reports `session notes: none` and
exits 0, moving nothing. The sweep also runs automatically after every
successful Orchestrator-role `update_status.py` and `update_task.py` write (a
refused transition, unknown task, or invalid role exits before the sweep): when
stale notes move, the command prints
`session-latest.md updated: archived N stale note(s): <names>` and reports
nothing when none move. A sweep error prints
`session-latest.md sweep failed: <reason>` on stderr and does not fail the
command.

```
python engine/stale_notes.py [--execute]
```

#### Optional: scheduled sweeping

Manual invocation is always available: the engine sweeps automatically after
every successful Orchestrator-role `update_status.py`/`update_task.py` write,
and an operator may run `stale_notes.py --execute` by hand at any time. That
automatic sweep is call-triggered: it runs only when one of those commands
writes. A session-lifecycle background scheduler — sweeping on a timer while a
session of this project is running, without any tool call, in any harness —
remains unimplemented, not prescribed here.

For always-on sweeping, a host registers the same command with its OS scheduler
instead. Windows Task Scheduler (`<framework-root>` is this
framework's root):

```
schtasks /create /f /tn "agentics-stale-notes" /tr "cmd /c py -3 <framework-root>/engine/stale_notes.py --execute >> <framework-root>/run/stale-notes.log 2>&1" /sc hourly
```

The crontab counterpart:

```
0 * * * * python3 <framework-root>/engine/stale_notes.py --execute >> <framework-root>/run/stale-notes.log 2>&1
```

Create the `run/` directory first: the log redirect fails when it does not
exist. The sweep is safe to run headless and hourly: the log lives in `run/` (project
scratch), and notes under `## Notes FROM Director` are exempt, so the hourly task
can never archive standing orders.

### notify.py TASK MESSAGE --kind clarify|report|ping [--all] [--dry-run]

Relays a message through the live notify channel(s) and records the attempt in
the task's `task_journal/notify.md`.

`user/channels.json` is the only channel state. Every entry
carries a `name`, a `driver` (`argv` or `http_post`), a `params` object, an
integer `priority`, a `state` of `live` or `suspended`, an optional `note`, and
an optional `changed_by` written by `set_channel.py` as
`"<NAME> YYYY-MM-DD HH:MM"`; nothing else is allowed, and a file that fails
validation is a refusal, never a fallback. Live entries are used in priority
ascending order, ties in config order: the plain call targets the first live
entry, `--all` targets every live entry.

`--kind` is required: `clarify` for a question whose answer missed, `report`
for a sign-off or status report, `ping` for a voluntary status note. A
`clarify` is relayed once per question — only the first successful send
consumes that slot, so a second relay of the same message is refused; failed
and `--dry-run` attempts never consume it. `--dry-run` records the attempt and
sends nothing; the relay itself is never implicit. The HTTP driver's topic is
read at send time from the entry's `topic_source` conf file and is never
printed, logged, or stored. Each record holds the kind, channel, result, and a
12-character hash of the message; the message text is not written to the log.
Exit is `0` when at least one attempt resulted `sent`, or when `--dry-run` and
at least one attempt recorded `dry-run`; exit `2` otherwise, including when
every live channel failed.

```
python engine/notify.py TASK MESSAGE --kind clarify --all
python engine/notify.py TASK "ready for Director sign-off: one-line summary" --kind report --dry-run
```

### set_channel.py NAME live|suspended --role director [--note TEXT] [--director NAME]

Flips one channel's `state` in `user/channels.json`. Channel state is
Director-owned: `--role` is required and any value other than `director`
(trimmed, case-insensitive) is refused. `--note` replaces that channel's note;
every other field and every other entry is left as it was; the changed entry
gains or updates `changed_by`. On every successful change the entry's optional
`changed_by` key is set to `"<NAME> YYYY-MM-DD HH:MM"`, where `<NAME>` is the
canonical stored spelling resolved from `--director`, else the
`AGENTICS_DIRECTOR` environment variable when set to a nonempty value (it must
name a known director), else the default director; an unknown name is refused.
The output keeps the `channel <name>: <old> -> <new>` line and adds
`director: <NAME>`.

```
python engine/set_channel.py ntfy suspended --role director --note "403 on every POST"
python engine/set_channel.py ntfy live --role director --director Alice
```

### archive_task.py TASK_NAME --role director [--director NAME]

Signs the task off under `## Director Sign-off` in `task.md` with one dated
entry `YYYY-MM-DD HH:MM - Sign-off: <NAME>`, then moves `tasks/TASK_NAME` to
`archive/tasks/TASK_NAME`. Requires `--role director` (trimmed,
case-insensitive), `DONE?` equal to `YES!` or `FAILED!`, and an absent
destination. `<NAME>` is resolved from `--director` case-insensitively to its
stored spelling, else the `AGENTICS_DIRECTOR` environment variable when set to
a nonempty value (it must name a known director), else the default director;
an unknown name is refused. Every refusal happens before any write: a
pre-existing sign-off entry and an ambiguous `Director Sign-off` heading
(more than one such heading, or one that is not an H2) refuse without touching
the task. A task whose `task.md` has no `## Director Sign-off` heading gets the
heading appended at the end of the file with the entry beneath it. A move
failure restores `task.md` byte for byte (the sign-off stamp is rolled back),
leaves the task live in `tasks/`, and exits 2. Prints
`archived <task> -> <destination>` and `signed off: <NAME> (YYYY-MM-DD HH:MM)`.

```
python engine/archive_task.py TASK_NAME --role director
python engine/archive_task.py TASK_NAME --role director --director Alice
```

### directors.py list|add|remove|rename|default [--role director]

Manages the director names in `user/directors.json`, whose shape is
`{"default": "PRIMARY", "directors": ["PRIMARY"]}`. An absent file means that
implicit registry on every read; the first mutation creates the file. A
malformed or contradictory file (bad JSON, wrong keys, empty list, duplicate
names case-insensitively, a default that is not a member, an invalid name) is a
refusal `ERROR: cannot read directors.json: <detail>` (exit 2), never a
fallback.

Director names are trimmed, non-empty, contain no control, format,
line-separator, or paragraph-separator characters (Unicode categories `Cc`,
`Cf`, `Zl`, `Zp`), do not start with `-`, and are at most 64 characters. Names
are stored as typed; uniqueness and lookup are case-insensitive, and lookups
return the stored spelling. An existing path that is not a regular file, a JSON
object with duplicate keys, and malformed JSON are all loud refusals, never a
silent fallback. The default director is the one used when a command takes no
`--director` and no `AGENTICS_DIRECTOR`; `--director` wins, then
`AGENTICS_DIRECTOR` (which must name a known director), then the registry
default.

| verb | behavior |
| --- | --- |
| `list` | prints `directors: NAME (default), NAME2, ...` in stored order; needs no `--role` |
| `add NAME` | adds a new name; refuses a case-insensitive duplicate (`director already exists: X`) |
| `remove NAME` | removes a non-default name; refuses an unknown name and refuses the current default (`the default director cannot be removed; rename it or make another name the default first`) |
| `rename OLD NEW` | renames a known director; refuses an unknown `OLD`, an exact no-op (`no change: ...`), or a `NEW` already used by another name; renaming the default moves the default to `NEW` (case-only rename allowed) |
| `default NAME` | makes a known director the default; refuses an unknown name or an unchanged default (`no change: default director is already X`) |

Every mutation requires `--role director`; a missing or different role is a
refusal. Each mutation prints one confirmation line and exits 0.

```
python engine/directors.py list
python engine/directors.py add Alice --role director
python engine/directors.py rename Alice Alicia --role director
python engine/directors.py default Alicia --role director
python engine/directors.py remove Alice --role director
```

## Mods

A mod is a drop-in tool for a role: a folder `user/mods/<name>/` carrying a
`mod.json` that names the roles it targets and when each should reach for it.
The engine only discovers mods: `mods.py` lists what is installed, and the
engine never imports, executes, or writes a mod. The tool runs only when the
Director or a role chooses to run it; a role reads the mod's own `README.md`
before working with it.

The manifest's keys are exactly these, casing included:

```json
{
  "name": "<the mod folder's name>",
  "target roles": [
    {"name": "critic", "when to use": "<short clause>"},
    {"name": "orchestrator", "when to use": "<short clause>"}
  ],
  "Description": "<one line: what the mod does and where its README is>"
}
```

`name` must equal the folder name; `target roles` is a non-empty list whose
entries each carry a `name` from `orchestrator`, `worker`, `critic`, `closer`
and a non-empty `when to use` clause; `Description` is a non-empty string. Any
other key, a missing key, an empty value, an unknown role name, a wrong type,
or a `name` that differs from the folder is a data error: every violation is
reported against its file and the command exits 2.

### mods.py [--role ROLE]

Lists every installed mod, sorted by folder name: a header naming the mod and
its folder, its `Description`, then one line per target role with its
when-to-use clause. `--role` shows only the mods that target that role; with
no match it prints `no mods target role ROLE`. No `user/mods/` directory, or
no `mod.json` under it, prints `no mods installed`. Read-only: it writes
nothing. Exit is `0` on a clean listing, `2` on any data error, and `3` on an
unexpected failure.

```
python engine/mods.py
python engine/mods.py --role worker
```

To create a mod: make `user/mods/<name>/`, write its `mod.json` with the four
keys above and `name` set to `<name>`, and put the tool plus its `README.md`
(usage, requirements, the evidence it produces) in the same folder.

## Library use

`agentics.py` is the shared core: header parse/format, byte-preserving reads and
writes, guarded field transitions (`validate_update`), section appends,
`git_blob_hash`, and `is_git_repo`. `agentics_directors.py` is the shared
director-registry and name-rule module: every consumer resolves director names,
validates them, and checks the Director-owned role spelling through it. Flow
commands build on them; they do not re-implement any of it.
