// treering-managed: written by `treering init`, deleted by `treering init --remove`.
import { spawnSync } from "node:child_process"

const PRE: string[] = __PRE__
const POST: string[] = __POST__
const parents = new Map<string, { parent: string; title: string }>()
const active = new Set<string>()

function hook(argv: string[], event: Record<string, unknown>) {
  const r = spawnSync(argv[0], argv.slice(1), { input: JSON.stringify(event), encoding: "utf8" })
  if (r.status !== 0 || !r.stdout || !r.stdout.trim()) return null
  try {
    return JSON.parse(r.stdout)
  } catch {
    return null
  }
}

function from(sessionID: string) {
  const base = { agent: "opencode", session_id: sessionID, cwd: process.cwd() }
  const child = parents.get(sessionID)
  if (!child) return base
  let top = child.parent
  for (let hop = 0; hop < 8 && parents.has(top); hop++) top = parents.get(top)!.parent
  return { ...base, parent_session_id: top, agent_type: child.title }
}

type TextLike = { type: string; text?: string; synthetic?: boolean }

export const TreeRingPlugin = async () => ({
  event: async ({ event }: { event: { type: string; properties?: any } }) => {
    const info = event.properties?.info
    if (event.type === "session.created" && info?.parentID) {
      parents.set(info.id, { parent: info.parentID, title: info.title || "subagent" })
      active.add(info.id)
      hook(POST, { ...from(info.id), hook_event_name: "SubagentStart" })
    } else if (event.type === "session.updated" && info?.parentID && info.title) {
      parents.set(info.id, { parent: info.parentID, title: info.title })
    } else if (event.type === "session.deleted" && info?.id) {
      if (active.delete(info.id)) {
        hook(POST, { ...from(info.id), hook_event_name: "SubagentStop" })
      }
      parents.delete(info.id)
    }
    const idle =
      event.type === "session.idle" ||
      (event.type === "session.status" && event.properties?.status?.type === "idle")
        ? event.properties?.sessionID
        : undefined
    if (idle && active.delete(idle)) {
      hook(POST, { ...from(idle), hook_event_name: "SubagentStop" })
    }
  },
  "chat.message": async (
    input: { sessionID: string; model?: { modelID?: string } },
    output: { parts: TextLike[] },
  ) => {
    const prompt = output.parts
      .filter((part) => part.type === "text" && !part.synthetic)
      .map((part) => part.text ?? "")
      .join("\n")
      .trim()
    if (prompt)
      hook(POST, {
        ...from(input.sessionID),
        hook_event_name: "UserPromptSubmit",
        prompt,
        model: input.model?.modelID,
      })
  },
  "tool.execute.before": async (
    input: { tool: string; sessionID: string; callID: string },
    output: { args: unknown },
  ) => {
    if (parents.has(input.sessionID)) active.add(input.sessionID)
    const res = hook(PRE, {
      ...from(input.sessionID),
      hook_event_name: "PreToolUse",
      tool_name: input.tool,
      tool_input: output.args,
      tool_use_id: input.callID,
    })
    const d = res?.hookSpecificOutput
    if (d?.permissionDecision === "deny") throw new Error(d.permissionDecisionReason)
    // This hook cannot open a prompt, so a rule that wants a human blocks the call.
    if (d?.permissionDecision === "ask")
      throw new Error(`${d.permissionDecisionReason} (needs a human; run it yourself)`)
  },
  "tool.execute.after": async (
    input: { tool: string; sessionID: string; callID: string; args?: unknown },
    output: { title: string; output: string; metadata?: any },
  ) => {
    const exit = output.metadata?.exit
    hook(POST, {
      ...from(input.sessionID),
      hook_event_name: "PostToolUse",
      tool_name: input.tool,
      tool_input: input.args ?? { title: output.title },
      tool_response: typeof exit === "number" ? { output: output.output, exitCode: exit } : output.output,
      tool_use_id: input.callID,
    })
  },
})
