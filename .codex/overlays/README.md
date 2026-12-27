# Agent & Model Overlays

`.codex/AGENTS.md` is auto-loaded by Codex (and Claude Code via `~/.claude/CLAUDE.md`). Keep all universal engineering rules and project overrides (`openclaw/*`, `morluto/rea`) there.

Files in this folder are **not** auto-loaded by Codex; they are loaded explicitly by a harness, skill, or `vstack` mode/worker wrapper so headless coding workers never pay token overhead for unrelated persona or other-model guidance.

| Overlay | Intended loader | Purpose |
|---|---|---|
| `kitsune.md` | OpenClaw workspace `SOUL.md` / assistant config | Kitsune persona & voice (kept out of coding workers) |
| `gpt-6.x.md` | `vstack` / Codex worker kickoffs | Guardrails against checkbox theatre, metric laundering, and local-patch drift |
| `claude.md` | `vstack` / Claude Code sessions | Action bias, literal-scope reminders, and concise evidence grounding |
