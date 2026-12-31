const { execFile } = require("child_process");
const crypto = require("crypto");
const fs = require("fs");
const os = require("os");
const path = require("path");
const vscode = require("vscode");
const { readCalls, countStops } = require("./rings");
const S = require("./suggestions");
const setup = require("./setup");

const POLL_MS = 1000;
const COST_REFRESH_MS = 60000;

function logPath() {
  const configured = vscode.workspace.getConfiguration("treering").get("logPath");
  return configured || process.env.TREERING_LOG || path.join(os.homedir(), ".treering", "rings.jsonl");
}

function clock(ts) {
  const date = new Date(ts);
  if (Number.isNaN(date.getTime())) return "";
  const parts = [date.getHours(), date.getMinutes(), date.getSeconds()];
  return parts.map((part) => String(part).padStart(2, "0")).join(":");
}

class CallsProvider {
  constructor(flaggedOnly) {
    this.flaggedOnly = flaggedOnly;
    this.calls = [];
    this.emitter = new vscode.EventEmitter();
    this.onDidChangeTreeData = this.emitter.event;
  }

  update(calls) {
    this.calls = this.flaggedOnly ? calls.filter((call) => call.rule) : calls;
    this.emitter.fire();
  }

  getChildren() {
    return this.calls;
  }

  getTreeItem(call) {
    const item = new vscode.TreeItem(`${call.tool}  ${call.summary}`);
    const when = clock(call.ts);
    item.description = call.rule ? `${call.rule} (${call.outcome}) · ${when}` : `${when} · ${call.agent}`;
    item.tooltip = [
      `${call.tool}: ${call.summary}`,
      `agent: ${call.agent}   session: ${call.session}`,
      call.rule ? `rule: ${call.rule} (${call.outcome})` : `decision: ${call.outcome}`,
      `ring #${call.seq}   ${call.ts}`,
    ].join("\n");
    if (!call.rule) {
      item.iconPath = new vscode.ThemeIcon("circle-small");
      return item;
    }
    const denied = call.outcome.includes("deny");
    item.iconPath = new vscode.ThemeIcon(
      denied ? "error" : "warning",
      new vscode.ThemeColor(denied ? "list.errorForeground" : "list.warningForeground"),
    );
    return item;
  }
}

const BIG_OUTPUT_BYTES = 50000;

// What setup.missing() last found; the empty views offer the setup while it is set.
let setupNeeded = null;
const VIEW_OPTIONS = { enableScripts: true, enableCommandUris: ["treering.setup"] };

function emptyHtml(more = "") {
  if (!setupNeeded) return `<p class="empty">No sessions yet.${more}</p>`;
  const why =
    setupNeeded === "install"
      ? "Nothing is recorded yet: this sidebar needs the <code>treering</code> program, which is not installed."
      : "Nothing is recorded yet: <code>treering</code> is installed but not attached to an agent.";
  return `<p class="empty">${why}</p><p class="empty"><a href="command:treering.setup">Set up TreeRing</a></p>`;
}

function plural(count, noun) {
  return `${count} ${noun}${count === 1 ? "" : "s"}`;
}

const IS_WINDOWS = process.platform === "win32";

function treeringCommands() {
  // `uv tool install` puts treering.exe in ~/.local/bin on every platform, and that
  // folder is not always on the editor's PATH. execFile runs real executables only,
  // so on Windows name the .exe rather than a .cmd shim.
  const exe = IS_WINDOWS ? "treering.exe" : "treering";
  return [
    [exe, []],
    [path.join(os.homedir(), ".local", "bin", exe), []],
    [IS_WINDOWS ? "uvx.exe" : "uvx", ["treering"]],
  ];
}

// treering prints UTF-8 JSON; on Windows a pipe would otherwise use the ANSI code page.
const CHILD_ENV = { ...process.env, PYTHONUTF8: "1", PYTHONIOENCODING: "utf-8" };

function loadSummary(file) {
  return runTreering(["summary", file, "--json", "--last", "5"]);
}

function loadGraph(file) {
  return runTreering(["graph", file, "--json", "--last", "8"]);
}

function loadSuggestions(file) {
  return runTreering(["suggest", file, "--json"]);
}

// Run the CLI for an action a person asked for; resolves { ok, out, err }.
function runTreeringAction(args) {
  const attempt = (candidates, last) =>
    new Promise((resolve) => {
      if (!candidates.length) return resolve(last || { ok: false, out: "", err: "treering not found" });
      const [command, prefix] = candidates[0];
      execFile(command, [...prefix, ...args], { timeout: 30000 }, (error, stdout, stderr) => {
        if (error && error.code === "ENOENT") return resolve(attempt(candidates.slice(1), last));
        resolve({ ok: !error, out: String(stdout || ""), err: String(stderr || "") });
      });
    });
  return attempt(treeringCommands());
}

function loadInsights(file) {
  return runTreering(["insights", file, "--json", "--with-versions", "--last", "8"]);
}

async function openLocalFile(filePath) {
  if (!filePath || !vscode.Uri || !vscode.workspace || !vscode.window) return;
  try {
    const doc = await vscode.workspace.openTextDocument(vscode.Uri.file(filePath));
    await vscode.window.showTextDocument(doc, { preview: true });
  } catch {
    return;
  }
}

const EXEC_MAX_BUFFER = 32 * 1024 * 1024;

function runTreering(args) {
  const attempt = (candidates) =>
    new Promise((resolve) => {
      if (!candidates.length) return resolve(null);
      const [command, prefix] = candidates[0];
      execFile(
        command,
        [...prefix, ...args],
        { timeout: 15000, maxBuffer: EXEC_MAX_BUFFER, env: CHILD_ENV },
        (error, stdout) => {
          if (error) return resolve(attempt(candidates.slice(1)));
          try {
            resolve(JSON.parse(stdout));
          } catch {
            resolve(attempt(candidates.slice(1)));
          }
        }
      );
    });
  return attempt(treeringCommands());
}

const ROW = 24;
const LANES = [12, 32];
const LANE_COLORS = ["#4d9cff", "#c678dd"];
const LEVEL_COLORS = { ask: "#e5c07b", deny: "#e06c75" };
const WASTE_COLOR = "#d19a66";

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (ch) => `&#${ch.charCodeAt(0)};`);
}

function rowSvg(node, first, last, branchThrough) {
  const mid = ROW / 2;
  const parts = [];
  const line = (x, y1, y2, color) =>
    parts.push(`<line x1="${x}" y1="${y1}" x2="${x}" y2="${y2}" stroke="${color}" stroke-width="2"/>`);
  line(LANES[0], first ? mid : 0, last ? mid : ROW, LANE_COLORS[0]);
  if (branchThrough) line(LANES[1], 0, ROW, LANE_COLORS[1]);
  const curve = (d) => parts.push(`<path d="${d}" fill="none" stroke="${LANE_COLORS[1]}" stroke-width="2"/>`);
  if (node.kind === "open") curve(`M${LANES[0]} 0 C${LANES[0]} ${mid + 4}, ${LANES[1]} ${mid - 4}, ${LANES[1]} ${ROW}`);
  if (node.kind === "close") curve(`M${LANES[1]} 0 C${LANES[1]} ${mid + 4}, ${LANES[0]} ${mid - 4}, ${LANES[0]} ${ROW}`);
  const x = LANES[node.lane || 0];
  const bg = "var(--vscode-sideBar-background, #1e1e1e)";
  if (node.kind === "request") {
    parts.push(`<circle cx="${x}" cy="${mid}" r="6" fill="${LANE_COLORS[0]}" stroke="${bg}" stroke-width="2"/>`);
  } else if (node.kind === "call") {
    const lane = LANE_COLORS[node.lane || 0];
    if (node.level) {
      const color = LEVEL_COLORS[node.level];
      parts.push(`<circle cx="${x}" cy="${mid}" r="5.5" fill="${color}" stroke="${bg}" stroke-width="1.5"/>`);
      if (node.blocked) {
        parts.push(
          `<path d="M${x - 2.5} ${mid - 2.5} L${x + 2.5} ${mid + 2.5} M${x + 2.5} ${mid - 2.5} L${x - 2.5} ${mid + 2.5}" stroke="${bg}" stroke-width="1.8"/>`,
        );
      }
    } else {
      const stroke = node.ok === false ? LEVEL_COLORS.deny : lane;
      parts.push(`<circle cx="${x}" cy="${mid}" r="3.5" fill="${bg}" stroke="${stroke}" stroke-width="2"/>`);
    }
  }
  return `<svg width="46" height="${ROW}" viewBox="0 0 46 ${ROW}">${parts.join("")}</svg>`;
}

function modelsText(models) {
  return (models || []).map((m) => `${m.model} ${m.text}`.trim()).join(" · ");
}

function costChip(item) {
  if (!item.cost_text) return "";
  const usd = item.cost ? item.cost.usd : 0;
  const level = usd >= 5 ? "high" : usd >= 1 ? "mid" : "low";
  const title = item.cost?.note ? ` title="${escapeHtml(item.cost.note)}"` : "";
  return `<span class="cost ${level}"${title}>${escapeHtml(item.cost_text)}</span>`;
}

