// Loaded per profile. Pass identity only, never messages, tool inputs or auth.
import { spawnSync } from "node:child_process"
import { homedir } from "node:os"
import { join } from "node:path"

const profile = "__OMP_PROFILE__"
const helper = join(homedir(), ".local", "lib", "omp-dotfiles", "tt-omp-session")

export default function (pi) {
  let bound = false
  let warned = false
  const approvals = new Set()
  function publish(ctx, activity) {
    if (!ctx.hasUI || !ctx.sessionModes || ctx.agent?.kind !== "main") return
    const session = ctx.sessionManager
    const input = { profile, activity, id: session.getSessionId(),
      path: session.getSessionFile() || "", cwd: ctx.cwd }
    const result = spawnSync(helper, ["bind"], {
      input: JSON.stringify(input), timeout: 1750, stdio: ["pipe", "ignore", "ignore"],
      env: Object.fromEntries(["HOME", "PATH", "LANG", "LC_ALL", "XDG_STATE_HOME",
        "TMUX", "TMUX_PANE"].filter(k => process.env[k]).map(k => [k, process.env[k]])),
    })
    bound = result.status === 0 && activity !== "clear"
    if (result.status !== 0 && !warned && activity !== "clear") {
      warned = true
      ctx.ui.notify("tt could not verify this terminal. Check the OMP snapshot before relying on recovery.", "warning")
    }
  }
  for (const event of ["session_start", "session_switch", "session_branch", "session_clear", "session_tree"]) {
    pi.on(event, (_event, ctx) => {
      approvals.clear()
      publish(ctx, "idle")
    })
  }
  pi.on("agent_start", (_event, ctx) => publish(ctx, "running"))
  pi.on("tool_approval_requested", (event, ctx) => {
    approvals.add(event.approvalId)
    publish(ctx, "permission")
  })
  pi.on("tool_approval_resolved", (event, ctx) => {
    approvals.delete(event.approvalId)
    if (!approvals.size) publish(ctx, "running")
  })
  pi.on("agent_end", (_event, ctx) => {
    approvals.clear()
    publish(ctx, "waiting")
  })
  pi.on("session_shutdown", (_event, ctx) => {
    if (bound) publish(ctx, "clear")
  })
}
