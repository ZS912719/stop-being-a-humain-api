---
date: 2026-12-10
task: Remediate Issue #9 Windows CI tarball extraction and align validation scope docs
status: completed
model: Gemini 4 Neon (High)
issue: "#9"
commit: f2533c4, b20dddd
context_files:
  - .github/workflows/ci.yml
  - docs/local-execution.md
  - README.md
---

# Prompt Record: Remediate Issue #9 CI Archive Extraction and Validation Docs

## Reproducible Prompt

> Fix the two acceptance blockers reported in Issue `#9` (`F-9-1` and `F-9-2`) on branch `fix/issues-3-to-9` in `ZS912719/stop-being-a-humain-api` without modifying `packages/`, `bin/`, `tests/`, `main`, or `feat/github-issue-acceptance-pipeline`:
> 1. `F-9-1`: In `.github/workflows/ci.yml`, replace `tar -xzf "${TARBALL}" -C "${EXTRACT_DIR}"` inside `Verify Node launcher and npm pack archive` with portable Python `tarfile` (`filter="data"`) extraction that verifies exactly 1 `.tgz` archive exists and fails closed if the archive is missing, duplicated, fails extraction, or omits `package/bin/ak-local.cjs`, then asserts the `initialize` (`protocolVersion == "2025-06-18"`) and 30-tool `tools/list` MCP handshake with empty stderr.
> 2. `F-9-2`: Narrow `docs/local-execution.md` Section 5 (`Validation summary`) strictly to the contracts verified by the shipped 30-test suite, explicitly list unverified areas (Tk GUI execution/usability, end-to-end CLI `reconcile` subcommands, `KeyboardInterrupt` unwinding recovery, post-modification stop cancellation, concurrent unrelated-task startup, real providers/billing, OS-level same-user sandboxing, PostgreSQL, and two-device live execution), remove stale upstream `(#12/#14)` references, and document the Windows deep `TEMP`/`TMP` `WinError 206` limitation in both `docs/local-execution.md` and `README.md` using relative paths only.
> 3. Run offline YAML, relative-link, no-absolute-path, and `pytest -v tests -p no:cacheprovider` verification, commit atomically, push `fix/issues-3-to-9`, verify all 4 GitHub Actions matrix jobs pass on the pushed HEAD SHA, and post an English follow-up comment on Issue `#9` while keeping it open.

## Key Actions

1. Verified `fix/issues-3-to-9` matched `origin/fix/issues-3-to-9` (`3590904`) with no remote divergence.
2. Updated `.github/workflows/ci.yml` to extract the `npm pack` `.tgz` archive via Python `tarfile.open(..., "r:gz")` with `filter="data"` and fail-closed cardinality/entrypoint checks, committed as `f2533c4`.
3. Aligned `docs/local-execution.md` Section 5 and added the Windows `TEMP`/`TMP` `WinError 206` note in `README.md` (`Testing & CI`), committed as `b20dddd`.
4. Verified YAML parsing, relative Markdown links, zero absolute paths, and `git diff 3590904 -- packages/ bin/ tests/` emptiness, then ran the full offline test suite (`30 passed` in one uninterrupted run with a short process-local `TEMP`/`TMP`).

## Verified Outcomes

- Offline regression suite (`python -B -m pytest -v tests -p no:cacheprovider` with short process-local `TEMP`/`TMP`) passed on Windows (`Python 3.14.10`, `pytest 9.2.0`): **30 passed, 0 failed, 0 skipped, 0 warnings**.
- `.github/workflows/ci.yml` parsed cleanly with `PyYAML`; `docs/local-execution.md` and `README.md` passed relative-link and no-absolute-path checks.
- Remote 4-job GitHub Actions CI matrix verification and Issue `#9` follow-up comment executed immediately after pushing this record.
