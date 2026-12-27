# Agent & Model Overlays

`.codex/AGENTS.md` is auto-loaded by Codex (and Claude Code via `~/.claude/CLAUDE.md`). Keep all universal engineering rules and project overrides (`openclaw/*`, `morluto/rea`) there.

Overlays here separate persona and model-specific guidance and are wired per harness at install/refresh time (and reusable at runtime by `vstack` for multi-model tools):

| Overlay | Activation | Purpose |
|---|---|---|
| `gpt-6.x.md` | Composed into `~/.codex/AGENTS.override.md` by `fleet-credentials refresh` | Guardrails against checkbox theatre, metric laundering, and local-patch drift |
| `claude.md` | Linked to `~/.claude/rules/claude-overlay.md` by `install.sh` (auto-loaded by Claude Code) | Action bias, literal-scope reminders, and concise evidence grounding |
| `kitsune.md` | Canonical source for OpenClaw workspace `SOUL.md` | Kitsune persona & voice (kept out of coding workers) |
