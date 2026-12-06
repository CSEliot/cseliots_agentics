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
- `install/` — per-harness installers: user-facing tooling that automates
  the any-harness short steps for known harnesses. Not frozen engine code,
  and never required reading: the harness guide remains the manual path.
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

## Installation

Any harness, three steps:

1. Place the framework: copy the distribution's contents to
   `<your-project>/cseliots_agentics/`. Live state (`tasks/`, `archive/`,
   `run/`, `session-latest.md`) is created on first use — a distribution
   never carries it.
2. Declare your harness: set the `AGENTICS_HARNESS` environment variable
   or write `user/harness.json` as `{"name": "<harness_name>"}`. The
   engine refuses every command until the declared harness's mechanics
   file exists.
3. Author `engine/harness/<harness_name>.md` describing how your harness
   dispatches, re-engages, and replaces instances — the make-harness
   guide walks an LLM through it.

For Hermes, the shipped declaration (`user/harness.json` names `hermes`)
and mechanics file (`engine/harness/hermes.md`) already satisfy steps 2
and 3: the framework works immediately after step 1, and the next section
automates the Hermes extras.

## Installing on Hermes

`install/hermes.py` automates the Hermes harness's short-path rows: the
per-task tier routing backend and the channels template. It prints every
action before performing any.

```
py -3 install/hermes.py             # dry run: the plan, nothing touched
py -3 install/hermes.py --execute   # perform the plan
```

Then restart the Hermes session: the delegation backend is read at session
start, so a running session keeps the old one.

Every step is idempotent, so re-running the dry run after a successful
install is a no-op plan — the backend value is read back before any set,
so nothing is re-proposed. `--help` lists the other flags
(`--framework-root`, `--hermes-root`, `--skip-channels`, `--force`,
`--self-test`).

The seam precondition comes first: `<hermes-root>/plugins/delegation/default/`
must exist. A Hermes without it predates the delegation-provider plugin
system, so per-task tier routing cannot work there; the installer refuses
instead of guessing, and the harness guide covers doing it by hand. The
tiers backend is copied from `install/plugins/delegation/tiers/` with its
default data path rewritten to this framework's `user/tiers.json` at
install time — the shipped payload carries no machine-absolute path.

Channels: the installer seeds a template only when `user/channels.json` is
still the shipped empty scaffold (`{"channels": []}`) — a Signal row live at
priority 1 and an ntfy row suspended at priority 2 whose `topic_source` is a
placeholder to point at your own ntfy conf, then flip live with
`engine/set_channel.py ntfy live --role director`. A `channels.json` holding any row
of yours is never touched, and `--skip-channels` omits the step entirely.
