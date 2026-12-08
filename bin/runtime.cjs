"use strict";

const { spawnSync } = require("node:child_process");
const path = require("node:path");

const localBootstrap =
  "import json,runpy,sys;sys.path[:0]=json.loads(sys.argv.pop(1));runpy.run_module('agent_knowledge_local',run_name='__main__')";

function findPython(env = process.env, platform = process.platform, probe = spawnSync) {
  const candidates = env.AK_PYTHON
    ? [[env.AK_PYTHON]]
    : platform === "win32"
      ? [["py", "-3"], ["python3"], ["python"]]
      : [["python3"], ["python"]];
  for (const [command, ...prefix] of candidates) {
    const result = probe(command, [...prefix, "-I", "-c", "import sys;print('%d.%d' % sys.version_info[:2])"], {
      encoding: "utf8", timeout: 5000, windowsHide: true, env,
    });
    const version = /^(\d+)\.(\d+)\s*$/.exec(result.stdout || "");
    if (!result.error && result.status === 0 && version && Number(version[1]) === 3 && Number(version[2]) >= 12) {
      return { command, prefix, version: version[0].trim() };
    }
  }
  throw new Error("Python 3.12+ is required. Install Python and add it to PATH, or set AK_PYTHON to the Python executable path (without quotes or arguments in its value).");
}

function invocation(python, args, root = path.resolve(__dirname, ".."), moduleName = "agent_knowledge_local") {
  if (moduleName !== "agent_knowledge_local") {
    throw new Error(`Unsupported module: ${moduleName}`);
  }
  const paths = [
    path.join(root, "packages", "local-execution"),
    path.join(root, "packages", "shared-contracts"),
  ];
  return [python.command, [...python.prefix, "-I", "-c", localBootstrap, JSON.stringify(paths), ...args]];
}

module.exports = { findPython, invocation };