function changeBadges(changes) {
  if (!changes || !changes.length) return "";
  return changes
    .slice(0, 2)
    .map((c) => {
      const tip = [
        `${c.kind || "harness"} ${c.change || "updated"}: ${c.label}`,
        c.to_sha ? `#${c.to_sha}` : "",
        c.path || "",
        c.path ? "click to open" : "",
      ]
        .filter(Boolean)
        .join("\n");
      const open = c.path ? ` data-open="${escapeHtml(c.path)}"` : "";
      const cls = c.path ? "hchg link" : "hchg";
      return `<span class="${cls}"${open} title="${escapeHtml(tip)}">↻ ${escapeHtml(c.label)}</span>`;
    })
    .join("");
}

function rowText(node) {
  if (node.kind === "request") {
    const prompt = node.time ? `&ldquo;${escapeHtml(node.text)}&rdquo;` : "(earlier request, not recorded)";
    const wasted = node.waste && node.waste.length ? `<span class="wastechip">↯ ${node.waste.length}</span>` : "";
    const swap = node.switched ? `<span class="swap" title="model switched">⇄ ${escapeHtml(node.main_model)}</span>` : "";
    const chips =
      swap || wasted || node.cost_text ? `<span class="chips right">${swap}${wasted}${costChip(node)}</span>` : "";
    return `<span class="time">${escapeHtml(node.time)}</span><span class="prompt">${prompt}</span>${chips}`;
  }
  if (node.kind === "open" || node.kind === "more") {
    const used = modelsText(node.models);
    const tail = used ? `<span class="submodel">${escapeHtml(used)}</span>` : "";
    return `<span class="sub">${escapeHtml(node.text)}</span>${tail}`;
  }
  if (node.kind === "close") return "";
  const badges = [];
  if (node.level) badges.push(`<span class="badge ${node.level}">⚠ ${escapeHtml(node.rule)}</span>`);
  if (node.ok === false) badges.push('<span class="badge deny">✗ failed</span>');
  else if (node.ok && node.shell) badges.push('<span class="ok">✓</span>');
  if (node.waste && node.waste.length) {
    const more = node.waste.length > 1 ? ` +${node.waste.length - 1}` : "";
    badges.push(`<span class="badge waste">↯ ${escapeHtml(node.waste[0])}${more}</span>`);
  }
  return `<span class="tool">${escapeHtml(node.tool)}</span><span class="text">${escapeHtml(node.text)}</span>${badges.join("")}`;
}

const LOCK =
  '<svg class="lock" width="11" height="12" viewBox="0 0 11 12"><rect x="1" y="5" width="9" height="6.5" rx="1.2" fill="currentColor"/><path d="M3 5V3.5a2.5 2.5 0 0 1 5 0V5" fill="none" stroke="currentColor" stroke-width="1.4"/></svg>';
const UNLOCK =
  '<svg class="lock" width="11" height="12" viewBox="0 0 11 12"><rect x="1" y="5" width="9" height="6.5" rx="1.2" fill="currentColor"/><path d="M3 5V3.5a2.5 2.5 0 0 1 5 0" fill="none" stroke="currentColor" stroke-width="1.4"/></svg>';

function sealChip(session) {
  const integrity = session.integrity || {};
  if (integrity.chain_ok === false) {
    const tip = "The hash chain no longer matches: a ring was edited after it was written.";
    return `<span class="seal broken" title="${tip}">⚠ tampered at ring ${escapeHtml(integrity.tampered_at)}</span>`;
  }
  if (session.sealed) {
    const tip = "Every ring is hash-chained and sealed with a key that was destroyed afterwards. Edits show up in treering verify --key.";
    return `<span class="seal sealed" title="${tip}">${LOCK} sealed</span>`;
  }
  const tip = "Hash-chained but not sealed. Open a terminal yourself and run: treering seal";
  return `<span class="seal open" title="${tip}">${UNLOCK} unsealed</span>`;
}

function rowTip(node) {
  const lines = [];
  if (node.kind === "request") {
    if (!node.time && !node.cost_text) return "";
    if (node.time) {
      lines.push(`<div class="muted">request · ${escapeHtml(node.time)}</div>`, `<div>${escapeHtml(node.text)}</div>`);
    }
    if (node.cost_text) {
      const how = node.cost.note || (node.cost.exact ? "as counted by the agent itself" : "estimated");
      lines.push(`<div class="ask">cost ${escapeHtml(node.cost_text)} <span class="muted">${escapeHtml(how)}</span></div>`);
    }
    for (const used of node.models || []) {
      const note = node.switched && used.model === node.main_model ? " · switched to this model here" : "";
      lines.push(`<div class="modelline">model ${escapeHtml(`${used.model} ${used.text}`.trim())}<span class="muted">${note}</span></div>`);
    }
    for (const chg of node.context_changes || []) {
      const sha = chg.to_sha ? ` #${chg.to_sha}` : "";
      lines.push(`<div class="chgline">↻ ${escapeHtml(chg.kind)} ${escapeHtml(chg.label)}<span class="muted">${escapeHtml(sha)}</span></div>`);
    }
    if (node.cost_text) {
      if (node.cost.context) {
        lines.push(`<div class="muted">context re-read each turn: ${Math.round(node.cost.context / 1000)}k tokens</div>`);
      }
    }
    for (const waste of node.waste || []) lines.push(`<div class="wasteline">↯ waste: ${escapeHtml(waste)}</div>`);
  } else if (node.kind === "call") {
    const where = node.lane ? " · in subagent" : "";
    lines.push(`<div class="muted">${escapeHtml(node.tool)} · ${escapeHtml(node.time)}${where}</div>`);
    if (node.text) lines.push(`<code>${escapeHtml(node.text)}</code>`);
    if (node.level) {
      lines.push(`<div class="${node.level}">⚠ ${escapeHtml(node.rule)} — ${escapeHtml(node.outcome)}</div>`);
      if (node.why) lines.push(`<div class="muted">${escapeHtml(node.why)}</div>`);
    }
    if (node.ok === false) lines.push('<div class="deny">✗ failed</div>');
    else if (node.ok) lines.push('<div class="okc">✓ succeeded</div>');
    for (const waste of node.waste || []) lines.push(`<div class="wasteline">↯ waste: ${escapeHtml(waste)}</div>`);
    if (node.output_bytes >= BIG_OUTPUT_BYTES) {
      lines.push(`<div class="ask">large output: ${Math.round(node.output_bytes / 1000)} KB went into the conversation</div>`);
    }
  } else if (node.text) {
    lines.push(`<div>${escapeHtml(node.text)}</div>`);
    for (const used of node.models || []) {
      lines.push(`<div class="modelline">model ${escapeHtml(`${used.model} ${used.text}`.trim())}</div>`);
    }
  }
  if (lines.length && node.stored) {
    lines.push('<div class="muted ring">request text read from the agent\'s own history; it is not part of the sealed record</div>');
  }
  if (lines.length && node.seq !== undefined) {
    const state = node.sealed ? `${LOCK} sealed ring` : `${UNLOCK} unsealed ring`;
    lines.push(`<div class="muted ring">${state} #${node.seq} · ${escapeHtml(node.hash)}…</div>`);
  }
  return lines.length ? `<div class="tip">${lines.join("")}</div>` : "";
}

const LEGEND = `<div class="legend">
<span><i class="dot req"></i>your request</span><span><i class="dot call"></i>tool call</span>
<span><i class="dot ask"></i>flagged by a rule</span><span><i class="dot deny"></i>blocked or failed</span>
<span><i class="dot sub"></i>subagent</span><span><b class="wastemark">↯</b>waste</span>
<span><b class="costmark">$</b>cost</span></div>`;

const HARNESS_ICONS = { harness: "⚙", rule: "§", skill: "★", mcp: "◈" };

function harnessStrip(ctx) {
  const items = (ctx && ctx.items) || [];
  if (!items.length) return "";
  const pills = items.slice(0, 8).map((item) => {
    const icon = HARNESS_ICONS[item.kind] || "·";
    const ver = item.version ? `<b>${escapeHtml(item.version)}</b>` : "";
    const meta = [
      item.kind,
      item.scope,
      item.version ? `${item.version}${item.sha ? ` #${item.sha}` : ""}` : "",
      item.used ? "used in session" : "loaded",
      item.servers && item.servers.length ? item.servers.join(", ") : "",
      item.path || "",
      item.path ? "click to open" : "",
    ]
      .filter(Boolean)
      .join("\n");
    const cls = `hpill k-${escapeHtml(item.kind)}${item.used ? " used" : ""}${item.path ? " link" : ""}`;
    const open = item.path ? ` data-open="${escapeHtml(item.path)}"` : "";
    return `<span class="${cls}"${open} title="${escapeHtml(meta)}">${icon} ${escapeHtml(item.name)}${ver ? ` ${ver}` : ""}</span>`;
  });
  const more = items.length > 8 ? `<span class="hpill">+${items.length - 8}</span>` : "";
  return `<div class="hstrip">${pills.join("")}${more}</div>`;
}

