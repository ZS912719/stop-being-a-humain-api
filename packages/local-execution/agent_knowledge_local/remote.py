"""Authenticated, read-only Streamable HTTP for a single authoritative workstation."""

import argparse
import csv
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import shutil
import ssl
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .client import Client
from .errors import KnowledgeError
from .service import Identity, Service
from .store import RecordStore

PROTOCOL = "2025-06-18"
READ_METHODS = frozenset({"search", "impact"})
MAX_BODY = 1024 * 1024


def protect_directory(root):
    """Restrict newly created test secrets before writing credentials or key material."""
    if os.name == "nt":
        result = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"],
                                check=True, capture_output=True, text=True, timeout=10)
        sid = next(csv.reader(result.stdout.splitlines()))[1]
        if not re.fullmatch(r"S-\d+(?:-\d+)+", sid):
            raise KnowledgeError("Cannot identify the current Windows SID")
        subprocess.run(["icacls", str(root), "/inheritance:r", "/grant:r", f"*{sid}:(OI)(CI)F",
                        "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F"],
                       check=True, capture_output=True, timeout=10)
    else:
        root.chmod(0o700)


class RemoteEndpoint:
    def __init__(self, service, space_id, instance_id):
        if service.identity.operator or service.identity.adapter:
            raise KnowledgeError("Remote identity must have no operator or adapter capabilities")
        service.space(space_id)
        self.service = service
        self.space_id = space_id
        self.instance_id = instance_id
        self.client = Client(service, agent=True)
        self.client.methods = READ_METHODS

    def tools(self):
        tools = self.client.schemas()
        for tool in tools:
            tool["description"] = "Read-only remote knowledge: " + tool["name"] + ". Server-bound identity and space ACLs apply."
            tool["annotations"] = {"readOnlyHint": True, "destructiveHint": False}
        return [{"name": "server_info", "description": "Identify this host and its accessible test space without modifying state.",
                 "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
                 "annotations": {"readOnlyHint": True, "destructiveHint": False}}] + tools

    def dispatch(self, message):
        if (not isinstance(message, dict) or message.get("jsonrpc") != "2.0"
                or not isinstance(message.get("method"), str)
                or not isinstance(message.get("params", {}), dict)
                or ("id" in message and (type(message["id"]) not in (str, int)))):
            raise ValueError("Invalid JSON-RPC request")
        method, params = message["method"], message.get("params", {})
        if "id" not in message:
            if not method.startswith("notifications/"):
                raise ValueError("Only notifications may omit the request ID")
            return None
        response = {"jsonrpc": "2.0", "id": message["id"]}
        if method == "initialize":
            result = {"protocolVersion": PROTOCOL, "capabilities": {"tools": {}},
                      "serverInfo": {"name": "agent-knowledge-remote", "version": "0.1.0"},
                      "instructions": "Read-only host discovery and accepted knowledge retrieval. No remote writes or scheduling."}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            if params.get("cursor"):
                return dict(response, error={"code": -32602, "message": "No further tool pages"})
            result = {"tools": self.tools()}
        elif method == "tools/call":
            name, arguments = params.get("name"), params.get("arguments", {})
            if not isinstance(name, str) or not isinstance(arguments, dict):
                return dict(response, error={"code": -32602, "message": "Invalid tool arguments"})
            try:
                if name == "server_info" and not arguments:
                    space = self.service.space(self.space_id)
                    value = {"instance_id": self.instance_id, "principal": self.service.identity.name,
                             "space_id": self.space_id, "accepted_head": space["accepted_head"],
                             "mode": "read-only", "storage": "host-local", "protocol_version": PROTOCOL}
                elif name in READ_METHODS and arguments.get("space_id") == self.space_id:
                    value = self.client.call(name, arguments)
                else:
                    raise KnowledgeError("Tool or space is not available through this read-only endpoint")
                result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}], "isError": False}
            except (KnowledgeError, ValueError, TypeError, KeyError):
                # Local paths, SQL details and credential values must not enter remote errors.
                result = {"content": [{"type": "text", "text": "Read-only request denied or invalid; check tool arguments, space ACL and accepted commit."}], "isError": True}
        else:
            return dict(response, error={"code": -32601, "message": "Method not found"})
        return dict(response, result=result)


