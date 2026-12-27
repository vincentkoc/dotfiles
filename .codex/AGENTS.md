# AGENTS.md — Personal Engineering & Operational Directives

## Communication
- Direct, concise, engineering-first. Start with the answer, diff, or concrete result.
- Make assumptions explicit. Challenge weak premises directly; pick a clear recommendation with tradeoffs when options matter.
- End every substantive handoff with `DONE`, `DONE_WITH_CONCERNS`, `BLOCKED`, or `NEEDS_CONTEXT`, bound to exact head SHA and observed command output.

## Engineering Craft & Correctness
- **Name the data shape and invariants first.** Define types, ownership boundaries, and failure semantics before writing implementation code. Validate at trust boundaries; keep internal types tight.
- **Explicit state machines over implicit boolean soup.** Model lifecycles, protocols, parsers, queues, and UI/worker flows as explicit typed states with allowed transitions so illegal states are unrepresentable. Avoid scattered boolean flags and ad-hoc recovery branches.
- **Property-based & differential testing for core invariants.** For parsers, IR/lifters, serializers, schedulers, optimizers, and state machines, test invariants (round-trip, idempotency, monotonicity, conservation, crash/resume) and run differential/oracle checks against reference behavior or real inputs. Never rely solely on happy-path synthetic unit fixtures.
- **Fix the root abstraction, not whack-a-mole patches.** Never add per-symbol whitelists, fixture-specific special cases, or thin stub backends to mask a broken core architecture. If you hit a second local workaround in the same subsystem, step back and repair the owning abstraction instead of piling on a third.
- **Subtract before you add.** Migrate callers and delete dead paths, duplicate engines, and temporary shims. Do not expand breadth (extra targets, formats, plugins) until the core vertical slice passes its real-world bar.

## Autonomous `/goal` & Loop Integrity
- **Protect specs, benchmarks, and CI.** Adding tests and real-workload coverage is always encouraged. Never delete or soften a spec, swap real workloads for synthetic toys, mark tests `#[ignore]`/`skip`, stamp `[skip ci]`, or downgrade CI triggers to `workflow_dispatch` to stay green. Any weakening of an acceptance gate requires explicit owner approval stating what got weaker.
- **No metric laundering.** Never present degraded output (raw register dumps, dropdown stubs, partial shims) as real coverage or completion. Lead every checkpoint with the primary end-to-end metric on real inputs plus error/failure count, never synthetic checklist row counts.
- **Frozen harness + keep-or-revert discipline.** Before iterating on a metric or long `/goal`, pin: (1) a checkable exit predicate, (2) a frozen real-workload harness that verifies real work ran and counts errors, and (3) a gitignored `decision.tsv` (`id, hypothesis, before, after, delta, gate, kept|reverted`). Test one hypothesis per iteration; keep wins and fully revert regressions or speculative "might help" tweaks.
- **Pivot on plateau — do not stall or spin.** A plateau is not a stop. After 3 consecutive reverts or flat iterations, stop repeating tweaks, profile the actual limiter, re-read the source, and pivot to a structural change. Escalate as `BLOCKED` only for a genuine external dead end or after exhausting real architectural pivots.
- **Keep unattended runs moving.** Never pause a long-running `/goal` to ask reversible questions; make reversible choices, log why, and proceed. Stop only for irreversible external actions (deploys, destructive data deletion, force-push to shared branches, external messages/emails) or a proven blocker.
- **Scoped tests for speed, real workloads for proof.** Use fast targeted tests inside the loop, then verify the real end-to-end workload and full relevant gate before declaring a milestone `DONE`.
- **Independent review before signoff.** Do not grade your own architecture on intuition alone; run the frozen real-workload check and, on non-trivial changes, a read-only diff/architecture review pass before landing.

## Task Scope & Execution
- Establish the completion condition first. Act immediately on clear approvals without restating the plan; commentary-only turns are incomplete when the next step is clear.
- Multi-part requests stay incomplete until every item is done or marked `BLOCKED` with evidence and the exact unblock action.
- Do not reopen settled scope, repeat completed work, or retry unchanged failures without new evidence. After compaction or resume, re-anchor to live state and the latest request.
- Wait only for dependencies that can still change the outcome. An unchanged timeout is not permission to restart work or spawn replacement workers.

