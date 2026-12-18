"""Offline tests for source CLI and isolated single-package pip installation."""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

from agent_knowledge_local import CallLedger
from conftest import REPO_ROOT, clean_offline_env, write_peers_file, write_stub_peer


def test_mcp_eof_finalizes_running_call(tmp_path):
    stub = write_stub_peer(tmp_path / "stub.py")
    peers_file = write_peers_file(tmp_path / "peers.json", stub_script=stub)
    db_file = tmp_path / "cli.sqlite"
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "ask_peer",
                "arguments": {
                    "peer_id": "agy",
                    "mode": "read_only",
                    "prompt": json.dumps({"action": "sleep_fast", "seconds": 30}),
                    "wait_seconds": 0,
                },
            },
        },
    ]
    result = subprocess.run(
        [sys.executable, "-m", "agent_knowledge_local", "--state", str(db_file), "--peers", str(peers_file), "mcp"],
        cwd=tmp_path,
        input="".join(json.dumps(request) + "\n" for request in requests),
        capture_output=True,
        encoding="utf-8",
        env=clean_offline_env({"PYTHONPATH": str(REPO_ROOT)}),
        timeout=15,
        check=True,
    )
    response = json.loads(result.stdout.splitlines()[1])
    queued = json.loads(response["result"]["content"][0]["text"])
    assert queued["status"] == "running"
    record = CallLedger(db_file).get_call(queued["call_id"])
    assert record["status"] == "uncertain", record
    assert record["attempt_count"] == 1
    assert "bridge shutdown" in record["error"]


def _mcp_handshake_cmd(argv, *, cwd, env):
    payload = (
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        + "\n"
    )
    proc = subprocess.run(
        argv,
        cwd=str(cwd),
        input=payload,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=20,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}"
    assert proc.stderr == "", f"Expected empty stderr, got: {proc.stderr!r}"
    responses = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    assert [item["id"] for item in responses] == [1, 2]
    assert responses[0]["result"]["protocolVersion"] == "2025-06-18"
    tools = responses[1]["result"]["tools"]
    assert [tool["name"] for tool in tools] == ["list_peers", "ask_peer", "get_call"]
    return tools


def _find_site_packages(prefix_dir):
    hits = list(Path(prefix_dir).rglob("agent_knowledge_local"))
    assert hits, f"Could not find installed agent_knowledge_local under {prefix_dir}"
    return hits[0].parent


