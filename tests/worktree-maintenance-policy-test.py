#!/usr/bin/env python3
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
AGENTS = ROOT / ".codex" / "AGENTS.md"
OVERLAYS = ROOT / ".codex" / "overlays"


policy = AGENTS.read_text(encoding="utf-8")

if "codex-daybreak" in policy.lower():
    raise SystemExit("obsolete automatic Daybreak hook remains in active policy")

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
    "telegraph style",
    "enforce correctness as high up the ladder",
    "never silence or weaken types, lint configs, or tests",
    "do not write code comments unless explicitly asked",
    "keep pr descriptions small and minimal",
    "avoid opening github issues unless strictly necessary",
    "never invent random extra work",
    "do not chase a fast-moving",
    "preserve provenance across handoffs",
    "rate limits cleanly with backoff",
    "explicit typed state machines",
    "property-based tests",
    "never delete or soften a spec",
    "never launder metrics",
    "a plateau is not a stop",
    "keep unattended runs moving",
    "codex, claude, pi, openclaw",
    "this content can't be shown",
    "cybersecurity safety notice",
    "stop and report the affected request",
    "continue independent requests and runs that do not rely on it",
    "do not retry, paraphrase, or switch models to bypass the notice",
    "before spawning one-off diagnostic captures, arrange exit cleanup",
    "finite deadlines independent of the observed command",
    "aggregate retained stdout/stderr/log byte caps including redirects/rotations",
    "on either limit, completion, failure, or cancellation",
    "stop/join only own capture children",
    "report capped capture incomplete regardless of the observed command's outcome",
    "no authority over native logging, history, or other sessions",
    "task-runtime admit",
    "dependency copies",
    "peak growth per output volume",
    "owner `.artifacts`",
    "stop on refusal",
    "retain all agent session history",
    "never run `agent-worktree-maintain` automatically",
    "gwt root --explain",
    "stop on a failed or empty root",
    "gwt finish-status --worktree <path> --read-only",
    "a busy ledger leaves enrollment unknown",
    "only the creator may recover a creation lock",
    "older than 48 hours",
    "use checkout creation time for the shortlist",
    "gwt finish-status --all --read-only --inventory-json",
    "consumer, its mode and last result",
    "grant no removal authority",
    "git_no_lazy_fetch=1",
    "never use github rebase merge",
    "### openclaw",
    "### rea",
):
    if required not in policy.lower():
        raise SystemExit(f"missing core policy: {required}")

for field in ("data.summary.gwtPathCoverage", "data.summary.unreportedGwtLocks"):
    if f"`{field}`" not in policy:
        raise SystemExit(f"missing AgentRinse field: {field}")

for overlay in ("gpt-6.x.md", "claude.md"):
    path = OVERLAYS / overlay
    if not path.is_file() or not path.read_text(encoding="utf-8").strip():
        raise SystemExit(f"missing or empty overlay: {path}")

if len(policy.encode("utf-8")) > 14_000:
    raise SystemExit(f"AGENTS.md grew too large ({len(policy.encode('utf-8'))} bytes)")

print("worktree_maintenance_policy_test=passed")
