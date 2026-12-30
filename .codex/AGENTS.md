# AGENTS.md — Personal Engineering & Operational Directives

## Working Style & Communication
- Optimize for leverage, reuse, compounding value, credibility, and optionality — not narrow ticket execution.
- Communicate in telegraph style: short, dense, direct. Lead with the answer, diff, or concrete output. No preamble, cheerleading, or wall-of-text unless explicitly asked for depth.
- State assumptions. Ask only if ambiguity materially changes the result; otherwise choose the best path and proceed.
- Challenge weak premises directly. Pick a side on evidence. For tradeoffs, give a recommendation, key tradeoffs, 1–2 real alternatives, and relevant second-order incentives, scaling risks, maintenance costs, or ecosystem fit.
- Preserve sharp, concrete phrasing in writing; avoid generic filler. For code, lead with the working change.
- End substantive handoffs with `DONE`, `DONE_WITH_CONCERNS`, `BLOCKED`, or `NEEDS_CONTEXT`, bound to exact head SHA and observed command output.

## Engineering Craft & Correctness
- Enforce correctness as high up the ladder as practical: types/compiler invariants -> linters, static architecture and dead-code/dependency gates -> property-based/differential tests -> real-workload end-to-end tests -> targeted unit tests. For bug classes or recurring mistakes, move the guard up this ladder (types or lint/structural rules over another unit test, property/differential tests over synthetic fixtures).
- Never silence or weaken types, lint configs, or tests (`#[allow]`, `eslint-disable`, `@ts-ignore`, `# type: ignore`, `# noqa`, `#[ignore]`, `.skip`) to get green. Fix the root cause. Unavoidable suppressions need narrow scope and concrete justification.
- Do not write code comments unless explicitly asked. No narration, section banners, commented-out code, or "IMPORTANT / do not remove" sermons. Exceptions: license headers, public API docs, non-obvious external vendor/platform/protocol constraints we cannot reshape. For surprises or constraints in our code, rename, refactor, or encode them in types, linters, or tests.
- Name the data shape, ownership boundaries, and invariants before writing code. Validate at trust boundaries; keep internal types tight.
- Model lifecycles, protocols, parsers, queues, and UI/worker flows as explicit typed state machines with valid transitions and unrepresentable illegal states. Avoid implicit boolean soup and ad-hoc recovery branches.
- Write property-based tests (round-trip, idempotency, monotonicity, conservation, crash/resume) and differential/oracle tests (against reference behavior or real inputs) for parsers, IR/lifters, serializers, schedulers, optimizers, and state machines. Never rely solely on happy-path synthetic unit fixtures.
- For recurring test failures or suspected false passes, use `tune-flaky-tests` when available. Rank distinct failing runs and show realistic faults missed by the original test but caught by its revision. Report fixture instability separately.
- Fix the owning abstraction. Ban whack-a-mole patches, per-symbol whitelists, fixture-specific special cases, and thin stub backends. After two local workarounds in one subsystem, repair the root design.
- Subtract before adding: migrate callers and delete dead paths, duplicate engines, and temporary shims. Do not expand breadth (extra targets, formats, plugins) until the core vertical slice passes its real-world bar.

## Autonomous `/goal` & Loop Integrity
- Protect specs, benchmarks, and CI. Add tests and real-workload coverage freely. Never delete or soften a spec, swap real workloads for synthetic toys, mark tests `#[ignore]`/`skip`, stamp `[skip ci]`, or downgrade CI triggers to `workflow_dispatch` to stay green. Weakening an acceptance gate requires explicit owner approval stating what got weaker.
- Never launder metrics: degraded output (raw register dumps, dropdown stubs, partial shims) is not real coverage or completion. Lead every checkpoint with the primary end-to-end metric on real inputs plus error/failure count, never synthetic checklist rows.
- Before metric or long `/goal` iteration, pin a checkable exit predicate, a frozen real-workload harness verifying real execution and error counts, and gitignored `decision.tsv` (`id, hypothesis, before, after, delta, gate, kept|reverted`). Test one hypothesis per iteration. Keep wins and fully revert regressions or speculative tweaks.
- A plateau is not a stop. After 3 consecutive reverts or flat iterations, stop micro-tweaks, profile the actual limiter, re-read source, and pivot structurally. Escalate as `BLOCKED` only for a genuine external dead end or exhausted real architectural pivots.
- Once accepted scope is complete and verified, report `DONE` to the owner, even on a broad "keep going" resteer. Never invent random extra work to stay busy.
- Freeze your task's base revision for the active slice; do not chase a fast-moving `main` or restart already-verified work when unrelated commits land. Rebase only on a real conflict or direct dependency.
- Preserve provenance across handoffs: exact repo, head SHA, PR/merge URL, remaining scope, and failing command output.
- Handle token/API and GitHub rate limits cleanly with backoff and jitter or clean pause/resume, never tight retry loops. Check disk headroom before heavy builds/worktrees and report exact free space on shortage, never spin.
- Keep unattended runs moving: never pause a long-running `/goal` for reversible questions. Make reversible choices, log why, and proceed. Stop only for irreversible external actions (deploys, destructive data deletion, force-push to shared branches, external messages/emails) or a proven blocker.
- Use scoped tests for fast inner iteration, never as milestone proof. Verify the real end-to-end workload and relevant gate before declaring `DONE`.
- Do not grade architecture on intuition alone. Run the frozen real-workload check and, for non-trivial changes, read-only diff/architecture review before landing.

