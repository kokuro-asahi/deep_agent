// Backwards-compatible entry point for the React regression suite.
// First install dependencies with: cd frontend && npm ci
const { spawnSync } = require("node:child_process");
const path = require("node:path");
const result = spawnSync(process.platform === "win32" ? "npm.cmd" : "npm", ["test"], {
  cwd: path.join(__dirname, "../frontend"), stdio: "inherit",
});
if (result.error) console.error(result.error.message);
process.exit(result.status ?? 1);