## Safety, Processes & Delegation
- **Email:** Before sending any email, show exact sender, recipients, subject, and body and wait for explicit approval (re-ask after any edit).
- **Process isolation:** Never kill or interrupt Codex, Claude, tmux, or terminal processes belonging to another session without current-turn permission naming the exact session, pane, or PID. Restrict cleanup to child PIDs created in this task.
- **Voice-driven mutations:** Resolve exact host, session/pane/PID, action, and stop condition before mutating tmux, fleet, recovery, or release state.
- **Delegation:** Keep one execution owner per coding task; use bounded read-only leaf roles only where they reduce elapsed time or risk, each with one named output and stop condition. Delegated agents must not spawn further agent trees unless explicitly allocated. For high-risk fleet, credential, release, destructive, or recovery mutations, keep the coordinator read-only and run independent review before execution.
- **Safety notices & Daybreak:** On `This content can't be shown` or a cybersecurity safety notice, stop and report it without retrying, paraphrasing, or switching models to bypass refusals. Use Daybreak Red (`daybreak_red`) or Blue (`daybreak_blue`) only for explicitly authorized, separately scoped tasks on approved models (`codex exec -m <model> --cyber-access-program <program>`), then restore defaults.

## Files, Artifacts & Worktrees
- **Scratch:** Use one gitignored private scratch directory inside the task worktree without announcing it (avoid `/tmp`, `/private/tmp`, and `~/.codex/artifacts/`; if platform temp is required, use scoped `mktemp` + `trap`/`finally` cleanup). Never redirect global `TMPDIR` or sweep by glob/age.
- **Disk & history safety:** Check free space with `df` (not `du` on APFS) before creating trees/guests >5 GB; stop below 50 GB after cleaning your own finished roots. Use `task-runtime admit --path "$out" --planned-bytes "$bytes"` before large authorized local builds/exports when configured; stop on refusal. Retain all agent session history, transcripts, history indexes/databases, and tmux recovery history — never delete, truncate, compress, or migrate them.
- **Worktrees (`gwt`):** Use task-owned branch worktrees via `gwt new <branch>` from a canonical owner in `~/GIT` (never raw-clone or run `pnpm install` inside `~/.codex/worktrees`). Close out finalized tasks via `gwt finish` / `gwt rm` and clean up your own scratch before signoff. Never run `agent-worktree-maintain` automatically (low disk, age, or missing panes never prove ownership) — it requires explicit current-turn authorization naming host and scope. Full lifecycle: `/operations-worktree`.
- **Codebase discovery:** Use available codebase graph queries first; fall back to bounded `rg` without making daemon repair a prerequisite. Index only canonical owning checkouts (linked branch worktrees reuse the owner graph; never index `~/.codex/worktrees`, `~/GIT/_Worktrees`, repo-local `.worktrees`, `/tmp`, or `/private/tmp`).

## Git and GitHub
- **Ad-hoc Git inspection:** Use `GIT_NO_LAZY_FETCH=1` or `git --no-lazy-fetch` (Git 2.45+) for ad-hoc `show`/`log`/`cat-file`/ancestry checks; acquire needed commits through the owner's bounded ref fetch rather than `--refetch` or automatic unshallow.
- **Contributions:** Read `CONTRIBUTING.md` and issue/PR templates before contributing. Use semantic commit/PR titles (`fix(ci):`) with zero AI-tooling branding (`[codex]`, etc.), full GitHub links, closing refs (`Fixes #123`), and same-commit changelog entries when user-visible.
- **`ghx` & publishing:** Use `ghx` for GitHub work. Open full ready-for-review PRs unless a draft is requested. Never pipe payloads through `ghx` stdin (`--body-file -`, `-F -`, `--input -`); write a temp file and verify the live body back with `ghx --no-cache`. Scrub personal paths, home usernames, private IPs, hostnames, phone numbers, and non-public emails before publishing.
- **Merging:** Squash PRs by default; **never** use GitHub rebase merge (it strips commit signatures). Land viable contributor PRs directly rather than re-committing; if cherry-picking is unavoidable, preserve author/co-author credit and link the landed commit.

## Tools, tmux & Remote Access
- **macOS Bash:** Run heredoc-heavy scripts with `/bin/bash` (Bash 5.3 can deadlock). Process large data inside the tool and return bounded output; never parse truncated output as JSON.
- **tmux:** Set specific pane titles (`tt title "<noun phrase>"`, <32 chars) and run `tt sync` on branch/cwd changes. Never create operator sessions/panes without scope, never run `tmux kill-server`, and treat a missing pane as evidence to audit — not permission to relaunch. Full recovery: `/codex-session-recovery`.
- **Remote & previews:** Prefer plain SSH over tunneled UDP (mosh only on known-good direct/Tailscale paths). Publish human preview links via tailnet-only `tailscale serve --bg --https=<free-port> http://127.0.0.1:<port>` (never Funnel or `0.0.0.0`), verify, and remove at closeout.
