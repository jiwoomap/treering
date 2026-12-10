const fs = require("fs");

const SUMMARY_KEYS = [
  "command",
  "file_path",
  "filePath",
  "target_file",
  "path",
  "pattern",
  "url",
  "query",
  "prompt",
  "message",
  "text",
  "content",
  "description",
];

function decodeJsonEscapes(text) {
  return text
    .replace(/\\(?:u[0-9a-fA-F]{0,3})?$/, "")
    .replace(/\\u([0-9a-fA-F]{4})/g, (_, hex) => String.fromCharCode(parseInt(hex, 16)))
    .replace(/\\[nrt]/g, " ")
    .replace(/\\"/g, '"')
    .replace(/\\\\/g, "\\")
    .replace(/\s+/g, " ")
    .trim();
}

function cleanSummary(raw) {
  const text = String(raw || "");
  const trimmed = text.trimStart();
  if (!trimmed.startsWith("{") && !trimmed.startsWith("[")) {
    return text.replace(/\s+/g, " ");
  }
  try {
    const parsed = JSON.parse(trimmed);
    if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
      for (const key of SUMMARY_KEYS) {
        if (parsed[key]) return String(parsed[key]).replace(/\s+/g, " ");
      }
      return JSON.stringify(parsed).replace(/\s+/g, " ");
    }
  } catch {
    const match = trimmed.match(/"(?:message|text|content|description)"\s*:\s*"((?:[^"\\]|\\.)*)/s);
    if (match) return decodeJsonEscapes(match[1]);
    if (trimmed.includes("\\u")) return decodeJsonEscapes(trimmed);
  }
  return text.replace(/\s+/g, " ");
}

function readCalls(file, limit = 300) {
  let text;
  try {
    text = fs.readFileSync(file, "utf8");
  } catch {
    return [];
  }
  const calls = [];
  for (const line of text.split("\n")) {
    if (!line.trim()) continue;
    let ring;
    try {
      ring = JSON.parse(line);
    } catch {
      continue;
    }
    const p = ring.payload || {};
    if (typeof p.action !== "string" || !p.action.startsWith("tool:")) continue;
    calls.push({
      seq: ring.seq,
      ts: p.ts || "",
      agent: p.module === "cursor" ? "grok-build" : (p.module || "?"),
      session: p.run_id || "",
      tool: p.action.slice("tool:".length),
      summary: cleanSummary(p.summary),
      rule: p.rule || null,
      outcome: p.would ? `would ${p.would}` : String(p.decision || ""),
    });
  }
  return calls.slice(-limit).reverse();
}

// How many times an agent stopped (end of a turn). The sidebar looks for new suggestions then.
function countStops(file) {
  let text;
  try {
    text = fs.readFileSync(file, "utf8");
  } catch {
    return 0;
  }
  return text.split('"action":"event:Stop"').length - 1;
}

module.exports = { readCalls, cleanSummary, countStops };
