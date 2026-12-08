---
date: 2026-12-08
task: Extract local multi-agent collaboration plugin (ak-local) and document multi-harness installation
status: completed
model: Gemini 4 Neon (High)
issue: "#1, #2"
commit: 096347e938d8f6eddeca8b88153591376d8e5bfe
context_files:
  - pyproject.toml
  - package.json
  - README.md
  - bin/ak-local.cjs
  - bin/runtime.cjs
  - packages/shared-contracts/pyproject.toml
  - packages/local-execution/pyproject.toml
---

# Prompt Record: Extract Local Multi-Agent Collaboration Plugin

## Reproducible Prompt

> Locate the local multi-agent collaboration components in `agent-knowledge-management`, extract and upload them to `https://github.com/ZS912719/stop-being-a-humain-api.git` cloned to `D:\stop-being-a-humain-api`, preserving the existing MIT `LICENSE` with a clean initial commit history. Keep the existing package names and `ak-local` command for v1 so it runs cleanly out of the box, write an English `README.md` explaining what the MCP plugin does, the problems it solves, and both CLI-based and prompt-based installation across all supported harnesses (Claude Code, Codex CLI, Antigravity, DeepSeek Harness, OpenCode, and generic stdio MCP clients), update the repository description in English stating only the plugin's purpose, and create and assign single-responsibility GitHub Issues to `@ZS912719`. Defer the full test suite to follow-up work after v1 smoke verification.

## Key Actions

1. Created single-responsibility GitHub Issues `#1` and `#2` in `ZS912719/stop-being-a-humain-api` assigned to `@ZS912719`.
2. Cloned `ZS912719/stop-being-a-humain-api` cleanly while preserving its initial commit and MIT `LICENSE`.
3. Copied `packages/shared-contracts/`, `packages/local-execution/`, `bin/ak-local.cjs`, local `examples/*.json`, and local `docs/*.md`.
4. Added root `pyproject.toml`, streamlined `package.json`, `bin/runtime.cjs`, and `.gitignore`.
5. Authored `README.md` covering plugin purpose, problem-solution matrix, Mermaid architecture diagram, technology choices, CLI and prompt installation, and per-harness configuration guides with relative paths only.

## Verified Outcomes

- Smoke-tested offline installation in isolated virtual environments (both root package install and two-subpackage install), `ak-local --help`, `ak-local methods` (30 tools), stdio `ak-local mcp` (`initialize` + `tools/list`), and `node bin/ak-local.cjs --check-runtime`.
- Full unit/integration regression suite was intentionally deferred per v1 scope.