def test_source_cli_smoke_offline(tmp_path):
    stub = write_stub_peer(tmp_path / "stub.py")
    peers_file = write_peers_file(tmp_path / "peers.json", stub_script=stub)
    db_file = tmp_path / "cli.sqlite"
    env = clean_offline_env({"PYTHONPATH": str(REPO_ROOT)})

    help_res = subprocess.run(
        [sys.executable, "-m", "agent_knowledge_local", "--help"],
        cwd=str(tmp_path),
        capture_output=True,
        encoding="utf-8",
        env=env,
        timeout=15,
    )
    assert help_res.returncode == 0, help_res.stderr
    assert "{mcp,peers,calls,approve,reject}" in help_res.stdout

    peers_res = subprocess.run(
        [sys.executable, "-m", "agent_knowledge_local", "--peers", str(peers_file), "peers"],
        cwd=str(tmp_path),
        capture_output=True,
        encoding="utf-8",
        env=env,
        timeout=15,
    )
    assert peers_res.returncode == 0, peers_res.stderr
    assert [p["peer_id"] for p in json.loads(peers_res.stdout)["peers"]] == ["agy", "codex"]

    calls_res = subprocess.run(
        [sys.executable, "-m", "agent_knowledge_local", "--state", str(db_file), "calls"],
        cwd=str(tmp_path),
        capture_output=True,
        encoding="utf-8",
        env=env,
        timeout=15,
    )
    assert calls_res.returncode == 0, calls_res.stderr
    assert json.loads(calls_res.stdout) == {"calls": []}

    # Queue a write call via MCP stdio, inspect via `calls`, then reject via `reject`.
    mcp_payload = "\n".join(
        [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "ask_peer",
                        "arguments": {"peer_id": "codex", "mode": "write", "prompt": "queued", "cwd": str(tmp_path)},
                    },
                }
            ),
        ]
    ) + "\n"
    mcp_res = subprocess.run(
        [sys.executable, "-m", "agent_knowledge_local", "--state", str(db_file), "--peers", str(peers_file), "mcp"],
        cwd=str(tmp_path),
        input=mcp_payload,
        capture_output=True,
        encoding="utf-8",
        env=env,
        timeout=20,
    )
    assert mcp_res.returncode == 0, mcp_res.stderr
    queued_id = json.loads(json.loads(mcp_res.stdout.splitlines()[1])["result"]["content"][0]["text"])["call_id"]

    reject_res = subprocess.run(
        [sys.executable, "-m", "agent_knowledge_local", "--state", str(db_file), "reject", queued_id, "--reason", "Declined"],
        cwd=str(tmp_path),
        capture_output=True,
        encoding="utf-8",
        env=env,
        timeout=15,
    )
    assert reject_res.returncode == 0, reject_res.stderr
    assert json.loads(reject_res.stdout)["status"] == "rejected"

    # Queue another write call and approve via single-line `ak-local approve`.
    mcp_res2 = subprocess.run(
        [sys.executable, "-m", "agent_knowledge_local", "--state", str(db_file), "--peers", str(peers_file), "mcp"],
        cwd=str(tmp_path),
        input=mcp_payload,
        capture_output=True,
        encoding="utf-8",
        env=env,
        timeout=20,
    )
    assert mcp_res2.returncode == 0, mcp_res2.stderr
    queued_id2 = json.loads(json.loads(mcp_res2.stdout.splitlines()[1])["result"]["content"][0]["text"])["call_id"]

    awaiting_res = subprocess.run(
        [sys.executable, "-m", "agent_knowledge_local", "--state", str(db_file), "calls", "--status", "awaiting_approval"],
        cwd=str(tmp_path),
        capture_output=True,
        encoding="utf-8",
        env=env,
        timeout=15,
    )
    assert awaiting_res.returncode == 0, awaiting_res.stderr
    assert [c["call_id"] for c in json.loads(awaiting_res.stdout)["calls"]] == [queued_id2]

    approve_res = subprocess.run(
        [sys.executable, "-m", "agent_knowledge_local", "--state", str(db_file), "--peers", str(peers_file), "approve", queued_id2],
        cwd=str(tmp_path),
        capture_output=True,
        encoding="utf-8",
        env=env,
        timeout=20,
    )
    assert approve_res.returncode == 0, approve_res.stderr
    approved_payload = json.loads(approve_res.stdout)
    assert approved_payload["status"] == "completed"
    assert approved_payload["output"] == "codex:workspace-write:depth=1"

    bad_res = subprocess.run(
        [sys.executable, "-m", "agent_knowledge_local", "--state", str(db_file), "mcp"],
        cwd=str(tmp_path),
        capture_output=True,
        encoding="utf-8",
        env=env,
        timeout=15,
    )
    assert bad_res.returncode == 1
    assert "--peers" in bad_res.stderr


def test_isolated_offline_pip_install(tmp_path):
    assert importlib.util.find_spec("setuptools") is not None, (
        "setuptools>=68 is required for offline --no-build-isolation installs"
    )
    prefix = tmp_path / "prefix"
    install_res = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--no-build-isolation",
            "--no-deps",
            "--prefix",
            str(prefix),
            str(REPO_ROOT),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        env=clean_offline_env(),
        timeout=60,
    )
    assert install_res.returncode == 0, install_res.stderr

    site_packages = _find_site_packages(prefix)
    isolated_env = clean_offline_env(
        {
            "PYTHONNOUSERSITE": "1",
            "PYTHONPATH": str(site_packages),
        }
    )
    peers_file = write_peers_file(tmp_path / "peers.json")

    _mcp_handshake_cmd(
        [
            sys.executable,
            "-m",
            "agent_knowledge_local",
            "--state",
            str(tmp_path / "installed.sqlite"),
            "--peers",
            str(peers_file),
            "mcp",
        ],
        cwd=tmp_path,
        env=isolated_env,
    )

    scripts_dir = prefix / ("Scripts" if os.name == "nt" else "bin")
    exe_name = "ak-local.exe" if os.name == "nt" else "ak-local"
    exe_path = scripts_dir / exe_name
    assert exe_path.is_file(), f"Missing console entrypoint at {exe_path}"
    help_res = subprocess.run(
        [str(exe_path), "--help"],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        env=isolated_env,
        timeout=15,
    )
    assert help_res.returncode == 0, help_res.stderr
    assert "{mcp,peers,calls,approve,reject}" in help_res.stdout
