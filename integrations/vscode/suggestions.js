// Suggestions view: fixes for skills, check hooks and new skills from `treering suggest`.
// Everything here runs in the editor. Nothing is sent to the agent, so it costs no tokens.
// Nothing is written until a person presses Apply and confirms.

const SCHEME = "treering-suggestion";

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (ch) => `&#${ch.charCodeAt(0)};`);
}

function tokens(n) {
  if (!n) return "";
  return n >= 1000 ? `~${(n / 1000).toFixed(1)}k tokens` : `~${Math.round(n)} tokens`;
}

function money(usd) {
  return usd >= 0.01 ? `~$${usd.toFixed(2)}` : "";
}

const REPEAT_LABEL = { reread: "read again", rerun: "run again", retry: "failed, run again" };

function fixBody(s) {
  const rows = (s.findings || []).map((f) => {
    const cost = [
      `${(f.calls / f.runs).toFixed(1)}× per run`,
      `${f.sessions} sessions`,
      `+${f.extra} calls`,
      tokens(f.tokens),
      money(f.usd),
    ].filter(Boolean);
    const error = (f.errors || [])[0];
    return `<li><span class="rk ${f.kind}">${REPEAT_LABEL[f.kind] || f.kind}</span> <code>${escapeHtml(f.target)}</code>
<div class="muted">${escapeHtml(cost.join(" · "))}</div>${error ? `<div class="err">${escapeHtml(error)}</div>` : ""}</li>`;
  });
  return `<ul>${rows.join("")}</ul>`;
}

function hookBody(s) {
  const ev = s.evidence || {};
  const steps = (ev.steps || []).map((step) => `<li><code>${escapeHtml(step)}</code></li>`).join("");
  const cost = [`${ev.runs} runs in ${ev.sessions} sessions`, tokens(ev.tokens) && `${tokens(ev.tokens)} of output`]
    .filter(Boolean)
    .join(" · ");
  return `<div class="muted">${escapeHtml(cost)}; silent on pass, short on failure</div><ul>${steps}</ul>`;
}

function pollBody(s) {
  const ev = s.evidence || {};
  if (s.mode === "recheck") {
    const calls = (s.calls || []).map((c) => `<li><code>${escapeHtml(c)}</code></li>`).join("");
    const asked = (ev.prompts || []).map((p) => `<div class="muted">asked: ${escapeHtml(p)}</div>`).join("");
    const cost = [`${ev.requests} requests in one session`, money(ev.usd) && `${money(ev.usd)} for the repeats (estimated)`]
      .filter(Boolean)
      .join(" · ");
    return `<div class="muted">${escapeHtml(cost)}; saved as one script</div><ul>${calls}</ul>${asked}`;
  }
  const cost = [
    `${ev.runs} looks in ${ev.streaks} waits`,
    `${ev.extra} extra turns`,
    money(ev.usd) && `${money(ev.usd)}${ev.exact ? "" : " (estimated)"}`,
  ]
    .filter(Boolean)
    .join(" · ");
  return `<div class="muted">${escapeHtml(cost)}; a script waits ${escapeHtml(s.stop_words || "")}</div><ul><li><code>${escapeHtml(s.label || s.key)}</code></li></ul>`;
}

function skillBody(s) {
  const steps = (s.steps || []).map((step) => `<li><code>${escapeHtml(step)}</code></li>`).join("");
  const ev = s.evidence || {};
  return `<div class="muted">${escapeHtml(`${ev.session_count} sessions · ${ev.occurrences} runs · ${ev.succeeded} ok`)}</div><ol>${steps}</ol>`;
}

function instructionBody(s) {
  const ev = s.evidence || {};
  const counts = [`${ev.session_count} sessions`, ev.at_start ? `${ev.at_start} in the first request` : ""]
    .filter(Boolean)
    .join(" · ");
  const said = (ev.wordings || []).map((w) => `<li>${escapeHtml(w)}</li>`).join("");
  const steps =
    s.kind === "skill" ? `<ol>${(s.steps || []).map((step) => `<li>${escapeHtml(step)}</li>`).join("")}</ol>` : "";
  return `<div class="muted">${escapeHtml(counts)}; you wrote:</div><ul class="said">${said}</ul>${steps}`;
}

