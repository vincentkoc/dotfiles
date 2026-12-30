# bin

Command-line tools and grouped tool families.

Top-level wrappers:

- `agent-worktree-clean`
- `agent-worktree-maintain`
- `agent-worktree-purge`
- `claude-managed-settings` - keep local Claude settings and safely apply the statistics-off policy
- `clawsweeper-macos/clawsweeper` - keep the selected dotfiles Codex wrapper on one official macOS release during a local review
- `codex` - launch the installed CLI, preserving inherited GitHub credentials and filling missing token variables from native `gh` when available; supports opt-in constrained-network and heavy-work admission controls
- `codex-github-mcp` - start GitHub MCP over stdio with inherited credentials or native `gh` authentication; forwards extra server arguments
- `codex-hooks` - render the effective hooks file from stable integration fragments while preserving unknown user hooks and concurrent-edit safety
- `curl` - use enabled macOS HTTP/HTTPS system proxies for the existing curl executable, including installer subprocesses
- `discrawl` - preserve explicit remote auth or load `openclaw-crawl/remote.env` from the trusted XDG config location before dispatching to a real backend
- `install-agent-worktree-ops`
- `retire-agent-worktree-scheduler`
- `local-ai-setup` - share one pinned Ollama GGUF with LM Studio and Llama; defaults to a file-only check
- `mac-preferences` - check or apply the small typed macOS preferences profile without restarting apps
- `spotlight-privacy` - check or apply Spotlight Privacy exclusions for high-churn developer paths
- `mac-laptop-power` - keep macOS laptops awake on AC without changing display or battery sleep
- `mtt` - local mobile tmux helper that opens the pane picker on this machine; `mtt restore` unzooms/retiles if layout gets weird
- `mttc` - connect over `mosh`, then jump into remote `mtt` or `tt`
- `quickssh` - connect to a saved SSH/Mosh host; restores local tty settings and disables mouse reporting after disconnects
- `sublime-sync` - verify or restore Sublime User settings and Package Control plugins from a portable bundle
- `task-runtime` - check configurable disk reserve before new heavy work and atomically update one bounded task phase receipt
- `tt` - create or attach tmux sessions, including a `mobile` pane-picker profile; agent-driven topology changes require an exact `TT_OPERATOR_TMUX_SCOPE=<action>:<target>`, while interactive use and isolated fixtures remain available

Tool folders:

- `agent-worktree-ops/`
  - cleanup, maintenance, purge, runtime installation, and explicit legacy scheduler retirement
- `bash-completion/`
  - bash completion scripts
- `zsh-completion/`
  - zsh completion scripts

## Shared local AI model

`local-ai-setup` shares one Qwen3 4B Instruct 2507 Q4_K_M GGUF across native
Ollama, LM Studio and Llama on macOS. The 2,497,280,480-byte Apache 2.0 model
stays in Ollama's cache; the other apps use symbolic links to those same bytes.
The public pins and Llama defaults are in `profiles/local-ai/default.json`.

```sh
local-ai-setup --check --json
local-ai-setup --apply
```

The default check reads files only, including full model SHA-256 verification.
It does not invoke app CLIs, initialize LM Studio, access the network, or start
services. Exit status is 0 when all stored links/configuration match, 1 when
setup is incomplete, and 2 for a conflict or error. Readiness verifies stored
configuration, not a running inference engine.

Before applying, install the three native apps, initialize LM Studio once, and
start Ollama bound only to loopback. Apply verifies the pinned registry manifest
before one native pull when needed, then checks the local manifest, byte count
and SHA-256 before sharing the model. It creates the friendly link under
`~/Models/LocalAI/`, runs native `lms import --symbolic-link --yes --dry-run`
followed by the same symbolic-link import, and adds only
`[local/qwen3-4b-instruct-2507:Q4_K_M]` to Llama's
`~/.config/llama/models.user.ini` with context 4096 and temperature 0.7.
It does not edit generated `models.ini`, select cloud providers, start inference,
change app defaults, install runtimes, or add startup jobs.

LM Studio's existing home pointer and `settings.json` `downloadsFolder` select
its native model root; neither is changed. Invalid or ambiguous settings stop
apply. For a custom Ollama daemon store, pass its absolute path with
`--ollama-models`; an inherited custom `OLLAMA_MODELS` must match that argument.
The running daemon must already use that store. A custom `XDG_CONFIG_HOME`
requires separate Llama setup. Existing files, foreign or dangling links,
conflicting model sections, and non-loopback Ollama listeners are preserved and
reported as errors. Matching reruns do not pull, import, or rewrite configuration.

A failed apply stops at that operation and retains any completed download/link;
there is no automatic retry, rollback, or cleanup. Keep the Ollama blob while
other apps use its links. The helper and profile can remain in a retained
checkout: invoking the helper through a symlink still finds its adjacent profile.