function versionsSection(versions) {
  if (!versions || !versions.length) return "";
  const cards = versions.slice(0, 6).map((entry) => {
    const icon = HARNESS_ICONS[entry.kind] || "·";
    const open = entry.path ? ` data-open="${escapeHtml(entry.path)}"` : "";
    const titleTip = entry.path ? `${entry.path}\nclick to open` : entry.name;
    const cls = entry.path ? "vname link" : "vname";
    const rows = (entry.versions || []).map((v, idx) => {
      const sha = v.sha ? `<span class="vsha">#${escapeHtml(v.sha)}</span>` : "";
      const cost = v.cost_text
        ? `${escapeHtml(v.cost_text)}${v.avg_cost_text ? ` (${escapeHtml(v.avg_cost_text)}/req)` : ""}`
        : `${v.calls} calls`;
      const fric = v.friction_reqs ? ` · ⚡ ${v.friction_reqs}/${v.requests}` : " · ✓ 0 friction";
      let delta = "";
      if (v.cost_delta_pct !== null && v.cost_delta_pct !== undefined) {
        const down = v.cost_delta_pct < 0;
        const arrow = down ? "↓" : "↑";
        delta = `<span class="vdelta ${down ? "good" : "bad"}">${arrow}${Math.abs(v.cost_delta_pct)}%</span>`;
      }
      const latest = idx === 0 && (entry.versions || []).length > 1 ? " latest" : "";
      return `<div class="vrow${latest}"><span class="vtag">${escapeHtml(v.version)}</span>${sha}<span class="vstat">${v.requests} req · ${cost} · ${v.avg_calls}/req${fric}</span>${delta}</div>`;
    });
    const scopePart = entry.scope && entry.scope !== "call" ? entry.scope : "";
    const attrPart = entry.attribution || "";
    const scopeLabel = [scopePart, attrPart].filter(Boolean).join(" · ") || entry.kind;
    return `<div class="vitem"><div class="vhead"><span class="${cls}"${open} title="${escapeHtml(titleTip)}">${icon} ${escapeHtml(entry.name)}</span><span class="vscope">${escapeHtml(scopeLabel)}</span></div>${rows.join("")}</div>`;
  });
  const lead = `<span class="lead">${CHEVRON}<span class="when">HARNESS &amp; SKILL VERSIONS</span></span>`;
  const chip = `<span class="chips"><span class="vcount">${versions.length} tracked</span></span>`;
  return `<details class="sess vcard" data-id="ins:versions" open><summary class="session">${lead}${chip}</summary>${cards.join("")}</details>`;
}

const HARNESS_CSS = `
.chevbox { display: inline-flex; align-items: center; justify-content: center; width: 16px; height: 16px;
  border-radius: 4px; background: rgba(77, 156, 255, 0.16); color: #7dcfff; flex: none; }
.chev { flex: none; transition: transform 0.12s ease; }
details[open] > summary.session .chev { transform: rotate(90deg); }
details.sess > summary.session { margin: 5px 6px 3px 8px; padding: 4px 6px 4px 5px; gap: 5px; border-radius: 5px;
  background: rgba(255, 255, 255, 0.035); border-left: 2px solid rgba(77, 156, 255, 0.48); }
details.sess:not([open]) > summary.session { background: rgba(255, 255, 255, 0.02);
  border-left-color: rgba(125, 207, 255, 0.25); }
details.sess > summary.session:hover { background: var(--vscode-list-hoverBackground, rgba(255, 255, 255, 0.08)); }
details.sess > summary.session .when { font-size: 0.94em; font-weight: 600; color: var(--vscode-foreground, #e0e0e0);
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
details.sess:not([open]) > summary.session .when { opacity: 0.82; }
.hstrip { display: flex; flex-wrap: wrap; gap: 4px 5px; padding: 2px 10px 6px 14px; }
.hpill { display: inline-flex; align-items: center; gap: 3px; padding: 1px 6px; border-radius: 8px;
  font-size: 0.78em; color: var(--vscode-descriptionForeground, #b0b0b0);
  background: rgba(255, 255, 255, 0.04); border: 1px solid rgba(255, 255, 255, 0.12); }
.hpill b { color: var(--vscode-foreground, #e8e8e8); font-weight: 600; }
.hpill.k-harness { color: #7dcfff; border-color: rgba(125, 207, 255, 0.35); }
.hpill.k-rule { color: #4d9cff; border-color: rgba(77, 156, 255, 0.35); }
.hpill.k-skill { color: #e5c07b; border-color: rgba(229, 192, 123, 0.35); }
.hpill.k-mcp { color: #c678dd; border-color: rgba(198, 120, 221, 0.35); }
.hpill.used { background: rgba(229, 192, 123, 0.12); font-weight: 600; }
.hpill.link, .vname.link, .hchg.link { cursor: pointer; }
.hpill.link:hover, .hchg.link:hover { filter: brightness(1.2); text-decoration: underline; }
.hchg { flex: none; max-width: 14em; overflow: hidden; text-overflow: ellipsis; padding: 0 5px;
  border-radius: 8px; font-size: 0.8em; font-weight: 600; color: #98c379;
  background: rgba(152, 195, 121, 0.1); border: 1px solid rgba(152, 195, 121, 0.45); }
.hchgrow { display: flex; align-items: center; height: 20px; }
.hchgrow svg { flex: none; }
.hchgcell { display: flex; align-items: center; gap: 5px; min-width: 0; padding-right: 8px; }
.tip .chgline { color: #98c379; }
.vcard { border-bottom: 1px solid rgba(255, 255, 255, 0.08); padding-bottom: 4px; margin-bottom: 4px; }
.vcount { font-size: 0.82em; color: var(--vscode-descriptionForeground, #9d9d9d); }
.vitem { padding: 4px 10px 6px 14px; border-top: 1px solid rgba(255, 255, 255, 0.04); }
.vhead { display: flex; align-items: center; justify-content: space-between; gap: 6px; margin-bottom: 3px; }
.vname { font-weight: 600; font-size: 0.88em; color: #7dcfff; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.vname.link:hover { text-decoration: underline; }
.vscope { font-size: 0.76em; color: var(--vscode-descriptionForeground, #888); flex: none; }
.vrow { display: flex; align-items: center; gap: 5px; padding: 2px 0; font-size: 0.8em; white-space: nowrap; }
.vrow.latest { color: var(--vscode-foreground, #e8e8e8); }
.vtag { flex: none; padding: 0 5px; border-radius: 6px; font-weight: 600;
  color: #4d9cff; border: 1px solid rgba(77, 156, 255, 0.45); }
.vrow.latest .vtag { color: #98c379; border-color: rgba(152, 195, 121, 0.55); }
.vsha { flex: none; font-family: var(--vscode-editor-font-family, monospace); font-size: 0.9em;
  color: var(--vscode-descriptionForeground, #888); }
.vstat { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis;
  color: var(--vscode-descriptionForeground, #b0b0b0); }
.vdelta { flex: none; padding: 0 5px; border-radius: 6px; font-weight: 600; font-size: 0.92em; }
.vdelta.good { color: #98c379; border: 1px solid rgba(152, 195, 121, 0.5); }
.vdelta.bad { color: #e06c75; border: 1px solid rgba(224, 108, 117, 0.5); }
`;

