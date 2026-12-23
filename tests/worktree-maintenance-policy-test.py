#!/usr/bin/env python3
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
AGENTS = ROOT / ".codex" / "AGENTS.md"


policy = AGENTS.read_text(encoding="utf-8")

for obsolete in (
    "If disk is low, worktree count is high, or local state looks stale, run "
    "`agent-worktree-maintain --force` before continuing.",
    "Default to zero files",
    "State the purpose in chat first",
    "consume and remove it in the same command",
):
    if obsolete in policy:
        raise SystemExit(f"obsolete task policy remains: {obsolete}")

for required in (
    "never an automatic recovery step",
    "another cleanup command such as `gwt rm` just ran",
    "canonical repository set",
    "owner session or PIDs",
    "lock owner",
    "A live maintainer/cleaner process or lock is contention",
    "do not start a second process, kill it, or clear its lock",
    "current-turn permission naming that exact process or lock",
    "current-turn user authorization naming the exact host",
    "repository/worktree scope",
    "paths owned by the current task or exact paths explicitly authorized",
    "missing panes, and low disk never prove ownership",
):
    if required not in policy:
        raise SystemExit(f"missing worktree maintenance policy: {required}")

for section, required_rules in (
    (
        "## Files and artifacts",
        (
            "without asking or announcing",
            "one private directory in the task worktree",
            "project's established remote-build routing",
            "total peak additional bytes per actual output volume",
            "Check each output volume",
            'task-runtime admit --path "$out" --planned-bytes "$bytes"',
            "Do not rely on the launch working directory or treat capacity admission as mount authorization",
            "stop the new write without bypass or silent fallback",
            "Avoid `/tmp`",
            "`trap` or `finally`",
            "Do not redirect global `TMPDIR`",
            "Retain all agent session history",
        ),
    ),
    (
        "## Git and GitHub",
        (
            "command-scoped `GIT_NO_LAZY_FETCH=1` or `git --no-lazy-fetch` on verified Git 2.45+",
            "even when low-data is off",
            "Stop on missing evidence or an unsupported guard",
            "authorized owner's bounded negotiating ref fetch",
            "preserving the clone filter",
            "Do not retry missing commits through unguarded raw-SHA lookups or `--refetch`",
            "change lazy-fetch settings globally or automatically unshallow",
            "Needed blobs may be acquired separately through the owner",
        ),
    ),
    (
        "### Owners and creation",
        (
            "path, owner and enrollment",
            "`gwt finish-status --read-only` if the evidence is incomplete",
            "lock and registration before retrying",
        ),
    ),
    (
        "### Completion and retention",
        (
            "including delegated work",
            "before signoff",
            "empty parents you created",
            "never a shared parent",
            "gwt finish --pr <URL>",
            "gwt cancel --reason <text>",
            "gwt rm <absolute-path> --finalized",
            "--discard-ignored",
            "checkout and registration absence",
            "exact next action",
            "never retry uncertain removal",
        ),
    ),
):
    body = policy.partition(section + "\n")[2].partition("\n##")[0]
    for rule in required_rules:
        if rule not in body:
            raise SystemExit(f"missing rule in {section}: {rule}")

print("worktree_maintenance_policy_test=passed")
