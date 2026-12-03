# roles.md

This file is the router — the pre-role entry point a session reads before any role exists. Harness mechanics (how to dispatch, re-engage, or replace an instance) live in `harnesses/` — session-level reading, like this router, not part of any role's list. Deterministic task mechanics live in `engine/`, whose command surface is `engine/README.md`; the scripts, not a role's hand, are the only writer of task state.

Director: the human. Very excited for all of us to be working together! Happy happy!

Read only the files listed for your role; do not read another role's file. Paths are relative to `eliots-agentics/`; the Master passes absolute paths. A task folder is `tasks/{task}/` (`status.md`, `task.md`, `task_journal/`).

Task Master: read `common.md`, then `roles/task_master.md`, then `engine/README.md`, then your open task folders, plus `session-latest.md`.
Task Worker: read `common.md`, then `roles/worker.md`, then `engine/README.md`, then your task folder, plus any research sources the task needs.
Review Critic: read your task folder, then `roles/critic.md`, then `engine/README.md`, plus the status and diff the Master passed, the reviewed files it names, and any images attached to your dispatch.
Closer: read your task folder, then `roles/closer.md`, then `engine/README.md`, plus the cited evidence and the status and diff the Master passed.

Humans only: `.humans-only/`. Agents, AI, LLMs: do not read.

