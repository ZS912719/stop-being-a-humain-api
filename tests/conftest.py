"""Shared offline helpers and isolation fixtures for v0.1 Peer-Bridge tests."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

import agent_knowledge_local

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True, scope="session")
def verify_in_repo_package():
    """Ensure pytest imports agent_knowledge_local from this checkout, not site-packages."""
    expected_root = (REPO_ROOT / "agent_knowledge_local").resolve()
    module_path = Path(agent_knowledge_local.__file__).resolve()
    assert expected_root in module_path.parents, (
        f"Expected agent_knowledge_local under {expected_root}, got {module_path}"
    )


def clean_offline_env(extra=None):
    """Return a clean environment dict with GitHub/AK overrides stripped."""
    env = dict(os.environ)
    for key in ("GH_TOKEN", "GITHUB_TOKEN", "AK_DATABASE_URL", "AK_PEERS_CONFIG", "AK_CALL_DEPTH"):
        env.pop(key, None)
    if extra:
        env.update(extra)
    return env


def git_run(repo_path, *args, check=True):
    """Run a local git command inside a temporary fixture repository."""
    return subprocess.run(
        ["git", "-C", str(repo_path), *args],
        capture_output=True,
        encoding="utf-8",
        check=check,
        timeout=15,
    )


def init_git_repo(repo_path, files=None):
    """Initialize a temporary Git repository with an initial commit and return its HEAD SHA."""
    repo_path = Path(repo_path)
    repo_path.mkdir(parents=True, exist_ok=True)
    git_run(repo_path, "init")
    git_run(repo_path, "config", "user.email", "test@example.invalid")
    git_run(repo_path, "config", "user.name", "Local Test")
    initial_files = files or {"README.md": "fixture\n", "app.py": "def add(a, b):\n    return a + b\n"}
    for rel_path, content in initial_files.items():
        target = repo_path / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
    git_run(repo_path, "add", ".")
    git_run(repo_path, "commit", "-m", "chore: initial fixture")
    return git_run(repo_path, "rev-parse", "HEAD").stdout.strip()


def write_stub_peer(path):
    """Write a cross-platform Python stub script simulating agy and codex CLI behavior."""
    script = Path(path)
    script.write_text(
        '''import json, os, pathlib, subprocess, sys, time

argv = sys.argv[1:]
mode = "unknown"
prompt = ""
out_file = None

if argv and argv[0] == "exec":
    kind = "codex"
    if "--sandbox" in argv:
        mode = argv[argv.index("--sandbox") + 1]
    if "-o" in argv:
        out_file = argv[argv.index("-o") + 1]
    prompt = sys.stdin.read()
else:
    kind = "agy"
    if "-p" in argv:
        prompt = argv[argv.index("-p") + 1]
    mode = "write" if "accept-edits" in argv else "read_only"

cfg = json.loads(prompt) if prompt.lstrip().startswith("{") else {"action": "ok"}
action = cfg.get("action", "ok")

if action in {"sleep_tree", "child_outlives_parent"}:
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    pid_file = pathlib.Path(cfg["pid_file"])
    pid_file.write_text(str(child.pid), encoding="utf-8")
    if action == "sleep_tree":
        time.sleep(30)
    sys.exit(0)

if action == "sleep_fast":
    time.sleep(cfg.get("seconds", 0.4))

if action == "mutate_file":
    pathlib.Path(cfg["target"]).write_text("mutated\\n", encoding="utf-8")

if action == "fail":
    sys.stderr.write(cfg.get("stderr", "stub failure sk-secret12345678901234\\n"))
    sys.exit(cfg.get("exit_code", 2))

if action == "invalid_json":
    sys.stdout.write("not-json-output\\n")
    sys.exit(0)

if action == "agy_non_success":
    sys.stdout.write(json.dumps({"status": "PARTIAL", "response": "partial", "denied_actions": []}))
    sys.exit(0)

if action == "codex_empty":
    sys.stdout.write(json.dumps({"type": "thread.started"}) + "\\n")
    sys.exit(0)

if action == "codex_jsonl_only":
    sys.stdout.write(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "from-jsonl"}}) + "\\n")
    sys.stdout.write(json.dumps({"type": "turn.completed"}) + "\\n")
    sys.exit(0)

depth = os.environ.get("AK_CALL_DEPTH", "")
if kind == "codex":
    msg = cfg.get("reply", f"codex:{mode}:depth={depth}")
    if out_file:
        pathlib.Path(out_file).write_text(msg, encoding="utf-8")
    sys.stdout.write(json.dumps({"type": "turn.completed"}) + "\\n")
else:
    payload = {
        "status": "SUCCESS",
        "response": cfg.get("reply", f"agy:{mode}:depth={depth}"),
        "denied_actions": cfg.get("denied_actions", []),
    }
    sys.stdout.write(json.dumps(payload) + "\\n")
''',
        encoding="utf-8",
        newline="\n",
    )
    return script


def write_peers_file(path, *, stub_script=None, allow_agy_direct=True, allow_codex_direct=True):
    """Write a valid peers.json targeting the local stub or explicit commands."""
    cmd = [sys.executable, str(stub_script)] if stub_script else [sys.executable, "-c", "pass"]
    payload = {
        "peers": {
            "agy": {
                "kind": "agy",
                "role": "architect",
                "description": "Local stub agy peer",
                "command": cmd,
                "read_only_args": ["--mode", "plan"],
                "write_args": ["--mode", "accept-edits"],
                "allow_direct_read_only": allow_agy_direct,
                "default_timeout_seconds": 15,
            },
            "codex": {
                "kind": "codex",
                "role": "developer",
                "description": "Local stub codex peer",
                "command": cmd,
                "disable_mcp_servers": ["ak-local"],
                "allow_direct_read_only": allow_codex_direct,
                "default_timeout_seconds": 15,
            },
        }
    }
    target = Path(path)
    target.write_text(json.dumps(payload, indent=2), encoding="utf-8", newline="\n")
    return target
