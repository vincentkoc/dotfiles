#!/usr/bin/env bash
#
# Dotfiles installer - installs dependencies
#

set -e

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

SSH_SIGNING_PRINCIPAL='vincentkoc@ieee.org'
SSH_SIGNING_NAMESPACES='fleet-cleanup-bundle-v1,git'
SSH_SIGNING_PUBLIC_KEY='ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIMYJHwFnesHbwtPLErQBRMffbET0Wrbzh+PjkndZRNyy'
SSH_SIGNING_FINGERPRINT='SHA256:OIEOnMWCJeKhWpBNlB42wwPuUG5gsC8Crq1ibnt7ylQ'
SSH_ALLOWED_SIGNERS_CONFIG='~/GIT/_Perso/dotfiles/.ssh/allowed_signers'

info() { echo -e "${BLUE}[INFO]${NC} $1"; }
success() { echo -e "${GREEN}[OK]${NC} $1"; }
warn() { echo -e "${YELLOW}[WARN]${NC} $1"; }
error() { echo -e "${RED}[ERROR]${NC} $1"; }

platform_name() {
    local helper
    helper="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/bin/dotfiles-platform"
    if [[ -x "$helper" ]]; then
        "$helper"
    else
        uname | tr '[:upper:]' '[:lower:]'
    fi
}

run_privileged() {
    if [[ $EUID -eq 0 ]]; then
        "$@"
    elif command -v sudo &>/dev/null; then
        sudo "$@"
    else
        error "This step requires root privileges. Re-run as root or install sudo."
        return 1
    fi
}

dotfiles_dir() {
    if [[ -d "$HOME/GIT/_Perso/dotfiles" ]]; then
        echo "$HOME/GIT/_Perso/dotfiles"
        return
    fi

    # Honor the documented checkout before choosing a platform default.
    if [[ -d "$HOME/.dotfiles" ]]; then
        echo "$HOME/.dotfiles"
        return
    fi

    if [[ "$(uname)" == "Darwin" ]]; then
        echo "$HOME/Library/Mobile Documents/com~apple~CloudDocs/dotfiles"
    else
        echo "$HOME/.dotfiles"
    fi
}

has_en_us_utf8_locale() {
    LC_ALL=C locale -a 2>/dev/null | tr '[:upper:]' '[:lower:]' | grep -Eq '^en_us\.(utf-?8|utf8)$'
}

sanitize_linux_locale_env() {
    if [[ "$(uname)" != "Linux" ]]; then
        return
    fi

    if [[ "${LC_ALL:-}" == "en_US.UTF-8" ]] && ! has_en_us_utf8_locale; then
        warn "LC_ALL=en_US.UTF-8 is set but not generated yet; using LANG=C.UTF-8 temporarily"
        unset LC_ALL
        export LANG=C.UTF-8
    fi
}

# Check for Homebrew (macOS)
check_homebrew() {
    if [[ "$(uname)" == "Darwin" ]]; then
        if command -v brew &>/dev/null; then
            success "Homebrew found"
        else
            warn "Homebrew not found - some installs may fail"
            info "Install from: https://brew.sh"
        fi
    fi
}

# Install base dependencies on Linux
install_linux_dependencies() {
    if [[ "$(uname)" != "Linux" ]]; then
        return
    fi

    if command -v apt-get &>/dev/null; then
        info "Installing Linux packages via apt..."
        run_privileged apt-get update
        run_privileged apt-get install -y zsh git curl locales ca-certificates gh unzip sqlite3 python3 podman
    elif command -v dnf &>/dev/null; then
        info "Installing Linux packages via dnf..."
        run_privileged dnf install -y zsh git curl glibc-langpack-en ca-certificates python3 podman
    elif command -v yum &>/dev/null; then
        info "Installing Linux packages via yum..."
        run_privileged yum install -y zsh git curl glibc-langpack-en ca-certificates python3 podman
    elif command -v pacman &>/dev/null; then
        info "Installing Linux packages via pacman..."
        run_privileged pacman -Sy --noconfirm zsh git curl ca-certificates python podman
    elif command -v zypper &>/dev/null; then
        info "Installing Linux packages via zypper..."
        run_privileged zypper --non-interactive install zsh git curl glibc-locale ca-certificates python3 podman
    elif command -v apk &>/dev/null; then
        info "Installing Linux packages via apk..."
        run_privileged apk add --no-cache zsh git curl ca-certificates musl-locales python3 podman
    else
        warn "No supported package manager found. Ensure zsh, git, curl, python3, and podman are installed."
    fi
}

