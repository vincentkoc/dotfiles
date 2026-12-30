#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
script="$root/bin/linux-server-bootstrap"
temporary="$(mktemp -d)"
trap 'rm -rf "$temporary"' EXIT

bash -n "$script"
bash -n "$root/bin/tt"
shellcheck "$script"
zsh -n \
  "$root/profiles/linux-server/zprofile" \
  "$root/profiles/linux-server/zshenv" \
  "$root/profiles/linux-server/zshrc"

mkdir -p "$temporary/home"
ln -s "$root" "$temporary/home/.dotfiles"
ln -s "$root/.aliases" "$temporary/home/.aliases"
ln -s "$root/.functions" "$temporary/home/.functions"
HOME="$temporary/home" zsh -dfc '
  source "$HOME/.dotfiles/profiles/linux-server/profile"
  source "$HOME/.dotfiles/profiles/linux-server/zshrc"
  alias gs >/dev/null
  whence -w gwt | grep -Fq "gwt: function"
  ! whence -w mymosh >/dev/null
  [[ "$TT_TMUX_BIN" == /usr/bin/tmux ]]
'

plan_one="$temporary/plan-one"
plan_two="$temporary/plan-two"
"$script" plan >"$plan_one"
"$script" plan >"$plan_two"
cmp "$plan_one" "$plan_two"
grep -Fxq 'mutates=no' "$plan_one"
grep -Fxq 'prepare.node=v24.19.0' "$plan_one"
grep -Fxq 'prepare.node_source=nodejs.org-checksum-pinned-user-install' "$plan_one"
grep -Fxq 'prepare.pnpm=pnpm@11.15.1' "$plan_one"
grep -Fxq 'prepare.remote_shell=ssh' "$plan_one"
grep -Fxq 'prepare.container_cli=podman' "$plan_one"
grep -Fxq 'prepare.excludes=credentials-signing-gui-apps-global-openclaw-mosh' "$plan_one"
grep -Fxq 'refresh_user.privilege=user-only' "$plan_one"
grep -Fxq 'refresh_user.codex=public-wrapper-standalone-backend' "$plan_one"
grep -Fxq 'refresh_user.pnpm_home=direct-path-no-bin-suffix' "$plan_one"
grep -Fxq 'enable_auth_proof.requires=admin-user,designated-key-sha256,unchanged-authorized_keys' "$plan_one"
grep -Fxq 'enable_auth_proof.expires_seconds=900' "$plan_one"
grep -Fxq 'proof.requires=fresh-nonmultiplexed-transport,designated-public-key,tailscale-whois' "$plan_one"
grep -Fxq 'lockdown.requires=valid-proof,passwordless-sudo,ufw-ipv6' "$plan_one"
grep -Fxq 'lockdown.interface=tailscale0' "$plan_one"

DOTFILES_SERVER_DRY_RUN=1 "$script" prepare >"$temporary/dry-run"
cmp "$plan_one" "$temporary/dry-run"

DOTFILES_SERVER_TAILSCALE_INTERFACE=ts0 \
  DOTFILES_SERVER_SSH_PORT=2222 \
  DOTFILES_SERVER_GATEWAY_PORT=8443 \
  "$script" plan >"$temporary/custom-plan"
grep -Fxq 'lockdown.interface=ts0' "$temporary/custom-plan"
grep -Fxq 'lockdown.ssh_port=2222' "$temporary/custom-plan"
grep -Fxq 'lockdown.gateway_port=8443' "$temporary/custom-plan"

mkdir -p "$temporary/installed-bin"
ln -s "$script" "$temporary/installed-bin/linux-server-bootstrap"
"$temporary/installed-bin/linux-server-bootstrap" plan >"$temporary/symlink-plan"
cmp "$plan_one" "$temporary/symlink-plan"

cat >"$temporary/fake-tmux" <<'EOF'
#!/usr/bin/env bash
[[ "${1:-}" == has-session ]] && exit 1
exit 0
EOF
chmod +x "$temporary/fake-tmux"
ln -s "$root/bin/tt" "$temporary/installed-bin/tt"
set +e
TT_TMUX_BIN="$temporary/fake-tmux" \
  bash -x "$temporary/installed-bin/tt" not-a-session \
  >"$temporary/tt-symlink.out" 2>&1