// What Apply does for this suggestion, or why it is off.
function applyState(s) {
  if (s.kind === "fix") return s.diff ? { ok: true, label: "Apply" } : { ok: false, why: "skill file not found" };
  if (s.kind === "hook") return { ok: true, label: "Add hook" };
  if (s.kind === "rule") return { ok: true, label: "Add rule" };
  if (s.kind === "poll") return { ok: true, label: "Add skill" };
  if (s.status === "update" && s.existing && s.existing.edited) {
    return { ok: false, why: "edited by hand: copy what you want from the diff" };
  }
  return { ok: true, label: s.status === "update" ? "Update" : "Add skill" };
}

function card(s, fresh) {
  const kind =
    s.kind === "poll"
      ? s.mode === "recheck" ? "check" : "wait"
      : ["fix", "hook", "rule"].includes(s.kind) ? s.kind : s.status === "update" ? "update" : "skill";
  const body =
    s.kind === "fix"
      ? fixBody(s)
      : s.kind === "hook"
        ? hookBody(s)
        : s.kind === "poll"
          ? pollBody(s)
          : s.kind === "rule" || s.source === "prompts"
            ? instructionBody(s)
            : skillBody(s);
  const apply = applyState(s);
  const id = escapeHtml(s.id);
  const target = s.target
    ? `<div class="target muted" data-open="${escapeHtml(s.target)}" title="${escapeHtml(s.target)}">${escapeHtml(s.target.split("/").slice(-3).join("/"))}</div>`
    : "";
  const buttons = [
    `<button data-act="diff" data-id="${id}">Diff</button>`,
    apply.ok
      ? `<button class="primary" data-act="apply" data-id="${id}">${apply.label}</button>`
      : `<span class="muted off">${escapeHtml(apply.why)}</span>`,
    `<button data-act="dismiss" data-id="${id}">Dismiss</button>`,
  ];
  return `<div class="card${fresh ? " fresh" : ""}">
<div class="head"><span class="kind ${kind}">${kind}</span>${fresh ? '<span class="new">new</span>' : ""}<span class="title">${escapeHtml(s.title || s.name)}</span></div>
${body}${target}<div class="buttons">${buttons.join("")}</div></div>`;
}

const SCRIPT = `
const api = acquireVsCodeApi();
document.addEventListener("click", (event) => {
  const button = event.target.closest("button[data-act]");
  if (button) return api.postMessage({ type: button.dataset.act, id: button.dataset.id });
  const link = event.target.closest("[data-open]");
  if (link) api.postMessage({ type: "openFile", path: link.dataset.open });
});
`;

function suggestionsHtml(data, nonce, freshIds = new Set()) {
  const list = (data && data.suggestions) || [];
  const notes = [];
  if (data && data.dismissed) notes.push(`${data.dismissed} dismissed`);
  if (data && data.hooks_kept) notes.push(`check hook in place in ${data.hooks_kept} project(s)`);
  const body = data && data.off
    ? `<div class="empty">Suggestions are off: no notifications, no badge, nothing in the terminal. Turn them on with the bell in this view's title bar.</div>`
    : list.length
    ? list.map((s) => card(s, freshIds.has(s.id))).join("")
    : `<div class="empty">No suggestions yet. TreeRing looks again each time a session ends.</div>`;
  const foot = notes.length ? `<div class="foot muted">${escapeHtml(notes.join(" · "))}</div>` : "";
  return `<!DOCTYPE html><html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline';${nonce ? ` script-src 'nonce-${nonce}';` : ""}">
<style>
body { margin: 0; padding: 6px 8px 40px; font-family: var(--vscode-font-family, sans-serif);
  font-size: var(--vscode-font-size, 13px); color: var(--vscode-foreground, #cccccc); }
.card { --green: var(--vscode-charts-green, #89d185);
  border: 1px solid color-mix(in srgb, var(--green) 45%, transparent); border-radius: 6px; padding: 7px 9px;
  margin-bottom: 8px; background: color-mix(in srgb, var(--green) 5%, transparent); }
.card.fresh { border-color: var(--green); box-shadow: inset 3px 0 0 var(--green); }
.head { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 6px; }
.title { font-weight: 600; overflow-wrap: anywhere; min-width: 0; flex: 1 1 140px; }
.card, li, .muted, .err { min-width: 0; overflow-wrap: anywhere; }
.kind, .new { flex: none; font-size: 0.75em; padding: 0 6px; border-radius: 8px; border: 1px solid currentColor; }
.kind.fix { color: #e5c07b; } .kind.hook { color: #61afef; } .kind.skill { color: #98c379; } .kind.update { color: #c678dd; } .kind.rule, .kind.wait, .kind.check { color: #56b6c2; }
.new { color: var(--vscode-charts-green, #89d185); }
ul, ol { margin: 5px 0 3px; padding-left: 18px; }
li { margin: 3px 0; overflow-wrap: anywhere; }
code { font-family: var(--vscode-editor-font-family, monospace); font-size: 0.92em; }
.rk { font-size: 0.82em; } .rk.reread { color: #61afef; } .rk.rerun { color: #e5c07b; } .rk.retry { color: #e06c75; }
.muted { color: var(--vscode-descriptionForeground, #9d9d9d); font-size: 0.88em; }
.err { color: #e06c75; font-size: 0.85em; font-family: var(--vscode-editor-font-family, monospace); overflow-wrap: anywhere; }
.target { cursor: pointer; margin-top: 3px; } .target:hover { text-decoration: underline; }
.buttons { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-top: 7px; }
button { font: inherit; font-size: 0.9em; padding: 2px 10px; border-radius: 3px; cursor: pointer;
  color: var(--vscode-button-secondaryForeground, #ccc); background: var(--vscode-button-secondaryBackground, #3a3d41);
  border: 1px solid transparent; }
button.primary { color: var(--vscode-button-foreground, #fff); background: var(--vscode-button-background, #0e639c); }
.off { font-size: 0.82em; }
.empty, .foot { padding: 8px 2px; }
</style></head><body>${body}${foot}${nonce ? `<script nonce="${nonce}">${SCRIPT}</script>` : ""}</body></html>`;
}

