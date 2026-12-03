# Development guide

Issues and pull requests are welcome, especially reports from softener models other than the GBX1.

| Topic | Rule |
|---|---|
| Commits | Conventional Commits: `type(scope): description`, imperative, lowercase, no trailing period. Types: feat, fix, refactor, perf, style, test, docs, build, ops, chore. |
| Attribution | No co-author trailers and no generator footers in commits or files. |
| Line endings | LF. |
| Checks before a push | `ruff check .`, `ruff format --check .`, `python tools/validate_local.py`, the pytest suites and `python -m mypy` as listed under [Checks](#checks). Coverage stays at or above 95 % in total and per module. |
| Agent files | Agent instruction files are gitignored; this file holds the contribution rules. |
| Documentation | Describe design, build and use. Keep API facts in `docs/culligan_azure_api.md` and measured against the device. |
| Secrets | No credentials, serial numbers or account details in code, tests, logs or screenshots. |

## Checks

```
python -m pytest tests/test_health.py tests/test_resin.py tests/test_capabilities.py tests/test_api.py -q
python -m pytest tests/ha -q      # needs pytest-homeassistant-custom-component
python -m mypy                    # settings and paths come from pyproject
python tools/validate_local.py
```

The first suite needs no Home Assistant: it covers the derived maths, the capability detector and the cloud client, the last against a local HTTP server rather than a request mock. The second needs `pytest-homeassistant-custom-component`, which pins the Home Assistant release and its Python version.

The GitHub `Tests` workflow runs both suites on every push under one coverage run and fails under 95%, in total and for every module on its own (`tools/check_module_coverage.py`, so one thinly covered platform cannot hide behind the rest), then `mypy --strict`, the offline validator and `ruff`. The quality-scale status of every rule is in [`quality_scale.yaml`](../custom_components/culligan_azure/quality_scale.yaml); the validator refuses a rule filed `done` whose mechanism is not in the tree.