tt_symlink_status=$?
set -e
[[ "$tt_symlink_status" == 2 ]]
grep -Fq "SCRIPT_DIR=$root/bin" "$temporary/tt-symlink.out"
grep -Fq "DOTFILES_DIR=$root" "$temporary/tt-symlink.out"

export SSH_CONNECTION=''
# shellcheck disable=SC1090
DOTFILES_SERVER_SOURCE_ONLY=1 source "$script"

audit_definition="$(declare -f audit)"
grep -qw podman <<<"$audit_definition"
# shellcheck disable=SC2016
grep -Fq 'audit_sshd_statuses "$(id -un)"' <<<"$audit_definition"
if grep -Eq 'sshd_effective_config|run_root' <<<"$audit_definition"; then
  printf 'audit can reach the interactive privileged SSH probe\n' >&2
  exit 1
fi

prepare_definition="$(declare -f prepare)"
if grep -Eq 'openssh-server|sshd|auth_proof|ssh_service|/etc/ssh|systemctl.*ssh' \
  <<<"$prepare_definition"; then
  printf 'prepare mutates SSH server state\n' >&2
  exit 1
fi
prepare_commands="$temporary/prepare-commands"
(
  # shellcheck disable=SC2329
  sudo() { :; }
  # shellcheck disable=SC2329
  validate_parameters() { :; }
  # shellcheck disable=SC2329
  require_non_root() { :; }
  # shellcheck disable=SC2329
  require_ubuntu() { :; }
  # shellcheck disable=SC2329
  ensure_sudo_access() { :; }
  # shellcheck disable=SC2329
  record_prepare_command() {
    printf '%s' "$1" >>"$prepare_commands"
    shift
    printf ' %q' "$@" >>"$prepare_commands"
    printf '\n' >>"$prepare_commands"
  }
  # shellcheck disable=SC2329
  run() { record_prepare_command run "$@"; }
  # shellcheck disable=SC2329
  run_root() { record_prepare_command run_root "$@"; }
  # shellcheck disable=SC2329
  apt_install_available() { record_prepare_command apt_install_available "$@"; }
  # shellcheck disable=SC2329
  install_pinned_checkout() { :; }
  # shellcheck disable=SC2329
  link_server_dotfiles() { :; }
  # shellcheck disable=SC2329
  install_openclaw_toolchain() { :; }
  # shellcheck disable=SC2329
  refresh_user_content() { :; }
  prepare
) >/dev/null
grep -Eq '^apt_install_available .* podman( |$)' "$prepare_commands"
if grep -Eq 'openssh-server|sshd|auth.proof|/etc/ssh|systemctl.*(ssh|sshd)' \
  "$prepare_commands"; then
  printf 'prepare execution attempted an SSH server mutation\n' >&2
  exit 1
fi

toolchain_test="$temporary/toolchain-prepare-test.sh"
cat >"$toolchain_test" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail

# shellcheck disable=SC1090
DOTFILES_SERVER_SOURCE_ONLY=1 source "$BOOTSTRAP_SCRIPT"
install_root="$HOME/.local/opt/node-v$node_version"
mkdir -p "$install_root/bin" "$HOME/.oh-my-zsh/custom/themes"
cat >"$install_root/bin/node" <<'NODE'
#!/usr/bin/env bash
if [[ "${1:-}" == --version ]]; then
  printf 'v24.19.0\n'
  exit
fi
printf 'node|%s|%s\n' "$PATH" "$*" >>"$TOOLCHAIN_TEST_LOG"
script="$1"
shift
exec /bin/bash "$script" "$@"
NODE
cat >"$install_root/bin/corepack" <<'COREPACK'
#!/usr/bin/env node
printf 'corepack|%s|%s\n' "$PATH" "$*" >>"$TOOLCHAIN_TEST_LOG"
if [[ "${1:-}" == enable && "${2:-}" == pnpm && "${3:-}" == --install-directory ]]; then
  for shim in pnpm pnpx; do
    if [[ ! -L "$4/$shim" ]]; then
      ln -s "$TOOLCHAIN_COREPACK_DIST_RELATIVE/$shim.js" "$4/$shim"
    fi
  done
