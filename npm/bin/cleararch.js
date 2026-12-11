#!/usr/bin/env node
// Runs the cleararch Python package shipped in this npm package. Needs Python 3.10+.
"use strict";
const { spawnSync } = require("child_process");
const path = require("path");

const root = path.resolve(__dirname, "..");
const candidates = process.platform === "win32"
  ? [["py", ["-3"]], ["python", []], ["python3", []]]
  : [["python3", []], ["python", []]];
const env = { ...process.env, PYTHONPATH: root + (process.env.PYTHONPATH ? path.delimiter + process.env.PYTHONPATH : "") };

for (const [cmd, pre] of candidates) {
  const probe = spawnSync(cmd, [...pre, "-c", "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"], { stdio: "ignore" });
  if (probe.status !== 0) continue;
  const r = spawnSync(cmd, [...pre, "-m", "cleararch", ...process.argv.slice(2)], { stdio: "inherit", env });
  process.exit(r.status === null ? 1 : r.status);
}
console.error("cleararch: Python 3.10 or newer is required (python3 not found).");
process.exit(1);
