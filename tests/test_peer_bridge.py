"""Offline tests for Peer-Bridge policies, ledger state machine, process-tree cleanup, and AST boundaries."""

import ast
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

import pytest

from agent_knowledge_local import (
    CallLedger,
    Conflict,
    Denied,
    KnowledgeError,
    PeerBridge,
    PeerConfig,
    ProcessNotStarted,
    ValidationError,
    build_invocation,
    load_peers,
)
from agent_knowledge_local.peers import validate_peer_entry

from conftest import REPO_ROOT, init_git_repo, write_peers_file, write_stub_peer


def _pid_alive(pid):
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    stat_path = Path(f"/proc/{pid}/stat")
    if stat_path.is_file():
        parts = stat_path.read_text(encoding="utf-8", errors="replace").split()
        if len(parts) >= 3 and parts[2] == "Z":
            return False
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def test_examples_peers_and_invocation_templates(tmp_path):
    peers = load_peers(REPO_ROOT / "examples" / "peers.json")
    assert sorted(peers) == ["agy", "codex"]

    ro_codex, stdin_codex = build_invocation(
        peers["codex"], "read_only", "review app.py", 90, output_file=tmp_path / "out.txt"
    )
    assert ro_codex[:7] == ["codex", "exec", "--ephemeral", "--sandbox", "read-only", "-c", 'approval_policy="never"']
    assert "--ignore-user-config" not in ro_codex
    assert "mcp_servers.ak-local.enabled=false" in ro_codex
    assert stdin_codex == "review app.py"

    wr_codex, _ = build_invocation(peers["codex"], "write", "fix bug", 90, output_file=tmp_path / "out.txt")
    assert "--sandbox" in wr_codex and "workspace-write" in wr_codex

    ro_agy, stdin_agy = build_invocation(peers["agy"], "read_only", "inspect", 60)
    assert "--sandbox" in ro_agy
    assert "--output-format" in ro_agy and "json" in ro_agy
    assert "--print-timeout" in ro_agy and "60s" in ro_agy
    assert "--disable-slash-commands" not in ro_agy
    assert "--dangerously-skip-permissions" not in ro_agy
    assert stdin_agy is None


@pytest.mark.parametrize(
    "bad_entry",
    [
        {"kind": "claude", "command": ["claude"]},
        {"kind": "opencode", "command": ["opencode"]},
        {"kind": "deepseek", "command": ["dsh"]},
        {"kind": "agy", "command": ["agy.cmd"]},
        {"kind": "codex", "command": ["codex.bat"]},
        {"kind": "agy", "command": ["agy"], "args": ["--resume"]},
        {"kind": "agy", "command": ["agy"], "args": ["-c"]},
        {"kind": "agy", "command": ["agy"], "args": ["-r"]},
        {"kind": "agy", "command": ["agy"], "args": ["--dangerously-skip-permissions"]},
        {"kind": "agy", "command": ["agy"], "read_only_args": ["--mode", "accept-edits"]},
        {"kind": "agy", "command": ["agy"], "read_only_args": ["--mode=auto"]},
        {"kind": "agy", "command": ["agy"], "read_only_args": ["--settings", "{}" ]},
        {"kind": "agy", "command": ["agy"], "args": ["remote-control"]},
        {"kind": "codex", "command": ["codex"], "args": ["--dangerously-bypass-approvals-and-sandbox"]},
        {"kind": "codex", "command": ["codex"], "args": ["--approve-for-me"]},
        {"kind": "codex", "command": ["codex"], "args": ["--trust"]},
        {"kind": "codex", "command": ["codex"], "args": ["resume"]},
        {"kind": "codex", "command": ["codex"], "args": ["--api-key=sk-1234567890abcdef"]},
    ],
)
def test_peer_validation_rejects_unsafe_configs(bad_entry):
    with pytest.raises(ValidationError):
        validate_peer_entry("bad-peer", bad_entry)


def test_read_only_git_audit_and_denied_actions(tmp_path):
    repo = tmp_path / "repo"
    init_git_repo(repo)
    stub = write_stub_peer(tmp_path / "stub.py")
    peers = load_peers(write_peers_file(tmp_path / "peers.json", stub_script=stub))
    ledger = CallLedger(tmp_path / "ledger.sqlite")
    bridge = PeerBridge(ledger, peers)

    try:
        # 1. Clean agy read_only surfaces denied_actions cleanly.
        clean_res = bridge.ask_peer(
            peer_id="agy",
            mode="read_only",
            prompt=json.dumps({"action": "ok", "reply": "", "denied_actions": [{"action": "write_file"}]}),
            cwd=str(repo),
            wait_seconds=10,
        )
        assert clean_res["status"] == "completed"
        assert clean_res["denied_actions"] == [{"action": "write_file"}]

        # 2. read_only run that mutates a workspace file fails closed.
        dirty_res = bridge.ask_peer(
            peer_id="agy",
            mode="read_only",
            prompt=json.dumps({"action": "mutate_file", "target": str(repo / "app.py")}),
            cwd=str(repo),
            wait_seconds=10,
        )
        assert dirty_res["status"] == "failed"
        assert dirty_res["attempt_count"] == 1
        assert "read_only boundary violated" in dirty_res["error"]

        # 3. codex fallback JSONL output works when -o file is absent.
        jsonl_res = bridge.ask_peer(
            peer_id="codex",
            mode="read_only",
            prompt=json.dumps({"action": "codex_jsonl_only"}),
            cwd=str(tmp_path),
            wait_seconds=10,
        )
        assert jsonl_res["status"] == "completed"
        assert jsonl_res["output"] == "from-jsonl"
    finally:
        bridge.shutdown(cancel=True, timeout=5.0)