fi
if [[ "${1:-}" == install && "${2:-}" == --global ]]; then
  exit 0
fi
COREPACK
mkdir -p "$install_root/lib/node_modules/corepack/dist"
for shim in pnpm pnpx; do
  cat >"$install_root/lib/node_modules/corepack/dist/$shim.js" <<'PROXY'
#!/usr/bin/env bash
printf '11.15.1\n'
PROXY
  chmod +x "$install_root/lib/node_modules/corepack/dist/$shim.js"
done
for executable in npm npx; do
  cat >"$install_root/bin/$executable" <<'TOOL'
#!/usr/bin/env bash
exit 0
TOOL
done
chmod +x "$install_root/bin/"*
export TOOLCHAIN_COREPACK_DIST_RELATIVE="../../opt/node-v$node_version/lib/node_modules/corepack/dist"
mkdir -p "$PNPM_HOME"
printf 'keep-yarn\n' >"$PNPM_HOME/yarn"

  # shellcheck disable=SC2329
  validate_parameters() { :; }
  # shellcheck disable=SC2329
  require_non_root() { :; }
  # shellcheck disable=SC2329
  require_ubuntu() { :; }
  # shellcheck disable=SC2329
  ensure_sudo_access() { :; }
  # shellcheck disable=SC2329
  run_root() { :; }
  # shellcheck disable=SC2329
  apt_install_available() { :; }
  # shellcheck disable=SC2329
  install_pinned_checkout() { :; }
  # shellcheck disable=SC2329
  link_server_dotfiles() { :; }

[[ ! -e "$HOME/.local/bin" ]]
prepare >/dev/null
first_prepare_path="$PATH"
[[ "$(grep -c '^corepack|' "$TOOLCHAIN_TEST_LOG")" == 2 ]]
awk -F'|' -v prefix="$HOME/.local/share/pnpm:$HOME/.local/bin:" '
  $1 == "corepack" && index($2, prefix) != 1 { exit 1 }
' "$TOOLCHAIN_TEST_LOG"
[[ "$("$HOME/.local/bin/node" --version)" == "v$node_version" ]]
[[ "$("$HOME/.local/share/pnpm/pnpm" --version)" == "$pnpm_version" ]]
[[ "$("$HOME/.local/share/pnpm/pnpx" --version)" == "$pnpm_version" ]]
[[ "$(<"$PNPM_HOME/yarn")" == keep-yarn ]]
[[ ! -e "$PNPM_HOME/yarnpkg" && ! -L "$PNPM_HOME/yarnpkg" ]]
grep -Fq "enable pnpm --install-directory $PNPM_HOME" "$TOOLCHAIN_TEST_LOG"
if grep -Eq 'enable .*yarn|enable --install-directory' "$TOOLCHAIN_TEST_LOG"; then
  printf 'Corepack enabled an unscoped package manager surface\n' >&2
  exit 1
fi

prepare >/dev/null
[[ "$PATH" == "$first_prepare_path" ]]
[[ "$(tr ':' '\n' <<<"$PATH" | grep -Fxc "$HOME/.local/bin")" == 1 ]]
[[ "$(tr ':' '\n' <<<"$PATH" | grep -Fxc "$HOME/.local/share/pnpm")" == 1 ]]
[[ "$(grep -c '^corepack|' "$TOOLCHAIN_TEST_LOG")" == 4 ]]
awk -F'|' -v prefix="$HOME/.local/share/pnpm:$HOME/.local/bin:" '
  $1 == "corepack" && index($2, prefix) != 1 { exit 1 }
' "$TOOLCHAIN_TEST_LOG"
[[ "$(<"$PNPM_HOME/yarn")" == keep-yarn ]]
[[ ! -e "$PNPM_HOME/yarnpkg" && ! -L "$PNPM_HOME/yarnpkg" ]]
EOF
chmod +x "$toolchain_test"
: >"$temporary/toolchain.log"
HOME="$temporary/toolchain-home" \
  XDG_DATA_HOME="$temporary/toolchain-home/.local/share" \
  XDG_STATE_HOME="$temporary/toolchain-home/.local/state" \
  PNPM_HOME="$temporary/toolchain-home/.local/share/pnpm" \
  PATH=/usr/bin:/bin \
  BOOTSTRAP_SCRIPT="$script" \
  TOOLCHAIN_TEST_LOG="$temporary/toolchain.log" \
  /bin/bash "$toolchain_test"

