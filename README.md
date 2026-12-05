# CSEliot's Agentics

Cross-Harness Professional Software Development

The task protocol framework: the Python engine owns deterministic task
state, md role prompts carry judgment, and data files carry host and
harness facts. Engine scripts are the only writers of `status.md`
headers, review and closure records, and session-note moves; the md
never carries hand-edit instructions for them. Works on any harness out of the
box; where a harness offers more — per-task model routing, per-child model
reporting — the protocol uses it, and the harness guide is the short path to
declaring support for a new one. Fresh installs live as
`cseliots_agentics/`; this checkout still carries the legacy folder
name `eliots-agentics`.

## Intentional structure

- `.humans-only/` — recommended actions for the human Director live here
  (the /goal command text, etc.). Director-only: the AI never reads,
  writes, lists, or stages it.
- `.task_template/` — the template folder meant to be copied for each new
  task into `tasks/` (`python engine/create_task.py "TASK NAME" "<desc>"`
  does the copy). Never edit the template itself.
- `engine/` — the Python CLIs plus the instructive behavioural md
  (`engine/common.md`, `engine/roles/`, `engine/README.md`) and `harness/`
  (per-harness mechanics files, one per harness; the running harness's file
  is required by the engine). Not meant to be touched by end users in
  production; changes go through the review flow.
- `user/` — functional data that is user specific: `channels.json`
  (notify channels and their live/suspended state),
  `tiers.json` (model tier rows and their classification contracts), and
  `harness.json` (declares the running harness's name). `channels.json` and
  `tiers.json` ship with empty rows: the Director adds channel rows and tier
  rows, and the FIRST tier row is the review floor.
- `tasks/` — live task folders, one per open task (`status.md`,
  `task.md`, `task_journal/`).
- `archive/` — where old tasks and session notes go
  (`archive/tasks/`, `archive/sessions/`).
- `run/` — project scratch.
- `session-latest.md` — notes by both user and AI, timestamped
  `YYYY-MM-DD HH:MM` in each note heading.

## Entry point

A session begins at `engine/roles/roles.md` — the router that names each
role's reading list and forbids reading another role's file. The engine's
full command surface is `engine/README.md`; notify channels are driven by
`engine/notify.py` and `engine/set_channel.py` against `user/channels.json`.
