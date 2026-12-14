# CSEliot's Agentics

Cross-Harness Professional Software Development

This is a task system for AI-assisted software development. Python
scripts own the task state: status flags, review verdicts, commit
staging, note archiving. Markdown files carry the judgment, what each
role should read, ask, and decide. Nothing that a script can write
gets hand-edited, so the task board cannot drift out of sync with what
actually happened.

Four roles run on the scripts. A Task Master plans the work and
dispatches it. Workers do the tasks. A Review Critic decides whether
the work is done or needs changes. A Closer decides a task cannot be
done. You are the Director: you assign work, answer the questions the
roles relay to you, and sign off on closures.

## What is where

- `engine/` holds the Python CLIs and the role instructions, plus
  `engine/harness/` with one mechanics file per harness. Treat it as
  frozen. Do not edit it in production.
- `user/` holds your data: `harness.json` names your harness,
  `tiers.json` holds your model tiers, `channels.json` holds your
  notify channels, `mods/` holds drop-in tools surfaced by
  `engine/mods.py`.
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

1. Copy the distribution into `<your-project>/cseliots_agentics/`.
   Live state (`tasks/`, `archive/`, `run/`, `session-latest.md`) is
   created on first use and never ships.
2. Run `py -3 install/setup.py`. The wizard asks which harness you
   run, which model runs your orchestrator session, and which models
   run your large and small tasks. It writes `user/harness.json` and
   `user/tiers.json` with your answers. On Hermes it also runs
   `hermes config set delegation.model <your answer>` for the
   orchestrator model, after showing you the command.
3. If `engine/harness/<your-harness>.md` does not exist, the engine
   refuses every command until it does. That file tells an AI session
   how your harness spawns, resumes, and replaces subagents. The
   make-harness guide walks an AI through writing one.

On Hermes, step 3 is already done: the distribution ships a Hermes
declaration and `hermes.md`, so the framework works right after the
copy.

## Installing on Hermes

`py -3 install/hermes.py --profile NAME` installs two things into your Hermes and
prints every action before doing it. The profile selects which Hermes profile's
config the switch is written to (say `default` for the default profile):

1. The tier-routing plugin (`plugins/delegation/tiers/`), wired to this
   framework's `user/tiers.json`. This is what makes per-task model
   routing work.
2. The config line `delegation.backend = tiers` that activates the
   plugin. The installer reads the value back after writing it.

It also seeds a channels template if `user/channels.json` is still
empty: a live Signal row and a suspended ntfy row whose topic path is a
placeholder you point at your own ntfy conf. It never touches a
channels.json that already has rows, and `--skip-channels` omits the
step.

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
full command surface is `engine/README.md`.

One naming note: this checkout lives at `cseliots-agentics/`;
fresh installs use `cseliots_agentics/`.