# Contributing

Issues and pull requests are welcome, especially reports from softener models other than the GBX1.

| Topic | Rule |
|---|---|
| Commits | Conventional Commits: `type(scope): description`, imperative, lowercase, no trailing period. Types: feat, fix, refactor, perf, style, test, docs, build, ops, chore. |
| Attribution | No co-author trailers and no generator footers in commits or files. |
| Line endings | LF. |
| Checks before a push | `ruff check .`, `ruff format --check .`, `python tools/validate_local.py`, the pytest suites and `python -m mypy` as listed under Development in the README. Coverage stays at or above 95 % in total and per module. |
| Agent files | `CLAUDE.md`, `AGENTS.md`, `CONTRIBUTING.md` and `.cursorrules` are gitignored; this file is the contribution guide. |
| Documentation | Describe design, build and use. Keep API facts in `docs/culligan_azure_api.md` and measured against the device. |
| Secrets | No credentials, serial numbers or account details in code, tests, logs or screenshots. |
