"""Newline-delimited stdio MCP framing, pinned to the 2025-06-18 protocol."""

import json
import sys


def serve_client(
    client,
    instructions,
    incoming=None,
    outgoing=None,
    server_name="agent-knowledge",
    server_version="0.2.0",
):
    """Serve a tool client without requiring a particular storage backend or process capability."""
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
