# Two-device MCP discovery test

The host owns SQLite, the knowledge Git repository, authorization and execution. The second
device connects through Harness's `@deepseek-ai/dsh-mcp-client` using Streamable HTTP over TLS.
This first stage exposes exactly `server_info`, `search` and `impact`. It does not enable remote
development, mailbox workers, team mutations, review, grants or publication. No live database
is copied or synchronized. The existing stdio transport and local scheduler are unchanged.

## Prepare the host

Requirements: Python 3.12+, Git, and OpenSSL for a 14-day self-signed test certificate. Node.js
22+ is needed for the handoff probe, not the Python listener. Run from the source checkout:

```powershell
python -m agent_knowledge_local.remote prepare --destination .local/two-device-test --host HOST_IPV4
# If OpenSSL is not on PATH, append --openssl with the executable's path.
python -m agent_knowledge_local.remote serve --config .local/two-device-test/host.json
```

Alternatively run the generated `.local/two-device-test/Start-Host.ps1`; it pins the Python
executable and application location used during preparation, including paths with spaces. If
either moves, prepare again. The preparation receipt includes the certificate SHA-256 fingerprint
for independent comparison with the second device's `expected-host.json`.

Replace `HOST_IPV4` with this host's specific LAN or VPN IPv4 address reachable from the other
device. The listener binds that address, port 8765, and the exact `/mcp` path. It does not perform
mDNS, UDP broadcasts or automatic LAN scanning: "discover" means that a configured Harness
endpoint successfully initializes and lists MCP tools. Keep the terminal/process running and the
host awake. If the address changes or the certificate expires, stop the old process and prepare a
new destination/configuration. `prepare` refuses existing destinations, even after failed setup.

Preparation creates an isolated empty `two-device-test` space, its bare Git repository, a random
bearer token and a stable host-instance marker. The token maps only to the server-configured
`harness-device-2` principal with read access. A caller cannot supply a user, agent or operator
identity. Existing project databases and client/provider settings are untouched. An empty search
result is expected until knowledge is separately proposed, reviewed and published by an operator.

All generated data stays under ignored `.local/`. The host configuration uses paths relative to
itself, independent of the server's working directory and `AK_DATABASE_URL`. Preserve the host
directory and its filesystem permissions. Preparation restricts the new root to the current user
(plus SYSTEM/Administrators on Windows) before writing secrets; child files inherit this boundary.
Only send the `client/` subdirectory to the intended tester over
a trusted channel. It contains a bearer secret; never commit or post it. Never send `token.txt`,
the host configuration, database, knowledge repository or TLS private key separately.

## Permit the test connection on Windows

Inspect the active interface before making a firewall rule:

```powershell
Get-NetIPAddress -AddressFamily IPv4
Get-NetConnectionProfile
```

In an administrator PowerShell, create a rule limited to the test port, actual host IP and second
device IP. Use the actual active profile (`Private` or `Public`); do not reclassify the network:

```powershell
New-NetFirewallRule -DisplayName "Agent Knowledge MCP test" -Direction Inbound -Action Allow -Protocol TCP -LocalAddress HOST_IPV4 -LocalPort 8765 -RemoteAddress SECOND_DEVICE_IPV4 -Profile Public
```

The generated host-side `Enable-Firewall.ps1 -Profile Public -RemoteAddress SECOND_DEVICE_IPV4`
performs the same operation with the pinned host/port and an instance-specific rule name.
Omitting `-RemoteAddress` limits it to `LocalSubnet`. Its name is
`AgentKnowledgeMcp-INSTANCE_ID`; use that name when removing a generated rule. Run it as
administrator; the script does not elevate itself or change the network category.

If the second IP is not yet known, `LocalSubnet` can be used for an initial same-subnet test and
tightened afterwards. Firewall changes require local administration. Campus/guest Wi-Fi may
isolate clients even with this rule. In that case, use a mutually reachable private LAN or VPN,
regenerate the certificate for that address and keep firewall scope restricted. No router port
forwarding or public Internet exposure is required. Confirm reachability on the second device:

```powershell
Test-NetConnection HOST_IPV4 -Port 8765
```

