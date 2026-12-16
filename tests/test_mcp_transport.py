"""Offline regression tests for stdio JSON-RPC 2.0 MCP framing and 3-tool Peer-Bridge surface."""

import io
import json
import os

import pytest

from agent_knowledge_local import CallLedger, PeerBridge, load_peers, serve_bridge, serve_client

from conftest import write_peers_file, write_stub_peer


def _run_stdio(bridge, lines):
    outgoing = io.StringIO()
    incoming = io.StringIO("".join(line + "\n" for line in lines))
    serve_bridge(bridge, incoming=incoming, outgoing=outgoing)
    return [json.loads(item) for item in outgoing.getvalue().splitlines() if item.strip()]


def test_mcp_lifecycle_3_tools_and_dispatch(tmp_path):
    stub = write_stub_peer(tmp_path / "stub.py")
    peers_file = write_peers_file(tmp_path / "peers.json", stub_script=stub)
    ledger = CallLedger(tmp_path / "bridge.sqlite")
    bridge = PeerBridge(ledger, load_peers(peers_file))

    try:
        responses = _run_stdio(
            bridge,
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
                json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 4,
                        "method": "tools/call",
                        "params": {"name": "list_peers", "arguments": {}},
                    }
                ),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 5,
                        "method": "tools/call",
                        "params": {
                            "name": "ask_peer",
                            "arguments": {
                                "peer_id": "agy",
                                "mode": "read_only",
                                "prompt": json.dumps({"action": "ok"}),
                                "cwd": str(tmp_path),
                                "wait_seconds": 10,
                            },
                        },
                    }
                ),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 6,
                        "method": "tools/call",
                        "params": {
                            "name": "ask_peer",
                            "arguments": {
                                "peer_id": "codex",
                                "mode": "write",
                                "prompt": "edit file",
                                "cwd": str(tmp_path),
                            },
                        },
                    }
                ),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 7,
                        "method": "tools/call",
                        "params": {"name": "approve", "arguments": {"call_id": "x"}},
                    }
                ),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 8,
                        "method": "tools/call",
                        "params": {"name": "get_call", "arguments": {"call_id": "missing"}},
                    }
                ),
            ],
        )

        assert [item["id"] for item in responses] == [1, 2, 3, 4, 5, 6, 7, 8]
        assert responses[0]["result"]["protocolVersion"] == "2025-06-18"
        assert responses[0]["result"]["serverInfo"] == {"name": "agent-knowledge-local", "version": "0.1.0"}
        assert responses[1]["result"] == {}

        tools = responses[2]["result"]["tools"]
        assert [t["name"] for t in tools] == ["list_peers", "ask_peer", "get_call"]

        peers_payload = json.loads(responses[3]["result"]["content"][0]["text"])
        assert [p["peer_id"] for p in peers_payload["peers"]] == ["agy", "codex"]
        for peer in peers_payload["peers"]:
            assert set(peer) == {
                "peer_id",
                "kind",
                "role",
                "description",
                "allow_direct_read_only",
                "default_timeout_seconds",
            }

        assert responses[4]["result"]["isError"] is False
        ro_call = json.loads(responses[4]["result"]["content"][0]["text"])
        assert ro_call["status"] == "completed"
        assert ro_call["output"] == "agy:read_only:depth=1"

        assert responses[5]["result"]["isError"] is False
        write_call = json.loads(responses[5]["result"]["content"][0]["text"])
        assert write_call["status"] == "awaiting_approval"
        assert write_call["approve_command"] == f"ak-local approve {write_call['call_id']}"

        assert responses[6]["result"]["isError"] is True
        assert "Denied:" in responses[6]["result"]["content"][0]["text"]

        assert responses[7]["result"]["isError"] is True
        assert "Missing call: missing" in responses[7]["result"]["content"][0]["text"]
    finally:
        bridge.shutdown(cancel=True, timeout=5.0)


