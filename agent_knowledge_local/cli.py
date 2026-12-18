"""Single-line operator and MCP CLI (`ak-local`)."""

import argparse
import json
import os
import sys

from .bridge import PeerBridge
from .errors import KnowledgeError, ValidationError
from .ledger import CALL_STATUSES, CallLedger
from .mcp import serve_bridge
from .peers import load_peers
from .runner import redact


def _resolve_state(args_state):
    return args_state or os.environ.get("AK_DATABASE_URL") or ".local/state.sqlite"


def _resolve_peers(args_peers):
    path = args_peers or os.environ.get("AK_PEERS_CONFIG")
    if not path:
        raise ValidationError("--peers <peers.json> (or AK_PEERS_CONFIG) is required for this command")
    return load_peers(path)


def main(argv=None):
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(prog="ak-local")
    parser.add_argument(
        "--state",
        default=None,
        help="Local SQLite Call Ledger path (defaults to AK_DATABASE_URL or .local/state.sqlite)",
    )
    parser.add_argument(
        "--peers",
        default=None,
        help="Path to peers.json config (defaults to AK_PEERS_CONFIG)",
    )

    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("mcp", help="Start the 3-tool Peer-Bridge stdio MCP server")
    commands.add_parser("peers", help="Print configured peers and policy summary")

    calls_cmd = commands.add_parser("calls", help="List recent SQLite Call Ledger entries")
    calls_cmd.add_argument("--status", choices=sorted(CALL_STATUSES))
    calls_cmd.add_argument("--limit", type=int, default=50)

    approve_cmd = commands.add_parser("approve", help="Approve and execute an awaiting_approval call")
    approve_cmd.add_argument("call_id")

    reject_cmd = commands.add_parser("reject", help="Reject an awaiting_approval call")
    reject_cmd.add_argument("call_id")
    reject_cmd.add_argument("--reason", default=None)

    args = parser.parse_args(argv)
    try:
        if args.command == "peers":
            peers = _resolve_peers(args.peers)
            result = {"peers": [peer.public_summary() for peer in peers.values()]}
        elif args.command == "calls":
            ledger = CallLedger(_resolve_state(args.state))
            result = {"calls": ledger.list_calls(status=args.status, limit=args.limit)}
        elif args.command == "reject":
            ledger = CallLedger(_resolve_state(args.state))
            bridge = PeerBridge(ledger, {})
            result = bridge.reject_call(args.call_id, reason=args.reason)
        elif args.command == "approve":
            peers = _resolve_peers(args.peers)
            ledger = CallLedger(_resolve_state(args.state))
            bridge = PeerBridge(ledger, peers)
            result = bridge.approve_call(args.call_id)
        else:
            peers = _resolve_peers(args.peers)
            ledger = CallLedger(_resolve_state(args.state))
            bridge = PeerBridge(ledger, peers)
            try:
                serve_bridge(bridge)
            finally:
                bridge.shutdown(cancel=True, timeout=None)
            return 0
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (KnowledgeError, ValueError, KeyError, OSError) as error:
        print(f"{type(error).__name__}: {redact(str(error))}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
