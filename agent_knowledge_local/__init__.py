"""Lightweight v0.1 Peer-Bridge MCP and SQLite Call Ledger for local agy and codex peers."""

from .bridge import PeerBridge
from .errors import Conflict, Denied, KnowledgeError, ProcessNotStarted, ValidationError
from .ledger import CallLedger
from .mcp import PeerBridgeMcpClient, serve_bridge, serve_client
from .peers import PeerConfig, build_invocation, load_peers

__version__ = "0.1.0"

__all__ = [
    "CallLedger",
    "Conflict",
    "Denied",
    "KnowledgeError",
    "PeerBridge",
    "PeerBridgeMcpClient",
    "PeerConfig",
    "ProcessNotStarted",
    "ValidationError",
    "__version__",
    "build_invocation",
    "load_peers",
    "serve_bridge",
    "serve_client",
]
