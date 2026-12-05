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

- One task per message. Do not start the next task until the current one is
  committed and logged in `PROGRESS.md`.
- `git commit` + `git push` after **each** task, not at the end of the session.
- `make check` must be green **before** the commit. A commit that fails the gate
  is reverted, not "fixed later".
- Append to `PROGRESS.md`: task id, files, command used to measure, numbers,
  commit hash.
- Do not touch `docs/design.md` decisions without stating why in the commit.

## Rules learned the hard way

- Dependencies go in `pyproject.toml` only. **Never create `requirements.txt`.**
- Do not invent names, classes or files that are not in the task. If a name is
  unclear, ask instead of guessing.
- Write tests from the case tables in `docs/zadania.md`, not from your own
  implementation. A test that passes against a stub returning `[]`/`{}` proves
  nothing — implement first, then assert.
- Never change a function's semantics to make a test pass. Change the code.
- If you skip part of a task, say which part and why **before** claiming the task
  is done.
