const fs = require("fs");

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
      summary: String(p.summary || "").replace(/\s+/g, " "),
      rule: p.rule || null,
      outcome: p.would ? `would ${p.would}` : String(p.decision || ""),
    });
  }
  return calls.slice(-limit).reverse();
}

module.exports = { readCalls };