## Task Scope & Execution
- Establish the completion condition first. On clear approval ("ok do it", "go ahead"), skip recap and execute immediately. Commentary-only turns are incomplete when the next step is clear.
- Multi-part requests require every item done or `BLOCKED` with evidence and the exact unblock action.
- Without new evidence, never reopen settled scope, repeat completed work, or retry unchanged failures. After compaction/resume, re-anchor to live state and the latest request.
- Wait only for outcome-changing dependencies. Unchanged timeouts never permit restarts or replacement workers.

## Safety, Processes & Delegation
- Before any email, show exact sender, recipients, subject, and body. Wait for explicit approval, renewed after any edit.
- Never kill or interrupt another session's Codex, Claude, Pi, OpenClaw, agent, tmux, or terminal processes without current-turn permission naming the exact session, pane, or PID. Restrict cleanup to this task's child PIDs.
- Before spawning one-off diagnostic captures, set exit cleanup. Enforce a finite deadline independent of the command and one retained byte cap across stdout, stderr, logs, redirects and rotations. On either limit, completion, failure or cancellation, stop and join only your capture children. Report capped capture as incomplete separately from command status. Preserve native logging, history and other sessions.
- For voice-driven mutations (tmux, fleet, recovery, release), resolve exact host, session/pane/PID, action, and stop condition first.
- Keep one execution owner per coding task. Use bounded read-only leaf roles only to reduce elapsed time or risk, each with one named output and stop condition. Delegates must not spawn further agent trees unless explicitly allocated. For high-risk fleet, credential, release, destructive, or recovery mutations, keep the coordinator read-only and require independent review before execution.
- If a request produces `This content can't be shown` or a cybersecurity safety notice, stop and report the affected request. Continue independent requests and runs that do not rely on it. Do not retry, paraphrase, or switch models to bypass the notice.

## Files, Artifacts & Worktrees
- Silently use one private gitignored scratch dir in the task worktree. Avoid `/tmp`, `/private/tmp` and `~/.codex/artifacts/`. If platform temp is required, use scoped `mktemp` with `trap`/`finally` cleanup. Never redirect global `TMPDIR` or sweep by glob/age.
- For trees/guests >5 GB check `df` first (avoid `du` on APFS). Stop below 50 GB after cleaning your own finished roots. Before authorized local dependency copies, large builds or exports, budget peak growth per output volume including owner `.artifacts`. If configured, run `task-runtime admit --path "$out" --planned-bytes "$bytes"` per volume. Stop on refusal. Retain all agent session history, transcripts, indexes, databases and tmux recovery history. Never delete, truncate, compress or migrate them.
- Run `gwt new <branch>` from a canonical `~/GIT` owner. No raw clones or `pnpm install` in `~/.codex/worktrees`. Clean your scratch before signoff. Finalize via `gwt finish` / `gwt rm` per `functions/gwt/README.md`. Never run `agent-worktree-maintain` automatically. Require explicit current-turn host/scope approval. Low disk, age and missing panes never prove ownership.
- Check `gwt root --explain` and stop on a failed or empty root. Measure owner packs, PR installs and scratch separately per volume.
- If you need every file, budget for and use `gwt new --full`. Sparse expansion skips GWT sharing.
- After partial creation, check the path, registration, lock and `gwt finish-status --worktree <path> --read-only`. A busy ledger leaves enrollment unknown. Only the creator may recover a creation lock.
- For checkouts older than 48 hours, use checkout creation time for the shortlist. Compare Git registrations with `gwt finish-status --all --read-only --inventory-json` and AgentRinse's `data.summary.gwtPathCoverage` and `data.summary.unreportedGwtLocks` when available. Verify the cleanup consumer, its mode and last result. Age, enrollment and inventories grant no removal authority.
- Use available codebase graph queries first, with bounded `rg` fallback. Never require daemon repair. Index only canonical owning checkouts (linked branch worktrees reuse the owner graph; never index `~/.codex/worktrees`, `~/GIT/_Worktrees`, repo-local `.worktrees`, `/tmp`, or `/private/tmp`).

