# dotfiles

Personal dotfiles managed with [Mackup](https://github.com/lra/mackup).

## Install

```bash
git clone https://github.com/vincentkoc/dotfiles.git ~/.dotfiles
~/.dotfiles/install.sh
```

The installer bootstraps dependencies and links core shell dotfiles.
It prefers the canonical checkout, then an existing `~/.dotfiles`, before the
platform default. A Git-based fzf install downloads and verifies the executable;
shared shell exports add its binary directory without replacing fzf shell files.

Portable AI harness configs now live in `dotskills`/`vstack`, while this
repository focuses on OS, shell, tmux, Git, Mackup, and Natilius setup. When
`bin/vstack-sync` is executable under `$VSTACK_DIR`, `~/GIT/_Perso/vstack`,
or `~/GIT/_Perso/dotskills`, `install.sh` delegates to it via
`setup_vstack_delegation`. Scoped credential and ephemeral SSH brokering is
handled by [`vincentkoc/keymaker`](https://github.com/vincentkoc/keymaker).

Install [`tune-flaky-tests`](https://github.com/vincentkoc/vstack/tree/main/skills/tune-flaky-tests)
separately from the harness settings. It ranks recurring failures and checks
which regressions the existing tests let through.

```bash
npx skills add vincentkoc/vstack --skill tune-flaky-tests --agent codex claude-code cursor openclaw --global -y
```

Codex and Claude Code share the global instructions in [`.codex/AGENTS.md`](.codex/AGENTS.md).
Model overlays live in [`.codex/overlays/`](.codex/overlays/README.md)
(linked to `$CODEX_HOME/overlays`):
- `claude.md` is linked to `~/.claude/rules/claude-overlay.md` (auto-loaded by Claude Code).
- `gpt-6.x.md` is composed into `~/.codex/AGENTS.override.md` by `fleet-credentials refresh`.

Claude setup links `.codex/AGENTS.md` to
[`~/.claude/CLAUDE.md`](https://code.claude.com/docs/en/memory#choose-where-to-put-claudemd-files)
only when no file or symlink exists; existing user overrides are preserved.
Codex reads a nonempty `AGENTS.override.md` before `AGENTS.md`, and the
installer warns if an override diverges from the linked base without clobbering it.

Git uses the dedicated SSH signing-only key at
`~/.ssh/git_signing_vincentkoc_ieee`. Keep a local `.ssh/allowed_signers` file
in the dotfiles root. It is intentionally ignored from git, and the installer
will stop if it is missing or does not contain exactly one canonical entry for
the signing identity. The entry authorizes Git signatures and signed fleet
cleanup bundles:

```text
vincentkoc@ieee.org namespaces="fleet-cleanup-bundle-v1,git" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMYJHwFnesHbwtPLErQBRMffbET0Wrbzh+PjkndZRNyy
```

The expected fingerprint remains
`SHA256:OIEOnMWCJeKhWpBNlB42wwPuUG5gsC8Crq1ibnt7ylQ`. Verify the public key,
then create a new trust file. Fleet Git config must use the stable literal
`~/GIT/_Perso/dotfiles/.ssh/allowed_signers`; resolve it only when accessing
the filesystem:

```bash
allowed_signers="$HOME/GIT/_Perso/dotfiles/.ssh/allowed_signers"
ssh-keygen -lf ~/.ssh/git_signing_vincentkoc_ieee.pub
test ! -e "$allowed_signers" || {
  printf 'refusing to overwrite existing signer entries: %s\n' "$allowed_signers" >&2
  exit 1
}
mkdir -p "$(dirname "$allowed_signers")"
umask 077
printf '%s\n' \
  'vincentkoc@ieee.org namespaces="fleet-cleanup-bundle-v1,git" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMYJHwFnesHbwtPLErQBRMffbET0Wrbzh+PjkndZRNyy' \
  > "$allowed_signers"
```

If the file already contains unrelated signer entries, preserve them and
replace only the entry for `vincentkoc@ieee.org` and the key above. The private
fleet bootstrap performs that normalization atomically.

Mackup is opt-in and selects only the custom `portable-tool-preferences`
application. Install its definition from `.mackup/portable-tool-preferences.cfg`
to `~/.mackup/portable-tool-preferences.cfg` explicitly before using the tracked
configuration. It includes only `.ripgreprc`, `.config/gh/config.yml`, and
Sublime's `Packages/User/Preferences.sublime-settings`; it does not select entire
app directories, authentication, browser profiles, or sessions.

The tracked storage policy still uses iCloud's `dotfiles` directory. Mackup 0.10
uses copy mode; the obsolete `[sync] symlink = true` setting is removed. This
explicit application list replaces Mackup's all-app default. For a one-time
migration, review a separate local-filesystem configuration and private custom
definition directory instead of running a global or iCloud restore. No Mackup
backup or restore runs as part of installing these dotfiles.

> For full macOS setup (apps, system prefs, Homebrew), see [natilius](https://github.com/vincentkoc/natilius).

The tracked [`.natiliusrc`](.natiliusrc) is the personal daily-driver package
inventory, including applications, developer CLIs, archive tools, fonts and
global packages. It excludes Kubernetes, Spark/Scala and the retired desktop
utilities. Package-only reruns should select Natilius's application modules;
they must not change Time Machine policy or trigger storage cleanup. Keep
credentials, archive migration, Git owner selection, scheduled maintenance and
pnpm dependency qualification in the private Mac bootstrap workflow.

## Oh My Pi

Use `./install.sh --omp plan`, review the paths and run
`./install.sh --omp apply --expect <plan-hash>`. This entry point needs
Python 3.9+, Ruby with Psych and OMP 19. It leaves the rest of the installer
alone. For a new host, download the matching stand-alone binary from
[OMP 19.8.14](https://github.com/can1357/oh-my-pi/releases/tag/v19.8.14)
and use `./install.sh --omp binary --file <download>`. This verifies the
platform digest and refuses to replace an existing executable. Use the
native `omp update` for later upgrades and rerun the plan for completions.

Start `omp` in a trusted project. To add a Google AI Ultra account, run
`/login google-ai-ultra` inside OMP and choose that account in the browser.
With an Ultra model selected, use [`/session pin`](https://github.com/can1357/oh-my-pi/blob/v19.8.14/packages/coding-agent/src/slash-commands/builtin-session.ts#L544-L550)
to choose a stored account for this session. Check `/usage`. Use
`/session unpin` to let OMP choose again. Both logins can share one profile.
The installer leaves authentication, keys and history in place.

F6 picks a temporary model, F7 toggles plan mode and session deletion has
no default shortcut. The status line shows the profile, provider, repo,
usage and context. Native `omp` honors project settings, so review them before
launching. During recovery, `tt` applies the managed policy and checks for
unexpected tool grants and shell rules before resuming the journal.
Fresh installs use `always-ask-cached`. The default profile and its `tt` restores
retain a previously selected approval mode on refresh. Check
`omp.default.approvalMode` in `omp-audit`. Older named profiles keep cached
approvals during recovery.
OMP discovers `tune-flaky-tests` in `~/.agents/skills`. For a Codex-only
install, the OMP setup plan links the existing skill from `~/.codex/skills`.
After updating the profile, check `omp.default.skill.tune-flaky-tests=ready`
in `omp-audit` and invoke `/skill:tune-flaky-tests`. Setup refreshes the
previous managed skill list only when the installed settings still match.
Operational skills are manual. MCP discovery stays restricted. Run
`omp-audit` or `bin/dotfiles-audit --agent omp` for a redacted readiness report.
An installed database does not prove a working login. See
[OMP recovery](#oh-my-pi-sessions) before relying on a saved pane.

## One shared local AI model

After installing Ollama, LM Studio and Llama, use the pinned small-model helper:

```sh
~/.dotfiles/bin/local-ai-setup --check --json
~/.dotfiles/bin/local-ai-setup --apply
```

Check mode only inspects files. Apply requires an initialized LM Studio and an
already-running loopback-only Ollama server. It downloads the 2.5 GB Qwen3 4B
Instruct 2507 GGUF once into Ollama's cache, verifies its pinned manifest and
SHA-256, and shares those bytes through symbolic links. It preserves other
models and settings. See [setup requirements and failure behavior](bin/README.md#shared-local-ai-model).

## Portable macOS preferences

Check the small personal preferences profile before applying it:

```sh
~/.dotfiles/bin/mac-preferences --check --json
~/.dotfiles/bin/mac-preferences --apply
```

The default command only checks. Apply changes individual typed keys, including
portable trackpad gestures, force click and hot corners. It merges the managed
input-switching shortcuts while preserving other preferences.
It never restarts apps, logs out, copies whole preference files, or changes
accounts, credentials, privacy permissions, network or hardware identity settings.
Verification covers stored values; the current UI may need a later login to
adopt them. See [the command's scope and exit codes](bin/README.md#portable-macos-preferences).

## Spotlight exclusions

Keep Spotlight off high-churn developer paths (`~/GIT`, toolchains, caches):

```sh
~/.dotfiles/bin/spotlight-privacy --check
sudo ~/.dotfiles/bin/spotlight-privacy --apply
```

Apply needs root and Full Disk Access. See [scope and limits](bin/README.md#spotlight-exclusions).

## Laptop power

The installer keeps macOS laptops awake on AC power so SSH and background work
continue when the display turns off. To check or apply just this setting:

```sh
~/.dotfiles/bin/mac-laptop-power --check --json
~/.dotfiles/bin/mac-laptop-power --apply
```

Apply elevates only `pmset -c sleep 0` and may ask for your administrator password.
Battery sleep, display timeout, lid behavior and thermal protection stay unchanged.
Desktops and other operating systems are skipped. See [details](bin/README.md#laptop-power).

Keep machine-specific shell paths in `~/.exports.local` and Git overrides in
`~/.gitconfig.local`; both load after the tracked defaults. Set `DOTFILES_ENV_FILE`
in the local exports file to choose a persistent local dotenv path. The core
dotfiles can stay symlinked to this checkout without losing local overrides.

## Windows and WSL2

WSL2 is the canonical Unix development environment. Run `./install.sh` inside
WSL, then verify it with `dotfiles-audit`. Keep tmux, Linux worktrees, SSH,
and cleanup inside WSL. Native Windows can also be an intentional ARM64
operator for Git, Node.js, PowerShell, GitHub CLI, and Codex without mounting
Windows drives inside WSL.

Plan, apply, check, or roll back the native operator setup:

```powershell
powershell -ExecutionPolicy Bypass -File .\windows\native-operator.ps1 -Mode Plan
powershell -ExecutionPolicy Bypass -File .\windows\native-operator.ps1 -Mode Apply
powershell -ExecutionPolicy Bypass -File .\windows\native-operator.ps1 -Mode Check
powershell -ExecutionPolicy Bypass -File .\windows\native-operator.ps1 -Mode Rollback
```

The operator keeps `git`, `node`, `npm`, `npx`, `pwsh`, `gh`, and `codex`
native. It adds argument-safe WSL bridges for `tt`, explicit-path
`gwt <wsl-repo-path> ...`, `dots`, `wgit`/`wg`, `wcx`/`cxw`, `wssh`, and
`wdeepclean`. Set `DOTFILES_WSL_DISTRO` if the distro is not named `Ubuntu`.
Apply receipts and profile backups live under
`%LOCALAPPDATA%\vincent-dotfiles\native-operator`.
Rollback checks every profile, backup, and package version before changing any
of them, then checks each target again before its restore. Drift stops the run
and preserves the remaining backups and apply receipt for recovery. These checks
do not make concurrent filesystem or package-manager writes atomic.

## Headless Linux servers

### Single-pane mobile mirror

`mtt cockpit:2.1` (or `mtt %12`) mirrors exactly one existing pane at its
source dimensions. `mtt` opens a metadata-only picker; `mtt --check %12`
prints the resolved ID and dimensions without capturing or sending input.
Use `--socket /path/to/socket` for an explicit existing server.
Python 3.9+ with curses and a UTF-8 terminal are required.

`mttc -p mobile -s cockpit:2.1 host` (or `-s %12`) starts the same viewer
over mosh. Omit `-s` for the pane picker. Bare session names are rejected:
they do not select one pane. Mobile requires remote `mtt` and fails without it;
it never falls back to attaching or creating a full tmux window.
The shell/ai profiles retain their `tt`, tmux and interactive-shell fallbacks.
QuickSSH aliases retain their configured SSH port; explicit `-P` takes priority,
including when `MOSH_TMUX_SSH` supplies custom SSH options.

For a full-phone single-pane view, run from plain SSH or a local terminal outside
tmux. Detach the old mobile tmux client first, without closing any panes. Inside
an already attached multi-pane cockpit, the outer grid still confines `mtt` to
the calling pane; `mtt` never automatically detaches clients or zooms panes.
An outer tmux also intercepts `Ctrl-b`, so use the shortcuts below from plain SSH.

The local viewport crops/pans the fixed-size screen and follows the source
cursor. Resizing the phone never resizes the source; only source-side changes
update the pad dimensions. No sessions are created or attached, and desktop
focus, zoom, layouts and sibling panes are left alone.

Input starts after the first validated frame. `Ctrl-b p` disarms input and
enables local arrows, PageUp/PageDown and Home; `Ctrl-b f` resumes follow/input.
`--read-only` never forwards input. `Ctrl-b d` or `Ctrl-b q` exits only the viewer,
leaving the source running. `Ctrl-b Ctrl-b` sends a literal Ctrl-b when interactive.
The legacy `Ctrl-]` prefix supports the same `d`, `q`, `p` and `f` actions;
`Ctrl-] Ctrl-]` sends a literal Ctrl-]. Mixed prefixes and unknown prefixed
actions are consumed locally. Ctrl-C, arrows,
backspace and ordinary keys go to the source application. Complete bracketed
paste frames are forwarded literally, up to 4096 bytes including delimiters;
incomplete or oversized frames close the viewer without sending that paste.
Typed/pasted newlines retain their normal application behavior; no Enter or
shell command is generated.

This is a monochrome, current-screen mirror, not a full terminal replica:
no tmux history, colors/attributes, mouse forwarding or copy-mode navigation.
Curses handles wide/combining glyphs; terminal/font width differences can
still affect rendering. The viewer closes on copy/other pane modes, synchronized
input, capture/send hooks, identity changes or uncertain delivery. Socket and
process births are checked locally, not atomically inside tmux; each send has a
separate non-yielding server-side identity/mode guard and acknowledgement.
Timed-out input is never retried.

### Server Profile

Use the guarded server profile instead of the full desktop installer:

```bash
git clone https://github.com/vincentkoc/dotfiles.git ~/.dotfiles
~/.dotfiles/bin/linux-server-bootstrap plan
~/.dotfiles/bin/linux-server-bootstrap audit
~/.dotfiles/bin/linux-server-bootstrap prepare
~/.dotfiles/bin/linux-server-bootstrap refresh-user
```

`prepare` installs the Ubuntu shell baseline, checksum-pinned Node 24.19.0,
pnpm 11.15.1, pinned zsh components, tmux, Git/GitHub tooling, and the portable
aliases/functions. Node and pnpm stay under the current user's home directory;
no downloaded script runs as root. The profile deliberately excludes macOS
paths, private dotfiles, Git credentials/signing, GUI apps, OpenClaw global npm
installs, Mosh, and firewall activation. Regular SSH is the safe default; add a
separately reviewed tailnet UDP policy before opting into Mosh. `prepare` does
not install, write, validate, or reload the SSH server; the Ubuntu host must
already have a working `sshd`.

The Linux profile also reads `~/.profile.local` when it is a regular,
current-user-owned, single-link file at mode `0600`, with no symlink at that
path. The bootstrap leaves this optional host configuration untouched. Use it
for reviewed tool-specific storage settings, preserving explicit task overrides;
qualify the destination mount before setting a path there. It runs in login and
non-interactive zsh children, so keep it silent and avoid installing tools or
starting services from it. Existing processes keep their current environment.

For an approved Mosh host, add its alias to `quickssh_mosh_hosts` in the private
`quickssh_hosts.sh`. Set `quickssh_mosh_ports_<alias>='60000:60010'` to match
the allowed UDP range, replacing hyphens in the alias with underscores.
Hosts without that setting keep Mosh's default range. Forwarding still uses SSH.

A managed alias can select a Keymaker target and auth route in private
`quickssh_hosts.sh`. Example:

```bash
quickssh_keymaker_targets_example_builder='example-builder'
quickssh_keymaker_auth_example_builder='desktop'
```

This dispatches to `keymaker ssh example-builder --auth desktop`. Use a
Keymaker release that supports the configured auth and transport options.
Quickssh reports an incomplete mapping or a failure from the selected route.

To switch a single alias to a specific Keymaker binary and config together, set
`quickssh_keymaker_generation_example_builder` to a protected, user-owned
directory containing `bin/keymaker` and `config/profiles.toml`. Use an absolute
path without a trailing slash. Stage and check both files before selecting that
directory. An invalid generation stops the connection.

The Linux tmux profile keeps the desktop status/tab colors, powerline separators,
indicators, and `tt` note/pane menus without macOS clipboard helpers or GUI setup.
On an existing server, parse it with `tmux source-file -n ~/.tmux.conf.local`,
then reload only that file with `tmux source-file ~/.tmux.conf.local`; do not
reload the full desktop configuration to apply the portable appearance.
The Linux `prefix r` and edit-config bindings reload only the local profile.
Plain Ctrl-L belongs to the foreground application and does not erase scrollback;
`prefix +` uses tmux's native zoom. `prefix R` requests a confirmed terminal-state
reset only for the same local foreground shell. It sends no shell commands and
does not run `stty` or reset an agent/SSH pane. If foreground identity cannot be
verified, it refuses the operation.

Agent attention hooks only style their own unmarked pane. They leave custom pane
styles, titles, other sessions, and terminal backgrounds alone. Repeated unchanged
states do not rewrite options or refresh clients. Existing attention-colored
styles without pane-local ownership state are left untouched. Reconnect-variable
checks read the global list, preserving separate session overrides and custom
entries. Shell startup retains all
noninteractive helper functions; login shells avoid loading the profile twice,
and inherited private cockpit scratch paths avoid another tmux query.

The installer links the maintained `.local/state/tt/AGENTS.md` recovery guide
beside the snapshots, respecting `XDG_STATE_HOME`. To install only that guide,
source `install.sh` and run `setup_tt_recovery_guidance`. The optional
`.mackup/tmux.cfg` definition includes the guide without live snapshot, marker or
timer state, but requires separate installation and explicit selection in
Mackup. The default `portable-tool-preferences` selection does not enable it.
Read it before restoring: native RGB defaults, pane colors and the native agent
environment must be ready before Codex starts; six-pane studio windows use
three columns and two rows.

Snapshots include owner state and exit status; recovery still reads legacy
eight-column files. They keep the task title set by `tt title`, falling back to
the current terminal title when no task title is set. ASCII control characters
in titles are recorded as spaces so each title fits on one TSV row. With
autosave enabled, `tt title` saves the cockpit immediately. Exited session IDs
are retained only with matching saved server, pane and process-start evidence.
Reaped owners without that evidence remain unresolved in the new snapshot.
Older snapshots remain in history.
Cockpit snapshots also save each tmux window name by session and window index.
Cold recovery restores the saved names. Older snapshots use the default
`ops`, `L1`, `L2` sequence.
Snapshot history is unlimited by default (`TT_SNAPSHOT_HISTORY_MAX=-1`). Set a
positive limit to prune older files, or `0` to stop recording new history without
deleting existing files. The autosave timer inherits the same setting.
Cold recovery checks every selected session's topology authorization before
creating the first session, including direct snapshot-helper invocation.

`refresh-user` reruns only the user-owned portion: safe directory modes,
public shell links, pinned prompt tooling, Node/pnpm, and the public Codex
launcher. It never invokes sudo, package management, firewall, account, or SSH
server mutations. PNPM globals live directly in `PNPM_HOME`, and the server
profile adds `cx` as an argument-preserving `codex --no-alt-screen` shortcut.
After the complete safety preflight, the owned dotfiles checkout and its
managed `codex`, `dotfiles-audit`, and `linux-server-bootstrap` source launchers
are normalized to mode `0755`. A fresh host gets the public Codex wrapper; an
existing, user-owned executable link from `~/.local/bin/codex` to the official
standalone target under `~/.codex/packages/standalone/current/bin/codex` is
preserved only when `current` resolves through owned, non-world-writable
directories to an unlinked mode-`0755` binary beneath the standalone
`releases` directory. Other Codex launcher files or links are rejected. The
private `~/.codex` surface remains host-local; no hooks, global instructions,
model catalog, credentials, QuickSSH, Mosh, or OpenClaw launcher configuration
is linked.

The server profile links the tracked `.hushlogin` to `~/.hushlogin` to suppress
the login MOTD and last-login display. This does not change a configured
pre-authentication SSH banner, package support, or health checks.

Run `up --system-only` for interactive Debian/Ubuntu package updates without
updating global tools or running cleanup. APT may add required dependencies but
cannot remove packages; needrestart lists pending restarts. Package scripts may
still restart their own services. The command reports a required reboot without
performing it. Use `up --updates-only` when global tool updates are also wanted.

Obtain the SHA256 fingerprint of the designated recovery public key through an
independent trusted path, then explicitly enable the temporary proof phase:

```bash
DOTFILES_SERVER_ADMIN_USER="$(id -un)" \
DOTFILES_SERVER_EXPECTED_KEY_SHA256='SHA256:replace-with-designated-key-fingerprint' \
  ~/.dotfiles/bin/linux-server-bootstrap enable-auth-proof
```

Failed activation rollback keeps its recovery state until SSH configuration and
daemon reload both succeed. `cleanup-auth-proof` retries that reload even when
the temporary drop-in was already removed.

The activation is bound to the current boot and expires after 15 minutes. If
the proof session is abandoned, remove the temporary exposure explicitly:

```bash
~/.dotfiles/bin/linux-server-bootstrap cleanup-auth-proof
```

Open the proof connection with a new transport, not an existing SSH control
socket:

```bash
ssh -o ControlMaster=no -o ControlPath=none <tailnet-host>
~/.dotfiles/bin/linux-server-bootstrap prove-second-session
```

Run `lockdown` from the independent original Tailscale SSH connection. The
proof requires the freshly authenticated public key to match the externally
supplied fingerprint and unchanged `authorized_keys`; it is boot-bound, expires
after 15 minutes, and records a distinct source connection. Successful proof
immediately removes the temporary exposure while retaining the proof evidence
needed by `lockdown`. This identifies the designated public key, not the agent
or service that supplied it. Lockdown verifies the peer with Tailscale WhoIs,
requires UFW IPv6 support, permits SSH and Gateway HTTPS only on `tailscale0`,
and transactionally publishes the owned SSH policy without clobbering unknown
content. It asserts effective password, keyboard-interactive, root, public-key,
authentication-method, auth-info, X11, and agent-forwarding values before and
after reload. Use another nonmultiplexed login for the final `audit`; it must
report the locked values, including `ssh:expose_auth_info=no` and
`ssh:user_auth_file=absent`. Override the interface or ports with the documented
`DOTFILES_SERVER_*` environment variables.

## Tmux Menus

Run `tt` for the launcher with descriptions, `tt help` for everyday commands, or `tt help all`
for advanced commands. `tt exit` detaches your tmux client and keeps the session
running. Use `tt attach <session>` to reopen it.

Click **Inbox** beside **CX SAVE** to open the current session’s attention list.
It shows agents ready for input, approval requests, and retained exited agent
panes. Select a pane to jump to it. Pane colors and markers are independent of
these signals.

Click a window tab to select it or drag it onto another tab to swap their
positions. Click the session label at the left of the status bar to open the
window picker. Right-click a tab for rename and window actions. Drag swapping
skips windows with multiple links in the same session.

Pane and window mouse menus ask for confirmation before kill or respawn.
Confirmation keeps the original pane/window ID; changing focus cannot redirect
it, and a removed target is never replaced by the current pane or window.
Right-click uses the clicked pane, socket and client. SSH/mosh panes still
receive the mouse event. Alt-right-click keeps the native copy/search menu.
Scroll up in a shell pane or press prefix then `[` to open scrollback and use
the draggable scrollbar. Press `q` to return to the pane.
`tt pane-menu-bind /absolute/socket` installs only the ordinary pane mouse binding
on an existing server; it does not reload configuration or change CX SAVE bindings.

## Structure

```
.codex/AGENTS.md & .codex/overlays/         # Global agent rules & harness/model overlays
.zshrc / .exports / .aliases / .functions   # Shell entrypoints
functions/                                  # Modular sourced shell features
bin/agent-worktree-ops/                     # Worktree cleanup and legacy scheduler retirement
bin/terminal-sync                           # Ghostty/full font pack/tmux parity audit and repair
bin/dotfiles-platform                       # macOS/Linux/WSL platform detection
bin/dotfiles-audit                          # portable shell/link/tool audit
functions/system/deepclean.zsh              # Dry-run-first Mole + worktree cleanup
windows/                                    # Native PowerShell bridge into WSL
git-sparse/                                 # Per-repo sparse-checkout profiles
.vimrc / .tmux.conf                         # Editors
.mackup/                                    # Mackup app configs
userscripts/                                # UserMonkey userscripts source
install.sh                                  # Dependency installer
```

## Cockpit Inbox

Click **Inbox** in the status bar or press **Prefix + Shift-I**. Input requests,
reviews and handoffs share the same list. The badge refreshes the pane count in
the background. Opening the Inbox reads current pane state.

Track a pull request from its pane with `tt inbox review <PR URL>`.
The row shows the last observed status. Open it to refresh GitHub review
evidence, checks and landing status. The review link identifies its source and
reviewed commit. A missing reviewed base is shown as unverified. Use
**Stop tracking** when the PR can leave your Inbox.

Offer the current clean worktree to another window in the same session.

```sh
tt inbox handoff --to ops --title "retry tests" --next "integrate the fix" \
  --evidence-note "targeted tests passed" --evidence /path/to/test.log
```

The receiving window can accept after `tt` verifies that the worktree still
holds the offered commit. Acceptance records the receiving window and removes
the row from the Inbox. `tt inbox list` includes accepted records. GitHub
review gates and Git worktree ownership are managed by their existing tools.

## Linked Tmux Snapshots

Start with **Recovery status** or `tt status` for the recovery table.
`tt status --plain` prints the detailed diagnostics for scripts.
Use **Preview recovery
snapshot** or `tt restore-preview [file]` to see saved pane and window counts,
exact agent resume plans, shell panes, and slots that need manual review.
Choose **Save recovery snapshot** or run `tt codex-snapshot` to save the current
map and keep a copy in snapshot history.

After a server loss, cold recovery rebuilds pane slots with their saved window
names, titles and working directories. It resumes verified Codex IDs using the
agent's own saved history. Unresolved agent slots reopen as labelled shells.
Use the live server for running shell processes and tmux scrollback. Cold
recovery uses the standard layout for each supported pane count.

Snapshots retain every session/window context of a linked physical pane.
An existing-server restore validates all selected contexts and resumes each
physical agent once. Shared UUIDs alone do not prove a link: conflicting records,
pane/window/process identities, and legacy duplicate UUIDs are refused.
Failed collection preserves the last good snapshot and history.

Cold recovery can select one session from a cross-session link. It refuses a
selection containing multiple contexts of the same physical pane before creating
anything; rebuilding linked-window topology is not supported. Snapshot columns,
identity version, content deduplication and history retention are unchanged.

### Oh My Pi sessions

Start `omp` in tmux and use `tt` as usual. The hook at
`~/.omp/agent/extensions/tt.ts` records the interactive parent, start time,
foreground terminal and tmux socket/pane. Use `tt title` for the task and
`tt sync` after changing worktrees. The activity indicator respects pane
markers. `OM` identifies OMP regardless of the selected account.

The normal autosave and `tt codex-snapshot` include OMP when the integrated
`tt`, `tt-codex-snapshot-writer` and `tt-omp-session` are installed together.
Sessions started before the hook loaded can remain unresolved. The writer
checks two samples and the journal header before marking a row exact.

```sh
tt snapshot-history codex-cockpit
tt restore-preview <snapshot>
tt codex-restore pane <session:window.pane> <snapshot>
```

The last command is a dry run. Review the full map, exact journal, live
owners and selected pane before authorizing recovery. The saved guard
checks UUID, profile, working directory, inode and header. It refuses
continuations, missing or replaced files and ambiguous owners. Confirm
the provider account in OMP after recovery. External terminals appear in
`tt outside` for manual review only. Never resume by most recent directory.
Keep journals, artifacts and authentication available separately.

The extension and writer use the same `~/bin/tt-omp-session` helper.
Keep the link in `~/.local/lib/omp-dotfiles/` intact while OMP is running.
Run the OMP setup plan after updating the shared helper. The audit checks
the link, the executable and the installed helper digest.

## Credits

- tmux: [gpakosz/.tmux](https://github.com/gpakosz/.tmux)
- neovim: [NvChad](https://github.com/NvChad/NvChad) & [nyoom.nvim](https://github.com/nyoom-engineering/nyoom.nvim)
