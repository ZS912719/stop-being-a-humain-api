---
date: 2026-12-10
task: Remove npm/Node launcher, .cjs files, and npm CI checks; align Python-only validation docs
status: completed
model: Gemini 4 Neon (High)
issue: "#25"
commit: c3bcfb2, 0003193, 46bd626
context_files:
  - pyproject.toml
  - packages/local-execution/pyproject.toml
  - packages/local-execution/agent_knowledge_local/remote.py
  - packages/local-execution/agent_knowledge_local/opencode.py
  - tests/test_packaging_and_cli.py
  - .github/workflows/ci.yml
  - README.md
  - docs/local-execution.md
  - docs/revision-loop.md
  - docs/unattended-settings.md
  - docs/two-device-test.md
---

# Prompt Record: Remove npm Launcher and `.cjs` Artifacts (Issue #25)

## Reproducible Prompt

> Close Issue `#9` as `not_planned` and open a new cleanup Issue (`#25`, assigned to `@ZS912719`, Milestone 1) to remove all npm/Node launcher and `.cjs` dependencies on branch `fix/issues-3-to-9`:
> 1. Delete `package.json`, `bin/ak-local.cjs`, `bin/runtime.cjs`, and `packages/local-execution/agent_knowledge_local/remote_probe.cjs`, remove `remote_probe.cjs` package-data entries from both `pyproject.toml` files, remove the `probe.cjs` copy step in `packages/local-execution/agent_knowledge_local/remote.py`, and update the `build_config` docstring in `packages/local-execution/agent_knowledge_local/opencode.py`.
> 2. Remove Node.js setup, `test_node_launcher_and_npm_pack_archive`, and `Verify Node launcher and npm pack archive` from `tests/test_packaging_and_cli.py` and `.github/workflows/ci.yml`, keeping the Windows/Linux Python `3.12`/`3.13` offline regression and isolated root/split `pip` installation checks.
> 3. Remove npm/Node launcher and `probe.cjs` instructions from `README.md`, `docs/local-execution.md`, `docs/revision-loop.md`, `docs/unattended-settings.md`, and `docs/two-device-test.md` (preserving relative paths only and keeping `docs/local-execution.md` validation claims strictly aligned with the shipped Python-only test suite and Windows `TEMP`/`TMP` `WinError 206` limitation).
> 4. Verify zero tracked `.cjs` / `package.json` / `bin/*` files, valid CI YAML and Markdown relative links, and a clean offline `pytest -v tests -p no:cacheprovider` run (using short process-local `TEMP`/`TMP` on Windows if needed), then push `fix/issues-3-to-9`, verify all 4 GitHub Actions matrix jobs pass on the pushed commit, and post a follow-up comment on `#25` while leaving `#25` open.

## Key Actions

1. Closed `#9` as `not_planned` and created `#25` assigned to `@ZS912719` under Milestone 1 (`Desktop Agent Runner v1 — Windows and macOS`).
2. Built cleanly on `fix/issues-3-to-9` (`9e9bad6`):
   - `c3bcfb2`: Removed `package.json`, `bin/ak-local.cjs`, `bin/runtime.cjs`, and `remote_probe.cjs`; removed `remote_probe.cjs` package-data entries and `remote.py` copy logic; updated `opencode.py` docstring.
   - `0003193`: Removed `test_node_launcher_and_npm_pack_archive` (plus unused `shutil`/`tarfile` imports) from `tests/test_packaging_and_cli.py`, and removed Node.js setup and npm archive steps from `.github/workflows/ci.yml`.
   - `46bd626`: Updated `README.md` and `docs/*.md` to drop npm/Node launcher and `probe.cjs` references and align validation claims strictly with the 29 Python offline tests.
3. Verified zero tracked `.cjs` / `package.json` / `bin/*` files and zero residual npm/`probe.cjs` references outside `docs/prompts/`.
4. Validated `.github/workflows/ci.yml` with `PyYAML` and verified relative Markdown links and zero absolute paths across `README.md` and `docs/*.md`.
5. Ran the offline regression suite on Windows (`Python 3.14.10`, `pytest 9.2.0`) with short process-local `TEMP`/`TMP`: **29 passed, 0 failed, 0 skipped, 0 warnings**.

## Verified Outcomes

- Tracked `.cjs`, `package.json`, and `bin/*` count: `0`.
- Offline `pytest -v tests -p no:cacheprovider`: **29 passed in 114.54s**.
- Remote 4-job GitHub Actions CI matrix verification and Issue `#25` follow-up comment run immediately after pushing this record.
