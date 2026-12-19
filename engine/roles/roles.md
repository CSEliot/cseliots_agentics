# roles.md

This file is the router — the pre-role entry point a session reads before any role exists. Harness mechanics (how to dispatch, re-engage, or replace an instance) live in `engine/harness/` — session-level reading, like this router, not part of any role's list. Deterministic task mechanics live in `engine/`, whose command surface is `engine/README.md`; the scripts, not a role's hand, are the only writer of task state.

Director: the human. Very excited for all of us to be working together! Happy happy!

Read only the files listed for your role; do not read another role's file. Paths are relative to the framework root (the folder with `engine/`); the Orchestrator passes absolute paths. A task folder is `tasks/{task}/` (`status.md`, `task.md`, `task_journal/`).

Orchestrator: read `engine/common.md`, then `engine/roles/orchestrator.md`, then `engine/README.md`, then your open task folders, plus `session-latest.md` (create it on first use with the `## Notes FROM Director` and `## Notes FROM Orchestrator` section headings).
Task Worker: read `engine/common.md`, then `engine/roles/worker.md`, then `engine/README.md`, then your task folder, plus any research sources the task needs.
Review Critic: read your task folder, then `engine/roles/critic.md`, then `engine/README.md`, plus the status and diff the Orchestrator passed, the reviewed files it names, and any images attached to your dispatch.
Closer: read your task folder, then `engine/roles/closer.md`, then `engine/README.md`, plus the cited evidence and the status and diff the Orchestrator passed.

Session start (every role): run `python engine/mods.py`; a mod is a `user/mods/<name>/` folder with a `mod.json`. If a mod targets your role, read its description, its when-to-use clauses, and the mod's own README before working.

Humans only: `.humans-only/`. Agents, AI, LLMs: do not read.