is_tailscale_ip 100.64.0.1
is_tailscale_ip 100.127.255.254
is_tailscale_ip fd7a:115c:a1e0::1
if is_tailscale_ip 100.63.255.255 ||
  is_tailscale_ip 100.128.0.1 ||
  is_tailscale_ip fd7a:115c:a1df::1 ||
  is_tailscale_ip fd7a::1; then
  printf 'out-of-range address accepted as Tailscale\n' >&2
  exit 1
fi

mkdir -p "$temporary/fake-bin"
cat >"$temporary/fake-bin/tailscale" <<'EOF'
#!/usr/bin/env bash
if [[ "$*" == "whois --json 100.64.0.1" ]]; then
  printf '{"Node":{"ID":"node"},"UserProfile":{"ID":1}}\n'
  exit 0
fi
exit 1
EOF
chmod +x "$temporary/fake-bin/tailscale"
PATH="$temporary/fake-bin:$PATH" tailscale_whois_valid 100.64.0.1
if PATH="$temporary/fake-bin:$PATH" tailscale_whois_valid 100.64.0.2; then
  printf 'unknown Tailscale identity passed WhoIs\n' >&2
  exit 1
fi
SSH_CONNECTION='100.64.0.1 50000 100.100.100.100 22' \
  PATH="$temporary/fake-bin:$PATH" tailnet_source
if SSH_CONNECTION='100.0.0.1 50000 100.100.100.100 22' \
  PATH="$temporary/fake-bin:$PATH" tailnet_source; then
  printf 'non-Tailscale SSH source passed validation\n' >&2
  exit 1
fi

cat >"$temporary/fake-bin/sudo" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$SUDO_TEST_LOG"
if [[ "$*" == "-n true" && "${SUDO_TEST_NONINTERACTIVE:-0}" == 1 ]]; then
  exit 0
fi
[[ "$*" == "-v" ]]
EOF
chmod +x "$temporary/fake-bin/sudo"
: >"$temporary/sudo.log"
PATH="$temporary/fake-bin:$PATH" \
  SUDO_TEST_LOG="$temporary/sudo.log" \
  SUDO_TEST_NONINTERACTIVE=1 \
  ensure_sudo_access
grep -Fxq -- '-n true' "$temporary/sudo.log"
if grep -Fxq -- '-v' "$temporary/sudo.log"; then
  printf 'interactive sudo validation ran despite working noninteractive sudo\n' >&2
  exit 1
fi
: >"$temporary/sudo.log"
PATH="$temporary/fake-bin:$PATH" \
  SUDO_TEST_LOG="$temporary/sudo.log" \
  SUDO_TEST_NONINTERACTIVE=0 \
  ensure_sudo_access
printf '%s\n' '-n true' '-v' >"$temporary/sudo.expected"
cmp "$temporary/sudo.expected" "$temporary/sudo.log"

cat >"$temporary/fake-bin/sudo" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$SUDO_TEST_LOG"
if [[ "${1:-}" != -n ]]; then
  : >"$SUDO_INTERACTIVE_MARKER"
  exit 99
fi
printf 'sudo: a password is required\n' >&2
exit 1
EOF
cat >"$temporary/fake-bin/sshd" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$SSHD_TEST_LOG"
[[ "${SSHD_TEST_NO_PRIVILEGE:-0}" != 1 ]] || exit 1
printf '%s\n' \
  'passwordauthentication no' \
  'kbdinteractiveauthentication no' \
  'permitrootlogin no' \
  'pubkeyauthentication yes' \
  'authenticationmethods publickey' \
  'exposeauthinfo no' \
  'x11forwarding no' \
  'allowagentforwarding no'
EOF
chmod +x "$temporary/fake-bin/sudo" "$temporary/fake-bin/sshd"
: >"$temporary/sudo.log"
: >"$temporary/sshd.log"
audit_ssh_output="$(
  PATH="$temporary/fake-bin:$PATH" \
    SUDO_TEST_LOG="$temporary/sudo.log" \
    SUDO_INTERACTIVE_MARKER="$temporary/sudo-interactive" \
    SSHD_TEST_LOG="$temporary/sshd.log" \
    audit_sshd_statuses "$(id -un)"
)"
[[ ! -e "$temporary/sudo-interactive" ]]
grep -Eq '^-n sshd -T -C user=[^,]+,host=[^,]+,addr=[^,]+,laddr=[^,]+,lport=[0-9]+$' \
  "$temporary/sudo.log"