def test_write_gate_approve_reject_and_no_retry_invariants(tmp_path, monkeypatch):
    stub = write_stub_peer(tmp_path / "stub.py")
    peers = load_peers(
        write_peers_file(tmp_path / "peers.json", stub_script=stub, allow_agy_direct=False, allow_codex_direct=True)
    )
    ledger = CallLedger(tmp_path / "ledger.sqlite")
    bridge = PeerBridge(ledger, peers)

    try:
        # Peer with allow_direct_read_only=False also gates read_only calls.
        gated_ro = bridge.ask_peer(
            peer_id="agy",
            mode="read_only",
            prompt=json.dumps({"action": "ok"}),
            cwd=str(tmp_path),
        )
        assert gated_ro["status"] == "awaiting_approval"
        assert ledger.get_call(gated_ro["call_id"])["attempt_count"] == 0

        # Rejecting transitions to terminal rejected and blocks later approve.
        rejected = bridge.reject_call(gated_ro["call_id"], reason="Not needed")
        assert rejected["status"] == "rejected"
        assert rejected["error"] == "Not needed"
        with pytest.raises(Conflict):
            bridge.approve_call(gated_ro["call_id"])

        # Write call executes only upon explicit approve_call.
        queued = bridge.ask_peer(
            peer_id="codex",
            mode="write",
            prompt=json.dumps({"action": "ok"}),
            cwd=str(tmp_path),
        )
        assert queued["status"] == "awaiting_approval"

        # Recursion guard blocks approve_call too.
        monkeypatch.setenv("AK_CALL_DEPTH", "1")
        with pytest.raises(Denied, match="recursion_blocked"):
            bridge.approve_call(queued["call_id"])
        monkeypatch.delenv("AK_CALL_DEPTH")
        assert ledger.get_call(queued["call_id"])["status"] == "awaiting_approval"

        approved = bridge.approve_call(queued["call_id"])
        assert approved["status"] == "completed"
        assert approved["attempt_count"] == 1
        assert approved["output"] == "codex:workspace-write:depth=1"

        # Second approve is strictly forbidden (zero retries).
        with pytest.raises(Conflict):
            bridge.approve_call(queued["call_id"])
    finally:
        bridge.shutdown(cancel=True, timeout=5.0)


