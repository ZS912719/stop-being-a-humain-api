"use strict";

// A no-model second-device check using only Node's built-in HTTPS support.
const https = require("node:https");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const { X509Certificate } = require("node:crypto");
const root = __dirname;
const entry = JSON.parse(fs.readFileSync(path.join(root, "harness-entry.json"), "utf8"));
const expected = JSON.parse(fs.readFileSync(path.join(root, "expected-host.json"), "utf8"));
const ca = fs.readFileSync(path.join(root, "host-cert.pem"));
let sequence = 0;

function send(method, params = {}, notification = false, authenticated = true) {
  const message = { jsonrpc: "2.0", method, params };
  if (!notification) message.id = ++sequence;
  const data = JSON.stringify(message);
  return new Promise((resolve, reject) => {
    const request = https.request(entry.config.url, {
      method: "POST", ca, timeout: 10000,
      headers: { "Content-Type": "application/json", Accept: "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-06-18", "Content-Length": Buffer.byteLength(data),
        ...(authenticated ? entry.config.headers : {}) },
    }, (response) => {
      let body = "";
      response.setEncoding("utf8");
      response.on("data", (chunk) => { body += chunk; });
      response.on("end", () => {
        try { resolve({ status: response.statusCode, value: body ? JSON.parse(body) : null }); }
        catch { reject(new Error("Invalid host response")); }
      });
      response.on("error", reject);
    });
    request.on("timeout", () => request.destroy(new Error("Host connection timed out")));
    request.on("error", reject);
    request.end(data);
  });
}

async function main() {
  assert.equal(new X509Certificate(ca).fingerprint256.replaceAll(":", "").toLowerCase(), expected.certificate_sha256);
  assert.equal((await send("tools/list", {}, false, false)).status, 401);
  const initialized = await send("initialize", { protocolVersion: "2025-06-18", capabilities: {},
    clientInfo: { name: "two-device-probe", version: "0.1.0" } });
  assert.equal(initialized.status, 200);
  assert.equal(initialized.value.result.protocolVersion, "2025-06-18");
  assert.equal((await send("notifications/initialized", {}, true)).status, 202);
  const listed = await send("tools/list");
  assert.equal(listed.status, 200);
  const names = listed.value.result.tools.map((tool) => tool.name).sort();
  assert.deepEqual(names, ["impact", "search", "server_info"]);
  const infoReply = await send("tools/call", { name: "server_info", arguments: {} });
  assert.equal(infoReply.status, 200);
  assert.equal(infoReply.value.result.isError, false);
  const info = JSON.parse(infoReply.value.result.content[0].text);
  assert.equal(info.instance_id, expected.instance_id);
  assert.equal(info.space_id, expected.space_id);
  assert.equal(info.mode, "read-only");
  const searched = await send("tools/call", { name: "search", arguments: {
    space_id: info.space_id, commit: info.accepted_head, query: "",
  } });
  assert.equal(searched.status, 200);
  assert.equal(searched.value.result.isError, false);
  const denied = await send("tools/call", { name: "start_task", arguments: {} });
  assert.equal(denied.value.result.isError, true);
  console.log(JSON.stringify({ connected: true, url: entry.config.url, instance_id: info.instance_id,
    space_id: info.space_id, tools: names, accepted_head: info.accepted_head,
    tls_verified: true, unauthenticated_denied: true, writes_denied: true, model_calls: 0 }, null, 2));
}

main().catch(() => {
  console.error("Probe failed. Check host process, IP, port/firewall, certificate validity/trust and handoff files. No credentials were printed.");
  process.exitCode = 1;
});
