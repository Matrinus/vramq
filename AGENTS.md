# AGENTS.md

This repository is developed with AI coding agents under human review.
The rules below are binding for agents and humans alike.

## Before you write code

1. Read `docs/design.md` and the task in `docs/zadania.md`.
2. Read the code you are about to change, plus every caller of it.
3. Stop at the first rung that works: does it need to exist -> already in the
   codebase -> standard library -> platform feature -> existing dependency ->
   one line -> minimal code.

## Hard rules

- No speculative abstractions, no compatibility layers for code nobody uses.
- **Never delete or rewrite data/state** (state files, queues, user configs).
  Code can be deleted once you have checked nothing calls it.
- No new dependency without a written reason in the commit message.
- Pure logic (parsers, decisions, formatting) must not do I/O and must be
  testable without a GPU, network, or model.
- Every non-trivial branch gets one runnable test.
- `make check` must pass before every commit.
- Never commit secrets, absolute paths of the author's machine, or user data.
- No telemetry.

## Work protocol

- `git commit` + `git push` after **each** task, not at the end of the session.
- Append to `PROGRESS.md`: task id, files, command used to measure, numbers,
  commit hash.
- Do not touch `docs/design.md` decisions without stating why in the commit.