grep -Eq '^-T -C user=[^,]+,host=[^,]+,addr=[^,]+,laddr=[^,]+,lport=[0-9]+$' \
  "$temporary/sshd.log"
grep -Fxq 'ssh:password_auth=no' <<<"$audit_ssh_output"
grep -Fxq 'ssh:kbd_interactive_auth=no' <<<"$audit_ssh_output"
grep -Fxq 'ssh:root_login=no' <<<"$audit_ssh_output"
grep -Fxq 'ssh:pubkey_auth=yes' <<<"$audit_ssh_output"
grep -Fxq 'ssh:authentication_methods=publickey' <<<"$audit_ssh_output"
grep -Fxq 'ssh:expose_auth_info=no' <<<"$audit_ssh_output"
grep -Fxq 'ssh:x11_forwarding=no' <<<"$audit_ssh_output"
grep -Fxq 'ssh:agent_forwarding=no' <<<"$audit_ssh_output"

: >"$temporary/sudo.log"
: >"$temporary/sshd.log"
audit_unknown_output="$(
  PATH="$temporary/fake-bin:$PATH" \
    SUDO_TEST_LOG="$temporary/sudo.log" \
    SUDO_INTERACTIVE_MARKER="$temporary/sudo-interactive" \
    SSHD_TEST_LOG="$temporary/sshd.log" \
    SSHD_TEST_NO_PRIVILEGE=1 \
    audit_sshd_statuses "$(id -un)"
)"
[[ ! -e "$temporary/sudo-interactive" ]]
for audit_label in \
  password_auth \
  kbd_interactive_auth \
  root_login \
  pubkey_auth \
  authentication_methods \
  expose_auth_info \
  x11_forwarding \
  agent_forwarding; do
  grep -Fxq "ssh:$audit_label=unknown" <<<"$audit_unknown_output"
done

ssh-keygen -q -t ed25519 -N '' -C proof-key -f "$temporary/proof-key"
ssh-keygen -q -t ed25519 -N '' -C wrong-key -f "$temporary/wrong-key"
mkdir -p "$temporary/auth-home/.ssh"
cp "$temporary/proof-key.pub" "$temporary/auth-home/.ssh/authorized_keys"
chmod 600 "$temporary/auth-home/.ssh/authorized_keys"
proof_fingerprint="$(ssh-keygen -lf "$temporary/proof-key.pub" -E sha256 | awk '{print $2}')"
wrong_fingerprint="$(ssh-keygen -lf "$temporary/wrong-key.pub" -E sha256 | awk '{print $2}')"
read -r proof_key_type proof_key_blob _ <"$temporary/proof-key.pub"
printf 'publickey %s %s\n' "$proof_key_type" "$proof_key_blob" >"$temporary/auth-info"
chmod 600 "$temporary/auth-info"
SSH_USER_AUTH="$temporary/auth-info"
export SSH_USER_AUTH
[[ "$(auth_info_publickey_fingerprint)" == "$proof_fingerprint" ]]
printf 'publickey %s %s\n' "$proof_key_type" "$proof_fingerprint" >"$temporary/auth-info"
if auth_info_publickey_fingerprint >/dev/null; then
  printf 'fabricated SSH_USER_AUTH fingerprint format accepted\n' >&2
  exit 1
fi
printf 'publickey %s %s\n' "$proof_key_type" "$proof_key_blob" >"$temporary/auth-info"
authorized_keys_has_fingerprint "$temporary/auth-home/.ssh/authorized_keys" "$proof_fingerprint"
if authorized_keys_has_fingerprint "$temporary/auth-home/.ssh/authorized_keys" "$wrong_fingerprint"; then
  printf 'wrong authorized key fingerprint accepted\n' >&2
  exit 1
