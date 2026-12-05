# Contributing

Thanks for taking the time to contribute.

## Development setup

```bash
git clone https://github.com/Matrinus/vramq.git
cd vramq
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
make check
```

## Ground rules

- **Minimalism.** Standard library first. A new dependency needs a reason in the PR
  description (what it replaces, how many lines it saves).
- **One problem per PR.** Bug fix = root cause, not a symptom patch.
- **Tests.** Behaviour changes need a test. New rule/check needs a positive and a
  negative case.
- **No telemetry, no network calls** except the ones the tool documents.
- **Never commit secrets, personal paths or user data.**

## Commits

Conventional Commits: `feat(probe): ...`, `fix(state): ...`, `docs: ...`.
Keep the subject under 72 characters.

## Review

Issues are answered within 48 hours. `good first issue` marks work that is
self-contained and does not require deep context.