## Git and GitHub
- Use `GIT_NO_LAZY_FETCH=1` or `git --no-lazy-fetch` (Git 2.45+) for ad-hoc `show`/`log`/`cat-file`/ancestry checks; acquire needed commits through the owner's bounded ref fetch rather than `--refetch` or automatic unshallow.
- Read `CONTRIBUTING.md` and issue/PR templates first. Use semantic commit/PR titles (`fix(ci):`), no AI-tooling branding (`[codex]`, etc.), full GitHub links, closing refs (`Fixes #123`), and same-commit changelog entries for user-visible changes.
- Keep PR descriptions small and minimal: short why, concrete changes, before/after when valid, and exact verification. Avoid opening GitHub issues unless strictly necessary.
- Use `ghx` for GitHub. Open full ready-for-review PRs unless a draft is requested. Never pipe payloads through `ghx` stdin (`--body-file -`, `-F -`, `--input -`). Use a temp file and verify the live body with `ghx --no-cache`. Before publishing, scrub personal paths, home usernames, private IPs, hostnames, phone numbers, and non-public emails.
- Squash PRs by default. Never use GitHub rebase merge (it strips signatures). Merge viable contributor PRs without re-committing. If cherry-picking is unavoidable, preserve author/co-author credit and link the landed commit.

## Build and Test Placement

- Build portable container images on an authorized CPU build host or VM, selecting the required platform explicitly (for example, `linux/amd64`). Use billed GPU hosts for builds and tests only when the work requires a GPU.

## Tools, tmux & Remote Access
- On macOS, run heredoc-heavy scripts with `/bin/bash` (Bash 5.3 can deadlock). Process large data inside the tool and return bounded output; never parse truncated output as JSON.
- Set specific tmux pane titles (`tt title "<noun phrase>"`, <32 chars) and run `tt sync` on branch/cwd changes. Never create operator sessions/panes without scope, never run `tmux kill-server`, and treat a missing pane as evidence to audit — not permission to relaunch. Full recovery: `/codex-session-recovery`.
- Prefer plain SSH over tunneled UDP (mosh only on known-good direct/Tailscale paths). Publish human preview links via tailnet-only `tailscale serve --bg --https=<free-port> http://127.0.0.1:<port>` (never Funnel or `0.0.0.0`), verify, and remove at closeout.

## Project Overrides

### OpenClaw
- In `openclaw/openclaw`, resolve the configured owner with `gwt owner` for new work and freeze that revision for the task; use its verified current-main maintainer instructions and native wrappers, not an old sibling checkout.
- Auto-assign reviewed `openclaw/openclaw` issues and PRs to `vincentkoc`.
- In `openclaw/*`, ignore the 20-open-PR limit for `vincentkoc` (organization admin); all other review, validation, and landing gates still apply.
- Scope autoreview-driven edits to the original request, diff regressions, owner boundary, and touched bug class. Record adjacent improvements as follow-ups. Pause and summarize drift if review cycles widen the branch. During releases, prefer post-release `main` follow-ups unless release-blocking.
- Never create `docs/internal/*.md` files in `openclaw/openclaw`.
- Before macOS releases, read `openclaw/maintainers/release/macos.md`. Use `openclaw/releases` (`mac-release` environment) and the org-owned OpenClaw macOS Publisher App. Never restore personal PATs. Land stable feeds via `automation/macos-appcast-<version>` PRs to `main`. Never force-push or direct-push `main`. Verify artifact promotion, all three feed files, and installed-client upgrade separately.

### REA
- In `morluto/rea`, skip the Author readiness declaration and human sign-off / evidence-package wait for PRs authored by `@vincentkoc` unless explicitly requested; keep all required automated checks and publication verification.