fi
authorized_keys_hash="$(sha256sum "$temporary/auth-home/.ssh/authorized_keys" | awk '{print $1}')"
validate_proven_authorized_keys \
  "$temporary/auth-home/.ssh/authorized_keys" \
  "$proof_fingerprint" \
  "$authorized_keys_hash"
printf '%s\n' "$(cat "$temporary/wrong-key.pub")" >"$temporary/auth-home/.ssh/authorized_keys"
if validate_proven_authorized_keys \
  "$temporary/auth-home/.ssh/authorized_keys" \
  "$proof_fingerprint" \
  "$authorized_keys_hash"; then
  printf 'changed authorized_keys accepted after proof\n' >&2
  exit 1
fi
printf 'keyboard-interactive\n' >>"$temporary/auth-info"
if auth_info_publickey_fingerprint >/dev/null; then
  printf 'multi-method SSH authentication accepted as publickey-only\n' >&2
  exit 1
fi
unset SSH_USER_AUTH

printf 'IPV6=yes\n' >"$temporary/ufw-good"
printf 'IPV6=no\n' >"$temporary/ufw-bad"
ufw_ipv6_enabled "$temporary/ufw-good"
if ufw_ipv6_enabled "$temporary/ufw-bad"; then
  printf 'UFW IPV6=no accepted\n' >&2
  exit 1
fi
ufw_rules='Status: active
22/tcp on tailscale0        ALLOW IN    Anywhere
22/tcp (v6) on tailscale0   ALLOW IN    Anywhere (v6)
443/tcp on tailscale0       ALLOW IN    Anywhere
443/tcp (v6) on tailscale0  ALLOW IN    Anywhere (v6)'
verify_ufw_coverage "$ufw_rules"
if verify_ufw_coverage "${ufw_rules//$'443/tcp (v6) on tailscale0  ALLOW IN    Anywhere (v6)'/}"; then
  printf 'UFW coverage accepted without Gateway IPv6 rule\n' >&2
  exit 1
fi

set +e
DOTFILES_SERVER_SSH_PORT=invalid "$script" audit >"$temporary/invalid.out" 2>&1
invalid_status=$?
HOME="$temporary/home" "$script" lockdown >"$temporary/lockdown.out" 2>&1
lockdown_status=$?
set -e
[[ "$invalid_status" == 2 ]]
grep -Fq 'must be a TCP port' "$temporary/invalid.out"
[[ "$lockdown_status" != 0 ]]
grep -Eq 'lockdown requires an exact Tailscale source verified by tailscale whois|requires Linux' \
  "$temporary/lockdown.out"

grep -Fq 'AuthenticationMethods publickey' "$script"
grep -Fq 'ExposeAuthInfo yes' "$script"
grep -Fq 'ExposeAuthInfo no' "$script"
grep -Fq 'cleanup-auth-proof) cleanup_auth_proof' "$script"
grep -Fq 'refresh-user) refresh_user' "$script"
# shellcheck disable=SC2016
grep -Fq 'ufw allow in on "$tailscale_interface"' "$script"
grep -Fq 'lockdown must run from a different SSH session' "$script"
grep -Fq 'authorized_keys changed or no longer contains the proven SSH key' "$script"
grep -Fq '14b342e71204f811bde6153be8e04b62aef63c236fef92b55f9c83154b409647' "$script"
if grep -Fq 'tmux mosh gh' "$script"; then
  printf 'Mosh is still installed by the server profile\n' >&2
  exit 1
fi

if grep -Eq '(^|[[:space:]])(npm install -g openclaw|tailscale up --ssh|PermitRootLogin yes)' "$script"; then
  printf 'linux server bootstrap contains a prohibited default\n' >&2
  exit 1
fi
if grep -Eq '(curl[^|]*\|[^|]*(sudo|sh|bash)|osxkeychain|/opt/homebrew|IdentityAgent|git_signing)' \
  "$script" "$root/profiles/linux-server/"*; then
  printf 'linux server profile contains an unsafe installer or machine-specific path\n' >&2
  exit 1
fi
if grep -Eq '([0-9]{1,3}\.){3}[0-9]{1,3}|\.ts\.net|tailnet' \
  "$root/profiles/linux-server/"*; then
  printf 'linux server profile contains a private network identity\n' >&2
  exit 1
fi

printf 'linux_server_bootstrap_test=passed\n'
