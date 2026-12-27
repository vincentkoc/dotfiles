#!/usr/bin/env python3
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
AGENTS = ROOT / ".codex" / "AGENTS.md"
OVERLAYS = ROOT / ".codex" / "overlays"


policy = AGENTS.read_text(encoding="utf-8")

for obsolete in (
    "If disk is low, worktree count is high, or local state looks stale, run "
    "`agent-worktree-maintain --force` before continuing.",
    "# SOUL.md - Who You Are",
    "Punchcard",
    "## Low Data Mode",
):
    if obsolete in policy:
        raise SystemExit(f"obsolete task policy remains: {obsolete}")

for required in (
    "Explicit state machines over implicit boolean soup",
    "Property-based & differential testing",
    "Never delete or soften a spec",
    "No metric laundering",
    "Pivot on plateau",
    "Keep unattended runs moving",
    "task-runtime admit",
    "Retain all agent session history",
    "Never run `agent-worktree-maintain` automatically",
    "GIT_NO_LAZY_FETCH=1",
    "use GitHub rebase merge",
):
    if required.lower() not in policy.lower():
        raise SystemExit(f"missing core policy: {required}")

for overlay in ("kitsune-openclaw.md", "gpt-6.x.md", "claude.md"):
    path = OVERLAYS / overlay
    if not path.is_file() or not path.read_text(encoding="utf-8").strip():
        raise SystemExit(f"missing or empty overlay: {path}")

if len(policy.encode("utf-8")) > 14_000:
    raise SystemExit(f"AGENTS.md grew too large ({len(policy.encode('utf-8'))} bytes)")

print("worktree_maintenance_policy_test=passed")