function graphHtml(sessions, nonce) {
  const blocks = sessions.map((session, index) => {
    let branch = false;
    const rows = session.nodes.map((node, index) => {
      const through = branch && node.kind !== "open";
      if (node.kind === "open") branch = true;
      if (node.kind === "close") branch = false;
      const svg = rowSvg(node, index === 0, index === session.nodes.length - 1, through && node.kind !== "close");
      const wasteful = node.kind === "call" && node.waste && node.waste.length;
      const tint = node.kind === "call" && node.level ? ` flag-${node.level}` : wasteful ? " flag-waste" : "";
      const main = `<div class="row ${node.kind}${tint}">${svg}<div class="cell">${rowText(node)}</div>${rowTip(node)}</div>`;
      if (node.kind === "request" && node.context_changes && node.context_changes.length) {
        const lineSvg = `<svg width="46" height="20" viewBox="0 0 46 20"><line x1="${LANES[0]}" y1="0" x2="${LANES[0]}" y2="20" stroke="${LANE_COLORS[0]}" stroke-width="2"/></svg>`;
        return `${main}<div class="hchgrow">${lineSvg}<div class="hchgcell">${changeBadges(node.context_changes)}</div></div>`;
      }
      return main;
    });
    const used = session.models || [];
    const model =
      used.length > 1
        ? `<span class="model" title="${escapeHtml(modelsText(used))}">${used.length} models</span>`
        : session.model
          ? `<span class="model">${escapeHtml(session.model)}</span>`
          : "";
    const runs = session.model_runs || [];
    const breakdown =
      runs.length > 1
        ? `<div class="modelrow">${runs
            .map((r) => `<span class="mtag" style="${tone(modelColor(sessionModels(session).indexOf(r.model)))}"><i></i>${escapeHtml(r.model)} <b>${escapeHtml(runSpan(r))}</b></span>`)
            .join("")}</div>`
        : used.length > 1
          ? `<div class="modelrow">${used.map((m) => `<span>${escapeHtml(m.model)} <b>${escapeHtml(m.text)}</b></span>`).join("")}</div>`
          : "";
    const chips = `<span class="chips">${model}${costChip(session)}${sealChip(session)}</span>`;
    const when = `${escapeHtml(session.agent)} · ${timeSpan(session.start, session.end)}`;
    const lead = `<span class="lead">${CHEVRON}<span class="when">${when}</span></span>`;
    const title = `<summary class="session">${lead}${chips}</summary>`;
    const open = index === 0 ? " open" : "";
    const harness = harnessStrip(session.context);
    return `<details class="sess" data-id="${escapeHtml(session.run)}"${open}>${title}${breakdown}${harness}${rows.join("")}</details>`;
  });
  const body = blocks.length ? LEGEND + blocks.join("") : emptyHtml();
  return `<!DOCTYPE html><html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline';${nonce ? ` script-src 'nonce-${nonce}';` : ""}">
<style>
body { margin: 0; padding: 4px 0 110px; font-family: var(--vscode-font-family, -apple-system, sans-serif);
  font-size: var(--vscode-font-size, 13px); color: var(--vscode-foreground, #cccccc);
  background: var(--vscode-sideBar-background, #1e1e1e); }
.session { display: flex; justify-content: space-between; align-items: center; gap: 8px; padding: 10px 12px 4px; font-size: 0.85em; text-transform: uppercase; letter-spacing: 0.04em;
  color: var(--vscode-descriptionForeground, #9d9d9d); }
.row { position: relative; display: flex; align-items: center; height: ${ROW}px; white-space: nowrap; }
.row svg { flex: none; }
.cell { display: flex; align-items: center; gap: 8px; flex: 1 1 auto; min-width: 0; padding-right: 8px; }
.flag-ask { box-shadow: inset 3px 0 0 ${LEVEL_COLORS.ask}; background: rgba(229, 192, 123, 0.05); }
.flag-deny { box-shadow: inset 3px 0 0 ${LEVEL_COLORS.deny}; background: rgba(224, 108, 117, 0.07); }
.time { flex: none; color: var(--vscode-descriptionForeground, #9d9d9d); }
.prompt { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; font-weight: 600; }
.tool { flex: none; font-weight: 600; }
.text { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; opacity: 0.85; }
.sub { min-width: 0; overflow: hidden; text-overflow: ellipsis; font-style: italic; color: ${LANE_COLORS[1]}; }
.badge { flex: none; padding: 1px 6px; border-radius: 8px; font-size: 0.85em; }
.badge.ask { color: ${LEVEL_COLORS.ask}; border: 1px solid ${LEVEL_COLORS.ask}; }
.badge.deny { color: ${LEVEL_COLORS.deny}; border: 1px solid ${LEVEL_COLORS.deny}; }
.ok { flex: none; color: #98c379; }
.tip { display: none; position: absolute; left: 40px; right: 6px; top: ${ROW - 2}px; z-index: 10; padding: 6px 9px;
  white-space: normal; overflow-wrap: anywhere; line-height: 1.45; font-size: 0.92em; border-radius: 4px;
  color: var(--vscode-editorHoverWidget-foreground, #cccccc);
  background: var(--vscode-editorHoverWidget-background, #252526);
  border: 1px solid var(--vscode-editorHoverWidget-border, #454545); box-shadow: 0 2px 8px rgba(0, 0, 0, 0.35); }
.row:hover .tip { display: block; }
.tip code { display: block; margin: 3px 0; font-family: var(--vscode-editor-font-family, monospace); }
.tip .muted { color: var(--vscode-descriptionForeground, #9d9d9d); }
.tip .ask { color: ${LEVEL_COLORS.ask}; }
.tip .deny { color: ${LEVEL_COLORS.deny}; }
.tip .okc { color: #98c379; }
.seal { flex: none; display: inline-flex; align-items: center; gap: 4px; padding: 1px 7px; border-radius: 8px;
  text-transform: none; letter-spacing: 0; }
.seal.sealed { color: #98c379; border: 1px solid #98c379; }
.seal.open { color: var(--vscode-descriptionForeground, #9d9d9d); border: 1px dashed currentColor; }
.seal.broken { color: #1e1e1e; background: ${LEVEL_COLORS.deny}; font-weight: 600; }
.lock { vertical-align: -1px; }
.tip .ring { margin-top: 4px; }
.legend { display: flex; flex-wrap: wrap; gap: 4px 12px; padding: 6px 12px 2px; font-size: 0.82em;
  color: var(--vscode-descriptionForeground, #9d9d9d); }
.legend span { display: inline-flex; align-items: center; gap: 5px; white-space: nowrap; }
.dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; box-sizing: border-box; }
.dot.req { background: ${LANE_COLORS[0]}; }
.dot.call { border: 2px solid ${LANE_COLORS[0]}; }
.dot.ask { background: ${LEVEL_COLORS.ask}; }
.dot.deny { background: ${LEVEL_COLORS.deny}; }
.dot.sub { border: 2px solid ${LANE_COLORS[1]}; }
.chips { flex: none; display: inline-flex; align-items: center; gap: 6px; }
.model { flex: none; padding: 0 6px; border-radius: 8px; font-size: 0.82em;
  text-transform: none; letter-spacing: 0; color: ${LANE_COLORS[1]}; border: 1px solid ${LANE_COLORS[1]}; }
.chips.right { margin-left: auto; }
.swap { flex: none; max-width: 9em; overflow: hidden; text-overflow: ellipsis; font-size: 0.82em;
  color: ${LANE_COLORS[1]}; }
.submodel { flex: none; margin-left: 8px; font-size: 0.85em; color: ${LANE_COLORS[1]}; opacity: 0.85; }
.modelrow { display: flex; flex-wrap: wrap; gap: 2px 12px; padding: 0 12px 4px 34px; font-size: 0.85em;
  color: ${LANE_COLORS[1]}; }
.modelrow b { font-weight: 600; color: var(--vscode-foreground, #cccccc); }
.modelrow .mtag { display: inline-flex; align-items: center; gap: 4px; color: var(--c); }
.modelrow .mtag i { display: inline-block; width: 6px; height: 6px; border-radius: 50%; background: var(--c); }
.modelrow .mtag b { color: inherit; opacity: 0.8; font-weight: 500; }
body.vscode-light .modelrow .mtag { color: var(--cl); }
body.vscode-light .modelrow .mtag i { background: var(--cl); }
.tip .modelline { color: ${LANE_COLORS[1]}; }
.badge.waste, .wastechip, .wastemark, .tip .wasteline { color: ${WASTE_COLOR}; }
.badge.waste { border: 1px solid ${WASTE_COLOR}; }
.wastechip { flex: none; font-size: 0.85em; font-weight: 600; }
.costmark { color: var(--vscode-descriptionForeground, #9d9d9d); }
.flag-waste { box-shadow: inset 3px 0 0 ${WASTE_COLOR}; background: rgba(209, 154, 102, 0.05); }
.cost { flex: none; margin-left: auto; padding: 0 6px; border-radius: 8px; font-size: 0.85em;
  font-variant-numeric: tabular-nums; text-transform: none; letter-spacing: 0;
  color: var(--vscode-descriptionForeground, #9d9d9d); border: 1px solid currentColor; }
.cost.mid { color: ${LEVEL_COLORS.ask}; }
.cost.high { color: #1e1e1e; background: ${LEVEL_COLORS.deny}; border-color: ${LEVEL_COLORS.deny}; font-weight: 600; }
.empty { padding: 8px 12px; color: var(--vscode-descriptionForeground, #9d9d9d); }
summary.session { cursor: pointer; list-style: none; }
summary.session::-webkit-details-marker { display: none; }
.lead { display: inline-flex; align-items: center; gap: 4px; min-width: 0; }
.chev { flex: none; color: var(--vscode-foreground, #f0f0f0); opacity: 1; transition: transform 0.12s; }
summary.session .when { font-size: 1.08em; font-weight: 600; color: var(--vscode-foreground, #e0e0e0); }
details[open] > summary.session .chev { transform: rotate(90deg); }
summary.session { padding: 8px 10px 6px 2px; border-radius: 4px; }
summary.session:hover { background: var(--vscode-list-hoverBackground, rgba(255, 255, 255, 0.06)); }
details.sess:not([open]) > summary.session .when { opacity: 0.75; }
${HARNESS_CSS}
</style></head><body>${body}${nonce ? `<script nonce="${nonce}">${REMEMBER_OPEN}</script>` : ""}</body></html>`;
}

const CHEVRON =
  '<span class="chevbox"><svg class="chev" width="9" height="9" viewBox="0 0 10 10"><path d="M3 1.5L8 5L3 8.5Z" fill="currentColor"/></svg></span>';

const REMEMBER_OPEN = `
const api = acquireVsCodeApi();
const remembered = api.getState() || {};
for (const block of document.querySelectorAll("details.sess")) {
  if (block.dataset.id in remembered) block.open = remembered[block.dataset.id];
  block.addEventListener("toggle", () => {
    remembered[block.dataset.id] = block.open;
    api.setState(remembered);
  });
}
document.addEventListener("click", (e) => {
  const link = e.target.closest("[data-open]");
  if (!link) return;
  e.preventDefault();
  e.stopPropagation();
  api.postMessage({ type: "openFile", path: link.dataset.open });
});`;

function dayPrefix(ts) {
  const date = new Date(ts);
  if (Number.isNaN(date.getTime()) || date.toDateString() === new Date().toDateString()) return "";
  return `${date.getMonth() + 1}/${date.getDate()} `;
}