def test_timeout_kills_process_tree_and_uncertain_failures_never_retry(tmp_path):
    stub = write_stub_peer(tmp_path / "stub.py")
    peers = load_peers(write_peers_file(tmp_path / "peers.json", stub_script=stub))
    peers["missing"] = PeerConfig(
        peer_id="missing",
        kind="codex",
        role="dev",
        description="missing exe",
        command=(str(tmp_path / "nonexistent-binary"),),
    )
    ledger = CallLedger(tmp_path / "ledger.sqlite")
    bridge = PeerBridge(ledger, peers)

    try:
        # 1. Timeout terminates child + grandchild process tree cleanly.
        pid_file = tmp_path / "grandchild.pid"
        queued_timeout = bridge.ask_peer(
            peer_id="agy",
            mode="write",
            prompt=json.dumps({"action": "sleep_tree", "pid_file": str(pid_file)}),
            cwd=str(tmp_path),
            timeout_seconds=2,
        )
        timed_out = bridge.approve_call(queued_timeout["call_id"])
        assert timed_out["status"] == "timeout"
        assert timed_out["attempt_count"] == 1
        assert pid_file.is_file()
        grandchild_pid = int(pid_file.read_text(encoding="utf-8").strip())

        deadline = time.monotonic() + 3.0
        while _pid_alive(grandchild_pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not _pid_alive(grandchild_pid), f"Orphan grandchild PID {grandchild_pid} survived timeout"

        with pytest.raises(Conflict):
            bridge.approve_call(queued_timeout["call_id"])

        # 2. Non-zero exit persists failed with secret redaction.
        failed = bridge.ask_peer(
            peer_id="agy",
            mode="read_only",
            prompt=json.dumps({"action": "fail", "exit_code": 3, "stderr": "fatal Bearer secret_token_123"}),
            cwd=str(tmp_path),
            wait_seconds=10,
        )
        assert failed["status"] == "failed"
        assert failed["exit_code"] == 3
        assert failed["attempt_count"] == 1
        assert "secret_token_123" not in failed["error"]
        assert "[REDACTED]" in failed["error"]

        # 3. Missing executable persists failed with exit_code None.
        missing = bridge.ask_peer(
            peer_id="missing",
            mode="read_only",
            prompt="hello",
            cwd=str(tmp_path),
            wait_seconds=10,
        )
        assert missing["status"] == "failed"
        assert missing["exit_code"] is None
        assert missing["attempt_count"] == 1

        # 4. Uncertain completion cases (exit 0 with invalid/incomplete output or runner crash).
        for peer_id, action in [("agy", "invalid_json"), ("agy", "agy_non_success"), ("codex", "codex_empty")]:
            unc = bridge.ask_peer(
                peer_id=peer_id,
                mode="read_only",
                prompt=json.dumps({"action": action}),
                cwd=str(tmp_path),
                wait_seconds=10,
            )
            assert unc["status"] == "uncertain", unc
            assert unc["attempt_count"] == 1

        def exploding_runner(*args, **kwargs):
            raise RuntimeError("unexpected post-launch crash")

        crash_bridge = PeerBridge(ledger, peers, runner=exploding_runner)
        crashed = crash_bridge.ask_peer(peer_id="agy", mode="read_only", prompt="boom", cwd=str(tmp_path), wait_seconds=10)
        assert crashed["status"] == "uncertain"
        assert crashed["attempt_count"] == 1
        assert "RuntimeError: unexpected post-launch crash" in crashed["error"]

        def pns_runner(*args, **kwargs):
            raise ProcessNotStarted("spawn blocked")

        pns_bridge = PeerBridge(ledger, peers, runner=pns_runner)
        pns_res = pns_bridge.ask_peer(peer_id="agy", mode="read_only", prompt="blocked", cwd=str(tmp_path), wait_seconds=10)
        assert pns_res["status"] == "failed"
        assert pns_res["attempt_count"] == 1
    finally:
        bridge.shutdown(cancel=True, timeout=5.0)


def test_timeout_kills_descendant_after_peer_exits(tmp_path):
    stub = write_stub_peer(tmp_path / "stub.py")
    peers = load_peers(write_peers_file(tmp_path / "peers.json", stub_script=stub))
    bridge = PeerBridge(CallLedger(tmp_path / "ledger.sqlite"), peers)
    pid_file = tmp_path / "descendant.pid"

    record = bridge.ask_peer(
        peer_id="agy",
        mode="read_only",
        prompt=json.dumps({"action": "child_outlives_parent", "pid_file": str(pid_file)}),
        cwd=str(tmp_path),
        timeout_seconds=2,
    )

    assert record["status"] == "timeout", record
    pid = int(pid_file.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 3
    while _pid_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _pid_alive(pid)


def test_read_only_audits_untracked_files_from_subdirectory(tmp_path):
    repo = tmp_path / "repo"
    init_git_repo(repo, {"src/app.py": "pass\n"})
    target = repo / "untracked" / "caf\u00e9 notes.txt"
    target.parent.mkdir()
    target.write_text("before\n", encoding="utf-8")
    stub = write_stub_peer(tmp_path / "stub.py")
    peers = load_peers(write_peers_file(tmp_path / "peers.json", stub_script=stub))
    bridge = PeerBridge(CallLedger(tmp_path / "ledger.sqlite"), peers)

    record = bridge.ask_peer(
        peer_id="agy",
        mode="read_only",
        prompt=json.dumps({"action": "mutate_file", "target": str(target)}),
        cwd=str(repo / "src"),
    )

    assert record["status"] == "failed", record
    assert "read_only boundary violated" in record["error"]


def test_ledger_schema_and_static_package_boundaries(tmp_path):
    db_path = tmp_path / "schema.sqlite"
    CallLedger(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        version_row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        mode_row = conn.execute("PRAGMA journal_mode;").fetchone()
        assert version_row == ("1",)
        assert mode_row[0].lower() == "wal"
    finally:
        conn.close()

    with pytest.raises(ValidationError):
        CallLedger("postgresql://localhost/forbidden")

    pkg_dir = REPO_ROOT / "agent_knowledge_local"
    forbidden_modules = {
        "agent_knowledge_contracts",
        "adapters",
        "automation",
        "backup",
        "client",
        "coordinator",
        "executor",
        "feedback",
        "host",
        "knowledge",
        "legacy",
        "locking",
        "mailbox",
        "opencode",
        "receipts",
        "reconcile",
        "remote",
        "scheduler",
        "service",
        "settings",
        "store",
        "team",
    }
    for path in sorted(pkg_dir.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_name = alias.name.split(".", 1)[0]
                    assert root_name not in forbidden_modules, f"{path.name} imports forbidden module {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                root_name = node.module.split(".", 1)[0]
                assert root_name not in forbidden_modules, f"{path.name} imports forbidden module {node.module}"
