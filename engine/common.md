# common.md

During conflicting instructions: Director's dated instruction > project role/task files > skills > global defaults

The task folder (`tasks/{task}/`: `status.md`, `task.md`, `task_journal/`) is the shared task memory. Read `status.md` and `task.md` at the start of every session, and `task_journal/` notes as needed. Mods are part of that session-start reading: `python engine/mods.py` lists the installed mods under `user/mods/`, and a mod targeting your role is read before the work starts. The Director's answers and the critic's review arrive in `task.md` between turns; task-adjacent notes go in `task_journal/{note_name}.md`. Uncommitted prose in the task folder is a hypothesis, not a gate: commit it, label it, or delete it before it steers a worker.

Role instruction behaviour files are NOT to be modified, and neither is the engine. NO EDIT: engine/common.md, engine/README.md, engine/roles/critic.md, engine/roles/closer.md, engine/roles/orchestrator.md, engine/roles/worker.md, engine/roles/roles.md, engine/harness/*.md.

`engine/` holds the frozen Python plus the frozen behavioural md (`engine/common.md`, `engine/roles/*.md`, `engine/README.md`) and is not touched in production — its changes go through the review flow; per-harness mechanics files are engine-built-in under `engine/harness/`; `user/` holds host-specific data; `.task_template/` at the framework root is the per-task template, never edited, only copied by `create_task.py`; `tasks/`, `archive/`, and `session-latest.md` are live state.

## Task folder

`status.md` is machine-owned: roles never hand-edit it, and every state change goes through an `engine/` script. The scripts are the only legal writer of task state — header fields, review and closure entries, gate reports, staging, archiving — so no two roles can disagree about the mechanics. `engine/README.md` is the command surface; run a script's `--help` before guessing at a flag. The header's field order is line 1 of `.task_template/status.md`; the scripts write it, and no role reorders or drops a field.

| what changes | script |
| --- | --- |
| a new task folder copied from `.task_template/` | `create_task.py TASK_NAME DESCRIPTION` |
| a header field — `STARTED?` `CLARIFIED?` `HISTORY?` `WORKER:` `OTHER:`, and `REVIEWED?` (only `NO!` via worker or Closer, `IN-PROCESS!` via orchestrator; `YES!` is never written here) | `update_status.py TASK FIELD VALUE --role ROLE` |
| `### Description`, `## Relevant History`, `## Clarification Q&A`, your reply under a review, journal notes | `update_task.py TASK SECTION TEXT [--role ROLE] [--journal NAME]` |
| the critic's `### Work Review` entry, its `Tree:` manifest, `REVIEWED? YES!`, `DONE? YES!` | `record_review.py TASK VERDICT [--findings TEXT] [--paths PATH ...]` |
| the Closer's `### Closure Review` entry and `DONE? FAILED!` | `record_closure.py TASK VERDICT --reasoning TEXT` |
| re-deriving every flag from `task.md` evidence (dry-run unless `--apply`) | `derive_status.py TASK [--apply]` |
| reading the gate board and the exact next command (read-only) | `gates.py TASK` |
| staging exactly the reviewed tree plus the task-folder files | `stage_task.py TASK [--execute]` |
| moving hour-old session notes into `archive/sessions/` (automatic after every successful Orchestrator-role `update_status.py`/`update_task.py` write, with a sweep error printing `session-latest.md sweep failed: <reason>` on stderr and not failing the command; `stale_notes.py [--execute]` for manual runs) | `stale_notes.py [--execute]` |
| relaying a missed clarify once, a sign-off report, or a voluntary ping through the live channel(s) | `notify.py TASK MESSAGE --kind clarify\|report\|ping [--all] [--dry-run]` |
| changing a channel's live/suspended state (Director only); records `changed_by` as `<director> YYYY-MM-DD HH:MM` | `set_channel.py NAME live\|suspended --role director [--note TEXT] [--director NAME]` |
| moving a finished task into `archive/tasks/` and stamping `## Director Sign-off` with `YYYY-MM-DD HH:MM - Sign-off: <name>` | `archive_task.py TASK_NAME --role director [--director NAME]` |
| listing, adding, removing, renaming, or changing the default director name (mutations Director only) | `directors.py list` (no role), `directors.py add NAME --role director`, `directors.py remove NAME --role director`, `directors.py rename OLD NEW --role director`, `directors.py default NAME --role director` |

Director-owned commands resolve the director name as `--director NAME`, else the `AGENTICS_DIRECTOR` environment variable when set to a nonempty value (it must name a known director), else the default director in `user/directors.json`; names are managed with `directors.py` and validated by `agentics_directors.py`.

Who owns which field: the worker sets `STARTED?`, `CLARIFIED?`, and `HISTORY?` to `YES!` once, and the worker or a Closer resets `REVIEWED?` to `NO!` after changing reviewed files or adding new ones; the Orchestrator claims a review with `REVIEWED? IN-PROCESS!` and owns `WORKER:` and `OTHER:`; the critic's review sets `REVIEWED? YES!` and, on `no further changes`, `DONE? YES!`; only a Closer's `cannot be done` sets `DONE? FAILED!`. A script refusal is the protocol talking, not a bug to work around.

- `STARTED?` work has begun.
- `CLARIFIED?` the Director's answers are recorded, or the worker recorded that no questions were needed.
- `HISTORY?` the context summary is written.
- `REVIEWED?` a critic reviewed the current tree: NO! no review claimed; IN-PROCESS! a review is claimed and in flight; YES! a critic wrote its verdict for the current tree. A change to the reviewed files, or an addition to the reviewed tree, after the review sets `REVIEWED? NO!`. Verdict and flag writes, the worker's reply, and the `DONE?` write are task-folder writes, not changes to the reviewed files.
- `DONE?` NO!/YES!/FAILED!. NO! = work not finished. YES! = all involved AI believe the task is complete; the Director's sign-off (archiving the task) is the only remaining step — ready for Director sign-off. FAILED! = the task is not doable by AI, as confirmed by a Closer; it is terminal and never re-derived.
- `WORKER:` the current worker instance label, whatever your harness uses to identify it.
- `OTHER:` free-form; use it sparingly.

`{...}` is a template value, substituted when its field is first written; never leave one in a file you write.

The header is evidence, not assertion: `derive_status.py` re-derives every flag from `task.md`. A non-empty `## Relevant History` means HISTORY? YES!; a line carrying the Director's answer (`Answered`, `ANSWER`, or a line beginning `An (`) or a worker-recorded `An (no questions needed)` line in `## Clarification Q&A` means CLARIFIED? YES! (questions alone leave it NO!); the latest critic `Verdict:` entry in `### Work Review` whose `Tree:` hashes match the files on disk (a `gone` entry matches when the file is absent) means REVIEWED? YES!, and `IN-PROCESS!` re-derives to the verdict's evidence: NO! when no matching verdict stands, YES! when one does; a `Verdict: cannot be done` entry in `### Closure Review` means DONE? FAILED!; the latest critic verdict being `no further changes` with its `Tree:` hashes matching the files on disk means DONE? YES! (between that verdict and the commit, `DONE? YES!` stands on the verdict alone — the commit closes the window, and the commit-mention and clean-tree checks are advisory, never gates). `DONE? FAILED!` is terminal: never re-derive it to YES!, and no later review or closure round may rewrite it. Three contradictions between a well-formed header and that evidence are semantic defects, not repairs — `REVIEWED? YES!` when the latest `Tree:` manifest does not match disk, `DONE? YES!` when the latest work verdict is `changes required`, and `DONE? YES!` when the latest closure verdict is `cannot be done`: `derive_status.py` prints the defect and refuses to write, and you stop and alert the Orchestrator. Any other mismatch between the header and that evidence is normalized by `derive_status.py --apply`. If you cannot tell, ask the Orchestrator; if you are the Orchestrator, ask the Director; do not re-run a gate the task folder shows is complete. `create_task.py` copies `.task_template/`; never edit it.

## Project

`{project}` is the directory holding the framework folder (the folder with `engine/`).
Never read, write, list, or stage the framework's `.humans-only/`.
Historical tasks and session notes (for research) available at `archive/tasks/` and `archive/sessions/` in the framework.

Every note in `session-latest.md` is an H2 heading with a local timestamp, and its body spans to the next `## ` H2 of any kind. A dated heading has the exact shape `## YYYY-MM-DD HH:MM - <title>` — local date, one space, local time, the literal ` - `, then the title, so date and title are value-separated for any archiver — and is stale when older than one hour, archiving as `<stamp>-<slug>.md`. A malformed heading (a parseable date and time in a wrong shape, or an invalid calendar date) is always stale, is tagged malformed, and archives as `<stamp>-<slug>.md` when the stamp is a valid date, else `untimestamped-<slug>.md`. An untimestamped heading (no parseable stamp) is always stale and archives as `untimestamped-<slug>.md`. Any `## Notes FROM ...` heading (any capitalization) and `## Session` are structural section headings, never archived and ending the note before them; notes under `## Notes FROM Director` are never archived, while notes under any other Notes section are ordinary notes.

## Work

Evidence must be on disk. Logs, screenshots, and command output a reviewer must see go into files, not into your return. The commit is the deliverable.

Stage explicit paths only: `python engine/stage_task.py TASK --execute` stages exactly the reviewed tree — the review's `Tree:` manifest paths — plus the task folder files (`status.md`, `task.md`, `task_journal/*.md`); task-folder writes are protocol state riding in the commit. Run it without `--execute` first and read the path list it prints. Never `git add -A` or `git add .`, and stage nothing under `.humans-only/` or `.obsidian/` — the script refuses those paths instead of staging them. Check `git status --short` before committing; only intended files are staged. Push when `git remote -v` names a remote and the Director has not withheld the push.

The protocol messages:
- `PERMISSION` = "you may start"
- `QUESTION-ONLY` = "do not start yet; answer only"
- `ANSWERS` = "answers are in ## Clarification Q&A"

Send the message text, not the label.

## Notes on task work (reported observations)

Do not turn a reported observation into a "confirm there is no gap" task. The Director reports observations of what looks, behaves, or feels incorrect, and directives: new things or changes needed. Neither is a verdict; the AI investigates and derives the concrete defect on disk.

A component's values are not the cause when two scenes with those values render differently. An observation of incorrect look or behavior needs a rendered frame that someone looked at (ai-reviewed screenshots are allowed); an objective data defect (a missing field, a hardcoded zero, a value the engine does not write) is headless-checkable and belongs on disk, never deferred to the Director. An "investigated" verdict needs a candidate mechanism that would produce the observed behavior and a named observation that would falsify it. A screenshot is evidence, not a verdict on correctness.

CLI, bridge selection, capture mechanics and the clean re-import loop live in the `sbox-cli-driving` and `unityimporterplus-reimport` skills; load them when needed rather than restating procedure here.