// "14:02–14:20" today, "12/9 14:02–14:20" on another day, and both dates when the
// span crosses midnight ("12/9 23:40–12/10 00:20").
function timeSpan(start, end) {
  const a = new Date(start);
  const b = new Date(end);
  const from = clock(start).slice(0, 5);
  const to = clock(end).slice(0, 5);
  if (Number.isNaN(a.getTime()) || Number.isNaN(b.getTime()) || a.toDateString() === b.toDateString()) {
    return `${dayPrefix(start)}${from === to ? from : `${from}–${to}`}`;
  }
  const day = (d) => `${d.getMonth() + 1}/${d.getDate()} `;
  return `${day(a)}${from}–${day(b)}${to}`;
}

function freshNonce() {
  return crypto.randomBytes(16).toString("hex");
}

const PHASE_ORDER = ["read", "edit", "run", "fail", "other"];
const PHASE_COLORS = {
  read: "#4d9cff",
  edit: "#98c379",
  run: "#7f848e",
  fail: "#e06c75",
  other: "#c678dd",
};
const INSIGHTS_LEGEND = `<div class="legend">
<span><i class="sw" style="background:${PHASE_COLORS.read}"></i>read</span>
<span><i class="sw" style="background:${PHASE_COLORS.edit}"></i>edit</span>
<span><i class="sw" style="background:${PHASE_COLORS.run}"></i>run</span>
<span><i class="sw" style="background:${PHASE_COLORS.fail}"></i>fail</span>
<span><i class="sw" style="background:${PHASE_COLORS.other}"></i>other</span>
<span><b class="fricmark">⚡</b>friction</span></div>`;

function modelLabel(model, effort) {
  if (!model) return "";
  if (!effort) return model;
  const parts = String(model).toLowerCase().replace(/_/g, "-").split("-");
  return parts.includes(String(effort).toLowerCase()) ? model : `${model} · ${effort}`;
}

function insightsTip(req) {
  const lines = [];
  if (req.prompt) {
    lines.push(`<div class="muted">request #${req.number}${req.time ? ` · ${escapeHtml(req.time)}` : ""}</div>`);
    lines.push(`<div>${escapeHtml(req.prompt)}</div>`);
  }
  if (req.cost_text) {
    lines.push(`<div class="ask">cost ${escapeHtml(req.cost_text)}</div>`);
    if (req.cost?.note) lines.push(`<div class="muted">${escapeHtml(req.cost.note)}</div>`);
  }
  const usedModels = req.models && req.models.length
    ? req.models
    : req.main_model
      ? [{ model: req.main_model, text: "" }]
      : [];
  for (const used of usedModels) {
    const label = used.model === req.main_model ? modelLabel(used.model, req.effort) : used.model;
    const note = req.switched && used.model === req.main_model ? " · switched to this model here" : "";
    lines.push(`<div class="modelline">model ${escapeHtml(`${label} ${used.text || ""}`.trim())}<span class="muted">${note}</span></div>`);
  }
  for (const chg of req.context_changes || []) {
    const sha = chg.to_sha ? ` #${chg.to_sha}` : "";
    lines.push(`<div class="chgline">↻ ${escapeHtml(chg.kind)} ${escapeHtml(chg.label)}<span class="muted">${escapeHtml(sha)}</span></div>`);
  }
  const mix = PHASE_ORDER.filter((k) => req.phases && req.phases[k])
    .map((k) => `${k} ${req.phases[k]} (${req.pct ? req.pct[k] : 0}%)`)
    .join(" · ");
  if (mix) lines.push(`<div class="muted">${escapeHtml(mix)}</div>`);
  for (const f of req.friction || []) {
    const cls = f.severity === "high" ? "deny" : "ask";
    lines.push(`<div class="${cls}">⚡ ${escapeHtml(f.label)} — ${escapeHtml(f.detail)}</div>`);
    if (f.hint) lines.push(`<div class="muted">→ ${escapeHtml(f.hint)}</div>`);
  }
  return lines.length ? `<div class="tip">${lines.join("")}</div>` : "";
}

function insightsHtml(payload, nonce) {
  const sessions = Array.isArray(payload) ? payload : (payload && payload.sessions) || [];
  const versions = Array.isArray(payload) ? [] : (payload && payload.versions) || [];
  const blocks = sessions.map((session, index) => {
    const fEntries = Object.entries(session.friction_counts || {});
    const fChip = fEntries.length
      ? `<span class="fricchip">⚡ ${escapeHtml(fEntries.slice(0, 2).map(([k, n]) => `${k} ${n}`).join(" · "))}</span>`
      : "";
    const chips = `<span class="chips">${fChip}${costChip(session)}</span>`;
    const when = `${escapeHtml(session.agent)} · ${timeSpan(session.start, session.end)}`;
    const lead = `<span class="lead">${CHEVRON}<span class="when">${when}</span></span>`;
    const title = `<summary class="session">${lead}${chips}</summary>`;
    const harness = harnessStrip(session.context);
    const reqs = (session.requests || []).map((req) => {
      const prompt = req.prompt ? `&ldquo;${escapeHtml(req.prompt)}&rdquo;` : "(earlier request, not recorded)";
      const mText = modelLabel(req.main_model, req.effort);
      const modelBadge = mText
        ? req.switched
          ? `<span class="swap" title="model switched: ${escapeHtml(mText)}">⇄ ${escapeHtml(mText)}</span>`
          : `<span class="mtag" title="${escapeHtml(mText)}">${escapeHtml(mText)}</span>`
        : "";
      const chg = changeBadges(req.context_changes);
      const total = (req.phases && req.phases.total) || 0;
      const segs = total
        ? PHASE_ORDER.filter((k) => req.phases[k] > 0)
            .map((k) => `<i style="flex:${req.phases[k]};background:${PHASE_COLORS[k]}"></i>`)
            .join("")
        : "";
      const counts = total
        ? PHASE_ORDER.filter((k) => req.phases[k] > 0)
            .map((k) => `${k} ${req.phases[k]}`)
            .join(" · ")
        : "0 calls";
      const fric = (req.friction || [])
        .map((f) => `<span class="badge ${f.severity === "high" ? "deny" : "ask"}">⚡ ${escapeHtml(f.label)}</span>`)
        .join("");
      const hasHigh = (req.friction || []).some((f) => f.severity === "high");
      const tint = hasHigh ? " flag-deny" : (req.friction || []).length ? " flag-ask" : "";
      return `<div class="icard${tint}">
        <div class="ihead"><span class="num">${req.number}.</span><span class="prompt">${prompt}</span><span class="chips right">${chg}${costChip(req)}</span></div>
        <div class="ibarrow"><div class="ibar">${segs}</div><span class="icounts">${escapeHtml(counts)}</span>${modelBadge}</div>
        ${fric ? `<div class="ifric">${fric}</div>` : ""}
        ${insightsTip(req)}
      </div>`;
    });
    const open = index === 0 ? " open" : "";
    return `<details class="sess" data-id="ins:${escapeHtml(session.run)}"${open}>${title}${harness}${reqs.join("")}</details>`;
  });
  const vBlock = versionsSection(versions);
  const body = blocks.length ? INSIGHTS_LEGEND + vBlock + blocks.join("") : emptyHtml();
  return `<!DOCTYPE html><html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline';${nonce ? ` script-src 'nonce-${nonce}';` : ""}">
<style>
body { margin: 0; padding: 4px 0 110px; font-family: var(--vscode-font-family, -apple-system, sans-serif);
  font-size: var(--vscode-font-size, 13px); color: var(--vscode-foreground, #cccccc);
  background: var(--vscode-sideBar-background, #1e1e1e); }
.legend { display: flex; flex-wrap: wrap; gap: 4px 12px; padding: 6px 12px 4px; font-size: 0.82em;
  color: var(--vscode-descriptionForeground, #9d9d9d); }
.legend span { display: inline-flex; align-items: center; gap: 5px; white-space: nowrap; }
.sw { display: inline-block; width: 10px; height: 7px; border-radius: 2px; }
.fricmark, .fricchip { color: ${LEVEL_COLORS.ask}; }
.fricchip { flex: none; font-size: 0.82em; text-transform: none; letter-spacing: 0; }
summary.session { display: flex; justify-content: space-between; align-items: center; gap: 8px; padding: 8px 10px 6px 2px;
  cursor: pointer; list-style: none; border-radius: 4px; color: var(--vscode-descriptionForeground, #9d9d9d); font-size: 0.85em; }
summary.session::-webkit-details-marker { display: none; }
summary.session:hover { background: var(--vscode-list-hoverBackground, rgba(255, 255, 255, 0.06)); }
.lead { display: inline-flex; align-items: center; gap: 4px; min-width: 0; }
.chev { flex: none; color: var(--vscode-foreground, #f0f0f0); transition: transform 0.12s; }
summary.session .when { font-size: 1.08em; font-weight: 600; color: var(--vscode-foreground, #e0e0e0); }
details[open] > summary.session .chev { transform: rotate(90deg); }
.chips { flex: none; display: inline-flex; align-items: center; gap: 6px; }
.chips.right { margin-left: auto; }
.cost { flex: none; padding: 0 6px; border-radius: 8px; font-size: 0.85em; font-variant-numeric: tabular-nums;
  color: var(--vscode-descriptionForeground, #9d9d9d); border: 1px solid currentColor; }
.cost.mid { color: ${LEVEL_COLORS.ask}; }
.cost.high { color: #1e1e1e; background: ${LEVEL_COLORS.deny}; border-color: ${LEVEL_COLORS.deny}; font-weight: 600; }
.swap { flex: none; margin-left: 6px; max-width: 16em; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 0.82em; color: ${LANE_COLORS[1]}; }
.mtag { flex: none; margin-left: 6px; max-width: 16em; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 0.82em; color: ${LANE_COLORS[1]}; opacity: 0.85; }
.tip .modelline { color: ${LANE_COLORS[1]}; }
.icard { position: relative; padding: 6px 10px 7px 14px; border-bottom: 1px solid rgba(255, 255, 255, 0.04); }
.flag-ask { box-shadow: inset 3px 0 0 ${LEVEL_COLORS.ask}; background: rgba(229, 192, 123, 0.04); }
.flag-deny { box-shadow: inset 3px 0 0 ${LEVEL_COLORS.deny}; background: rgba(224, 108, 117, 0.06); }
.ihead { display: flex; align-items: center; gap: 6px; white-space: nowrap; }
.num { flex: none; color: ${LANE_COLORS[0]}; font-weight: 600; }
.prompt { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; font-weight: 600; }
.ibarrow { display: flex; align-items: center; gap: 8px; margin-top: 5px; }
.ibar { display: flex; flex: 0 0 110px; height: 8px; border-radius: 4px; overflow: hidden; background: rgba(255, 255, 255, 0.07); gap: 1px; }
.ibar i { display: block; height: 100%; min-width: 3px; }
.icounts { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 0.84em;
  color: var(--vscode-descriptionForeground, #9d9d9d); }
.ifric { display: flex; flex-wrap: wrap; gap: 4px 6px; margin-top: 5px; }
.badge { flex: none; padding: 1px 6px; border-radius: 8px; font-size: 0.82em; }
.badge.ask { color: ${LEVEL_COLORS.ask}; border: 1px solid ${LEVEL_COLORS.ask}; }
.badge.deny { color: ${LEVEL_COLORS.deny}; border: 1px solid ${LEVEL_COLORS.deny}; }
.tip { display: none; position: absolute; left: 14px; right: 8px; top: calc(100% - 2px); z-index: 10; padding: 6px 9px;
  white-space: normal; overflow-wrap: anywhere; line-height: 1.45; font-size: 0.9em; border-radius: 4px;
  color: var(--vscode-editorHoverWidget-foreground, #cccccc);
  background: var(--vscode-editorHoverWidget-background, #252526);
  border: 1px solid var(--vscode-editorHoverWidget-border, #454545); box-shadow: 0 2px 8px rgba(0, 0, 0, 0.35); }
.icard:hover .tip { display: block; }
.tip .muted { color: var(--vscode-descriptionForeground, #9d9d9d); }
.tip .ask { color: ${LEVEL_COLORS.ask}; }
.tip .deny { color: ${LEVEL_COLORS.deny}; }
.empty { padding: 8px 12px; color: var(--vscode-descriptionForeground, #9d9d9d); }
${HARNESS_CSS}
</style></head><body>${body}${nonce ? `<script nonce="${nonce}">${REMEMBER_OPEN}</script>` : ""}</body></html>`;
}

