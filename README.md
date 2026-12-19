# CSEliot's Agentics

Cross-Harness Professional Software Development

This is a task system for AI-assisted software development. Python
scripts own the task state: status flags, review verdicts, commit
staging, note archiving. Markdown files carry the judgment, what each
role should read, ask, and decide. Nothing that a script can write
gets hand-edited, so the task board cannot drift out of sync with what
actually happened.

Four roles run on the scripts. The Orchestrator plans the work and
dispatches it. Workers do the tasks. A Review Critic decides whether
the work is done or needs changes. A Closer decides a task cannot be
done. You are the Director: you assign work, answer the questions the
roles relay to you, and sign off on closures.

## What is where

- `engine/` holds the Python CLIs and the role instructions, plus
  `engine/harness/` with one mechanics file per harness. Treat it as
  frozen. Do not edit it in production.
- `user/` holds your data: `harness.json` names your harness,
  `tiers.json` holds your model tiers, `directors.json` holds the
  director names and the default name used when none is given
  (`PRIMARY` when unset), `channels.json` holds your notify channels,
  `mods/` holds drop-in tools surfaced by `engine/mods.py`.
- `.task_template/` is the template every new task copies. Do not edit
  it; `create_task.py` copies it for you.
- `tasks/` holds live task folders, one per open task.
- `archive/` holds old tasks and old session notes.
- `run/` is scratch space.
- `session-latest.md` is the running notes file, yours and the AI's,
  one timestamped note per entry.
- `.humans-only/` holds recommended actions for you, the Director. The
  AI never reads, writes, lists, or stages it.
- `install/` holds setup tooling for known harnesses. It is not engine
  code and you can skip reading it.

## Getting started

Copy the distribution into `<your-project>/cseliots_agentics/`. Live
state (`tasks/`, `archive/`, `run/`, `session-latest.md`) is created on
first use and never ships.

Every step below says its scope:

- **Project-scoped** writes stay inside `<your-project>/cseliots_agentics/`.
- **Profile-scoped** writes go to one Hermes profile's `config.yaml`
  and affect only sessions started in that profile.
- **Machine-wide** writes go into the shared Hermes checkout and are
  seen by every profile on this Hermes install.

## Pre-built harnesses

Only one harness ships pre-built: Hermes. Its declaration
(`user/harness.json`) and mechanics file (`engine/harness/hermes.md`)
are in the distribution, so the framework works on Hermes right after
the copy.

Every other harness needs its own `engine/harness/<your-harness>.md`
first. The engine refuses every command until that file exists. It
tells an AI session how your harness spawns, resumes, and replaces
subagents; the make-harness guide walks an AI through writing one.

## Into your harness

Project-scoped: `py -3 install/setup.py`. The wizard asks which
harness you run, which model runs your orchestrator session, and
which models run your large and small tasks; it also asks for your
director names (the default director name and optional additional
names). It writes `user/harness.json`, `user/tiers.json` and
`user/directors.json` inside the project with your answers. If the
declared harness has no mechanics file, the wizard warns; the engine
refuses until you add one (see Pre-built harnesses). On Hermes the
wizard also sets one profile setting; that is described in Hermes
below.

## Hermes

Profile-scoped: the wizard's orchestrator answer becomes
`delegation.model` in whichever Hermes profile the `hermes` CLI
resolves for that command. It runs `hermes config set delegation.model
<your answer>` with no profile selector (the wizard takes no
`--profile` option; by default that is the CLI's active/default
profile) after showing you the command. To set another profile, run
`hermes --profile NAME config set delegation.model <model>` yourself.
That setting applies to sessions started in that profile.

`py -3 install/hermes.py --profile NAME` installs two things and
prints every action before doing it. The profile selects which Hermes
profile's config the switch is written to (say `default` for the
default profile):

1. Machine-wide: the tier-routing plugin
   (`plugins/delegation/tiers/` in the shared Hermes checkout),
   wired to this framework's `user/tiers.json`. Every profile on
   this Hermes install sees it. This is what makes per-task model
   routing work.
2. Profile-scoped: the config line `delegation.backend = tiers`
   that activates the plugin, written to the named profile's config.
   The installer reads the value back after writing it.

Project-scoped: it also seeds a channels template if
`user/channels.json` is still empty: a live Signal row and a
suspended ntfy row whose topic path is a placeholder you point at
your own ntfy conf. It never touches a channels.json that already has
rows, and `--skip-channels` omits the step.

```
py -3 install/hermes.py --profile NAME             # runs the install
py -3 install/hermes.py --profile NAME --dry-run   # prints the plan, writes nothing
```

After it finishes, restart your Hermes session. The delegation backend
is read at session start, so a running session keeps the old one.
Re-running the dry run after a successful install prints an empty
plan; every step is idempotent. The installer refuses early if your
Hermes checkout predates the delegation-plugin seam
(`plugins/delegation/default/`) instead of guessing.

## Where a session starts

An AI session begins at `engine/roles/roles.md`, the role router. The
full command surface is `engine/README.md`. The Director's sign-off
(archiving a task) records the date/time and the director's name in
the task's Director Sign-off section: the name given with
`--director NAME`, else the configured default director name (`PRIMARY`
until you change it, or when `user/directors.json` does not exist).
Manage director names after install with `python engine/directors.py`
(`add`, `remove`, `rename`, `default`, `list`); engine actions record
the director name (the archive stamp, `set_channel`'s `changed_by`).

One naming note: this checkout lives at `cseliots-agentics/`;
fresh installs use `cseliots_agentics/`.