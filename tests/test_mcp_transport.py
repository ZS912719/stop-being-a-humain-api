"""Regression tests for stdio MCP framing, privilege boundaries, and Issues #6 and #7."""

import io
import json

import pytest

from agent_knowledge_contracts.mcp import serve_client
from agent_knowledge_local.client import LocalExecutionMcpClient, OPERATOR_METHODS
from agent_knowledge_local.errors import Denied
from agent_knowledge_local.mcp import serve_local

from conftest import make_service


def _run_stdio(service, lines):
    outgoing = io.StringIO()
    incoming = io.StringIO("".join(line + "\n" for line in lines))
    serve_local(service, incoming=incoming, outgoing=outgoing)
    return [json.loads(item) for item in outgoing.getvalue().splitlines() if item.strip()]


def test_mcp_lifecycle_30_tools_and_privilege_boundary(tmp_path):
    service = make_service(tmp_path / "state.sqlite", operator=False, agent_id="dev-1")
    responses = _run_stdio(
        service,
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
                    "params": {"name": "team_status", "arguments": {}},
                }
            ),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {"name": "get_execution_receipt", "arguments": {"receipt_id": "missing"}},
                }
            ),
        ],
    )

    assert [item["id"] for item in responses] == [1, 2, 3, 4, 5]
    assert responses[0]["result"]["protocolVersion"] == "2025-06-18"
    assert responses[0]["result"]["serverInfo"]["name"] == "agent-knowledge-local"
    assert responses[1]["result"] == {}

    tools = responses[2]["result"]["tools"]
    tool_names = {tool["name"] for tool in tools}
    assert len(tools) == 30
    assert {"list_execution_receipts", "get_execution_receipt", "team_status"} <= tool_names

    operator_only = (OPERATOR_METHODS - tool_names) | {"execute", "reconcile"}
    for forbidden in ("confirm_membership", "decide_work", "review", "grant", "publish", "configure_team", "configure_unattended", "reconcile_work", "execute", "reconcile"):
        assert forbidden in operator_only
        assert forbidden not in tool_names

    assert responses[3]["result"]["isError"] is False
    status_payload = json.loads(responses[3]["result"]["content"][0]["text"])
    assert status_payload["agent_id"] == "dev-1"

    assert responses[4]["result"]["isError"] is True
    assert "Missing execution_receipt" in responses[4]["result"]["content"][0]["text"]

    mcp_client = LocalExecutionMcpClient(service, agent=True)
    for forbidden in ("confirm_membership", "decide_work", "review", "grant", "publish", "execute", "reconcile"):
        with pytest.raises(Denied):
            mcp_client.call(forbidden, {})


def test_malformed_json_emits_parse_error_and_recovers_issue_6():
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
def test_invalid_jsonrpc_envelope_rejected_without_initializing_issue_7(bad_request):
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