class InsightsViewProvider {
  constructor() {
    this.payload = { sessions: [], versions: [] };
    this.view = null;
  }

  resolveWebviewView(view) {
    this.view = view;
    view.webview.options = VIEW_OPTIONS;
    view.webview.onDidReceiveMessage((msg) => {
      if (msg && msg.type === "openFile") openLocalFile(msg.path);
    });
    view.webview.html = insightsHtml(this.payload, freshNonce());
  }

  update(payload) {
    this.payload = payload || { sessions: [], versions: [] };
    if (this.view) this.view.webview.html = insightsHtml(this.payload, freshNonce());
  }
}

class GraphViewProvider {
  constructor() {
    this.sessions = [];
    this.view = null;
  }

  resolveWebviewView(view) {
    this.view = view;
    view.webview.options = VIEW_OPTIONS;
    view.webview.onDidReceiveMessage((msg) => {
      if (msg && msg.type === "openFile") openLocalFile(msg.path);
    });
    view.webview.html = graphHtml(this.sessions, freshNonce());
  }

  update(sessions) {
    this.sessions = sessions;
    if (this.view) this.view.webview.html = graphHtml(sessions, freshNonce());
  }
}

const FILES_SHOWN = 30;

function splitPath(path) {
  const cut = path.replace(/\/+$/, "").lastIndexOf("/");
  return cut < 0 ? { dir: "", base: path } : { dir: path.slice(0, cut), base: path.slice(cut + 1) };
}

function fileLabels(files) {
  const seen = {};
  for (const f of files) {
    const { base } = splitPath(f.path);
    seen[base] = (seen[base] || 0) + 1;
  }
  return files.map((f) => {
    const { dir, base } = splitPath(f.path);
    if (seen[base] < 2 || !dir) return base;
    return `${dir.slice(dir.lastIndexOf("/") + 1)}/${base}`;
  });
}

function sessionModels(session) {
  const seen = [];
  for (const run of session.model_runs || []) if (!seen.includes(run.model)) seen.push(run.model);
  return seen;
}

function runSpan(run) {
  const requests = run.first === run.last ? `#${run.first}` : `#${run.first}–${run.last}`;
  return `${requests} · ${timeSpan(run.start, run.end)}`;
}

const PASTEL = {
  read: ["#8ec5ff", "#2b6cb0"],
  edit: ["#a6e3a1", "#2f7d32"],
  models: [
    ["#c9b6ff", "#6b4fbb"],
    ["#ffb3c7", "#b4416b"],
    ["#f9d29b", "#a3620a"],
    ["#9fe0d0", "#1f7a66"],
    ["#b8d4ff", "#3a5fa8"],
  ],
};

function modelColor(index) {
  return PASTEL.models[index % PASTEL.models.length];
}

function tone(pair) {
  return `--c:${pair[0]};--cl:${pair[1]}`;
}

function fileRow(file, label, palette, multi) {
  const chips = [];
  if (file.reads) {
    const across = file.requests > 1 ? `<span class="dim"> · ${file.requests} req</span>` : "";
    chips.push(`<span class="pill" style="${tone(PASTEL.read)}">read ${file.reads}${across}</span>`);
  }
  if (file.edits) chips.push(`<span class="pill" style="${tone(PASTEL.edit)}">edit ${file.edits}</span>`);
  if (file.shell) chips.push(`<span class="pill sh">sh</span>`);
  const open = file.full && (file.full.startsWith("/") || /^[A-Za-z]:/.test(file.full)) ? file.full : "";
  const tip = [file.full || file.path];
  if (file.reads) tip.push(`read ${file.reads}× in ${plural(file.requests, "request")}`);
  if (file.edits) tip.push(`edited ${file.edits}×`);
  if (file.shell) tip.push(`${file.shell} of these seen in shell commands (best guess)`);
  for (const m of file.models || []) tip.push(`${m.model}: ${plural(m.calls, "call")}`);
  const name = `<span class="fname"${open ? ` data-open="${escapeHtml(open)}"` : ""}>${escapeHtml(label)}</span>`;
  let models = "";
  if (multi && (file.models || []).length) {
    const parts = file.models.map(
      (m) =>
        `<span class="mtag" style="${tone(palette[m.model] || modelColor(0))}"><i></i>${escapeHtml(m.model)} <b>${m.calls}</b></span>`,
    );
    models = `<div class="fmodels">${parts.join("")}</div>`;
  }
  return `<div class="frow" title="${escapeHtml(tip.join("\n"))}"><div class="fline">${name}<span class="pills">${chips.join("")}</span></div>${models}</div>`;
}