## Configure Harness on the second device

Transfer `client/`, keeping all files together. This device needs Harness with the MCP client
plugin; it does not need this application, Python, SQLite or Git. Node.js is needed only to run
the independent probe:

```powershell
node ./client/probe.cjs
```

The probe pins `host-cert.pem`, validates the IP and certificate, initializes MCP, lists the three
tools, matches `instance_id`, reads the accepted head, performs an empty search and verifies that
unauthenticated calls and writes are denied. Success prints a JSON receipt without the secret.
This proves transport access from the device where it ran; it is not a Harness UI/model test.

Completely quit Harness first so that an existing process cannot retain its old TLS trust settings.
Start it with the supplied certificate added only to that process's trust:

```powershell
./client/Start-Harness.ps1 -HarnessExecutable YOUR_HARNESS_EXECUTABLE
# For a CLI executable that needs subcommands:
./client/Start-Harness.ps1 -HarnessExecutable YOUR_HARNESS_CLI -HarnessArguments tui
```

Alternatively set `NODE_EXTRA_CA_CERTS` to the absolute path of `host-cert.pem` before starting
Harness. This is Node's extra-CA mechanism; packaged hosts must retain/support it. If a particular
Desktop build ignores it, use that build's supported certificate trust configuration or CLI and
verify again. Never disable certificate verification (`NODE_TLS_REJECT_UNAUTHORIZED=0`). Verify
the certificate fingerprint with the host before trusting a handoff received by another channel.

Merge the single entry from `client/harness-entry.yaml` into the chosen Harness profile, or enter
the same fields through plugin settings. `harness-entry.json` holds the identical structured entry.
Preserve all unrelated profile entries and model/provider settings. The configuration is:

```yaml
- id: mcp-team-knowledge-remote
  name: '@deepseek-ai/dsh-mcp-client'
  config:
    serverName: team-knowledge-remote
    transport: streamable-http
    url: https://HOST_IPV4:8765/mcp
    headers:
      Authorization: 'Bearer YOUR_GENERATED_TEST_TOKEN'
```

Use the generated values, not the placeholders above. Reload the profile or restart Harness. In
its connected MCP/tool list, look for `mcp__team-knowledge-remote__server_info`, `search` and `impact`
under the same server prefix. If on-demand tool loading is enabled, use the server's loader to
load them. Calling `server_info` must return the marker from `client/expected-host.json`, the
`two-device-test` space and `read-only` mode. Protocol negotiation returns `2025-06-18`; the client
must support that revision. GET/SSE and session deletion intentionally return 405: this endpoint
uses stateless JSON POST responses, without server-push notifications or session IDs.

## Acceptance and cleanup

Record the second device's probe receipt, Harness version and observed tool discovery. First
stage passes only after Harness on the second device actually shows the remote tools and
`server_info` identifies the correct host. A host-only test is preparatory evidence, not that pass.
Model invocation is optional and separate. Investigate failures in this order: host process/IP,
TCP connectivity/firewall/client isolation, certificate trust/expiry, token/config and Harness
protocol/tool registration. HTTP 401 means missing/wrong token; 403 means an unsupported Origin
or Host header; 400 can mean an unsupported protocol; 405 on a browser GET is expected.

Stop the host with Ctrl+C (or stop the recorded host PID), remove only the test firewall rule and
remove this MCP profile entry when done. Discard the client handoff and rotate the token for a
new tester. Rotate by generating a fresh URL-safe secret of at least 32 characters, updating
`token.txt` and the client profile, then restarting the listener; old tokens stop working on restart.
Do not install a startup service for this initial test.

```powershell
Remove-NetFirewallRule -DisplayName "Agent Knowledge MCP test"
```

This transport centralizes execution on the host. It does not make the workstation lock a
distributed lock, implement remote worker recovery, or establish independently authenticated
human review. Those are later milestones before enabling remote collaborative writes.

References: [Harness MCP client configuration](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/mcp/mcp-client/README.md),
[MCP Streamable HTTP](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports),
[Node extra CA certificates](https://nodejs.org/api/cli.html#node_extra_ca_certsfile).