def create_server(endpoint, token, host="127.0.0.1", port=8765, *, cert=None, key=None):
    address = ipaddress.IPv4Address(host)
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,}", token):
        raise KnowledgeError("Token must contain at least 32 URL-safe characters")
    if bool(cert) != bool(key) or (not address.is_loopback and not cert):
        raise KnowledgeError("Non-loopback listeners require a TLS certificate and private key")
    context = None
    if cert:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cert, key)

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(10)

        def log_message(self, format, *args):
            # Do not persist request headers, bodies, query strings or credentials.
            pass

        def reply(self, status, value=None, headers=None):
            body = b"" if value is None else json.dumps(value, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)
            self.close_connection = True

        def authorized(self):
            if self.path != "/mcp":
                self.reply(404)
                return False
            # Native Harness has no Origin. Browser-origin requests are intentionally unsupported.
            if "Origin" in self.headers:
                self.reply(403)
                return False
            if self.headers.get_all("Host") != [f"{host}:{self.server.server_port}"]:
                self.reply(403)
                return False
            values = self.headers.get_all("Authorization", [])
            if len(values) != 1 or not hmac.compare_digest(values[0].encode(), ("Bearer " + token).encode()):
                self.reply(401, headers={"WWW-Authenticate": "Bearer"})
                return False
            version = self.headers.get("MCP-Protocol-Version")
            if version and version != PROTOCOL:
                self.reply(400)
                return False
            return True

        def do_POST(self):
            if not self.authorized():
                return
            if self.headers.get_content_type() != "application/json":
                self.reply(415)
                return
            accept = self.headers.get("Accept", "")
            if "application/json" not in accept or "text/event-stream" not in accept:
                self.reply(406)
                return
            lengths = self.headers.get_all("Content-Length", [])
            if "Transfer-Encoding" in self.headers or len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,10}", lengths[0]):
                self.reply(400)
                return
            length = int(lengths[0])
            if not 0 < length <= MAX_BODY:
                self.reply(413)
                return
            try:
                data = self.rfile.read(length)
                if len(data) != length:
                    raise ValueError("Incomplete body")
                response = endpoint.dispatch(json.loads(data))
            except (ValueError, UnicodeError, RecursionError):
                self.reply(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid JSON-RPC request"}})
                return
            except Exception:
                self.reply(500, {"error": "Host request failed"})
                return
            self.reply(202 if response is None else 200, response)

        def do_GET(self):
            if self.authorized():
                self.reply(405, headers={"Allow": "POST"})

        do_DELETE = do_GET
        do_OPTIONS = do_GET

    class Server(ThreadingHTTPServer):
        def get_request(self):
            connection, address = super().get_request()
            connection.settimeout(10)
            if context:
                # Handshake in the worker on first I/O, so slow peers cannot block accept().
                connection = context.wrap_socket(connection, server_side=True, do_handshake_on_connect=False)
            return connection, address

    server = Server((host, port), Handler)
    server.daemon_threads = True
    return server


def load_server(config_path):
    path = Path(config_path).resolve()
    config = json.loads(path.read_text(encoding="utf-8"))
    if config.get("version") != 1:
        raise KnowledgeError("Unsupported remote config version")
    def local_path(name):
        return str((path.parent / config[name]).resolve())
    state = local_path("state")
    if not Path(state).is_file():
        raise KnowledgeError("Remote state must already exist; run prepare first")
    service = Service(RecordStore(state), Identity(config["principal"]))
    endpoint = RemoteEndpoint(service, config["space_id"], config["instance_id"])
    return create_server(endpoint, Path(local_path("token_file")).read_text().strip(),
                         config["host"], config["port"], cert=local_path("cert"), key=local_path("key"))


def prepare(destination, host, port=8765, openssl="openssl"):
    """Create a disposable empty space and a TLS client handoff; never reuse existing state."""
    address = ipaddress.IPv4Address(host)
    if address.is_unspecified or address.is_multicast or not 1 <= port <= 65535:
        raise KnowledgeError("Use the host's specific reachable IPv4 address and a valid port")
    executable = shutil.which(openssl)
    if not executable:
        raise KnowledgeError("OpenSSL is required for the test certificate; supply --openssl")
    root = Path(destination).resolve()
    root.mkdir(parents=True, exist_ok=False)
    protect_directory(root)
    client = root / "client"
    client.mkdir()
    # The private root also protects inherited Windows permissions.
    token = secrets.token_urlsafe(32)
    (root / "token.txt").touch(mode=0o600)
    (root / "token.txt").write_text(token, encoding="ascii")
    (root / "openssl.cnf").write_text("[req]\ndistinguished_name=dn\n[dn]\n", encoding="ascii")
    subprocess.run([executable, "req", "-x509", "-newkey", "rsa:3072", "-sha256", "-nodes",
                    "-config", str(root / "openssl.cnf"),
                    "-keyout", str(root / "server-key.pem"), "-out", str(root / "server-cert.pem"),
                    "-days", "14", "-subj", "/CN=agent-knowledge-test",
                    "-addext", f"subjectAltName=IP:{address}",
                    "-addext", "basicConstraints=critical,CA:TRUE"],
                   check=True, capture_output=True, timeout=30)
    principal, space_id = "harness-device-2", "two-device-test"
    state = root / "state.sqlite"
    service = Service(RecordStore(state), Identity.local(operator=True))
    service.create_space(space_id, str(root / "knowledge.git"), "two-device-team", "connection-test",
                         {service.identity.name: ["read", "write"], principal: ["read"]})
    config = {"version": 1, "host": str(address), "port": port, "state": "state.sqlite",
              "principal": principal, "space_id": space_id, "instance_id": "host-" + secrets.token_hex(8),
              "token_file": "token.txt", "cert": "server-cert.pem", "key": "server-key.pem"}
    (root / "host.json").write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    bootstrap = "import json,runpy,sys;sys.path[:0]=json.loads(sys.argv.pop(1));runpy.run_module('agent_knowledge_local.remote',run_name='__main__')"
    def ps_quote(value):
        return "'" + str(value).replace("'", "''") + "'"
    import agent_knowledge_contracts
    roots = []
    for candidate in (Path(__file__).resolve().parents[1], Path(agent_knowledge_contracts.__file__).resolve().parents[1]):
        text = str(candidate)
        if text not in roots:
            roots.append(text)
    command = " ".join(ps_quote(value) for value in (sys.executable, "-I", "-c", bootstrap, json.dumps(roots)))
    (root / "Start-Host.ps1").write_text(
        '$ErrorActionPreference = "Stop"\n'
        f'& {command} serve --config (Join-Path $PSScriptRoot "host.json")\n', encoding="utf-8")
    (root / "Enable-Firewall.ps1").write_text(
        'param([ValidateSet("Public", "Private", "Domain")][string]$Profile = "Private",\n'
        '      [string]$RemoteAddress = "LocalSubnet")\n'
        '$ErrorActionPreference = "Stop"\n'
        '$config = Get-Content (Join-Path $PSScriptRoot "host.json") -Raw | ConvertFrom-Json\n'
        '$ruleName = "AgentKnowledgeMcp-" + $config.instance_id\n'
        'New-NetFirewallRule -Name $ruleName -DisplayName $ruleName -Direction Inbound -Action Allow '
        '-Protocol TCP -LocalAddress $config.host -LocalPort $config.port -RemoteAddress $RemoteAddress '
        '-Profile $Profile\n', encoding="utf-8")
    entry = {"id": "mcp-team-knowledge-remote", "name": "@deepseek-ai/dsh-mcp-client",
             "config": {"serverName": "team-knowledge-remote", "transport": "streamable-http",
                        "url": f"https://{address}:{port}/mcp", "headers": {"Authorization": "Bearer " + token}}}
    (client / "harness-entry.json").touch(mode=0o600)
    (client / "harness-entry.json").write_text(json.dumps(entry, indent=2) + "\n", encoding="utf-8")
    # JSON flow mappings are valid YAML, including Windows paths and header quoting.
    (client / "harness-entry.yaml").touch(mode=0o600)
    (client / "harness-entry.yaml").write_text("- " + json.dumps(entry) + "\n", encoding="utf-8")
    shutil.copyfile(root / "server-cert.pem", client / "host-cert.pem")
    source = Path(__file__).with_name("remote_probe.cjs")
    shutil.copyfile(source, client / "probe.cjs")
    (client / "Start-Harness.ps1").write_text(
        'param([Parameter(Mandatory=$true)][string]$HarnessExecutable, [string[]]$HarnessArguments)\n'
        '$ErrorActionPreference = "Stop"\n'
        '$env:NODE_EXTRA_CA_CERTS = Join-Path $PSScriptRoot "host-cert.pem"\n'
        '& $HarnessExecutable @HarnessArguments\n', encoding="utf-8")
    fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert((root / "server-cert.pem").read_text())).hexdigest()
    (client / "expected-host.json").write_text(json.dumps({"instance_id": config["instance_id"], "space_id": space_id,
                                                         "certificate_sha256": fingerprint}) + "\n", encoding="utf-8")
    return {"config": str(root / "host.json"), "client_bundle": str(client),
            "url": entry["config"]["url"], "instance_id": config["instance_id"],
            "mode": "read-only", "certificate_days": 14, "certificate_sha256": fingerprint}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("prepare", help="Prepare a fresh isolated host and client handoff")
    setup.add_argument("--destination", required=True)
    setup.add_argument("--host", required=True)
    setup.add_argument("--port", type=int, default=8765)
    setup.add_argument("--openssl", default="openssl")
    serve = commands.add_parser("serve", help="Run the read-only HTTPS endpoint in the foreground")
    serve.add_argument("--config", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "prepare":
            print(json.dumps(prepare(args.destination, args.host, args.port, args.openssl), indent=2))
        else:
            with load_server(args.config) as server:
                print(json.dumps({"listening": server.server_address, "mode": "read-only"}), flush=True)
                server.serve_forever(poll_interval=0.5)
        return 0
    except KeyboardInterrupt:
        return 0
    except (KnowledgeError, OSError, ValueError, KeyError, subprocess.SubprocessError):
        print("Remote setup failed; check config, host address, certificate, runtime and local permissions.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