function filesHtml(sessions, nonce) {
  const blocks = sessions.map((session, index) => {
    const files = session.files || [];
    const models = sessionModels(session);
    const palette = {};
    models.forEach((model, i) => (palette[model] = modelColor(i)));
    const multi = models.length > 1;
    const inside = files.filter((f) => !f.outside);
    const outside = files.filter((f) => f.outside);
    const labels = fileLabels(inside);
    const rows = inside.slice(0, FILES_SHOWN).map((f, i) => fileRow(f, labels[i], palette, multi));
    if (inside.length > FILES_SHOWN) rows.push(`<div class="more">+${inside.length - FILES_SHOWN} more files</div>`);
    if (outside.length) {
      const outRows = outside.slice(0, FILES_SHOWN).map((f) => fileRow(f, f.path, palette, multi));
      if (outside.length > FILES_SHOWN) outRows.push(`<div class="more">+${outside.length - FILES_SHOWN} more files</div>`);
      rows.push(
        `<details class="outside"><summary class="more">${CHEVRON}outside the project · ${plural(outside.length, "file")}</summary>${outRows.join("")}</details>`,
      );
    }
    if (!files.length) {
      const ran = session.shell_calls || 0;
      rows.push(
        ran
          ? `<div class="more">no file tools used · ${plural(ran, "shell command")}; files changed inside scripts aren't visible</div>`
          : '<div class="more">no files read or edited</div>',
      );
    }
    const tags = models
      .map((m) => `<span class="mtag" style="${tone(palette[m])}"><i></i>${escapeHtml(m)}</span>`)
      .join("");
    const runTip = (session.model_runs || []).map((r) => `${r.model}  ${runSpan(r)}`).join("\n");
    const when = `${escapeHtml(session.agent)} · ${timeSpan(session.start, session.end)}`;
    const lead = `<span class="lead">${CHEVRON}<span class="when">${when}</span></span>`;
    const count = `<span class="count">${plural(inside.length, "file")}${outside.length ? ` +${outside.length}` : ""}</span>`;
    const title = `<summary class="session" title="${escapeHtml(runTip)}">${lead}${count}</summary>`;
    const modelLine = tags ? `<div class="smodels">${tags}</div>` : "";
    const open = index === 0 ? " open" : "";
    return `<details class="sess" data-id="${escapeHtml(session.run)}"${open}>${title}${modelLine}${rows.join("")}</details>`;
  });
  const body = blocks.length
    ? blocks.join("")
    : emptyHtml(" Each session lists the files the agent read and edited, most read first, counted across all its requests.");
  return `<!DOCTYPE html><html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline';${nonce ? ` script-src 'nonce-${nonce}';` : ""}">
<style>
body { margin: 0; padding: 2px 0 40px; font-family: var(--vscode-font-family, -apple-system, sans-serif);
  font-size: var(--vscode-font-size, 13px); color: var(--vscode-foreground, #cccccc);
  background: var(--vscode-sideBar-background, #1e1e1e); }
.empty, .more { padding: 4px 12px 4px 28px; font-size: 0.85em; color: var(--vscode-descriptionForeground, #9d9d9d); }
summary.session { display: flex; justify-content: space-between; align-items: center; gap: 8px; cursor: pointer;
  list-style: none; padding: 7px 10px 4px 2px; border-radius: 4px; }
summary.session::-webkit-details-marker { display: none; }
summary.session:hover { background: var(--vscode-list-hoverBackground, rgba(255, 255, 255, 0.06)); }
.lead { display: inline-flex; align-items: center; gap: 4px; min-width: 0; overflow: hidden; }
.chevbox { display: inline-flex; width: 16px; justify-content: center; }
.chev { flex: none; transition: transform 0.12s; }
details[open] > summary.session .chev { transform: rotate(90deg); }
.when { font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
details.sess:not([open]) > summary.session .when { opacity: 0.75; }
.count { flex: none; font-size: 0.85em; color: var(--vscode-descriptionForeground, #9d9d9d); }
.smodels, .fmodels { display: flex; flex-wrap: wrap; gap: 2px 8px; }
.smodels { padding: 0 10px 6px 24px; }
.frow { margin: 0 8px 3px 20px; padding: 4px 8px; border-radius: 5px;
  background: rgba(255, 255, 255, 0.035); border: 1px solid rgba(255, 255, 255, 0.05); }
.frow:nth-of-type(even) { background: rgba(255, 255, 255, 0.055); }
.frow:hover { background: var(--vscode-list-hoverBackground, rgba(255, 255, 255, 0.09)); }
body.vscode-light .frow { background: rgba(0, 0, 0, 0.03); border-color: rgba(0, 0, 0, 0.06); }
body.vscode-light .frow:nth-of-type(even) { background: rgba(0, 0, 0, 0.05); }
details.outside > summary { list-style: none; cursor: pointer; display: flex; align-items: center; gap: 2px; }
details.outside > summary::-webkit-details-marker { display: none; }
details.outside[open] > summary .chev { transform: rotate(90deg); }
details.outside .frow { opacity: 0.75; }
details.sess + details.sess { border-top: 1px solid rgba(128, 128, 128, 0.18); }
.fline { display: flex; align-items: center; gap: 8px; min-width: 0; }
.fname { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.fname[data-open] { cursor: pointer; }
.fname[data-open]:hover { text-decoration: underline; }
.pills { flex: none; display: inline-flex; gap: 4px; }
.pill { padding: 0 6px; border-radius: 8px; font-size: 0.8em; line-height: 1.6; white-space: nowrap;
  font-variant-numeric: tabular-nums; color: var(--c);
  background: color-mix(in srgb, var(--c) 16%, transparent); }
.pill .dim { opacity: 0.75; }
.pill.sh { color: var(--vscode-descriptionForeground, #9d9d9d); background: rgba(128, 128, 128, 0.16);
  font-family: var(--vscode-editor-font-family, monospace); }
.fmodels { padding: 1px 0 0 10px; }
.mtag { display: inline-flex; align-items: center; gap: 4px; font-size: 0.78em; white-space: nowrap; color: var(--c); }
.mtag i { display: inline-block; width: 6px; height: 6px; border-radius: 50%; background: var(--c); }
.mtag b { font-weight: 600; font-variant-numeric: tabular-nums; }
body.vscode-light .pill, body.vscode-light .mtag { color: var(--cl); }
body.vscode-light .pill { background: color-mix(in srgb, var(--cl) 12%, transparent); }
body.vscode-light .mtag i { background: var(--cl); }
</style></head><body>${body}${nonce ? `<script nonce="${nonce}">${REMEMBER_OPEN}</script>` : ""}</body></html>`;
}

class FilesViewProvider {
  constructor() {
    this.sessions = [];
    this.view = null;
  }

  resolveWebviewView(view) {
    this.view = view;
    view.webview.options = VIEW_OPTIONS;
    view.webview.onDidReceiveMessage((msg) => {
      if (msg && msg.type === "openFile") openLocalFile(msg.path);
    });
    view.webview.html = filesHtml(this.sessions, freshNonce());
  }

  update(sessions) {
    this.sessions = sessions;
    if (this.view) this.view.webview.html = filesHtml(sessions, freshNonce());
  }
}

class SuggestionsViewProvider {
  constructor(context) {
    this.context = context;
    this.data = { suggestions: [] };
    this.view = null;
    this.fresh = new Set(context.globalState.get("treering.suggest.unseen", []));
    this.docs = new Map();
    this.onApplied = () => {};
  }

  resolveWebviewView(view) {
    this.view = view;
    view.webview.options = { enableScripts: true };
    view.webview.onDidReceiveMessage((msg) => this.handle(msg));
    view.onDidChangeVisibility(() => {
      if (view.visible) this.markSeen();
    });
    this.render();
    if (view.visible) setTimeout(() => this.markSeen(), 4000);
  }

  render() {
    if (!this.view) return;
    this.view.webview.html = S.suggestionsHtml(this.data, freshNonce(), this.fresh);
    const n = this.data.off ? 0 : this.fresh.size;
    this.view.badge = n ? { value: n, tooltip: `${n} new suggestion${n === 1 ? "" : "s"}` } : undefined;
  }

  // Seen once the view has been open for a moment: the "new" marks and the badge go.
  markSeen() {
    if (!this.fresh.size) return;
    setTimeout(() => {
      if (!this.view || !this.view.visible) return;
      this.fresh.clear();
      this.context.globalState.update("treering.suggest.unseen", []);
      this.render();
    }, 4000);
  }

  update(data, ids) {
    this.data = data || { suggestions: [] };
    const live = new Set(this.data.suggestions.map((s) => s.id));
    for (const id of ids || []) this.fresh.add(id);
    for (const id of [...this.fresh]) if (!live.has(id)) this.fresh.delete(id);
    this.context.globalState.update("treering.suggest.unseen", [...this.fresh]);
    this.render();
  }

  find(id) {
    return this.data.suggestions.find((s) => s.id === id);
  }

  provideTextDocumentContent(uri) {
    return this.docs.get(uri.path) || "";
  }

  async showDiff(s) {
    const name = path.basename(s.target || `${s.name}.md`);
    const right = vscode.Uri.from({ scheme: S.SCHEME, path: `/${s.id}/${name}` });
    this.docs.set(right.path, S.proposedText(s));
    let left;
    if (s.target && fs.existsSync(s.target)) {
      left = vscode.Uri.file(s.target);
    } else {
      left = vscode.Uri.from({ scheme: S.SCHEME, path: `/${s.id}/empty/${name}` });
      this.docs.set(left.path, "");
    }
    await vscode.commands.executeCommand("vscode.diff", left, right, `${name}: TreeRing suggestion ${s.id}`);
    if (s.kind === "hook" || s.kind === "rule") await this.showSnippets(s);
  }

  async showSnippets(s) {
    const doc = await vscode.workspace.openTextDocument({ content: S.snippetsText(s), language: "markdown" });
    await vscode.window.showTextDocument(doc, { preview: true, viewColumn: vscode.ViewColumn.Beside });
  }

  async handle(msg) {
    if (!msg) return;
    if (msg.type === "openFile") return openLocalFile(msg.path);
    const s = this.find(msg.id);
    if (!s) return;
    if (msg.type === "diff") return this.showDiff(s);
    if (msg.type === "dismiss") {
      const done = await runTreeringAction(["suggest", logPath(), "--dismiss", s.id]);
      if (!done.ok) vscode.window.showErrorMessage(`TreeRing: ${done.err.trim() || "could not dismiss"}`);
      return this.onApplied();
    }
    if (msg.type !== "apply" || !S.applyState(s).ok) return;
    // Applying is a person's action: always ask first.
    const choice = await vscode.window.showWarningMessage(S.confirmText(s), { modal: true }, "Apply");
    if (choice !== "Apply") return;
    const done = await runTreeringAction(S.applyArgs(s, logPath()));
    if (!done.ok) {
      vscode.window.showErrorMessage(`TreeRing: ${done.err.trim().split("\n")[0] || "not applied"}`);
    } else {
      vscode.window.showInformationMessage(`TreeRing: ${done.out.trim().split("\n")[0]}`);
      if (s.kind === "hook") await this.showSnippets(s);
      else if (s.target) await openLocalFile(s.target.replace(/^~/, os.homedir()));
    }
    this.onApplied();
  }
}

