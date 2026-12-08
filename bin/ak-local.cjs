#!/usr/bin/env node
"use strict";

const { spawn, spawnSync } = require("node:child_process");
const { constants } = require("node:os");
const path = require("node:path");
const { findPython, invocation } = require("./runtime.cjs");

try {
  const python = findPython();
  const args = process.argv.slice(2);
  if (args.length === 1 && args[0] === "--check-runtime") {
    const git = spawnSync("git", ["--version"], { encoding: "utf8", timeout: 5000, windowsHide: true });
    if (git.error || git.status !== 0) {
      throw new Error("Git is required. Install Git and add it to PATH.");
    }
    console.error(`Python ${python.version}; ${git.stdout.trim()}. Local-execution runtime ready; no pip install is needed for SQLite mode.`);
  } else {
    const [command, parameters] = invocation(python, args, path.resolve(__dirname, ".."), "agent_knowledge_local");
    const child = spawn(command, parameters, { stdio: "inherit", windowsHide: true });
    const handlers = new Map();
    for (const signal of ["SIGINT", "SIGTERM"]) {
      const handler = () => child.kill(signal);
      handlers.set(signal, handler);
      process.on(signal, handler);
    }
    child.on("error", (error) => {
      console.error(`ak-local: ${error.message}`);
      process.exitCode = 1;
    });
    child.on("close", (code, signal) => {
      for (const [name, handler] of handlers) process.removeListener(name, handler);
      process.exitCode = code ?? (signal ? 128 + constants.signals[signal] : 1);
    });
  }
} catch (error) {
  console.error(`ak-local: ${error.message}`);
  process.exitCode = 1;
}