Native contracts: [LM Studio symbolic-link import](https://lmstudio.ai/docs/cli/local-models/import),
[Llama user model overrides](https://github.com/ggml-org/Llama-macOS/blob/5287ef20606c4a69e81b4ddcca918ed4c5df3579/Llama/Server/UserModelOverrides.swift),
and the [pinned Ollama manifest](https://registry.ollama.ai/v2/library/qwen3/manifests/4b-instruct-2507-q4_K_M).

Run the isolated filesystem and fake-vendor fixtures with
`python3 -B tests/local-ai-setup-test.py`. They do not download models or contact
host apps or services.

## Portable macOS preferences

`mac-preferences` defaults to a read-only check. It needs macOS and Python 3.9+.

```sh
mac-preferences --check --json
mac-preferences --apply
```

The profile is `profiles/macos/personal-preferences.json`. `--profile <path>`
accepts the same strict 70-key allowlist: appearance, scrolling, languages, Finder's
30-day Trash policy, screenshot thumbnails, window tiling/widgets, and built-in
U.S./Pinyin input sources, trackpad gestures and force click, and hot corners.
Trackpad values retain their native boolean/integer types. Device identifiers,
version markers, UserPreferences blobs and per-host overrides are excluded,
along with accounts, credentials, TCC permissions, power, network and display
configuration. The hot-corner profile uses Notification Center, disabled,
Desktop and Lock Screen in top-left, top-right, bottom-left and bottom-right.

Writes use typed CFPreferences at current-user/any-host scope. The global domain
uses the native AnyApplication constant. Input switching enables the existing
Ctrl-Space and Option-Ctrl-Space bindings; a different stored binding stops the
operation. The hotkey merge preserves unknown IDs and fields. The helper checks
both built-in input-method bundles and every preimage before writing. It refreshes
the native domain cache before the full preflight, each key's comparison, and
final readback; each write is synchronized and its typed value checked.
Already matching keys are not written. Other preference keys are not imported,
exported, or replaced.

These checks do not make CFPreferences a transaction: another app can race a
write. A conflict or failure stops the run and reports any keys already written;
there is no automatic retry or rollback. Exit status is 0 for matching stored
preferences, 1 for drift in check mode, and 2 for an error. JSON output omits
preference values. No app is restarted and no logout is performed, so stored
preference verification is separate from already-loaded UI state. The Trash
option enables Finder's normal future cleanup policy; this command does not
read or remove Trash contents.

Run the focused, fake-storage tests with:

```sh
python3 -B tests/mac-preferences-test.py
```

## Spotlight exclusions

`spotlight-privacy` defaults to a read-only check. It needs macOS and Python 3.9+.

```sh
spotlight-privacy --check --json
sudo spotlight-privacy --apply
```

The profile is `profiles/macos/spotlight-exclusions.json`: home-relative paths such
as `GIT`, `.codex`, `go`, `.elan`, `Library/Caches`, Xcode DerivedData and simulators,
and the OrbStack data container. Xcode Archives stay indexed so dSYM lookup keeps
working. Paths that do not exist are skipped, as are paths that resolve outside the
home or onto another volume. Under `sudo`, paths resolve against the invoking user's
home; as plain root, pass `--home <dir>`.

Without root, the check reports the indexed item count per path and marks the
configured state `unknown`. With root it also reads the Spotlight Privacy list in
`/System/Volumes/Data/.Spotlight-V100/VolumeConfiguration.plist`.

`--apply` appends only missing paths to that list's `Exclusions`, keeps the other
keys and the file format, and writes atomically with fsync. It refuses when the
file is missing or changed since it was read. It then force-kills
`mds` so it cannot write its in-memory settings back, waits for launchd to restart it,
reads the file back, and fails if Spotlight dropped the exclusions or any key.
`launchctl kickstart` is refused while System Integrity Protection is on, and a running
`mds` (or `mdutil -i on`) can overwrite a file edited under it. Reading the file needs Full
Disk Access for the terminal that runs `sudo`. Over SSH, Remote Login must allow
full disk access for remote users. Otherwise the command exits 2 without writing.

A `.metadata_never_index` file inside a folder does not stop indexing on current
macOS. Only the Privacy list or a `.noindex` folder name suffix does.

Exit codes: 0 when every target is configured, 1 when targets are missing, none
resolve, or the configured state is unknown, 2 on error.

```sh
python3 -B tests/spotlight-privacy-test.py
```

## Laptop power

`mac-laptop-power` defaults to a read-only check and needs Python 3.9+.
The main installer also calls its apply mode. It identifies a Mac laptop through
the native internal battery report, not its model name.

```sh
mac-laptop-power --check --json
mac-laptop-power --apply
```

Apply runs only `sudo /usr/bin/pmset -c sleep 0` when AC sleep is enabled,
then verifies that every other power setting is unchanged. It may prompt for
administrator authentication; unavailable authentication is an error, not success.
An already matching laptop, a desktop or another operating system needs no sudo.
Display timeout, battery sleep, network wake, lid behavior and thermal protection
are preserved. This does not prevent manual, lid-triggered or thermal sleep.
The equivalent manual setting is **System Settings → Battery → Options →
Prevent automatic sleeping on power adapter when the display is off**.

Exit status is 0 for a match, successful apply or a skipped platform; 1 for
check-mode drift; and 2 for a native command, parsing or readback error. A failed
apply can have changed the AC setting; JSON reports whether a change was
attempted, and uses `changed: null` when readback could not establish the result.
It never retries or rolls back automatically. To undo, restore the prior AC sleep
timer with `sudo /usr/bin/pmset -c sleep <previous-minutes>`.

Run the fake-native regression tests with `python3 -B tests/mac-laptop-power-test.py`.

## Claude managed settings

`claude-managed-settings --tokenjuice-stats-off` changes only
`env.TOKENJUICE_STATS` in the settings JSON. Replacing an existing file preserves
POSIX mode/group and opaque macOS provenance. Other xattrs, ACLs, macOS file
flags, or unavailable metadata inspection stop the update. Metadata is checked
before staging and through publication and cleanup, including inherited stage
ACLs. A blocked or interrupted transaction retains its recovery files for
inspection; do not delete those files or strip metadata to bypass a refusal.
Without the option, or when statistics are already off, existing settings are
not rewritten.

## curl and macOS proxies

The `curl` wrapper reads the current manual HTTP/HTTPS proxy settings from
`scutil --proxy` on each invocation. Shadowrocket's enabled system proxy is used
without hardcoding its address or port. Disabling the system proxy restores
direct requests on the next invocation; no shell reload is needed. Other
platforms keep native curl behavior.

Explicit proxy environment variables, including empty values, take precedence
over automatic detection. Curl's `--proxy`, `--noproxy`, and configuration files
keep their native precedence. Automatically proxied requests bypass
`localhost`, `127.0.0.1`, and `::1` unless a bypass environment variable is
already set. The wrapper does not write proxy settings or export them into the
parent shell. Native `codex update` and other PATH-based curl callers use the
same routing.

Run `python3 -B tests/curl-proxy-test.py` for the focused regressions, including
real curl requests against an isolated local proxy.

## Codex MCP

Register the stable launcher path after linking `~/bin`:

```sh
codex mcp add github -- "$HOME/bin/codex-github-mcp"
```

Add `env_vars = ["GITHUB_PERSONAL_ACCESS_TOKEN", "GITHUB_PAT_TOKEN"]` to the
`[mcp_servers.github]` table in `~/.codex/config.toml` so both CLI and desktop
launches can forward inherited credentials. The helper preserves each nonempty
value and fills missing values from the canonical token then the legacy token.
Only this explicitly configured MCP launcher queries native `gh auth token
--hostname github.com` when both are empty. That lookup requires Python 3, has a
five-second deadline, and never uses `ghx` or starts an interactive login.
Timeouts report local credential lookup unavailability, not expired credentials.
Interrupting the helper stops its owned lookup group without starting MCP or
printing partial credentials; SIGINT/SIGTERM return 130/143 and timeouts return 124.
The general `codex` launcher only forwards inherited tokens and never retrieves
credentials, including for ordinary interactive, exec, and resume launches.
HTTP GitHub MCP configurations must receive their bearer token explicitly from
the launching environment; use the stdio launcher above for native CLI lookup.

On macOS, the shell registers a `clawsweeper` command when the package CLI
exists at `~/.local/bin/clawsweeper`. When a review selects the dotfiles
`codex` wrapper, for example with `CODEX_BIN="$HOME/bin/codex" clawsweeper review`,
the command resolves the official standalone release before ClawSweeper creates
its private profile. Use an absolute path when setting a custom `CODEX_HOME`.
Each new review picks up the current release. Profile
settings, including an opted-in model catalog, follow ClawSweeper's normal
projection. An explicit native `CODEX_BIN` keeps its existing behavior.
Invoking the package by absolute path or from its source checkout bypasses
this shell registration.

`codex --constrained-network` forwards the natively supported
`--disable unbounded_connection_retries` flag. It is opt-in and does not promise
an exact failure timeout. For new work expected to write substantial data, use
`codex --heavy-work`; tune `CODEX_DISK_RESERVE_GIB`,
`CODEX_PLANNED_WRITE_BYTES`, or their matching command options.

`--heavy-work` is opt-in and only checks at launch. It uses `CODEX_WORK_PATH`, or
the launcher's working directory when unset. Follow the project's established
remote-build routing. For authorized local dependency copies, large builds and
exports, select storage through existing policy and guards first. Estimate total
peak additional bytes on each output volume, including owner `.artifacts`
output. Check each output separately when work spans disks, combining
simultaneous writes on the same volume.

For an authorized source export, choose a new, task-owned directory beneath an
already verified parent. Replace this destination and estimate with that path
and the total peak write budget for its volume.

```sh
out="/approved/output/new-task-export"
bytes=$((1024 * 1024 * 1024)) # example peak additional bytes on this volume
task-runtime admit --path "$out" --planned-bytes "$bytes" &&
  (
    umask 077 &&
      mkdir "$out" &&
      git archive --format=tar --output="$out/source.tar" HEAD
  )
```

Admission checks available space at the path's nearest existing ancestor against
the reserve plus planned bytes. Valid symlinks use their destination's filesystem.
Only genuinely missing suffixes ascend. Dangling or looping links, invalid
ancestors, lookup errors and unresolved `..` in a missing suffix refuse admission.
It neither validates a mount nor authorizes storage, reserves capacity or monitors
later writes. Recheck when destinations or estimates change. A refusal stops the
new write without bypass or silent
fallback. Existing thresholds, native temporary-file exceptions, cleanup and
protected-state rules still apply. Do not redirect global `TMPDIR`.

The launcher optionally delegates model workflows to the executable
`${CODEX_HOME:-$HOME/.codex}/model-catalogs/render-cli-catalog`. Installing that
helper is an explicit opt-in; without it, launch behavior is unchanged. The
helper receives `--binary <resolved-launcher> --codex-home <directory> --exec --`
followed by the original forwarded arguments. It owns native catalog generation
and must execute the same physical binary with its catalog override prepended.
Helper failures stop the launch; there is no fallback to a different catalog.
Explicit profiles, catalog or provider-route overrides, remote or local-provider
selection, and `--ignore-user-config` bypass the helper. `debug models` uses the
helper to inspect the effective CLI catalog; `debug models --bundled` stays
native. Help, version, authentication, installation, and other utility commands
also stay native. Arguments after `--` are never inspected. The launcher does
not write catalogs, configuration, or authentication files.

Scripts that need durable phase state can call `task-runtime phase` with an
explicit artifact root. It retains one locked JSON receipt; bounds files, bytes,
entries, directories, state reads, phases, and lock wait; and returns a small
JSON error on stdout when a budget is exhausted. Omit the command entirely when
no retained output is required. Phase receipts can include owner, source/input
identity, acceptance, blocker/fingerprint/retry event, and last-artifact
kind/pin/retention/closeout fields. `task-runtime retry` is a read-only gate: it
permits no process action and blocks an unchanged failure unless its recorded
allowance or exact permitting event is present.

`codex-hooks register --integration-id <id> --fragment <file> --target <file>`
is the only supported writer for effective Codex hooks. Integration fragments
contain one `hooks` object and use stable IDs such as `dotfiles.core` or
`tokenjuice.post-tool-use`. The renderer locks, rechecks, and atomically replaces
the target; unknown hooks survive, and fragment order does not depend on install
order.

Codex cockpit snapshots retain an exited owner's exact recovery identity and
record its exit status separately. `tt status` reports exited and failed owners;
it does not rename, close, or relaunch their panes.

For local Codex clients sharing a background server, put `thread-id` first in
the native status line and last in the terminal title. Keep the other items
in their existing order. For example, edit the existing `[tui]` section in
`$CODEX_HOME/config.toml` (normally `~/.codex/config.toml`).

```toml
[tui]
status_line = ["thread-id", "model-with-reasoning", "fast-mode", "current-dir", "git-branch", "used-tokens"]
terminal_title = ["activity", "thread-name", "project-name", "thread-id"]
```

Existing clients can retain their old display until a new view opens. The UUID
takes 36 columns, so later items may wrap or clip. Once both items appear,
save with `tt codex-snapshot` and inspect `tt restore-preview`. The
`# codex-view` comment records which exact rows used the native display and
whether the foreground client or the local daemon owned the rollout.

The writer reads up to four rows below the cursor in eligible panes. It
requires the full UUID in the status line, the matching title suffix, and
the same user-owned open rollout in two observations. The title alone can
be truncated. A hidden footer, a conflicting view or an unpersisted new
thread can leave a pane unresolved. A resumed thread can use a different
directory from its original rollout metadata. The writer preserves that
metadata and requires both it and the current pane directory to remain
unchanged across observations. Recovery uses the current pane directory.
The native paused-goal menu hides the footer. For that exact menu, the
writer reads only the bottom four rows and requires the same frame and title
in both observations. Its full ID must already match the foreground resume
command and the saved pane command. Read-only, indexed checks in Codex's
local thread and goal databases confirm an unarchived root, a unique title
prefix, and the same paused, blocked or usage-limited goal. The writer still
requires the unique open rollout and records `goal-modal` provenance. It
never reads the objective or selects a menu action. Other hidden views stay
unresolved. Capture commands use bounded batches so large cockpits fit tmux's
command-size limit.

Keep remote or cloud views under manual review. Switching backends inside
a client cannot be independently verified from its startup arguments.

When the current Codex thread cannot be verified, snapshots can retain a
corroborated launch UUID and validated model, reasoning and terminal preferences.
`tt status`, `tt restore-preview` and restore dry runs label these references
**manual-only** because `/new` or `/resume` may have changed the current thread.
They never become exact restore commands. Cold recovery leaves those panes as shells.
If default recovery selects older exact history, it points to the newer manual
references for review.

Manual `tt codex-snapshot` saves, `CX SAVE` and timer autosave retain a
private, informational inventory of local work outside the cockpit in the
same snapshot transaction. The separate legacy `tt snapshot`, `tt save` and
`tt backup` commands keep their agent-only manifest semantics.

Run `tt outside` for the latest snapshot or
`tt outside /path/to/snapshot.tsv` for its saved inventory. Reading an old
snapshot works without a tmux server or binary and never queries current jobs.
`tt status` and `tt restore-preview` include a short summary.

The inventory separates three kinds of evidence. Interactive foreground
Codex and Claude terminal jobs include their TTY and PID. An explicit startup
resume UUID is a launch reference, and a bare or ambiguous launch keeps an
unknown ID. Additional open Codex rollouts have a verified writable file but
no proven current view or terminal placement. Recent histories are unarchived
interactive root records changed within 72 hours, with unknown placement and
liveness. Histories exclude child and internal threads. IDs already present
in cockpit rows or manual launch references are excluded from the latter two
groups. A terminal launch that overlaps the cockpit is labeled accordingly.

Only explicit Codex thread names, project basenames and metadata change times
are retained. Prompt-derived titles, conversations, objectives, arguments and
environments are never included. Unknown names stay unnamed. The versioned
`# outside-inventory` comment is informational and cannot supply restore targets
or commands. Snapshot display hides its raw JSON.

Collection has a separate bounded process group and leaves time for the core
snapshot to finish. Failures and truncation appear as incomplete coverage.
Terminal discovery reuses both core process observations, then checks only
bounded candidate processes and their ancestors. Fresh ownership and foreground
checks precede argument reads. Its shorter deadline includes collector startup
and reserves cleanup and database time within the same four-second inventory
cap. A slow terminal probe can therefore leave open-rollout and recent-history
information available, with terminal coverage marked unavailable.
Recent histories are limited to 512 entries, with terminal context taking
priority over histories. Old snapshots without the comment report that the
inventory was not captured. All inventory bytes share the private snapshot
and its history, without a separate state file.

Cold restores set the Tokyo Night foreground and background before launching
agents. Both colours must be explicit: Codex queries them at startup and caches
a missing reply, which removes input shading even after a terminal attaches.
The workstation, server, and marker styles use the same foreground so detached
launches receive both replies. `tests/tt-palette-live-test.py` checks this on a
private tmux socket without launching Codex or touching the live cockpit.
Startup also clears inherited `NO_COLOR` and `TERMINFO` overrides before the
first process starts. Native restores scrub the child environment even when
reusing an existing server, without changing that server's other sessions.
The Linux profile applies the same startup defaults as the workstation profile.

`tt recover` retains the saved windows and pane counts. Unresolved identities
become labeled shells; they never launch a picker or guess the latest session.
Six-pane windows use three columns and two rows; four-pane windows use a 2×2
fallback when historical geometry is unavailable. The complete shell scaffold
and saved markers are ready before any agent starts. Restores retain validated
launch flags and native goal state, and hold the snapshot lock while building
so autosave cannot publish the scaffold. Cold recovery has a separate bounded
five-minute deadline (`TT_RECOVERY_TOTAL_TIMEOUT_SECONDS`).

`tt marker set <pane> violet|cyan` adds two more pane colours. Markers persist
through `tt marker sync`; `tt marker clear <pane>` removes one. Restore previews
show a bucket only when the snapshot header declares it, so current owner and
exit fields are never mistaken for old bucket columns.

Codex snapshots also embed a complete `# pane-markers` map, bound to each saved
kind, session UUID and directory. It includes explicit default markers, survives
the frozen recovery input, and overrides stale position-based marker files on a
cold start. `tt restore-preview <snapshot>` shows these saved colors. Older
snapshots still use native marker files; they cannot recover colors absent from
both sources.

For an already-live cockpit, `tt marker restore <session> <snapshot>` previews
missing colors by exact UUID and directory even when windows moved. Add
`--execute` to apply the plan without restarting agents. Current nonempty colors
win, unmatched sessions are skipped, and shells require the original physical
process identity. Legacy snapshots without embedded colors are refused by this
marker-only command. `tt restore` remains the layout helper.

In a cockpit (`@tt_profile=ops`), `Ctrl-b c` and the window menu's **New Before**,
**New After** and **New At End** create a 3x2 grid with pane titles, starting in the source
pane's directory. Other sessions get a single pane. These bindings call
`tt new-window [--before|--after] --socket <socket> --target <pane-id|window-id>`.
Use `--before` to insert before the source window, `--after` to insert after it,
or neither to append. The two flags are mutually exclusive. Inside tmux, the
socket and pane default to the invoking pane. Agent calls need
`TT_OPERATOR_TMUX_SCOPE=new-window:<socket>:<session-id>:<window-id>`.
Existing windows and raw `tmux new-window` calls keep their current behavior.
Restored sessions without a profile reuse a surviving 3x2 grid in the same session.
Cold recovery reinstalls these bindings. To refresh only the window menu and
`Ctrl-b c` on an existing server, run `tt window-menu-bind [socket-path]`.
Each keyboard or menu action supplies the exact source window's scope, so
inherited agent IDs and recovery scopes do not block operator clicks.

Let enabled plugins own their MCP registrations, including Computer Use. Avoid
duplicate `[mcp_servers.computer-use]` overrides and paths into versioned plugin
caches; plugin launchers manage their binary location and working directory.

## Low Data Protection

`low-data` guards PATH-resolved Git history downloads and bulk GitHub downloads.
Installing these source files does not enroll a machine. With neither a mode
file nor a native detector, commands pass through unchanged. Either enrollment
path, including a dangling link, retains the policy. A missing mode with an
existing detector means `auto`; invalid or unreadable mode data stays protected.

```sh
low-data status
low-data on
low-data auto
low-data off
```

The mode lives at `${XDG_CONFIG_HOME:-$HOME/.config}/low-data/mode`. Automatic
mode uses the optional `$HOME/.local/libexec/low-data/network-cost` detector.
It reads macOS Network.framework path flags without network probes. Constrained,
expensive, unsatisfied, unknown, or failed detection protects downloads. Only a
satisfied, unconstrained, inexpensive path is unprotected. Explicitly selecting
`auto` without a detector stays protected. Source installation never builds or
replaces the detector, changes a saved mode, or stops existing transfers.

The Git wrapper discovers a real backend in PATH and rejects itself, symlink
aliases, and marked wrapper copies. Protection limits clone/fetch/pull,
submodule downloads, remote updates, and maintenance to Git's file transport;
Git still resolves local paths and URL rewrites. It also disables lazy object
fetches. Normal commits, pushes and metadata commands remain available.

`gh` and `ghx` block repository clones, release/run downloads, repository
archives, Actions artifact ZIPs, and binary release-asset requests before native
or proxy dispatch. Metadata, PR/issue operations, authentication and stdin pass
through normally. Individual entrypoint symlinks resolve their source helpers.
An enrolled machine with a missing runtime or required support fails explicitly.

A reviewed native detector can be built from `low-data-support/network-cost.c`
with the existing macOS toolchain and installed separately. Keep dotfiles `bin`
ahead of the native Git backend. A new shell (or `rehash` in zsh, `hash -r` in
bash) picks up changed command paths.

For one explicitly approved download, prefix that command with
`LOW_DATA_ALLOW_NETWORK=1`; never export it globally. This is a command guard,
not a firewall: absolute binaries, custom aliases/hooks and direct daemon calls
can bypass it, and file transports can address network mounts. Curl, package
installs and model traffic are outside its scope. Cached refs do not prove the
current remote head.

## GitHub Throughput

`gh` and `ghx` use the same routing helper. Run `ghx-bootstrap` once after linking
`~/bin`. It creates a private `~/.ghx/config.yaml` only when absent, preserving
upstream defaults and existing configuration. ghx 1.5.4 otherwise ignores
`GHX_GH_PATH` when no config file exists. The helper neither installs a backend
nor restarts an existing daemon. Without native `gh`, both wrappers fail clearly.

The proxy is reserved for `pr view`, `pr checks`, `issue view`, and `run view`
with a numeric item ID, explicit repository, and `--json`. Management commands
`xdaemon` and `xcache` still reach ghx. By default, API requests, writes, auth, implicit
repository reads, `GH_REPO`-dependent calls, interactive modes, and unknown
options go directly to native `gh`. This preserves stdin and avoids relying on
the proxy's API method classification.

```sh
ghx pr view 123 -R example/repo --json number,headRefOid,state
ghx --ttl 15 pr view 123 -R example/repo --json number,headRefOid,state
ghx --no-cache pr view 123 -R example/repo --json number,headRefOid,state
ghx api repos/example/repo/pulls/123 --cache 15s
ghx --no-cache api repos/example/repo/pulls/123
```

Keep repository, item, and field spelling consistent for repeated reads.
Upstream ghx still keys entries by the current branch and exact arguments:
these wrappers do not combine caches across worktrees. Explicit endpoint GETs
with native `api --cache 15s` are an opt-in alternative; API caching is never
enabled automatically. Cache only endpoints whose stale responses are safe.

Use `--no-cache` (before the command), or `GHX_NO_CACHE=1`, for exact-head decisions
and post-write verification. Native writes do not invalidate existing ghx
entries. An uncached read bypasses rather than refreshes those entries.
Combining an uncached request with `api --cache` is rejected. `--ttl <integer
seconds>` only applies to eligible proxy reads; native routes reject it instead
of implying a TTL was honored. The wrappers do not accept `--ttl=...` or
`--no-cache=...`.

On macOS, native `gh` and Octopool invocations read the active manual HTTP/HTTPS
proxy from `scutil --proxy`. An explicit proxy environment variable (even empty)
takes precedence. The default bypass covers localhost, `127.0.0.1`, and `::1`.
Set `no_proxy` or `NO_PROXY` for a custom bypass list. Cached reads use the
daemon's own network environment. Use `--no-cache` for a fresh read through
the current system proxy.

New native invocations unset `GH_FORCE_TTY` and disable color. Non-TTY stdin
also selects `GH_PROMPT_DISABLED=1` and `GH_PAGER=cat`, except auth, which retains
the caller's prompt/pager policy. Existing daemon environment is unchanged.
API jq filters compact actual object results through native `gh`'s formatter;
scalars, arrays, and unfiltered responses retain native output. No external
`jq` is required. The deployed low-data guard belongs at each entrypoint, once,
before this helper; the helper never calls one entrypoint from the other.

### Wait for pull request updates

On GitHub.com, use GitHub CLI 2.105.0 or newer and an account with Event Streams
preview access. Version 2.108.0 adds ordinary PR comment events. On Homebrew,
`brew upgrade gh` updates the native binary used by both wrappers.

```sh
ghx --no-cache event listen \
  --resource https://github.com/OWNER/REPO/pull/123 \
  --event com.github.pull_request.review.submitted.v1,com.github.pull_request.check_suite.status.changed.v1,com.github.pull_request.state.changed.v1 \
  --timeout 30m
```

The listener uses the caller's GitHub identity and writes one JSON event by
default. Once stderr says `Listening for events.`, read the PR state to catch
changes that preceded the connection. Re-read the head and the required checks
with `ghx --no-cache` after a relevant event, reconnect, or timeout. GitHub sends
one event per check suite and has no replay on reconnect. Use bounded polling
for identities without preview access. For queue position and merge-group CI,
query the merge queue and its workflow runs directly.

[GitHub Event Streams documentation](https://docs.github.com/en/integrations/how-tos/using-github-event-streams)

### Legacy Inner-Shim Auth Repair

`ghx-auth-repair` is an explicit Python 3.9+ migration for one legacy 349-byte
inner shim, SHA-256
`1c5c55becb3aaad20409892a3b3e40c18f15a6447efdffd067575346e292d420`.
It adds only a leading `auth` bypass to independently verified native `gh`.
It does not install or generate shims, change the shared router or PATH,
authenticate, enroll an Octopool client, or start a daemon. Non-auth arguments,
including `--no-cache`, keep their original behavior.

Audit the target and native binary first. Supply absolute paths and their
current lowercase SHA-256 digests; target and backup parent directories must
be canonical, user-owned, and not group/world writable. Inspection is the default:

```sh
ghx-auth-repair --target /absolute/path/to/legacy/ghx \
  --expected-sha256 TARGET_SHA256 --native-gh /absolute/path/to/native/gh \
  --native-sha256 NATIVE_SHA256
```

To apply, append `--apply --backup /absolute/private-directory/ghx.before`.
Create that private directory with mode `0700` beforehand. The backup must not
exist; it retains the original bytes with mode `0600`. The helper rechecks the
target identity and both digests before atomically replacing the target.
Do not run it alongside another editor or installer. A failure can leave the
private backup for inspection; there is no automatic rollback.

The target must be a singly linked regular executable owned by the current
user. Unknown bytes, a symlink target, native scripts/wrappers, changed pins,
ACLs, file flags, and unsupported extended attributes are refused. On macOS,
`com.apple.provenance` is preserved and verified; other attributes are refused.
On Linux, all extended attributes (including ACLs) are refused. Mode, UID,
GID, atime, and mtime are preserved; replacement necessarily changes inode and
ctime/birth time. Supported platforms are macOS and Linux.

The inserted command pins the supplied native **path**, not its digest at
runtime. A symlink is allowed for native `gh`; its resolution and digest are
verified during migration. Prefer a versioned binary path when later symlink
updates must not change auth dispatch. An exact repaired shim with the same
path is a no-op when supplied with its current digest and a verified native
binary. A different path pin is not an automatic upgrade: audit it separately.

### Optional Octopool Reads

Both entrypoints can send a narrow set of public REST reads to Octopool before
considering ghx. This is explicitly activated per host, never by finding a
binary or login alone. Install the reviewed Octopool 0.6.3 binary at a stable
versioned path, native `gh`, and `jq`. Keep existing entrypoints and their
low-data hooks; the routing change is in `bin/gh-support/route.sh`. No daemon
restart or ghx configuration change is needed.

After independently verifying the binary and native CLI paths, create the
private host-local `~/.config/gh-routing/octopool.json` with exactly these keys:

```json
{
  "enabled": true,
  "octopool_path": "/absolute/versioned/octopool",
  "gh_path": "/absolute/native/gh"
}
```

The file is parsed as JSON, not sourced. Unknown keys, relative paths, wrapper
pins, missing executables, and symlinked configuration files disable activation.
A valid configuration pins native `gh` for every default route, including writes,
`--no-cache`, and ghx's backend. This avoids PATH selecting another Octopool
version or a wrapper. Existing `GHX_GH_PATH` and `OCTOPOOL_GH_PATH` cannot override
the selected backend.

Relay reads additionally require a regular, nonsymlink saved `auth.json` for
exactly `https://octopool.dev`, pool `maintainers`, and a nonempty caller token.
Octopool's native auth location is used: `~/Library/Application
Support/octopool/auth.json` on macOS, or
`${XDG_CONFIG_HOME:-$HOME/.config}/octopool/auth.json` on Linux. Keep caller
credentials host-local; never copy auth files between hosts. Missing or invalid
auth, config, `jq`, or binaries leaves the prior native/ghx route in use.

Only literal relative `api repos/openclaw/openclaw/...` and
`api repos/openclaw/octopool/...` GETs can use the relay:

- PR lists and numeric PR details, files, commits, reviews.
- Issue lists and numeric issue details or comments.
- Commit lists and single-segment commit refs, check runs/suites, status/statuses.
- Numeric check runs or check-suite check-run lists.
- Actions run lists, numeric runs, attempts and jobs; numeric jobs; workflow
  lists, numeric workflows and their runs. Logs and artifacts stay native.

Repository-root metadata stays native because its permission fields depend on
the authenticated caller.

Supported flags are `--paginate`, `--slurp` (with pagination and without jq),
`--jq <filter>`, `-q <filter>`, `--jq=<filter>`, `-X GET`, `--method GET`, and
`--method=GET`. Attached `-q...` and `-XGET` stay native. Allowed query parameters
are positive `page`, `per_page` from 1 to 100, `state=open|closed|all`, and
`filter=latest|all`. All other endpoints, options, headers, fields, input files,
hosts, URL/path escapes, and placeholders stay native. Nonempty `GH_HOST` or
`GH_REPO` disables relay routing. Top-level commands retain their prior routes.

On the relay path, inherited Octopool caller/admin tokens and destination/backend
overrides are removed. The service, pool, and native backend are pinned; native
GitHub credentials remain available only for local fallback. API jq filters use
the same object-to-JSONL transformation on both routes. No ghx cache surrounds
Octopool. Relay failures retain Octopool's exit status and native-fallback policy;
the wrapper neither retries failures nor performs login.

Use `GH_OCTOPOOL=0` to disable relay routing immediately while retaining valid
native pins. Remove the activation file (or set `enabled` to `false`) to restore
legacy PATH discovery as well. By default, `--no-cache` and `GHX_NO_CACHE=1` bypass
Octopool and ghx. `--ttl` never selects Octopool. `OCTOPOOL_FRESH=1` requests
relay revalidation but is not the native escape hatch for exact-head decisions.

### Protected Maintainer Commands

For a task that requires Octopool's outbound publication guards, explicitly set
`GH_OCTOPOOL_PROTECTED=1` on that task's command or shell. Ordinary invocations
keep the routing above. Do not set the mode globally or install a second PATH
shim to activate it.

First qualify a released Octopool binary at a stable versioned path and update
the existing activation file's `octopool_path` pin. Version 0.7.1 or later is
required for the [protected auto-merge shape](https://github.com/openclaw/octopool/pull/179).
Verify the release checksum and the exact command shape before authorizing a
write; the runtime version check alone is not capability or permission proof.
Keep the existing native `gh_path`, host-local login, and rewrite policy.

```sh
GH_OCTOPOOL_PROTECTED=1 OPENCLAW_GH_BIN="$HOME/bin/ghx" scripts/pr merge 123
```

The protected mode routes native command dispatch through the pinned Octopool
binary. Octopool owns command classification, policy checks, and guarded native
execution. The wrapper does not retry a refused or failed command through raw
`gh`. A valid activation, saved caller auth, recognized release version, and
default GitHub host are required. `GH_HOST=github.com` and `GH_REPO` are supported;
other hosts, `GH_OCTOPOOL=0`, missing prerequisites, and invalid mode values fail
closed. Only unset, `0`, and `1` are accepted mode values.

Native `auth` and ghx management commands retain their existing routes. Eligible
structured reads still use the real ghx cache. For `--no-cache` or
`GHX_NO_CACHE=1`, protected mode skips ghx and forces `OCTOPOOL_FRESH=1`; this asks
Octopool to revalidate reads while retaining publication guards. Explicit API
cache conflicts and `--ttl` restrictions remain unchanged. Low-data checks still
run once at the entrypoint.

Merge arguments, including numeric PR, `--squash --auto`, exact head,
`--subject`, and `--body-file`, are passed intact to Octopool. Use a real body
file. Qualification with an inert native child proves dispatch and policy
handling, not a live GitHub merge or writer permissions. If the pin or router
must be rolled back, stop protected work first; restoring the old read-only
route does not qualify it for maintainer writes.

## Repo Fetch Policy

`git-throughput` changes only the selected repository's common Git config.
It sets `fetch.prune=true`, `fetch.pruneTags=false`, and, only for explicitly
named review remotes, `skipFetchAll=true` plus `tagOpt=--no-tags`. It does not
fetch, prune, delete refs, narrow refspecs, change upstreams, change origin's tag
behavior, enable maintenance, or modify global Git settings.

Review active lanes and remotes first, then capture the current common-config
SHA-256. Provide an unused receipt directory under a private parent:

```sh
git-throughput apply --repo /path/to/repo \
  --expect-sha256 <reviewed-config-sha256> --receipt /private/path/receipt \
  --review-remote contributor
git-throughput rollback --repo /path/to/repo \
  --receipt /private/path/receipt --rollback-receipt /private/path/undo-receipt
```

The helper holds Git's real `config.lock`, checks the preimage again, preserves
file metadata, and writes atomically. Receipts contain private before/after
config files and digests. Rollback refuses a changed postimage. Do not commit or
share receipts. Config lock contention and drift are stop conditions, not retry
or lock-removal instructions.

Refresh one explicit ref when a lane needs it:

```sh
git-throughput refresh --repo /path/to/repo --remote origin \
  --source refs/heads/main --destination refs/remotes/origin/main
git-throughput refresh --repo /path/to/repo --remote origin \
  --source refs/pull/123/head --destination refs/remotes/origin/pr-123
```

Refresh disables tag following, pruning, configured wildcard mappings,
`FETCH_HEAD` writes, submodule recursion, and auto-maintenance for that command.
It updates only a ref below `refs/remotes/<remote>/`; source and destination
must be explicit full refs. It honors installed low-data protection. Maintenance
and broader refspec narrowing require a separate owner/active-upstream audit;
these helpers never schedule them.

## Gitcrawl environment wrapper

`gitcrawl` loads optional defaults from `OPENCLAW_CRAWL_ENV`, or
`${XDG_CONFIG_HOME:-$HOME/.config}/openclaw-crawl/remote.env`. This is a dotfiles
convention; Gitcrawl does not load that file itself. The file is trusted shell
code. Its output is suppressed, and a source failure stops dispatch with a fixed
diagnostic. Only values exported by the file reach the backend. Caller exports,
including empty values and custom token variable names, take precedence.

The wrapper prefers the existing `$HOME/.local/bin/gitcrawl` backend, then
Homebrew on macOS, then PATH. It skips itself, symlink aliases, and marked wrapper
copies. Arguments, stdin, working directory, and backend exit status are retained.
It does not install a backend, read auth configuration, select a token source, or
change credentials. Gitcrawl and Crawlkit remain the owners of token resolution.

## Crabbox and Boat

`boat-install` installs the official, SHA-256-verified Boat executable in
`~/.local/bin/boat`. It does not start onboarding, change shell files, or choose a
plan. Add `~/.local/bin` to PATH if your shell does not load the dotfiles exports.

The `crabbox` launcher normally passes through to the native Crabbox on PATH.
`CRABBOX_BIN` can select an explicit native executable. To enable per-command
Boat credentials, register the existing key with `fleet-credentials`:

```sh
fleet-credentials key PROFILE CRABBOX_ASCII_BOX_API_KEY op://VAULT/ITEM/FIELD
```

Set `CRABBOX_BOAT_CREDENTIAL_PROFILE=PROFILE` in private `~/.exports.local`.
Set `BOX_ORG` there to the intended Boat organization ID as well: Crabbox defaults
to personal billing and does not inherit Boat's active wallet. Keep identities
and secret references out of public dotfiles.

The launcher resolves the selected provider from arguments before `--`, or from
Crabbox's merged configuration. Only Boat requests use the selected credential
profile; other providers, help, and version pass through. Existing
`CRABBOX_ASCII_BOX_API_KEY` or `ASCII_BOX_API_KEY` values take precedence.
The helper injects the key only into that command. Native Crabbox may persist it
in its private Boat CLI state; the launcher does not export it to the parent shell.
