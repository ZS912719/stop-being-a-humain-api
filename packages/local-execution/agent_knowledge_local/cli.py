"""Local execution CLI (`ak-local`)."""

import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import sys

from agent_knowledge_contracts.contracts import EXECUTION_STATUSES, RECONCILIATION_DECISIONS

from .backup import backup, restore
from .client import Client, LocalExecutionMcpClient, OPERATOR_METHODS
from .coordinator import read_json
from .errors import KnowledgeError
from .executor import LocalExecutor
from .host import OllamaHost
from .legacy import inspect_legacy_state, migrate_legacy_state
from .receipts import ReceiptStore
from .reconcile import ReconcileService
from .service import Identity, Service
from .store import RecordStore


def _resolve_location(args_state):
    location = os.environ.get("AK_DATABASE_URL", args_state)
    if not location.startswith(("postgres://", "postgresql://")):
        Path(location).resolve().parent.mkdir(parents=True, exist_ok=True)
        location = str(Path(location).resolve())
    return location


def main(argv=None):
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    values = list(sys.argv[1:] if argv is None else argv)
    if values[:1] == ["schedule"]:
        from .scheduler import main as schedule_main

        return schedule_main(values[1:])
    if values[:1] == ["coordinate"]:
        from .coordinator import main as coordinate_main

        return coordinate_main(values[1:])

    parser = argparse.ArgumentParser(prog="ak-local")
    parser.add_argument(
        "--state",
        default=".local/state.sqlite",
        help="SQLite file or PostgreSQL DSN (prefer AK_DATABASE_URL environment variable for secrets)",
    )
    parser.add_argument(
        "--agent-id",
        help="Stable local agent routing ID; defaults to AK_AGENT_ID (not authentication)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("schedule", help="Run the local mailbox scheduler", add_help=False)
    commands.add_parser("coordinate", help="Run the legacy revision coordinator", add_help=False)

    call = commands.add_parser("call", help="Call an application method using a JSON input file")
    call.add_argument("method", choices=sorted(OPERATOR_METHODS))
    call.add_argument("--input", required=True, help="UTF-8 JSON file, or - for stdin")
    commands.add_parser("mcp", help="Run the local-execution stdio MCP server")
    commands.add_parser("methods", help="List local-execution agent tool schemas")
    review = commands.add_parser("review-show", help="Display an exact candidate diff and review summary")
    review.add_argument("proposal")
    team_review = commands.add_parser(
        "team-review", help="Display the exact preflight, inbox and digest for human approval"
    )
    team_review.add_argument("check")
    configure = commands.add_parser("configure", help="Open the local MCP plugin settings & reconciliation window")
    configure.add_argument("--space-id", help="Initially selected managed project")
    opencode = commands.add_parser("opencode-config", help="Print an OpenCode MCP config fragment without changing settings")
    opencode.add_argument("--server-name", default="team-knowledge")
    opencode.add_argument("--config-version", type=int, choices=(1, 2), default=2)
    host = commands.add_parser("host", help="Send exact context to local Ollama and record a receipt")
    host.add_argument("--offer", required=True)
    host.add_argument("--model", required=True)
    host.add_argument("--prompt", required=True)
    for name in ("backup", "restore"):
        command = commands.add_parser(name)
        command.add_argument("destination")
        if name == "restore":
            command.add_argument("--source", required=True)

    execute = commands.add_parser("execute", help="Run an explicitly authorized execution-request (1.0)")
    execute.add_argument("--request", required=True, help="Path to execution-request 1.0 JSON file")
    execute.add_argument("--client", required=True, help="Path to client config JSON file")
    execute.add_argument("--workspace", required=True, help="Authorized workspace directory")
    prompt_group = execute.add_mutually_exclusive_group(required=True)
    prompt_group.add_argument("--prompt", help="Prompt text")
    prompt_group.add_argument("--prompt-file", help="UTF-8 prompt file")
    execute.add_argument("--timeout", type=int, default=300)
    execute.add_argument("--handoff-dir", help="Optional directory to emit read-only v1 receipt files")

    receipts_cmd = commands.add_parser("receipts", help="Inspect or export local v1 execution receipts")
    receipts_sub = receipts_cmd.add_subparsers(dest="receipts_command", required=True)
    receipts_list = receipts_sub.add_parser("list", help="List stored execution receipts")
    receipts_list.add_argument("--status", choices=sorted(EXECUTION_STATUSES))
    receipts_list.add_argument("--unresolved", action="store_true")
    receipts_show = receipts_sub.add_parser("show", help="Show one execution receipt")
    receipts_show.add_argument("receipt_id")
    receipts_export = receipts_sub.add_parser("export", help="Export read-only v1 receipts for sync-coordinator")
    receipts_export.add_argument("--out", required=True)

    reconcile_cmd = commands.add_parser("reconcile", help="Inspect and resolve uncertain local executions")
    reconcile_sub = reconcile_cmd.add_subparsers(dest="reconcile_command", required=True)
    reconcile_sub.add_parser("list", help="List receipts requiring human reconciliation")
    reconcile_show = reconcile_sub.add_parser("show", help="Show receipt, request, and reconciliation status")
    reconcile_show.add_argument("receipt_id")
    reconcile_resolve = reconcile_sub.add_parser("resolve", help="Record an explicit human reconciliation decision")
    reconcile_resolve.add_argument("receipt_id")
    reconcile_resolve.add_argument("--decision", required=True, choices=sorted(RECONCILIATION_DECISIONS))
    reconcile_resolve.add_argument("--note", required=True)

    legacy_cmd = commands.add_parser("legacy", help="Read-only inspection and manual migration of legacy .local state")
    legacy_sub = legacy_cmd.add_subparsers(dest="legacy_command", required=True)
    legacy_inspect = legacy_sub.add_parser("inspect", help="Inspect legacy SQLite state strictly read-only")
    legacy_inspect.add_argument("--source", help="Legacy SQLite file path (defaults to --state)")
    legacy_migrate = legacy_sub.add_parser("migrate", help="Manually copy legacy SQLite state without altering runs")
    legacy_migrate.add_argument("--source", required=True)
    legacy_migrate.add_argument("--destination", required=True)

    args = parser.parse_args(argv)
    try:
        if args.command == "opencode-config":
            from .opencode import build_config

            result = build_config(
                args.state,
                args.agent_id,
                args.server_name,
                args.config_version,
                module="agent_knowledge_local",
            )
        elif args.command == "restore":
            result = restore(args.source, args.destination)
        elif args.command == "legacy":
            if args.legacy_command == "inspect":
                source = args.source or os.environ.get("AK_DATABASE_URL", args.state)
                result = inspect_legacy_state(source)
            else:
                result = migrate_legacy_state(args.source, args.destination)
        else:
            location = _resolve_location(args.state)
            service = Service(
                RecordStore(location),
                Identity.local(operator=args.command != "mcp", adapter=args.command == "host"),
            )
            if args.agent_id is not None:
                service.identity = replace(service.identity, agent_id=args.agent_id)
            if args.command == "mcp":
                from .mcp import serve_local

                serve_local(service)
                return 0
            if args.command == "configure":
                from .settings import show_settings

                show_settings(service, args.space_id)
                return 0
            if args.command == "call":
                data = sys.stdin.read() if args.input == "-" else Path(args.input).read_text(encoding="utf-8-sig")
                result = Client(service).call(args.method, json.loads(data))
            elif args.command == "methods":
                result = LocalExecutionMcpClient(service, agent=True).schemas()
            elif args.command == "team-review":
                result = service.inspect_work(args.check)
            elif args.command == "review-show":
                packet = service.review_packet(args.proposal)
                proposal = packet["proposal"]
                print(
                    f"Proposal: {proposal['id']}  version: {proposal['version']}\n"
                    f"Base: {proposal['base']}\nCandidate: {proposal['candidate']}\n"
                    f"Approval digest: {proposal['approval_digest']}\n"
                    f"Evidence digest: {packet['current_evidence_digest']}\n"
                    f"Status: {proposal['review_status']} / {proposal['publication_status']}"
                )
                print(proposal["diff"])
                result = {"evidence": packet["evidence"], "policy": packet["policy"], "rationale": proposal["rationale"]}
            elif args.command == "host":
                result = OllamaHost(service).chat(args.offer, args.model, args.prompt)
            elif args.command == "execute":
                service.operator()
                prompt_text = (
                    args.prompt
                    if args.prompt is not None
                    else Path(args.prompt_file).read_text(encoding="utf-8")
                )
                executor = LocalExecutor(service.store, handoff_dir=args.handoff_dir)
                result = executor.execute(
                    read_json(args.request),
                    read_json(args.client),
                    args.workspace,
                    prompt_text,
                    timeout=args.timeout,
                )
            elif args.command == "receipts":
                store = ReceiptStore(service.store)
                if args.receipts_command == "list":
                    result = store.list_receipts(status=args.status, unresolved_only=args.unresolved)
                elif args.receipts_command == "show":
                    result = store.get_receipt(args.receipt_id)
                else:
                    result = store.export_handoff(args.out)
            elif args.command == "reconcile":
                reconcile = ReconcileService(service.store)
                if args.reconcile_command == "list":
                    result = reconcile.list_pending()
                elif args.reconcile_command == "show":
                    result = reconcile.show(args.receipt_id)
                else:
                    service.operator()
                    result = reconcile.resolve(
                        args.receipt_id, args.decision, args.note, service.identity.name
                    )
            else:
                result = backup(service, args.destination)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (KnowledgeError, ValueError, KeyError, OSError, ImportError) as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
