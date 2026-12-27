# Agent & Model Overlays

Keep `.codex/AGENTS.md` lean, tool-agnostic, and focused on engineering + loop integrity.
Put persona, harness-specific, and model-specific guidance in focused overlays here so headless coding workers never pay token overhead for unrelated instructions.

| Overlay | Loaded by | Purpose |
|---|---|---|
| `kitsune-openclaw.md` | OpenClaw / Kitsune assistant workspaces | Kitsune persona/voice + OpenClaw & `morluto/rea` repo overrides |
| `gpt-6.x.md` | GPT-6.x coding workers & `/goal` loops | Guardrails against checkbox theatre, metric laundering, and local-patch drift |
| `claude.md` | Claude Code / Opus / Sonnet sessions | Action bias, literal-scope reminders, and concise evidence grounding |