def test_mcp_async_wait_zero_and_recursion_guard(tmp_path, monkeypatch):
    stub = write_stub_peer(tmp_path / "stub.py")
    peers_file = write_peers_file(tmp_path / "peers.json", stub_script=stub)
    ledger = CallLedger(tmp_path / "bridge.sqlite")
    bridge = PeerBridge(ledger, load_peers(peers_file))

    try:
        resps = _run_stdio(
            bridge,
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
                            "arguments": {
                                "peer_id": "codex",
                                "mode": "read_only",
                                "prompt": json.dumps({"action": "sleep_fast", "seconds": 0.4}),
                                "cwd": str(tmp_path),
                                "wait_seconds": 0,
                            },
                        },
                    }
                ),
            ],
        )
        first = json.loads(resps[1]["result"]["content"][0]["text"])
        assert first["status"] == "running"
        assert bridge.wait_idle(timeout=10.0)

        polled = _run_stdio(
            bridge,
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {"name": "get_call", "arguments": {"call_id": first["call_id"]}},
                    }
                ),
            ],
        )
        final_record = json.loads(polled[1]["result"]["content"][0]["text"])
        assert final_record["status"] == "completed"
        assert final_record["output"] == "codex:read-only:depth=1"

        monkeypatch.setenv("AK_CALL_DEPTH", "1")
        blocked = _run_stdio(
            bridge,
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
                            "arguments": {"peer_id": "agy", "mode": "read_only", "prompt": "loop"},
                        },
                    }
                ),
            ],
        )
        assert blocked[1]["result"]["isError"] is True
        assert "recursion_blocked" in blocked[1]["result"]["content"][0]["text"]
        assert len(ledger.list_calls()) == 1
    finally:
        bridge.shutdown(cancel=True, timeout=5.0)


def test_malformed_json_emits_parse_error_and_recovers():
    class FakeClient:
        def schemas(self):
            return [{"name": "ok"}]

        def call(self, name, arguments):
            return {"name": name, "arguments": arguments}

    outgoing = io.StringIO()
    incoming = io.StringIO(
        "{invalid\n"
        "   \n"
        + json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "method": "notifications/progress", "params": {"note": "中文"}})
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "echo", "arguments": {"text": "你好"}}})
        + "\n"
    )
    serve_client(FakeClient(), "inst", incoming=incoming, outgoing=outgoing)
    responses = [json.loads(line) for line in outgoing.getvalue().splitlines()]

    assert [item["id"] for item in responses] == [None, 1, 2]
    assert responses[0]["jsonrpc"] == "2.0"
    assert responses[0]["error"]["code"] == -32700
    assert responses[1]["result"]["protocolVersion"] == "2025-06-18"
    assert json.loads(responses[2]["result"]["content"][0]["text"]) == {
        "name": "echo",
        "arguments": {"text": "你好"},
    }


@pytest.mark.parametrize(
    "bad_request",
    [
        {"jsonrpc": "1.0", "id": 10, "method": "initialize"},
        {"id": 10, "method": "initialize"},
        {"jsonrpc": 2.0, "id": 10, "method": "initialize"},
        {"jsonrpc": None, "id": 10, "method": "initialize"},
        {"jsonrpc": "2.0", "method": "initialize"},
        {"jsonrpc": "2.0", "id": 10, "method": ""},
        {"jsonrpc": "2.0", "id": 10, "method": 123},
        {"jsonrpc": "2.0", "id": 10, "method": "initialize", "params": []},
        {"jsonrpc": "2.0", "id": True, "method": "initialize"},
        {"jsonrpc": "2.0", "id": {}, "method": "initialize"},
        [],
        123,
    ],
)
def test_invalid_jsonrpc_envelope_rejected_without_initializing(bad_request):
    class FakeClient:
        def schemas(self):
            return [{"name": "ping_tool"}]

    outgoing = io.StringIO()
    stream_lines = [
        json.dumps(bad_request),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        json.dumps({"jsonrpc": "2.0", "id": 99, "method": "tools/list"}),
        json.dumps({"jsonrpc": "2.0", "id": 100, "method": "initialize"}),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        json.dumps({"jsonrpc": "2.0", "id": 101, "method": "tools/list"}),
    ]
    serve_client(FakeClient(), "", incoming=io.StringIO("\n".join(stream_lines) + "\n"), outgoing=outgoing)
    responses = [json.loads(line) for line in outgoing.getvalue().splitlines()]

    assert len(responses) == 4
    assert responses[0]["error"]["code"] == -32600
    assert responses[1]["id"] == 99
    assert responses[1]["error"]["code"] == -32600
    assert "initialization required" in responses[1]["error"]["message"]
    assert responses[2]["id"] == 100
    assert responses[2]["result"]["protocolVersion"] == "2025-06-18"
    assert responses[3]["id"] == 101
    assert responses[3]["result"]["tools"] == [{"name": "ping_tool"}]
