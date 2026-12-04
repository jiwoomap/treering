// treering-managed: written by `treering init`, deleted by `treering init --remove`.
import { spawnSync } from "node:child_process"

const PRE: string[] = __PRE__
const POST: string[] = __POST__

function hook(argv: string[], event: Record<string, unknown>) {
  const r = spawnSync(argv[0], argv.slice(1), { input: JSON.stringify(event), encoding: "utf8" })
  if (r.status !== 0 || !r.stdout || !r.stdout.trim()) return null
  try {
    return JSON.parse(r.stdout)
  } catch {
    return null
  }
}

export const TreeRingPlugin = async () => ({
  "tool.execute.before": async (
    input: { tool: string; sessionID: string; callID: string },
    output: { args: unknown },
  ) => {
    const res = hook(PRE, {
      agent: "opencode",
      hook_event_name: "PreToolUse",
      session_id: input.sessionID,
      tool_name: input.tool,
      tool_input: output.args,
      tool_use_id: input.callID,
      cwd: process.cwd(),
    })
    const d = res?.hookSpecificOutput
    if (d?.permissionDecision === "deny") throw new Error(d.permissionDecisionReason)
    // This hook cannot open a prompt, so a rule that wants a human blocks the call.
    if (d?.permissionDecision === "ask")
      throw new Error(`${d.permissionDecisionReason} (needs a human; run it yourself)`)
  },
  "tool.execute.after": async (
    input: { tool: string; sessionID: string; callID: string },
    output: { title: string; output: string },
  ) => {
    hook(POST, {
      agent: "opencode",
      hook_event_name: "PostToolUse",
      session_id: input.sessionID,
      tool_name: input.tool,
      tool_input: { title: output.title },
      tool_response: output.output,
      tool_use_id: input.callID,
      cwd: process.cwd(),
    })
  },
})