// Ids in `data` that a person has not been told about yet.
function newIds(data, notified) {
  return ((data && data.suggestions) || []).map((s) => s.id).filter((id) => !notified.has(id));
}

function notificationText(data, ids) {
  const list = ((data && data.suggestions) || []).filter((s) => ids.includes(s.id));
  if (!list.length) return "";
  if (list.length === 1) return `TreeRing suggests: ${list[0].title}`;
  return `TreeRing has ${list.length} new suggestions: ${list[0].title}, and ${list.length - 1} more`;
}

// The right side of the diff editor, and for a hook the snippets a person pastes by hand.
function proposedText(s) {
  if (s.kind === "hook") return s.draft || "";
  if (s.kind === "poll") return `${s.draft || ""}\n<!-- ${s.script_target} -->\n${s.script || ""}`;
  return s.draft || "";
}

function snippetsText(s) {
  if (s.kind === "rule") {
    return [
      "# TreeRing rule",
      "",
      `Apply writes ${s.target}, a rules file of its own that Claude Code reads in every session. Delete it to undo.`,
      "",
      `## Or instead: this line in ${s.claude_md || "CLAUDE.md"}, yours to add`,
      "",
      "```diff",
      (s.rule_diff || "").trimEnd(),
      "```",
      "",
    ].join("\n");
  }
  if (s.kind !== "hook") return "";
  return [
    "# TreeRing check hook",
    "",
    `Apply writes the hook script ${s.target} and turns it on in ${s.settings_target || ".claude/settings.local.json"}, a settings file that is only yours (it is not committed). Everything already in that file stays; this entry is added once, and the file is backed up first.`,
    "",
    "## Turned on by Apply",
    "",
    "```json",
    (s.settings || "").trimEnd(),
    "```",
    "",
    "## Yours to add: this rule to CLAUDE.md, so the agent does not run the checks twice",
    "",
    "```diff",
    (s.rule_diff || "").trimEnd(),
    "```",
    "",
  ].join("\n");
}

function applyArgs(s, file) {
  if (s.kind === "fix") return ["suggest", file, "--apply", s.id];
  return ["suggest", file, "--accept", s.id];
}

function confirmText(s) {
  if (s.kind === "fix") {
    const n = (s.findings || []).length;
    return `Add ${n} line${n === 1 ? "" : "s"} to the "Avoid repeats" section of ${s.target}? Nothing else in the file changes.`;
  }
  if (s.kind === "hook") {
    const local = s.settings_target || ".claude/settings.local.json";
    return `Write the hook script ${s.target} and turn it on in ${local}? What is already in that file stays, and it is backed up first. CLAUDE.md is not changed.`;
  }
  if (s.kind === "rule") return `Write the rule file ${s.target}? CLAUDE.md is not changed.`;
  if (s.kind === "poll") return `Write the skill ${s.target} and its script ${s.script_target}? Nothing else changes.`;
  if (s.status === "update") return `Rewrite ${s.target} with the updated steps?`;
  return `Write the new skill ${s.target}?`;
}

module.exports = {
  SCHEME,
  suggestionsHtml,
  newIds,
  notificationText,
  proposedText,
  snippetsText,
  applyArgs,
  confirmText,
  applyState,
};
