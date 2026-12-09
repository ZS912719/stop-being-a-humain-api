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
        try:
            method = message["method"]
            params = message.get("params", {})
            if method == "initialize":
                initialized = True
                result = {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": server_name, "version": server_version},
                    "instructions": instructions,
                }
            elif method == "notifications/initialized" and initialized:
                ready = True
                continue
            elif method.startswith("notifications/"):
                continue
            elif "id" not in message:
                raise ValueError("Requests require an ID; only notifications/* are notifications")
            elif method == "ping":
                result = {}
            elif not ready:
                raise ValueError("MCP initialization required")
            elif method == "tools/list":
                result = {"tools": client.schemas()}
            elif method == "tools/call":
                try:
                    value = client.call(params["name"], params.get("arguments", {}))
                    result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}], "isError": False}
                except Exception as error:
                    result = {"content": [{"type": "text", "text": f"{type(error).__name__}: {error}"}], "isError": True}
            else:
                raise ValueError("Unknown MCP method")
            response = {"jsonrpc": "2.0", "id": message.get("id"), "result": result}
        except Exception as error:
            response = {
                "jsonrpc": "2.0",
                "id": message.get("id") if isinstance(message, dict) else None,
                "error": {"code": -32600, "message": str(error)},
            }
        outgoing.write(json.dumps(response, ensure_ascii=False) + "\n")
        outgoing.flush()
