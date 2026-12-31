// One-click setup: the extension is only a viewer, so a person who installs it alone has no
// `treering` program and no hook, and nothing is ever recorded. This finds out what is missing
// and, once the person agrees, installs it. Nothing here runs before they press the button.
const { execFile } = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");

const IS_WINDOWS = process.platform === "win32";
const STEP_TIMEOUT_MS = 10 * 60 * 1000; // uv may have to download Python too
// Never an older release that happens to resolve: the views read what this one writes.
const PACKAGE = "treering>=0.5.2";
// The full-screen dashboard needs windows-curses, which has no build for later versions.
const PYTHON = IS_WINDOWS ? ["--python", ">=3.11,<3.15"] : [];
const UV_DOCS = "https://docs.astral.sh/uv/getting-started/installation/";

function exeName(name) {
  return IS_WINDOWS ? `${name}.exe` : name;
}

function isFile(file) {
  try {
    return fs.statSync(file).isFile();
  } catch {
    return false;
  }
}

function pathDirs(env) {
  const key = Object.keys(env).find((k) => k.toUpperCase() === "PATH");
  // A relative entry would be looked up in whatever folder is open, so leave those out.
  return ((key && env[key]) || "").split(path.delimiter).filter((dir) => path.isAbsolute(dir));
}

function find(name, extra = []) {
  const dirs = [...pathDirs(process.env), path.join(os.homedir(), ".local", "bin"), ...extra];
  return dirs.map((dir) => path.join(dir, exeName(name))).find(isFile) || null;
}

function findUv() {
  // An editor started from the Dock or Start menu often lacks the folders a shell adds.
  const extra = [path.join(os.homedir(), ".cargo", "bin")];
  if (!IS_WINDOWS) extra.push("/opt/homebrew/bin", "/usr/local/bin");
  return find("uv", extra);
}

function mentionsTreering(file) {
  try {
    return /treering/i.test(fs.readFileSync(file, "utf8"));
  } catch {
    return false;
  }
}

function isAttached() {
  const home = os.homedir();
  const config = process.env.XDG_CONFIG_HOME || path.join(home, ".config");
  return [
    path.join(process.env.CLAUDE_CONFIG_DIR || path.join(home, ".claude"), "settings.json"),
    path.join(process.env.CODEX_HOME || path.join(home, ".codex"), "hooks.json"),
    path.join(home, ".cursor", "hooks.json"),
    path.join(config, "opencode", "plugins", "treering.ts"),
  ].some(mentionsTreering);
}

// "install": no program. "attach": the program is there but no agent runs it. null: nothing to do.
function missing(log) {
  const cli = find("treering");
  if (!cli && !find("uvx")) return "install";
  if (isFile(log)) return null;
  if (!cli) return "install";
  return isAttached() ? null : "attach";
}

function uvInstaller() {
  if (!IS_WINDOWS) return ["/bin/sh", ["-c", "curl -LsSf https://astral.sh/uv/install.sh | sh"]];
  const root = process.env.SystemRoot || "C:\\Windows";
  return [
    path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"),
    ["-NoProfile", "-ExecutionPolicy", "ByPass", "-Command", "irm https://astral.sh/uv/install.ps1 | iex"],
  ];
}

// Windows PowerShell cannot load its own modules with the module path of PowerShell 7, which an
// editor started from a PowerShell 7 terminal inherits. Without the variable it uses its own.
function withoutModulePath() {
  return Object.fromEntries(Object.entries(process.env).filter(([k]) => k.toUpperCase() !== "PSMODULEPATH"));
}

function withPath(dir) {
  const env = { ...process.env, PYTHONUTF8: "1", PYTHONIOENCODING: "utf-8" };
  const key = Object.keys(env).find((k) => k.toUpperCase() === "PATH") || "PATH";
  env[key] = [dir, env[key]].filter(Boolean).join(path.delimiter);
  return env;
}

// execFile throws, instead of calling back, for a program that is still being written.
function start(command, args, options, done) {
  try {
    return execFile(command, args, options, done);
  } catch (error) {
    done(error, "", "");
    return null;
  }
}

function run(command, args, log, env = process.env) {
  log(`> ${command} ${args.join(" ")}`);
  return new Promise((resolve) => {
    // Run from the home folder: an open project's files must not steer the install.
    const options = { cwd: os.homedir(), env, timeout: STEP_TIMEOUT_MS, maxBuffer: 32 * 1024 * 1024, windowsHide: true };
    const child = start(command, args, options, (error, stdout, stderr) => {
      const out = String(stdout || "");
      const err = String(stderr || "");
      if (out.trim()) log(out.trimEnd());
      if (err.trim()) log(err.trimEnd());
      if (error && !err.trim()) log(error.message);
      const lines = err.trim().split("\n");
      resolve({ ok: !error, out, why: lines[lines.length - 1] || (error ? error.message.split("\n")[0] : "") });
    });
    if (child && child.stdin) child.stdin.end();
  });
}

// Resolves { ok, out, why }. `customLog` is a log path the person set in their own settings.
async function setUp({ log, progress, customLog }) {
  let cli = find("treering");
  if (!cli) {
    let uv = findUv();
    if (!uv) {
      progress("installing uv");
      const [command, args] = uvInstaller();
      const done = await run(command, args, log, withoutModulePath());
      uv = findUv();
      if (!uv) return { ok: false, why: `could not install uv (${done.why || "not found afterwards"}). See ${UV_DOCS}` };
    }
    progress("installing treering");
    const installed = await run(uv, ["tool", "install", ...PYTHON, PACKAGE], log);
    if (!installed.ok) return { ok: false, why: `could not install treering: ${installed.why}` };
    const bin = await run(uv, ["tool", "dir", "--bin"], log);
    const placed = bin.ok ? path.join(bin.out.trim(), exeName("treering")) : "";
    cli = isFile(placed) ? placed : find("treering");
    if (!cli) return { ok: false, why: "treering was installed but could not be found" };
    // So `treering` also works in the person's own terminal. Setup does not depend on it.
    await run(uv, ["tool", "update-shell"], log);
  }
  progress("attaching to your agents");
  const args = ["init", "--no-sidebar", ...(customLog ? ["--log", customLog] : [])];
  const done = await run(cli, args, log, withPath(path.dirname(cli)));
  if (!done.ok) return { ok: false, why: done.why };
  return { ok: true, out: done.out };
}

module.exports = { find, findUv, isAttached, missing, setUp, start };
