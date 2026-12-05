import { spawnSync } from "node:child_process"

const LOG = process.env.TREERING_LOG
const DENY = (process.env.TREERING_DENY ?? "").split(",").filter(Boolean)
const parents = new Map<string, { parent: string; title: string }>()
const active = new Set<string>()

function hook(event: Record<string, unknown>, enforce = false) {
  const args = [
    "hook",
    ...(LOG ? ["--log", LOG] : []),
    ...(enforce ? DENY.flatMap((d) => ["--deny", d]) : []),
  ]
  const r = spawnSync("treering", args, { input: JSON.stringify(event), encoding: "utf8" })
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
      hook({ ...from(info.id), hook_event_name: "SubagentStart" })
    } else if (event.type === "session.updated" && info?.parentID && info.title) {
      parents.set(info.id, { parent: info.parentID, title: info.title })
    } else if (event.type === "session.deleted" && info?.id) {
      if (active.delete(info.id)) {
        hook({ ...from(info.id), hook_event_name: "SubagentStop" })
      }
      parents.delete(info.id)
    }
    const idle =
      event.type === "session.idle" ||
      (event.type === "session.status" && event.properties?.status?.type === "idle")
        ? event.properties?.sessionID
        : undefined
    if (idle && active.delete(idle)) {
      hook({ ...from(idle), hook_event_name: "SubagentStop" })
    }
  },
  "chat.message": async (input: { sessionID: string }, output: { parts: TextLike[] }) => {
    const prompt = output.parts
      .filter((part) => part.type === "text" && !part.synthetic)
      .map((part) => part.text ?? "")
      .join("\n")
      .trim()
    if (prompt) hook({ ...from(input.sessionID), hook_event_name: "UserPromptSubmit", prompt })
  },
  "tool.execute.before": async (
    input: { tool: string; sessionID: string; callID: string },
    output: { args: unknown },
  ) => {
    if (parents.has(input.sessionID)) active.add(input.sessionID)
    const res = hook(
      {
        ...from(input.sessionID),
        hook_event_name: "PreToolUse",
        tool_name: input.tool,
        tool_input: output.args,
        tool_use_id: input.callID,
      },
      true,
    )
    const d = res?.hookSpecificOutput
    if (d?.permissionDecision === "deny") throw new Error(d.permissionDecisionReason)
    if (d?.permissionDecision === "ask")
      throw new Error(`${d.permissionDecisionReason} (needs a human; run it yourself)`)
  },
  "tool.execute.after": async (
    input: { tool: string; sessionID: string; callID: string; args?: unknown },
    output: { title: string; output: string; metadata?: any },
  ) => {
    const exit = output.metadata?.exit
    hook({
      ...from(input.sessionID),
      hook_event_name: "PostToolUse",
      tool_name: input.tool,
      tool_input: input.args ?? { title: output.title },
      tool_response:
        typeof exit === "number" ? { output: output.output, exitCode: exit } : output.output,
      tool_use_id: input.callID,
    })
  },
})