function activate(context) {
  const graph = new GraphViewProvider();
  const graphRegistration = vscode.window.registerWebviewViewProvider("treering.graph", graph);
  const insights = new InsightsViewProvider();
  const insightsRegistration = vscode.window.registerWebviewViewProvider("treering.insights", insights);
  const files = new FilesViewProvider();
  const filesRegistration = vscode.window.registerWebviewViewProvider("treering.files", files);
  let summaryLoading = false;
  let summaryPending = false;
  let lastCostRefresh = 0;
  const refreshSummary = async (file, costsOnly = false) => {
    if (summaryLoading) {
      if (!costsOnly) summaryPending = true;
      return;
    }
    summaryLoading = true;
    lastCostRefresh = Date.now();
    try {
      if (!costsOnly) files.update((await loadSummary(file)) || []);
      const sessions = await loadGraph(file);
      if (!costsOnly || (sessions && JSON.stringify(sessions) !== JSON.stringify(graph.sessions))) {
        graph.update(sessions || []);
      }
      const payload = await loadInsights(file);
      if (!costsOnly || (payload && JSON.stringify(payload) !== JSON.stringify(insights.payload))) {
        insights.update(payload || []);
      }
    } finally {
      summaryLoading = false;
      if (summaryPending) {
        summaryPending = false;
        refreshSummary(logPath());
      }
    }
  };
  const suggestions = new SuggestionsViewProvider(context);
  const suggestionsRegistration = vscode.window.registerWebviewViewProvider("treering.suggestions", suggestions);
  const suggestionDocs = vscode.workspace.registerTextDocumentContentProvider(S.SCHEME, suggestions);
  let suggestLoading = false;
  // Look for suggestions when the extension starts and each time an agent stops. All of it
  // runs here in the editor; the agent never sees it, so it costs no tokens.
  // A refresh asked for while one runs (an Apply right after a stop) runs once more after it,
  // and the notification is not awaited under the lock: a toast nobody clicked must not hold
  // back the refresh that clears an applied card.
  let suggestAgain = false;
  const refreshSuggestions = async (file, notify) => {
    if (suggestLoading) {
      suggestAgain = true;
      return;
    }
    suggestLoading = true;
    let note = null;
    try {
      const data = await loadSuggestions(file);
      if (data) vscode.commands.executeCommand("setContext", "treering.suggestionsOff", !!data.off);
      if (data && data.off) {
        suggestions.update(data, []);
      } else if (data) {
        const notified = new Set(context.globalState.get("treering.suggest.notified", []));
        const ids = S.newIds(data, notified);
        suggestions.update(data, ids);
        if (ids.length) {
          context.globalState.update("treering.suggest.notified", [...notified, ...ids].slice(-500));
          if (notify) note = { text: S.notificationText(data, ids), ids };
        }
      }
    } finally {
      suggestLoading = false;
    }
    if (suggestAgain) {
      suggestAgain = false;
      refreshSuggestions(logPath(), false);
    }
    if (!note) return;
    const buttons = note.ids.length === 1 ? ["Show", "Dismiss"] : ["Show"];
    const pick = await vscode.window.showInformationMessage(note.text, ...buttons);
    if (pick === "Show") vscode.commands.executeCommand("treering.suggestions.focus");
    if (pick === "Dismiss") suggestions.handle({ type: "dismiss", id: note.ids[0] });
  };
  suggestions.onApplied = () => refreshSuggestions(logPath(), false);
  const switchSuggestions = async (on) => {
    const done = await runTreeringAction(["suggest", logPath(), on ? "--on" : "--off"]);
    if (!done.ok) {
      vscode.window.showErrorMessage(`TreeRing: ${done.err.trim() || "could not switch suggestions"}`);
    }
    refreshSuggestions(logPath(), on);
  };
  let stops = null;
  const live = new CallsProvider(false);
  const flagged = new CallsProvider(true);
  const liveView = vscode.window.createTreeView("treering.live", { treeDataProvider: live });
  const flaggedView = vscode.window.createTreeView("treering.flagged", { treeDataProvider: flagged });

  let settingUp = false;
  const checkSetup = () => {
    const before = setupNeeded;
    setupNeeded = setup.missing(logPath());
    if (setupNeeded === before) return;
    vscode.commands.executeCommand("setContext", "treering.needsSetup", !!setupNeeded);
    graph.update(graph.sessions);
    insights.update(insights.payload);
    files.update(files.sessions);
  };
  const runSetup = async () => {
    if (settingUp) return;
    settingUp = true;
    const output = vscode.window.createOutputChannel("TreeRing");
    try {
      const done = await vscode.window.withProgress(
        { location: vscode.ProgressLocation.Notification, title: "TreeRing" },
        (progress) =>
          setup.setUp({
            log: (line) => output.appendLine(line),
            progress: (message) => progress.report({ message }),
            customLog: vscode.workspace.getConfiguration("treering").inspect("logPath")?.globalValue,
          }),
      );
      checkSetup();
      if (!done.ok) {
        const pick = await vscode.window.showErrorMessage(`TreeRing setup stopped: ${done.why}`, "Show Log");
        if (pick === "Show Log") output.show();
        return;
      }
      refresh(true);
      const codex = /^codex\s/m.test(done.out) ? " In Codex, also type /hooks and trust the TreeRing hooks." : "";
      const pick = await vscode.window.showInformationMessage(
        `TreeRing is set up. Reload this window and restart your agents; what they do from then on is recorded.${codex}`,
        "Reload Window",
        "Show Log",
      );
      if (pick === "Reload Window") vscode.commands.executeCommand("workbench.action.reloadWindow");
      if (pick === "Show Log") output.show();
    } finally {
      settingUp = false;
    }
  };
  const offerSetup = async () => {
    if (!setupNeeded || context.globalState.get("treering.setup.declined", false)) return;
    const text =
      setupNeeded === "install"
        ? "TreeRing needs its own program to record your agents. Set Up installs `treering` (and `uv`, from astral.sh, if you do not have it) and attaches it to the agents on this computer, as `treering init` does. It only records."
        : "TreeRing is not attached to an agent yet. Set Up attaches it to the agents on this computer, as `treering init` does. It only records.";
    const pick = await vscode.window.showInformationMessage(text, "Set Up", "Don't Ask Again");
    if (pick === "Set Up") await runSetup();
    if (pick === "Don't Ask Again") context.globalState.update("treering.setup.declined", true);
  };

  let lastStamp = null;
  const refresh = (force = false) => {
    const file = logPath();
    let stamp = "missing";
    try {
      const stat = fs.statSync(file);
      stamp = `${file}:${stat.size}:${stat.mtimeMs}`;
    } catch {
      stamp = `missing:${file}`;
    }
    if (!force && stamp === lastStamp) {
      if (
        Date.now() - lastCostRefresh >= COST_REFRESH_MS &&
        (graph.view?.visible || insights.view?.visible) &&
        graph.sessions.some((s) => s.agent === "grok-build" || s.agent === "codex" || (s.agent === "claude-code" && !s.cost?.exact))
      ) {
        refreshSummary(file, true);
      }
      return;
    }
    lastStamp = stamp;
    checkSetup();
    const calls = readCalls(file);
    live.update(calls);
    flagged.update(calls);
    const count = calls.filter((call) => call.rule).length;
    flaggedView.badge = count ? { value: count, tooltip: `${count} flagged calls` } : undefined;
    refreshSummary(file);
    const nowStops = countStops(file);
    if (stops === null || nowStops > stops) refreshSuggestions(file, true);
    stops = nowStops;
  };

  refresh(true);
  offerSetup();
  const timer = setInterval(refresh, POLL_MS);
  context.subscriptions.push(
    graphRegistration,
    insightsRegistration,
    filesRegistration,
    suggestionsRegistration,
    suggestionDocs,
    liveView,
    flaggedView,
    { dispose: () => clearInterval(timer) },
    vscode.commands.registerCommand("treering.refresh", () => {
      refresh(true);
      refreshSuggestions(logPath(), false);
    }),
    vscode.commands.registerCommand("treering.setup", runSetup),
    // The on/off switch in the Suggestions title bar; kept next to the log, so the terminal
    // notice and the status line follow it too.
    vscode.commands.registerCommand("treering.suggestionsOff", () => switchSuggestions(false)),
    vscode.commands.registerCommand("treering.suggestionsOn", () => switchSuggestions(true)),
    vscode.commands.registerCommand("treering.openDashboard", () => {
      const terminal = vscode.window.createTerminal("TreeRing");
      terminal.show();
      // On Windows the dashboard uses windows-curses; without it `treering ui` falls back
      // to the plain live feed.
      terminal.sendText("treering ui");
    }),
  );
}

function deactivate() {}

module.exports = {
  activate,
  deactivate,
  FilesViewProvider,
  filesHtml,
  CallsProvider,
  loadSummary,
  loadGraph,
  loadInsights,
  loadSuggestions,
  SuggestionsViewProvider,
  graphHtml,
  insightsHtml,
};
