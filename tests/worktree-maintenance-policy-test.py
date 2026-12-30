#!/usr/bin/env python3
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
AGENTS = ROOT / ".codex" / "AGENTS.md"
OVERLAYS = ROOT / ".codex" / "overlays"
GWT_README = ROOT / "functions" / "gwt" / "README.md"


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
    "before spawning one-off diagnostic captures, set exit cleanup",
    "finite deadline independent of the command",
    "one retained byte cap across stdout, stderr, logs, redirects and rotations",
    "on either limit, completion, failure or cancellation",
    "stop and join only your capture children",
    "report capped capture as incomplete separately from command status",
    "preserve native logging, history and other sessions",
    "task-runtime admit",
    "dependency copies",
    "peak growth per output volume",
    "owner `.artifacts`",
    "stop on refusal",
    "never delete, truncate, compress or migrate agent histories, transcripts, indexes, databases or tmux recovery",
    "create personal tasks from canonical `~/git` owners with `gwt new <branch> --finish-managed`",
    "qualified managed closeout",
    "check returned `worktree`, `owners` and `retirement_state=enrolled`",
    "enrollment is optional and creation-only. never retrofit",
    "ordinary non-force, explicit-donor and repo-native lifecycles",
    "never run `agent-worktree-maintain` automatically",
    "gwt root --explain",
    "stop if `gwt root --explain` fails or returns no root",
    "gwt finish-status --worktree <path> --read-only",
    "busy ledgers leave enrollment unknown",
    "only its creator may recover a creation lock",
    "shortlist >48h checkouts by creation time",
    "gwt finish-status --all --read-only --inventory-json",
    "check cleanup consumer, mode and last result",
    "grant no removal authority",
    "git_no_lazy_fetch=1",
    "never use github rebase merge",
    "### openclaw",
    "### rea",
):
    if required not in policy.lower():
        raise SystemExit(f"missing core policy: {required}")

admission_rule = (
    'If configured, run `task-runtime admit --path "$out" --planned-bytes "$bytes"` '
    "on each output volume before writing. Stop on refusal."
)
if admission_rule not in policy or "`task-runtime admit`" in policy:
    raise SystemExit("disk admission must bind path and planned bytes on each output volume before writes")

for field in ("data.summary.gwtPathCoverage", "data.summary.unreportedGwtLocks"):
    if f"`{field}`" not in policy:
        raise SystemExit(f"missing AgentRinse field: {field}")

readme = GWT_README.read_text(encoding="utf-8")
primary_example = readme.split("```sh\n", 1)[1].split("```", 1)[0]
if "gwt new fix/example <verified-commit> --checkout full --finish-managed" not in primary_example:
    raise SystemExit("primary personal GWT example must select managed finish")

for required in (
    "For new personal tasks, select `--finish-managed` at creation",
    "Verify the returned `worktree`, `owners` and `retirement_state`",
    "(`enrolled`)",
    "gwt finish-status --worktree <path> --read-only",
    "Enrollment is optional and creation-only, never retrofitted to existing trees",
    "Ordinary non-force GWT, explicit-donor and repository-native lifecycles",
    "Explicit dependency donors cannot combine with `--finish-managed`",
    "Enrollment alone grants no removal authority",
):
    if required not in " ".join(readme.split()):
        raise SystemExit(f"missing GWT creation guidance: {required}")

for overlay in ("gpt-6.x.md", "claude.md"):
    path = OVERLAYS / overlay
    if not path.is_file() or not path.read_text(encoding="utf-8").strip():
        raise SystemExit(f"missing or empty overlay: {path}")

if len(policy.encode("utf-8")) > 14_000:
    raise SystemExit(f"AGENTS.md grew too large ({len(policy.encode('utf-8'))} bytes)")

print("worktree_maintenance_policy_test=passed")
