"""Newline-delimited stdio MCP framing (2025-06-18) and frozen 3-tool Peer-Bridge adapter."""

import json
import sys

from .errors import Denied, ValidationError

BRIDGE_INSTRUCTIONS = (
    "Lightweight single-hop Peer-Bridge MCP for local agy and codex peers. "
    "Use list_peers to inspect configured peers, ask_peer for read_only direct dispatch or "
    "human-gated write queuing, and get_call to poll call status/output. "
    "Write calls stay awaiting_approval until the operator runs `ak-local approve <call_id>`."
)

TOOL_SCHEMAS = [
    {
        "name": "list_peers",
        "description": "List configured local coding-agent peers and their read-only/timeout policies.",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "ask_peer",
        "description": (
            "Dispatch a single-hop task to a configured peer. read_only runs directly when allowed; "
            "write blocks in awaiting_approval until operator approval."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "peer_id": {"type": "string"},
                "mode": {"type": "string", "enum": ["read_only", "write"]},
                "prompt": {"type": "string"},
                "cwd": {"type": "string"},
                "timeout_seconds": {"type": "integer", "minimum": 1},
                "wait_seconds": {"type": "integer", "minimum": 0, "maximum": 30},
            },
            "required": ["peer_id", "mode", "prompt"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_call",
        "description": "Return the SQLite ledger record for a Peer-Bridge call by call_id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "call_id": {"type": "string"},
            },
            "required": ["call_id"],
            "additionalProperties": False,
        },
    },
]


class PeerBridgeMcpClient:
    """Expose strictly the 3 frozen Peer-Bridge MCP tools."""

    def __init__(self, bridge):
        self.bridge = bridge

    def schemas(self):
        return list(TOOL_SCHEMAS)

    def call(self, name, arguments):
        if not isinstance(arguments, dict):
            raise ValidationError("Tool arguments must be an object")
        if name == "list_peers":
            if arguments:
                raise ValidationError(f"list_peers accepts no arguments; unexpected: {sorted(arguments)}")
            return self.bridge.list_peers()
        if name == "ask_peer":
            unknown = set(arguments) - {"peer_id", "mode", "prompt", "cwd", "timeout_seconds", "wait_seconds"}
            if unknown:
                raise ValidationError(f"Unknown arguments for ask_peer: {sorted(unknown)}")
            missing = [key for key in ("peer_id", "mode", "prompt") if key not in arguments]
            if missing:
                raise ValidationError(f"Missing required ask_peer arguments: {missing}")
            return self.bridge.ask_peer(
                peer_id=arguments["peer_id"],
                mode=arguments["mode"],
                prompt=arguments["prompt"],
                cwd=arguments.get("cwd"),
                timeout_seconds=arguments.get("timeout_seconds"),
                wait_seconds=arguments.get("wait_seconds", 10),
            )
        if name == "get_call":
            unknown = set(arguments) - {"call_id"}
            if unknown:
                raise ValidationError(f"Unknown arguments for get_call: {sorted(unknown)}")
            if "call_id" not in arguments:
                raise ValidationError("Missing required argument: call_id")
            return self.bridge.get_call(arguments["call_id"])
        raise Denied(f"MCP tool '{name}' is not exposed; allowed tools are list_peers, ask_peer, and get_call")


def serve_client(
    client,
    instructions,
    incoming=None,
    outgoing=None,
    server_name="agent-knowledge-local",
    server_version="0.1.0",
):
    """Serve newline-delimited JSON-RPC 2.0 stdio MCP (protocol 2025-06-18)."""
    incoming, outgoing = incoming or sys.stdin, outgoing or sys.stdout
    for stream in (incoming, outgoing):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    initialized = False
    ready = False
    for line in incoming:
        if not line.strip():
            continue
        message = {}
        try:
            message = json.loads(line)
        except json.JSONDecodeError as error:
            response = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {error}"},
            }
            outgoing.write(json.dumps(response, ensure_ascii=False) + "\n")
            outgoing.flush()
            continue
        request_id = None
        try:
            if not isinstance(message, dict):
                raise ValueError("JSON-RPC request must be a JSON object")
            raw_id = message.get("id")
            if "id" in message:
                if raw_id is not None and type(raw_id) not in (str, int):
                    raise ValueError("Invalid JSON-RPC request ID")
                request_id = raw_id
            if message.get("jsonrpc") != "2.0":
                raise ValueError("Invalid JSON-RPC version; expected '2.0'")
            method = message.get("method")
            if not isinstance(method, str) or not method:
                raise ValueError("JSON-RPC method must be a non-empty string")
            params = message.get("params", {})
            if not isinstance(params, dict):
                raise ValueError("JSON-RPC params must be an object")
            if "id" not in message:
                if method == "notifications/initialized" and initialized:
                    ready = True
                    continue
                if method.startswith("notifications/"):
                    continue
                raise ValueError("Requests require an ID; only notifications/* are notifications")
            if method == "initialize":
                initialized = True
                result = {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": server_name, "version": server_version},
                    "instructions": instructions,
                }
            elif method == "ping":
                result = {}
            elif not ready:
                raise ValueError("MCP initialization required")
            elif method == "tools/list":
                result = {"tools": client.schemas()}
            elif method == "tools/call":
                tool_name = params.get("name")
                arguments = params.get("arguments", {})
                if not isinstance(tool_name, str) or not isinstance(arguments, dict):
                    raise ValueError("tools/call requires string name and object arguments")
                try:
                    value = client.call(tool_name, arguments)
                    result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}], "isError": False}
                except Exception as error:
                    result = {"content": [{"type": "text", "text": f"{type(error).__name__}: {error}"}], "isError": True}
            else:
                raise ValueError("Unknown MCP method")
            response = {"jsonrpc": "2.0", "id": request_id, "result": result}
        except Exception as error:
            response = {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32600, "message": str(error)},
            }
        outgoing.write(json.dumps(response, ensure_ascii=False) + "\n")
        outgoing.flush()


def serve_bridge(bridge, incoming=None, outgoing=None, server_name="agent-knowledge-local", server_version="0.1.0"):
    """Serve the frozen 3-tool Peer-Bridge MCP interface."""
    return serve_client(
        PeerBridgeMcpClient(bridge),
        BRIDGE_INSTRUCTIONS,
        incoming=incoming,
        outgoing=outgoing,
        server_name=server_name,
        server_version=server_version,
    )


__all__ = ["BRIDGE_INSTRUCTIONS", "PeerBridgeMcpClient", "TOOL_SCHEMAS", "serve_bridge", "serve_client"]