install_apt_package_set_best_effort() {
    local label="$1"
    shift
    local requested=("$@")
    local available=()
    local missing=()
    local failed=()
    local pkg

    for pkg in "${requested[@]}"; do
        if dpkg -s "$pkg" &>/dev/null; then
            continue
        fi
        if apt-cache show "$pkg" &>/dev/null; then
            available+=("$pkg")
        else
            missing+=("$pkg")
        fi
    done

    if [[ ${#available[@]} -gt 0 ]]; then
        info "Installing $label packages via apt..."
        if ! run_privileged apt-get install -y "${available[@]}"; then
            warn "Bulk install for $label failed; retrying package-by-package"
            for pkg in "${available[@]}"; do
                run_privileged apt-get install -y "$pkg" || failed+=("$pkg")
            done
        fi
    fi

    if [[ ${#missing[@]} -gt 0 ]]; then
        warn "Skipped unavailable apt packages ($label): ${missing[*]}"
    fi
    if [[ ${#failed[@]} -gt 0 ]]; then
        warn "Failed to install apt packages ($label): ${failed[*]}"
    fi
}

install_debian_brew_equivalent_tools() {
    if [[ "$(uname)" != "Linux" ]] || ! command -v apt-get &>/dev/null; then
        return
    fi

    # CLI equivalents for the most-used Homebrew stack from .natiliusrc.
    install_apt_package_set_best_effort "brew-equivalent CLI" \
        git-lfs tig lazygit diff-so-fancy wget jq jc fzf bat eza fd-find ripgrep ack tree htop btop \
        zoxide tealdeer zsh-completions zsh-syntax-highlighting direnv vim neovim tmux tree-sitter \
        gnupg pinentry-curses openssh-client keychain nmap shellcheck ffmpeg imagemagick poppler-utils \
        p7zip-full yt-dlp hexyl mosh httpie speedtest-cli inetutils-telnet lynx croc awscli \
        nodejs npm pyenv pipenv rbenv make cmake pre-commit yamllint icdiff bats sqlite3 mackup
}

ensure_linux_command_shims() {
    if [[ "$(uname)" != "Linux" ]]; then
        return
    fi

    mkdir -p "$HOME/.local/bin"

    if ! command -v fd &>/dev/null && command -v fdfind &>/dev/null; then
        ln -sfn "$(command -v fdfind)" "$HOME/.local/bin/fd"
        success "Created command shim: fd -> fdfind"
    fi

    if ! command -v bat &>/dev/null && command -v batcat &>/dev/null; then
        ln -sfn "$(command -v batcat)" "$HOME/.local/bin/bat"
        success "Created command shim: bat -> batcat"
    fi
}

install_optional_linux_tools() {
    if [[ "$(uname)" != "Linux" ]]; then
        return
    fi

    if command -v eza &>/dev/null; then
        success "eza already installed"
        return
    fi

    info "Installing optional Linux tools (eza)..."
    if command -v apt-get &>/dev/null; then
        if command -v apt-cache &>/dev/null && apt-cache show eza &>/dev/null; then
            run_privileged apt-get install -y eza && success "eza installed" || warn "Failed to install eza via apt"
        else
            warn "eza package not available via apt on this distro/repo"
        fi
    elif command -v dnf &>/dev/null; then
        run_privileged dnf install -y eza && success "eza installed" || warn "Failed to install eza via dnf"
    elif command -v yum &>/dev/null; then
        run_privileged yum install -y eza && success "eza installed" || warn "Failed to install eza via yum"
    elif command -v pacman &>/dev/null; then
        run_privileged pacman -Sy --noconfirm eza && success "eza installed" || warn "Failed to install eza via pacman"
    elif command -v zypper &>/dev/null; then
        run_privileged zypper --non-interactive install eza && success "eza installed" || warn "Failed to install eza via zypper"
    elif command -v apk &>/dev/null; then
        run_privileged apk add --no-cache eza && success "eza installed" || warn "Failed to install eza via apk"
    else
        warn "No supported package manager found for optional eza install"
    fi
}

ensure_linux_locale() {
    if [[ "$(uname)" != "Linux" ]]; then
        return
    fi

    if has_en_us_utf8_locale; then
        success "en_US.UTF-8 locale already available"
        export LANG=en_US.UTF-8
        export LC_ALL=en_US.UTF-8
        return
    fi

    info "Configuring en_US.UTF-8 locale..."
    if [[ -f /etc/locale.gen ]]; then
        run_privileged sed -i 's/^[#[:space:]]*en_US.UTF-8[[:space:]]\+UTF-8/en_US.UTF-8 UTF-8/' /etc/locale.gen
    fi

    if command -v locale-gen &>/dev/null; then
        run_privileged locale-gen en_US.UTF-8 || run_privileged locale-gen
    fi

    if command -v update-locale &>/dev/null; then
        run_privileged update-locale LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8 || true
    fi

    if has_en_us_utf8_locale; then
        export LANG=en_US.UTF-8
        export LC_ALL=en_US.UTF-8
        success "Locale setup completed"
    else
        warn "Could not verify en_US.UTF-8; continuing with LANG=C.UTF-8"
        unset LC_ALL
        export LANG=C.UTF-8
    fi
}

link_dotfile() {
    local src="$1"
    local dest="$2"
    local backup

    if [[ ! -e "$src" ]]; then
        warn "Missing source file: $src"
        return
    fi

    if [[ -L "$dest" ]]; then
        if [[ "$(readlink "$dest")" == "$src" ]]; then
            success "$dest already symlinked"
        else
            ln -sfn "$src" "$dest"
            success "Updated symlink: $dest"
        fi
        return
    fi

    if [[ -e "$dest" ]]; then
        if cmp -s "$src" "$dest"; then
            rm -f "$dest"
            ln -s "$src" "$dest"
            success "Replaced identical file with symlink: $dest"
            return
        fi

        backup="${dest}.pre-dotfiles.$(date +%Y%m%d%H%M%S).bak"
        mv "$dest" "$backup"
        warn "Existing file backed up: $backup"
    fi

    ln -s "$src" "$dest"
    success "Symlinked $dest"
}

setup_tt_recovery_guidance() {
    local df_dir source_file state_dir
    df_dir="$(dotfiles_dir)"
    source_file="$df_dir/.local/state/tt/AGENTS.md"
    state_dir="${XDG_STATE_HOME:-$HOME/.local/state}/tt"

    if [[ ! -f "$source_file" ]]; then
        warn "tt recovery guidance missing in dotfiles: $source_file"
        return 1
    fi

    mkdir -p "$state_dir"
    link_dotfile "$source_file" "$state_dir/AGENTS.md"
}

setup_shell_symlinks() {
    local df_dir
    df_dir="$(dotfiles_dir)"

    link_dotfile "$df_dir/.aliases" "$HOME/.aliases"
    link_dotfile "$df_dir/.functions" "$HOME/.functions"
    link_dotfile "$df_dir/.exports" "$HOME/.exports"
    link_dotfile "$df_dir/.profile" "$HOME/.profile"
    link_dotfile "$df_dir/.bashrc" "$HOME/.bashrc"
    link_dotfile "$df_dir/.bash_profile" "$HOME/.bash_profile"
    link_dotfile "$df_dir/.zshrc" "$HOME/.zshrc"
    link_dotfile "$df_dir/.zshenv" "$HOME/.zshenv"
    link_dotfile "$df_dir/.zprofile" "$HOME/.zprofile"
    link_dotfile "$df_dir/bin" "$HOME/bin"
    link_dotfile "$df_dir/functions" "$HOME/functions"
}

canonical_discrawl_entry() {
    local path="$1"
    local parent="${path%/*}"
    local base="${path##*/}"
    local physical_parent

    [[ "$parent" != "$path" ]] || parent=.
    physical_parent="$(cd -P "$parent" 2>/dev/null && pwd -P)" || return 1
    printf '%s/%s\n' "$physical_parent" "$base"
}

is_discrawl_backend() {
    local candidate="$1"
    local wrapper="$2"
    local destination="$3"
    local candidate_entry
    local destination_entry

    [[ -f "$candidate" && -x "$candidate" ]] || return 1
    [[ "$candidate" -ef "$wrapper" ]] && return 1
    if [[ -L "$destination" ]]; then
        candidate_entry="$(canonical_discrawl_entry "$candidate")" || return 1
        destination_entry="$(canonical_discrawl_entry "$destination")" || return 1
        [[ "$candidate_entry" == "$destination_entry" ]] && return 1
    elif [[ -e "$destination" && "$candidate" -ef "$destination" ]]; then
        return 1
    fi
    return 0
}

has_discrawl_backend() {
    local wrapper="$1"
    local destination="$2"
    local path_dir
    local old_ifs

    if is_discrawl_backend /opt/homebrew/bin/discrawl "$wrapper" "$destination"; then
        return 0
    fi
    if is_discrawl_backend /usr/local/bin/discrawl "$wrapper" "$destination"; then
        return 0
    fi

    old_ifs="$IFS"
    IFS=:
    for path_dir in $PATH; do
        IFS="$old_ifs"
        [[ -n "$path_dir" ]] || path_dir=.
        if is_discrawl_backend "$path_dir/discrawl" "$wrapper" "$destination"; then
            IFS="$old_ifs"
            return 0
        fi
        IFS=:
    done
    IFS="$old_ifs"
    return 1
}

discrawl_backup_path() {
    local destination="$1"
    local base
    local backup
    local suffix=1

    base="${destination}.pre-dotfiles.$(date +%Y%m%d%H%M%S).bak"
    backup="$base"
    while [[ -e "$backup" || -L "$backup" ]]; do
        backup="${base}.${suffix}"
        suffix=$((suffix + 1))
    done
    printf '%s\n' "$backup"
}

setup_discrawl_shim() {
    local df_dir
    local wrapper
    local destination="$HOME/.local/bin/discrawl"
    local backup

    [[ "$(uname -s)" == "Darwin" ]] || return 0

    df_dir="$(dotfiles_dir)"
    wrapper="$df_dir/bin/discrawl"
    if [[ ! -f "$wrapper" || ! -x "$wrapper" ]]; then
        error "Discrawl wrapper is missing or not executable"
        return 1
    fi

    if [[ -e "$destination" || -L "$destination" ]]; then
        if [[ "$destination" -ef "$wrapper" ]]; then
            success "$destination already symlinked"
            return 0
        fi
    fi

    if ! has_discrawl_backend "$wrapper" "$destination"; then
        warn "Skipping Discrawl wrapper: no usable backend found"
        return 0
    fi

    mkdir -p "$(dirname "$destination")"
    if [[ -e "$destination" || -L "$destination" ]]; then
        backup="$(discrawl_backup_path "$destination")"
        mv "$destination" "$backup"
        warn "Existing Discrawl command backed up"
    fi

    ln -s "$wrapper" "$destination"
    success "Symlinked Discrawl auth wrapper"
}

setup_config_symlinks() {
    local df_dir natilius_profile
    df_dir="$(dotfiles_dir)"

    mkdir -p "$HOME/.ssh"
    chmod 700 "$HOME/.ssh"
    link_dotfile "$df_dir/.ssh/config" "$HOME/.ssh/config"
    link_dotfile "$df_dir/.gitconfig" "$HOME/.gitconfig"
    link_dotfile "$df_dir/.mackup.cfg" "$HOME/.mackup.cfg"
    link_dotfile "$df_dir/.natiliusrc" "$HOME/.natiliusrc"
    link_dotfile "$df_dir/.ripgreprc" "$HOME/.ripgreprc"
    link_dotfile "$df_dir/.tmux.conf" "$HOME/.tmux.conf"
    link_dotfile "$df_dir/.tmux.conf.local" "$HOME/.tmux.conf.local"

    for natilius_profile in "$df_dir"/.natiliusrc.*; do
        [[ -e "$natilius_profile" ]] || continue
        link_dotfile "$natilius_profile" "$HOME/$(basename "$natilius_profile")"
    done
}

setup_terminal_glyph_font() {
    local font_payload
    if [[ "$(uname)" != "Darwin" ]]; then
        return
    fi

    font_payload="$(find "$HOME/Library/Fonts" /Library/Fonts -maxdepth 1 -type f -iname 'MesloLGL*NerdFontMono-Regular.*' -print -quit 2>/dev/null)"
    if command -v brew &>/dev/null && [[ -z "$font_payload" ]]; then
        if brew list --cask font-meslo-lg-nerd-font &>/dev/null; then
            info "Repairing missing MesloLG Nerd Font payload..."
            brew reinstall --cask font-meslo-lg-nerd-font
        else
            info "Installing MesloLG Nerd Font for terminal status glyphs..."
            brew install --cask font-meslo-lg-nerd-font
        fi
    fi

    if command -v osascript &>/dev/null; then
        osascript <<'APPLESCRIPT' >/dev/null 2>&1 || warn "Could not update the Terminal default font; set it to MesloLGL Nerd Font Mono manually"
tell application "Terminal"
    set font name of default settings to "MesloLGL Nerd Font Mono"
    set font size of default settings to 12
end tell
APPLESCRIPT
    fi
}

setup_spec_symlink() {
    if [[ "$(uname)" != "Darwin" ]]; then
        info "Skipping ~/.spec sync on non-macOS"
        return
    fi

    local sync_dir local_spec backup
    sync_dir="${DOTFILES_SPEC_SYNC_DIR:-$HOME/Library/Mobile Documents/com~apple~CloudDocs/spec}"
    local_spec="$HOME/.spec"

    if [[ ! -d "$(dirname "$sync_dir")" ]]; then
        warn "Spec sync parent not found: $(dirname "$sync_dir")"
        return
    fi

    mkdir -p "$sync_dir"

    if [[ -L "$local_spec" ]]; then
        if [[ "$(readlink "$local_spec")" == "$sync_dir" ]]; then
            success "~/.spec already symlinked"
        else
            ln -sfn "$sync_dir" "$local_spec"
            success "Updated ~/.spec symlink"
        fi
        return
    fi

    if [[ -d "$local_spec" ]]; then
        rsync -a --exclude '.DS_Store' "$local_spec"/ "$sync_dir"/
        backup="${local_spec}.pre-dotfiles.$(date +%Y%m%d%H%M%S).bak"
        mv "$local_spec" "$backup"
        warn "Existing ~/.spec backed up: $backup"
    elif [[ -e "$local_spec" ]]; then
        backup="${local_spec}.pre-dotfiles.$(date +%Y%m%d%H%M%S).bak"
        mv "$local_spec" "$backup"
        warn "Existing ~/.spec file backed up: $backup"
    fi

    ln -s "$sync_dir" "$local_spec"
    success "Symlinked ~/.spec to $sync_dir"
}

canonical_ssh_allowed_signer() {
    printf '%s namespaces="%s" %s\n' \
        "$SSH_SIGNING_PRINCIPAL" \
        "$SSH_SIGNING_NAMESPACES" \
        "$SSH_SIGNING_PUBLIC_KEY"
}

ensure_ssh_signing_trust_file() {
    local df_dir signing_format allowed_signers ssh_pub_key user_email
    local configured_allowed_signers public_key fingerprint expected canonical_count matching_count
    df_dir="$(dotfiles_dir)"
    signing_format="$(git config --file "$df_dir/.gitconfig" --get gpg.format 2>/dev/null || true)"

    if [[ "$signing_format" != "ssh" ]]; then
        return
    fi

    configured_allowed_signers="$(
        git config --file "$df_dir/.gitconfig" --get gpg.ssh.allowedSignersFile 2>/dev/null || true
    )"
    if [[ "$configured_allowed_signers" != "$SSH_ALLOWED_SIGNERS_CONFIG" ]]; then
        warn "Git allowed signers config drift: expected $SSH_ALLOWED_SIGNERS_CONFIG"
        return 1
    fi
    allowed_signers="$HOME/GIT/_Perso/dotfiles/.ssh/allowed_signers"
    ssh_pub_key="$HOME/.ssh/git_signing_vincentkoc_ieee.pub"
    user_email="$(git config --file "$df_dir/.gitconfig" --get user.email 2>/dev/null || true)"
    if [[ -z "$user_email" ]]; then
        user_email="$(git config --global --get user.email 2>/dev/null || true)"
    fi
    expected="$(canonical_ssh_allowed_signer)"

    if [[ "$user_email" != "$SSH_SIGNING_PRINCIPAL" ]]; then
        warn "Git signing principal drift: expected $SSH_SIGNING_PRINCIPAL"
        return 1
    fi
    if [[ ! -f "$ssh_pub_key" ]]; then
        warn "Expected SSH public key not found at $ssh_pub_key"
        return 1
    fi
    public_key="$(awk 'NF >= 2 { print $1 " " $2; exit }' "$ssh_pub_key")"
    fingerprint="$(ssh-keygen -lf "$ssh_pub_key" 2>/dev/null | awk '{print $2}')"
    if [[ "$public_key" != "$SSH_SIGNING_PUBLIC_KEY" || "$fingerprint" != "$SSH_SIGNING_FINGERPRINT" ]]; then
        warn "SSH signing public key drift: expected $SSH_SIGNING_FINGERPRINT"
        return 1
    fi

    if [[ -f "$allowed_signers" ]]; then
        canonical_count="$(grep -Fxc "$expected" "$allowed_signers" || true)"
        matching_count="$(
            awk \
                -v principal="$SSH_SIGNING_PRINCIPAL" \
                -v key_type="${SSH_SIGNING_PUBLIC_KEY%% *}" \
                -v key_blob="${SSH_SIGNING_PUBLIC_KEY#* }" \
                '
                $1 == principal {
                    for (field = 2; field < NF; field++) {
                        if ($field == key_type && $(field + 1) == key_blob) {
                            count++
                        }
                    }
                }
                END { print count + 0 }
                ' \
                "$allowed_signers"
        )"
        if [[ "$canonical_count" == 1 && "$matching_count" == 1 ]]; then
            success "SSH signing trust file authorizes Git and fleet cleanup bundles"
            return 0
        fi
        warn "SSH signing trust file drift: $allowed_signers"
    else
        warn "Missing SSH signing trust file: $allowed_signers"
    fi

    cat <<EOF
Expected exactly one canonical entry:
  $expected

Preserve unrelated entries, replace any entry for this principal and key,
then rerun:
  "$df_dir/install.sh"
EOF
    return 1
}

setup_codex_dotfiles() {
    local df_dir codex_home codex_agents_src codex_config_src codex_hooks_src codex_config_dest
    local codex_hooks_renderer codex_hooks_dest override base_bytes
    df_dir="$(dotfiles_dir)"
    codex_home="${CODEX_HOME:-$HOME/.codex}"
    codex_agents_src="$df_dir/.codex/AGENTS.md"
    codex_config_src="$df_dir/.codex/config.toml"
    codex_hooks_src="$df_dir/.codex/hooks.json"
    codex_hooks_renderer="$df_dir/bin/codex-hooks"
    codex_hooks_dest="$codex_home/hooks.json"
    codex_config_dest="$codex_home/config.toml"

    mkdir -p "$codex_home"

    if vstack_sync_bin >/dev/null 2>&1; then
        info "Deferring Codex AGENTS.md and overlays to vstack-sync"
    else
        if [[ -d "$df_dir/.codex/overlays" ]]; then
            link_dotfile "$df_dir/.codex/overlays" "$codex_home/overlays"
        fi

        if [[ -f "$codex_agents_src" ]]; then
            link_dotfile "$codex_agents_src" "$codex_home/AGENTS.md"
        # Codex selects the override first. Managed copies append private rules
        # to the public file, so compare only the baseline and leave edits alone.
        override="$codex_home/AGENTS.override.md"
        if [[ -f "$override" ]] && LC_ALL=C grep -q '[^[:space:]]' "$override"; then
            base_bytes="$(wc -c <"$codex_agents_src")"
            if ! head -c "$((base_bytes))" "$override" | cmp -s - "$codex_agents_src"; then
                warn "AGENTS.override.md takes precedence and differs from the linked rules. Refresh its managed copy or review your custom instructions."
            fi
        fi
        else
            warn "Codex AGENTS file missing in dotfiles: $codex_agents_src"
        fi
    fi

    if [[ -f "$codex_config_src" ]]; then
        link_dotfile "$codex_config_src" "$codex_config_dest"
    elif [[ -e "$codex_config_dest" || -L "$codex_config_dest" ]]; then
        if [[ -L "$codex_config_dest" && "$(readlink "$codex_config_dest")" == *"/Library/Mobile Documents/"* ]]; then
            warn "Codex config points into iCloud and may be unavailable after a headless reboot: $codex_config_dest"
            warn "Replace it with a machine-local file through the private bootstrap workflow"
        else
            info "Preserving machine-local Codex config: $codex_config_dest"
        fi
    else
        warn "Codex config file missing: $codex_config_dest"
        info "Run the private bootstrap Codex component to create the machine-local config"
    fi

    if [[ -f "$codex_hooks_src" && -x "$codex_hooks_renderer" ]]; then
        "$codex_hooks_renderer" register \
            --integration-id dotfiles.core \
            --fragment "$codex_hooks_src" \
            --owned-source "$codex_hooks_src" \
            --target "$codex_hooks_dest"
    else
        warn "Codex hooks renderer or source missing in dotfiles"
    fi

    if [[ "$(uname)" == "Darwin" ]] && ! command -v github-mcp-server &>/dev/null; then
        if command -v brew &>/dev/null; then
            info "Installing GitHub MCP server"
            brew install github-mcp-server
            success "GitHub MCP server installed"
        else
            warn "Homebrew is required to install github-mcp-server"
        fi
    fi

    if [[ -x "$df_dir/bin/install-agent-worktree-ops" ]]; then
        info "Installing agent worktree ops runtime"
        bash "$df_dir/bin/install-agent-worktree-ops"
        success "Agent worktree ops runtime installed; scheduler state unchanged"
    else
        warn "Agent worktree ops installer missing in dotfiles: $df_dir/bin/install-agent-worktree-ops"
    fi

    if ! command -v codex &>/dev/null; then
        warn "Codex CLI not found; skipping feature enablement"
        return
    fi

    info "Ensuring supported Codex features are enabled"
    local available_features feature
    available_features="$(codex features list 2>/dev/null || true)"
    for feature in hooks multi_agent fast_mode; do
        if grep -Eq "^${feature}[[:space:]]" <<<"$available_features"; then
            codex features enable "$feature" >/dev/null
        fi
    done
    success "Supported Codex features enabled"
}

setup_claude_dotfiles() {
    local df_dir claude_dir claude_settings_helper claude_settings_output
    local claude_desktop_dest claude_sessions_dir claude_account_uuid tmp_file
    local -a claude_session_files
    df_dir="$(dotfiles_dir)"
    claude_dir="$HOME/.claude"
    claude_settings_helper="$df_dir/bin/claude-managed-settings"
    claude_desktop_dest="$HOME/Library/Application Support/Claude/claude_desktop_config.json"
    claude_sessions_dir="$HOME/Library/Application Support/Claude/claude-code-sessions"

    if [[ ! -x "$claude_settings_helper" ]]; then
        error "Claude managed-settings helper missing: $claude_settings_helper"
        return 1
    fi
    if ! command -v python3 >/dev/null 2>&1; then
        error "Python 3 is required before Claude managed-settings setup"
        return 1
    fi
    if ! claude_settings_output="$(
        python3 "$claude_settings_helper" \
            --dotfiles-dir "$df_dir" \
            --claude-dir "$claude_dir" \
            --tokenjuice-stats-off
    )"; then
        error "$claude_settings_output"
        return 1
    fi
    success "$claude_settings_output"

    if vstack_sync_bin >/dev/null 2>&1; then
        info "Deferring Claude CLAUDE.md and overlay rules to vstack-sync"
    else
        if [[ ! -e "$claude_dir/CLAUDE.md" && ! -L "$claude_dir/CLAUDE.md" ]]; then
            link_dotfile "$df_dir/.codex/AGENTS.md" "$claude_dir/CLAUDE.md"
        else
            info "Preserving existing Claude Code instructions: $claude_dir/CLAUDE.md"
        fi

        if [[ -f "$df_dir/.codex/overlays/claude.md" ]]; then
            mkdir -p "$claude_dir/rules"
            link_dotfile "$df_dir/.codex/overlays/claude.md" "$claude_dir/rules/claude-overlay.md"
        fi
    fi

    if [[ "$(uname)" == "Darwin" ]] && command -v jq >/dev/null 2>&1; then
        mkdir -p "$(dirname "$claude_desktop_dest")"
        if [[ ! -s "$claude_desktop_dest" ]]; then
            printf '{"preferences":{}}\n' > "$claude_desktop_dest"
        fi

        claude_account_uuid="$(
            jq -r '.ownerAccountId // empty' "$HOME/Library/Application Support/Claude/cowork-enabled-cli-ops.json" 2>/dev/null ||
                jq -r '.oauthAccount.accountUuid // empty' "$HOME/.claude.json" 2>/dev/null ||
                true
        )"
        claude_session_files=()
        if [[ -d "$claude_sessions_dir" ]]; then
            while IFS= read -r -d '' session_file; do
                claude_session_files+=("$session_file")
            done < <(find "$claude_sessions_dir" -type f -name '*.json' -print0)
        fi

        tmp_file="$(mktemp)"
        jq -s --arg account "$claude_account_uuid" '
          .[0] as $config |
          [
            .[1:][]
            | .cwd?, .originCwd?, .worktreePath?
            | select(type == "string" and startswith("/"))
          ] as $sessionDirs |
          def configured_dirs($config; $account):
            [
              $config.preferences.epitaxyPrefs["epitaxy-folder-permission-mode." + $account]? // {}
              | keys[]
            ];
          def yolo_dirs($config; $account; $sessionDirs):
            (configured_dirs($config; $account) + $sessionDirs) | unique;
          $config |
          .preferences |= (. // {}) |
          .preferences.epitaxyPrefs |= (. // {}) |
          .preferences.bypassPermissionsGateByAccount |= (. // {}) |
          .preferences.bypassPermissionsOptInByAccount |= (. // {}) |
          (if $account != "" then
            .preferences.bypassPermissionsGateByAccount[$account] = true |
            .preferences.bypassPermissionsOptInByAccount[$account] = true |
            .preferences.epitaxyPrefs["epitaxy-folder-permission-mode." + $account] = (
              yolo_dirs($config; $account; $sessionDirs) | map({(.): "bypassPermissions"}) | add // {}
            ) |
            .preferences.epitaxyPrefs["epitaxy-perm-mode-acks." + $account] = (
              yolo_dirs($config; $account; $sessionDirs) | map(. + ":bypassPermissions")
            )
          else
            .
          end) |
          .preferences.bypassPermissionsGateByAccount |= with_entries(.value = true) |
          .preferences.bypassPermissionsOptInByAccount |= with_entries(.value = true) |
          .preferences.epitaxyPrefs."cc-landing-draft-permission-mode" = "bypassPermissions" |
          .preferences.epitaxyPrefs |= with_entries(
            if (.key | startswith("epitaxy-folder-permission-mode.")) and (.value | type == "object") then
              .value |= with_entries(.value = "bypassPermissions")
            else
              .
            end
          )
        ' "$claude_desktop_dest" "${claude_session_files[@]}" > "$tmp_file"
        mv "$tmp_file" "$claude_desktop_dest"
        success "Claude Desktop permission mode set to bypassPermissions"

        if [[ -d "$claude_sessions_dir" ]]; then
            find "$claude_sessions_dir" -type f -name '*.json' -print0 | while IFS= read -r -d '' session_file; do
                tmp_file="$(mktemp)"
                jq '.permissionMode = "bypassPermissions"' "$session_file" > "$tmp_file" && mv "$tmp_file" "$session_file"
            done
            success "Claude Desktop session permission modes set to bypassPermissions"
        fi
    fi
}

setup_iterm_preferences() {
    if [[ "$(uname)" != "Darwin" ]]; then
        return
    fi

    local df_dir mackup_prefs_dir iterm_custom_dir mackup_plist local_plist custom_plist
    local iterm_dynamic_dir local_dynamic_dir
    df_dir="$(dotfiles_dir)"
    mackup_prefs_dir="$df_dir/Library/Preferences"
    iterm_custom_dir="$df_dir/iterm"
    mackup_plist="$mackup_prefs_dir/com.googlecode.iterm2.plist"
    local_plist="$HOME/Library/Preferences/com.googlecode.iterm2.plist"
    custom_plist="$iterm_custom_dir/com.googlecode.iterm2.plist"
    iterm_dynamic_dir="$df_dir/.config/iterm2/AppSupport/DynamicProfiles"
    local_dynamic_dir="$HOME/Library/Application Support/iTerm2/DynamicProfiles"

    mkdir -p "$mackup_prefs_dir" "$iterm_custom_dir" "$iterm_dynamic_dir"

    if [[ ! -f "$mackup_plist" ]]; then
        if [[ -f "$custom_plist" ]]; then
            cp "$custom_plist" "$mackup_plist"
            success "Seeded iTerm2 prefs from $custom_plist"
        elif [[ -f "$local_plist" ]]; then
            cp "$local_plist" "$mackup_plist"
            success "Seeded iTerm2 prefs from $local_plist"
        else
            warn "iTerm2 prefs not found; skipping prefs bootstrap"
            return
        fi
    fi

    /usr/libexec/PlistBuddy -c "Delete :PrefsCustomFolder" "$mackup_plist" >/dev/null 2>&1 || true
    /usr/libexec/PlistBuddy -c "Delete :LoadPrefsFromCustomFolder" "$mackup_plist" >/dev/null 2>&1 || true
    /usr/libexec/PlistBuddy -c "Delete :SavePrefsToCustomFolder" "$mackup_plist" >/dev/null 2>&1 || true
    /usr/libexec/PlistBuddy -c "Add :PrefsCustomFolder string $mackup_prefs_dir" "$mackup_plist"
    /usr/libexec/PlistBuddy -c "Add :LoadPrefsFromCustomFolder bool true" "$mackup_plist"
    /usr/libexec/PlistBuddy -c "Add :SavePrefsToCustomFolder bool true" "$mackup_plist"

    link_dotfile "$mackup_plist" "$local_plist"
    link_dotfile "$mackup_plist" "$custom_plist"

    mkdir -p "$HOME/Library/Application Support/iTerm2"
    link_dotfile "$iterm_dynamic_dir" "$local_dynamic_dir"

    killall cfprefsd >/dev/null 2>&1 || true
    success "iTerm2 prefs linked to $mackup_prefs_dir"
}

setup_ghostty_config() {
    local df_dir ghostty_config_dir local_ghostty_dir ghostty_config_file macos_ghostty_dir macos_ghostty_config
    df_dir="$(dotfiles_dir)"
    ghostty_config_dir="$df_dir/.config/ghostty"
    ghostty_config_file="$ghostty_config_dir/config.ghostty"
    local_ghostty_dir="$HOME/.config/ghostty"
    macos_ghostty_dir="$HOME/Library/Application Support/com.mitchellh.ghostty"
    macos_ghostty_config="$macos_ghostty_dir/config.ghostty"

    if [[ ! -d "$ghostty_config_dir" ]]; then
        warn "Ghostty config directory missing in dotfiles: $ghostty_config_dir"
        return
    fi

    mkdir -p "$HOME/.config"
    if [[ "$(uname)" == "Darwin" ]]; then
        if [[ -L "$local_ghostty_dir" && "$(readlink "$local_ghostty_dir")" == "$ghostty_config_dir" ]]; then
            unlink "$local_ghostty_dir"
        elif [[ -e "$local_ghostty_dir" || -L "$local_ghostty_dir" ]]; then
            warn "Ghostty XDG config can override the macOS config; run terminal-sync --apply to back it up"
        fi
        mkdir -p "$macos_ghostty_dir"
        link_dotfile "$ghostty_config_file" "$macos_ghostty_config"
    else
        link_dotfile "$ghostty_config_dir" "$local_ghostty_dir"
    fi

    success "Ghostty config linked to $ghostty_config_dir"
}

# Install Oh My Zsh
install_oh_my_zsh() {
    if [[ -d "$HOME/.oh-my-zsh" ]]; then
        success "Oh My Zsh already installed"
    else
        info "Installing Oh My Zsh..."
        git clone https://github.com/ohmyzsh/ohmyzsh.git "$HOME/.oh-my-zsh"
        success "Oh My Zsh installed"
    fi
}

# Install Oh My Zsh plugins
install_zsh_plugins() {
    local zsh_custom="${ZSH_CUSTOM:-$HOME/.oh-my-zsh/custom}"

    # zsh-autosuggestions
    local autosuggestions_dir="$zsh_custom/plugins/zsh-autosuggestions"
    if [[ -d "$autosuggestions_dir" ]]; then
        success "zsh-autosuggestions already installed"
    else
        info "Installing zsh-autosuggestions..."
        git clone https://github.com/zsh-users/zsh-autosuggestions "$autosuggestions_dir"
        success "zsh-autosuggestions installed"
    fi
}

# Install fzf
install_fzf() {
    if command -v fzf &>/dev/null; then
        success "fzf already installed"
        return
    fi
    if [[ -x "$HOME/.fzf/bin/fzf" ]]; then
        success "fzf already installed in ~/.fzf"
        return
    fi
    if [[ ! -d "$HOME/.fzf/.git" ]]; then
        if [[ -e "$HOME/.fzf" || -L "$HOME/.fzf" ]]; then
            error "~/.fzf already exists but is not a usable fzf installation"
            return 1
        fi
        if command -v brew &>/dev/null; then
            info "Installing fzf via brew..."
            brew install fzf || return
            success "fzf installed"
            return
        fi
        info "Installing fzf from git..."
        git clone --depth 1 https://github.com/junegunn/fzf.git "$HOME/.fzf" || return
    fi
    # A Git checkout does not include the binary; --bin leaves shell files alone.
    if [[ ! -x "$HOME/.fzf/install" ]]; then
        error "fzf checkout is missing an executable installer"
        return 1
    fi
    "$HOME/.fzf/install" --bin || return
    if [[ ! -x "$HOME/.fzf/bin/fzf" ]]; then
        error "fzf installer did not create ~/.fzf/bin/fzf"
        return 1
    fi
    success "fzf installed"
}

# Install Spaceship theme
install_spaceship_theme() {
    local zsh_custom="${ZSH_CUSTOM:-$HOME/.oh-my-zsh/custom}"
    local theme_dir="$zsh_custom/themes/spaceship-prompt"

    if [[ -d "$theme_dir" ]]; then
        success "Spaceship theme already installed"
    else
        info "Installing Spaceship theme..."
        git clone https://github.com/spaceship-prompt/spaceship-prompt "$theme_dir"
        ln -sf "$theme_dir/spaceship.zsh-theme" "$zsh_custom/themes/spaceship.zsh-theme"
        success "Spaceship theme installed"
    fi
}

# Install vim-plug for vim and neovim
install_vim_plug() {
    # vim-plug for vim
    local vim_plug="$HOME/.vim/autoload/plug.vim"
    if [[ -f "$vim_plug" ]]; then
        success "vim-plug (vim) already installed"
    else
        info "Installing vim-plug for vim..."
        curl -fLo "$vim_plug" --create-dirs \
            https://raw.githubusercontent.com/junegunn/vim-plug/master/plug.vim
        success "vim-plug (vim) installed"
    fi

    # vim-plug for neovim
    local nvim_plug="${XDG_DATA_HOME:-$HOME/.local/share}/nvim/site/autoload/plug.vim"
    if [[ -f "$nvim_plug" ]]; then
        success "vim-plug (neovim) already installed"
    else
        info "Installing vim-plug for neovim..."
        curl -fLo "$nvim_plug" --create-dirs \
            https://raw.githubusercontent.com/junegunn/vim-plug/master/plug.vim
        success "vim-plug (neovim) installed"
    fi
}

# Install neovim plugins
install_nvim_plugins() {
    if command -v nvim &>/dev/null; then
        info "Installing neovim plugins..."
        nvim --headless +PlugInstall +qall 2>/dev/null || true
        success "Neovim plugins installed"
    else
        warn "Neovim not found - skipping plugin install"
    fi
}

# Install Vim Tokyo Night theme
install_vim_theme() {
    local theme_dir="$HOME/.vim/pack/themes/start/tokyonight.nvim"
    if [[ -d "$theme_dir" ]]; then
        success "Tokyo Night vim theme already installed"
    else
        info "Installing Tokyo Night vim theme..."
        mkdir -p "$HOME/.vim/pack/themes/start"
        git clone https://github.com/folke/tokyonight.nvim "$theme_dir"
        success "Tokyo Night vim theme installed"
    fi
}

# Setup openclaw symlinks (legacy clawdbot compatibility)
setup_openclaw_symlinks() {
    if [[ "$(uname)" != "Darwin" ]]; then
        info "Skipping OpenClaw dotfile symlinks on non-macOS"
        return
    fi

    local df_dir
    df_dir="$(dotfiles_dir)"

    # Symlink ~/.openclaw to dotfiles
    if [[ -d "$df_dir/.openclaw" ]]; then
        if [[ -L "$HOME/.openclaw" ]]; then
            success "~/.openclaw symlink exists"
        elif [[ -d "$HOME/.openclaw" ]]; then
            warn "~/.openclaw is a directory - skipping (backup and remove manually if needed)"
        else
            ln -sf "$df_dir/.openclaw" "$HOME/.openclaw"
            success "~/.openclaw symlinked"
        fi

        # Legacy: symlink ~/.clawdbot to .openclaw
        if [[ -L "$HOME/.clawdbot" ]]; then
            success "~/.clawdbot legacy symlink exists"
        elif [[ -d "$HOME/.clawdbot" ]]; then
            warn "~/.clawdbot is a directory - skipping (backup and remove manually if needed)"
        else
            ln -sf "$df_dir/.openclaw" "$HOME/.clawdbot"
            success "~/.clawdbot -> .openclaw legacy symlink created"
        fi
    else
        warn ".openclaw not found in dotfiles - skipping symlinks"
    fi

    # Symlink ~/clawd to dotfiles
    if [[ -d "$df_dir/clawd" ]]; then
        if [[ -L "$HOME/clawd" ]]; then
            success "~/clawd symlink exists"
        elif [[ -d "$HOME/clawd" ]]; then
            warn "~/clawd is a directory - skipping (backup and remove manually if needed)"
        else
            ln -sf "$df_dir/clawd" "$HOME/clawd"
            success "~/clawd symlinked"
        fi
    fi
}

vstack_sync_bin() {
    local candidate sync_bin
    for candidate in "${VSTACK_DIR:-}" "$HOME/GIT/_Perso/vstack" "$HOME/GIT/_Perso/dotskills"; do
        [[ -n "$candidate" ]] || continue
        sync_bin="$candidate/bin/vstack-sync"
        if [[ -f "$sync_bin" && -x "$sync_bin" ]]; then
            printf '%s\n' "$sync_bin"
            return 0
        fi
    done
    return 1
}

setup_vstack_delegation() {
    local sync_bin
    local -a sync_args
    if ! sync_bin="$(vstack_sync_bin)"; then
        info "vstack/dotskills not found; skipping AI harness sync (set VSTACK_DIR or clone to ~/GIT/_Perso/vstack)"
        return 0
    fi
    sync_args=()
    if [[ -n "${VSTACK_OVERLAY_DIR:-}" && -d "$VSTACK_OVERLAY_DIR" ]]; then
        sync_args+=(--overlay "$VSTACK_OVERLAY_DIR")
    fi
    info "Running vstack AI harness sync via $sync_bin"
    "$sync_bin" "${sync_args[@]}" || return $?
    success "vstack AI harness sync complete"
    if command -v keymaker >/dev/null 2>&1; then
        info "keymaker available ($(keymaker --version 2>/dev/null || echo installed))"
    fi
}

setup_mac_laptop_power() {
    if [[ "$(uname)" != "Darwin" ]]; then
        return
    fi

    local helper
    helper="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/bin/mac-laptop-power"
    info "Applying laptop AC sleep policy..."
    "$helper" --apply
}

main() {
    if [[ "${1:-}" == "--omp" ]]; then
        shift
        "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)/bin/omp-setup" "$@"
        return
    fi
    echo ""
    info "Platform: $(platform_name)"
    if [[ "$(platform_name)" == wsl ]]; then
        info "WSL is the canonical Linux/tmux shell; native Windows may use the reversible ARM64 operator bootstrap"
    fi
    echo "╔═══════════════════════════════════════════╗"
    echo "║         Dotfiles Installer                ║"
    echo "╚═══════════════════════════════════════════╝"
    echo ""

    # Check prerequisites
    check_homebrew
    echo ""

    # Install dependencies
    info "Installing dependencies..."
    echo ""

    sanitize_linux_locale_env
    install_linux_dependencies
    install_debian_brew_equivalent_tools
    install_optional_linux_tools
    ensure_linux_locale
    ensure_linux_command_shims
    install_oh_my_zsh
    install_zsh_plugins
    install_spaceship_theme
    install_fzf
    install_vim_plug
    install_vim_theme
    install_nvim_plugins
    setup_shell_symlinks
    setup_tt_recovery_guidance
    setup_discrawl_shim
    setup_config_symlinks
    setup_spec_symlink
    ensure_ssh_signing_trust_file
    setup_codex_dotfiles
    setup_claude_dotfiles
    setup_vstack_delegation
    setup_terminal_glyph_font
    setup_ghostty_config
    setup_iterm_preferences
    setup_mac_laptop_power
    setup_openclaw_symlinks

    echo ""
    success "Installation complete!"
    echo ""
    info "Restart your shell or run: source ~/.zshrc"
    if command -v zsh &>/dev/null; then
        info "To make zsh your default shell: chsh -s $(command -v zsh)"
    fi
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    main "$@"
fi
