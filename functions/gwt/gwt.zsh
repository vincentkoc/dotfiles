[[ -n "${DOTFILES_GWT_LOADED:-}" ]] && return 0
typeset -g DOTFILES_GWT_LOADED=1

# Resolve literal paths without consulting CDPATH or running interactive zsh chpwd hooks.
_gwt_path_cd() {
    CDPATH= builtin cd ${ZSH_VERSION:+-q} "$@" >/dev/null
}

_gwt_physical_source_path() {
    local source_path="$1"
    local source_target=""
    local source_dir=""

    if [[ "$source_path" != /* ]]; then
        source_path="$PWD/$source_path"
    fi

    while [[ -L "$source_path" ]]; do
        source_target=$(readlink "$source_path") || return 1
        if [[ "$source_target" == /* ]]; then
            source_path="$source_target"
        else
            source_path="$(dirname "$source_path")/$source_target"
        fi
    done

    source_dir=$(_gwt_path_cd -P -- "$(dirname "$source_path")" 2>/dev/null && builtin pwd -P) || return 1
    printf '%s/%s\n' "$source_dir" "$(basename "$source_path")"
}

if [[ -n "${ZSH_VERSION:-}" ]]; then
    _gwt_loaded_source="${(%):-%x}"
else
    _gwt_loaded_source="${BASH_SOURCE[0]:-$0}"
fi
DOTFILES_GWT_SOURCE_PATH=$(_gwt_physical_source_path "$_gwt_loaded_source") || return 1
DOTFILES_GWT_CHECKOUT_ROOT=$(
    _gwt_path_cd -P -- "$(dirname "$DOTFILES_GWT_SOURCE_PATH")/../.." 2>/dev/null && builtin pwd -P
) || return 1
unset _gwt_loaded_source
unset -f _gwt_physical_source_path 2>/dev/null || true

_gwt_git_probe() {
    GIT_OPTIONAL_LOCKS=0 GIT_NO_LAZY_FETCH=1 command git "$@"
}

_gwt_main_worktree_path() {
    # Let Git write the full list so a large registry works under pipefail.
    _gwt_git_probe "$@" worktree list --porcelain |
        awk '/^worktree / && !found {print substr($0, 10); found = 1}'
}

_gwt_storage() {
    python3 "$DOTFILES_GWT_CHECKOUT_ROOT/bin/gwt-storage" "$@"
}

_gwt_routed_new() {
    [[ $# -ge 3 && -n "$1" ]] || { echo "gwt: missing routed creation record" >&2; return 1; }
    local _gwt_route_record="$1"
    shift
    gwt "$@"
}

_gwt_verify_routed_worktree() {
    local record="$1" owner="$2" branch="$3" target="$4" head="$5" registered
    local actual_common owner_common actual_branch actual_head
    _gwt_storage check-route --record "$record" --repo "$owner" --branch "$branch" --created-head "$head" >/dev/null || return
    registered=$(_gwt_registered_worktree_path "$owner" "$target") || return
    actual_common=$(_gwt_common_dir "$registered") || return
    owner_common=$(_gwt_common_dir "$owner") || return
    actual_branch=$(_gwt_git_probe -C "$registered" symbolic-ref --quiet HEAD) || return
    actual_head=$(_gwt_git_probe -C "$registered" rev-parse --verify HEAD) || return
    if [[ "$registered" != "${target:A}" || "$actual_common" != "$owner_common" ||
          "$actual_branch" != "refs/heads/$branch" || "$actual_head" != "$head" ]]; then
        echo "gwt: routed worktree registration, branch or HEAD changed" >&2
        return 1
    fi
}

_gwt_path_is_clouddocs() {
    case "$1" in
        *"/Library/Mobile Documents/com~apple~CloudDocs"|*"/Library/Mobile Documents/com~apple~CloudDocs/"*)
            return 0
            ;;
    esac
    return 1
}

_gwt_slug_from_origin() {
    local origin="$1"
    local cleaned slug

    [[ -n "$origin" ]] || return 1

    cleaned=${origin%.git}
    cleaned=${cleaned#ssh://}
    cleaned=${cleaned#https://}
    cleaned=${cleaned#http://}
    cleaned=${cleaned#*:*@}
    cleaned=${cleaned#git@}
    if [[ "${cleaned%%/*}" == *:* ]]; then
        cleaned="${cleaned/:/\/}"
    fi
    cleaned=${cleaned#*/}
    slug=$(printf '%s' "$cleaned" | tr -s '/' '-' | tr -cd '[:alnum:]._-')
    [[ -n "$slug" ]] || return 1
    printf '%s\n' "$slug"
}

_gwt_clone_dest_name() {
    local origin="$1"
    local trimmed="${origin%/}"
    trimmed=${trimmed##*:}
    trimmed=${trimmed##*/}
    trimmed=${trimmed%.git}
    printf '%s\n' "$trimmed"
}

_gwt_repo_slug() {
    local repo_root="${1:-}"
    local top origin slug

    if [[ -n "$repo_root" ]]; then
        top=$(_gwt_git_probe -C "$repo_root" rev-parse --show-toplevel 2>/dev/null) || return 1
        origin=$(_gwt_git_probe -C "$repo_root" config --get remote.origin.url 2>/dev/null || true)
    else
        top=$(_gwt_git_probe rev-parse --show-toplevel 2>/dev/null) || return 1
        origin=$(_gwt_git_probe config --get remote.origin.url 2>/dev/null || true)
    fi

    if [[ -n "$origin" ]]; then
        slug=$(_gwt_slug_from_origin "$origin" 2>/dev/null || true)
    fi

    if [[ -z "$slug" ]]; then
        slug=$(basename "$top")
    fi

    printf '%s\n' "$slug"
}

_gwt_sparse_root() {
    printf '%s\n' "${DOTFILES_GIT_SPARSE_ROOT:-$DOTFILES_GWT_CHECKOUT_ROOT/git-sparse}"
}

_gwt_sparse_repo_dir() {
    local repo_root="${1:-}"
    local repo_slug
    repo_slug=$(_gwt_repo_slug "$repo_root") || return 1
    printf '%s/%s\n' "$(_gwt_sparse_root)" "$repo_slug"
}

_gwt_sparse_repo_dir_from_slug() {
    local repo_slug="$1"
    printf '%s/%s\n' "$(_gwt_sparse_root)" "$repo_slug"
}

_gwt_sparse_default_profile() {
    local repo_root="$1"
    local repo_dir default_file
    repo_dir=$(_gwt_sparse_repo_dir "$repo_root") || return 1
    default_file="$repo_dir/default.profile"
    [[ -f "$default_file" ]] || return 1
    awk 'NF {print; exit}' "$default_file"
}

_gwt_sparse_clone_filter() {
    local repo_slug="$1"
    local filter_file repo_dir
    repo_dir=$(_gwt_sparse_repo_dir_from_slug "$repo_slug")
    filter_file="$repo_dir/clone.filter"
    [[ -f "$filter_file" ]] || return 1
    awk 'NF {print; exit}' "$filter_file"
}

_gwt_worktree_source_checkout_risk() {
    local repo_root="$1"
    local shallow="false"
    local promisor="false"
    local promisor_filter=""
    local -a reasons

    repo_root=$(_gwt_git_probe -C "$repo_root" rev-parse --show-toplevel 2>/dev/null) || return 1
    shallow=$(_gwt_git_probe -C "$repo_root" rev-parse --is-shallow-repository 2>/dev/null || echo false)
    promisor=$(_gwt_git_probe -C "$repo_root" config --bool remote.origin.promisor 2>/dev/null || echo false)
    promisor_filter=$(_gwt_git_probe -C "$repo_root" config --get remote.origin.partialclonefilter 2>/dev/null || true)

    [[ "$shallow" == "true" ]] && reasons+=("shallow=true")
    [[ "$promisor" == "true" ]] && reasons+=("promisor=true")
    [[ -n "$promisor_filter" ]] && reasons+=("filter=$promisor_filter")

    (( ${#reasons[@]} > 0 )) || return 1
    printf '%s\n' "${(j: :)reasons}"
}

_gwt_creation_recovery() {
    # Setup can fail after Git locks the checkout but before there is a ledger row.
    # Recovery must verify both. A busy or unavailable ledger proves neither.
    printf 'gwt: inspect the registration and run gwt finish-status --worktree %q --read-only\n' "$1" >&2
    printf 'gwt: only for this failed creation with a matching lock and not-enrolled status, run gwt finish-abandon-creation --worktree %q --creation-token %q\n' "$1" "$2" >&2
}

_gwt_preserve_failed_worktree() {
    local worktree_path="$1"
    printf 'gwt: setup failed; preserved worktree and registration at %s\n' "$worktree_path" >&2
    if [[ -n "${2:-}" ]]; then
        _gwt_creation_recovery "$worktree_path" "$2"
    else
        echo "gwt: inspect the path before retrying setup or explicitly removing it" >&2
    fi
}

_gwt_sparse_profile_file() {
    local repo_root="$1"
    local profile="$2"
    local repo_dir
    repo_dir=$(_gwt_sparse_repo_dir "$repo_root") || return 1

    if [[ -f "$repo_dir/$profile.paths" ]]; then
        printf '%s\n' "$repo_dir/$profile.paths"
        return 0
    fi

    if [[ -f "$repo_dir/$profile.patterns" ]]; then
        printf '%s\n' "$repo_dir/$profile.patterns"
        return 0
    fi

    return 1
}

_gwt_sparse_profile_mode() {
    local profile_file="$1"
    case "$profile_file" in
        *.paths) printf '%s\n' "cone" ;;
        *.patterns) printf '%s\n' "no-cone" ;;
        *) return 1 ;;
    esac
}

_gwt_sparse_list_profiles() {
    local repo_root="$1"
    local repo_dir
    repo_dir=$(_gwt_sparse_repo_dir "$repo_root") || return 1
    [[ -d "$repo_dir" ]] || return 0

    find "$repo_dir" -maxdepth 1 -type f \( -name '*.paths' -o -name '*.patterns' \) -print \
        | while IFS= read -r file; do
            basename "$file" | sed -E 's/\.(paths|patterns)$//'
        done | sort -u
}

_gwt_sparse_record_profile() {
    local worktree_path="$1"
    local profile="$2"
    local profile_file="${3:-}"
    local config_status=0

    # Native Git has already changed the checkout. A metadata failure is not a rollback.
    git -C "$worktree_path" config --worktree dotfiles.sparseProfile "$profile" || config_status=$?
    if (( config_status == 0 )); then
        if [[ -n "$profile_file" ]]; then
            git -C "$worktree_path" config --worktree dotfiles.sparseProfileFile "$profile_file" || config_status=$?
        else
            git -C "$worktree_path" config --worktree --unset-all dotfiles.sparseProfileFile || config_status=$?
            # --unset-all returns 5 when the key is already absent.
            (( config_status == 5 )) && config_status=0
        fi
    fi
    if (( config_status != 0 )); then
        echo "gwt: Git sparse-checkout succeeded, but profile metadata update failed; inspect 'gwt sparse status' before retrying" >&2
        return "$config_status"
    fi
}

_gwt_sparse_apply_profile() {
    local worktree_path="$1"
    local profile="$2"
    local repo_root repo_dir profile_file mode

    repo_root=$(_gwt_git_probe -C "$worktree_path" rev-parse --show-toplevel 2>/dev/null) || return 1
    repo_dir=$(_gwt_sparse_repo_dir "$repo_root") || return 1
    if [[ "$profile" == "full" ]]; then
        git -C "$worktree_path" sparse-checkout disable || return $?
        _gwt_sparse_record_profile "$worktree_path" full || return $?
        echo "gwt: sparse profile full (disabled) for $worktree_path"
        return 0
    fi

    if ! profile_file=$(_gwt_sparse_profile_file "$repo_root" "$profile"); then
        echo "gwt: sparse profile '$profile' not found for repo config $repo_dir" >&2
        return 1
    fi

    mode=$(_gwt_sparse_profile_mode "$profile_file") || return 1
    if [[ "$mode" == "cone" ]]; then
        git -C "$worktree_path" sparse-checkout set --cone --sparse-index --stdin < "$profile_file" || return $?
    else
        git -C "$worktree_path" sparse-checkout set --no-cone --no-sparse-index --stdin < "$profile_file" || return $?
    fi

    _gwt_sparse_record_profile "$worktree_path" "$profile" "$profile_file" || return $?
    echo "gwt: sparse profile $profile ($mode) from $profile_file"
}

_gwt_sparse_apply_default_profile() {
    local worktree_path="$1"
    local explicit_profile="${2:-}"
    local repo_root default_profile

    repo_root=$(_gwt_git_probe -C "$worktree_path" rev-parse --show-toplevel 2>/dev/null) || return 1

    if [[ -n "$explicit_profile" ]]; then
        _gwt_sparse_apply_profile "$worktree_path" "$explicit_profile" || return 1
        return 0
    fi

    default_profile=$(_gwt_sparse_default_profile "$repo_root" 2>/dev/null || true)
    [[ -n "$default_profile" ]] || return 0
    _gwt_sparse_apply_profile "$worktree_path" "$default_profile" || return 1
}

_gwt_sparse_status() {
    local worktree_path="${1:-}"
    local repo_root repo_dir repo_slug sparse_enabled current_profile profile_file

    if [[ -z "$worktree_path" ]]; then
        worktree_path=$(_gwt_git_probe rev-parse --show-toplevel 2>/dev/null) || return 1
    fi

    repo_root=$(_gwt_git_probe -C "$worktree_path" rev-parse --show-toplevel 2>/dev/null) || return 1
    repo_slug=$(_gwt_repo_slug "$repo_root") || return 1
    repo_dir=$(_gwt_sparse_repo_dir "$repo_root") || return 1
    sparse_enabled=$(_gwt_git_probe -C "$worktree_path" config --bool core.sparseCheckout 2>/dev/null || echo false)
    current_profile=$(_gwt_git_probe -C "$worktree_path" config --worktree --get dotfiles.sparseProfile 2>/dev/null || true)
    profile_file=$(_gwt_git_probe -C "$worktree_path" config --worktree --get dotfiles.sparseProfileFile 2>/dev/null || true)

    if [[ -z "$current_profile" ]]; then
        if [[ "$sparse_enabled" == "true" ]]; then
            current_profile="custom"
        else
            current_profile="full"
        fi
    fi

    printf 'repo_slug=%s\n' "$repo_slug"
    printf 'worktree=%s\n' "$worktree_path"
    printf 'sparse_enabled=%s\n' "$sparse_enabled"
    printf 'profile=%s\n' "$current_profile"
    printf 'profile_file=%s\n' "${profile_file:-"(generated)"}"
    printf 'profile_dir=%s\n' "$repo_dir"
    printf 'available_profiles=%s\n' "$(_gwt_sparse_list_profiles "$repo_root" | tr '\n' ' ' | sed 's/ $//')"
}

_gwt_sparse_add_paths() {
    local worktree_path="$1"
    shift
    local sparse_enabled config_status=0

    [[ $# -gt 0 ]] || {
        echo "Usage: gwt sparse add <path...>" >&2
        return 1
    }

    sparse_enabled=$(_gwt_git_probe -C "$worktree_path" config --bool core.sparseCheckout) || config_status=$?
    if (( config_status != 0 && config_status != 1 )); then
        echo "gwt: cannot read sparse-checkout state; no paths added" >&2
        return "$config_status"
    fi
    if [[ "$sparse_enabled" == "true" ]]; then
        git -C "$worktree_path" sparse-checkout add -- "$@" || return $?
    else
        git -C "$worktree_path" sparse-checkout set --cone --sparse-index -- "$@" || return $?
    fi
    _gwt_sparse_record_profile "$worktree_path" custom || return $?
}

_gwt_sparse_clear_shell_env() {
    unset GWT_SPARSE_PROFILE
    unset GWT_SPARSE_PROFILE_FILE
    unset GWT_SPARSE_REPO_SLUG
    unset OPENCLAW_SPARSE_PROFILE
}

_gwt_current_repo_root_fast() {
    local dir="${PWD:A}"

    while [[ "$dir" != "/" && -n "$dir" ]]; do
        if [[ -d "$dir/.git" || -f "$dir/.git" ]]; then
            printf '%s\n' "$dir"
            return 0
        fi
        dir="${dir:h}"
    done

    return 1
}

_gwt_git_dir_fast() {
    local repo_root="$1"
    local git_file git_dir

    if [[ -d "$repo_root/.git" ]]; then
        printf '%s\n' "$repo_root/.git"
        return 0
    fi

    [[ -f "$repo_root/.git" ]] || return 1
    IFS= read -r git_file < "$repo_root/.git" || return 1
    git_dir="${git_file#gitdir: }"
    [[ "$git_dir" != "$git_file" && -n "$git_dir" ]] || return 1
    [[ "$git_dir" = /* ]] || git_dir="$repo_root/$git_dir"
    printf '%s\n' "${git_dir:A}"
}

_gwt_config_value_from_file() {
    local config_file="$1"
    local wanted_section="$2"
    local wanted_key="$3"
    local section="" line key value

    [[ -r "$config_file" ]] || return 1

    while IFS= read -r line; do
        line="${line#"${line%%[![:space:]]*}"}"
        line="${line%"${line##*[![:space:]]}"}"
        [[ -n "$line" && "$line" != \#* && "$line" != \;* ]] || continue

        if [[ "$line" == \[*\] ]]; then
            section="${line#\[}"
            section="${section%%\]*}"
            continue
        fi

        [[ "$section" == "$wanted_section" && "$line" == *=* ]] || continue
        key="${line%%=*}"
        key="${key%"${key##*[![:space:]]}"}"
        [[ "$key" == "$wanted_key" ]] || continue
        value="${line#*=}"
        value="${value#"${value%%[![:space:]]*}"}"
        value="${value%"${value##*[![:space:]]}"}"
        printf '%s\n' "$value"
        return 0
    done < "$config_file"

    return 1
}

_gwt_sparse_sync_shell_env() {
    local repo_root repo_slug git_dir config_file sparse_enabled current_profile profile_file

    if ! repo_root=$(_gwt_current_repo_root_fast); then
        _gwt_sparse_clear_shell_env
        return 0
    fi

    git_dir=$(_gwt_git_dir_fast "$repo_root") || {
        _gwt_sparse_clear_shell_env
        return 0
    }
    config_file="$git_dir/config.worktree"

    sparse_enabled=$(_gwt_config_value_from_file "$config_file" core sparseCheckout 2>/dev/null || echo false)
    if [[ "$sparse_enabled" != "true" ]]; then
        _gwt_sparse_clear_shell_env
        return 0
    fi

    current_profile=$(_gwt_config_value_from_file "$config_file" dotfiles sparseProfile 2>/dev/null || true)
    profile_file=$(_gwt_config_value_from_file "$config_file" dotfiles sparseProfileFile 2>/dev/null || true)
    [[ -n "$current_profile" ]] || current_profile="custom"

    if [[ -n "$profile_file" ]]; then
        repo_slug="${profile_file:h:t}"
    else
        repo_slug="${repo_root:t}"
    fi

    export GWT_SPARSE_PROFILE="$current_profile"
    export GWT_SPARSE_REPO_SLUG="$repo_slug"
    if [[ -n "$profile_file" ]]; then
        export GWT_SPARSE_PROFILE_FILE="$profile_file"
    else
        unset GWT_SPARSE_PROFILE_FILE
    fi

    case "$repo_slug" in
        *openclaw*) export OPENCLAW_SPARSE_PROFILE="$current_profile" ;;
        *) unset OPENCLAW_SPARSE_PROFILE ;;
    esac
}

_gwt_sparse_register_shell_hook() {
    [[ -o interactive ]] || return 0
    autoload -Uz add-zsh-hook 2>/dev/null || true
    if typeset -f add-zsh-hook >/dev/null 2>&1; then
        add-zsh-hook chpwd _gwt_sparse_sync_shell_env 2>/dev/null || true
    fi
    _gwt_sparse_sync_shell_env
}

_gwt_worktrees_root() {
    local configured_root selected_root selected_by
    if (( $# > 1 )) || { (( $# == 1 )) && [[ "$1" != --explain ]]; }; then
        echo "Usage: gwt root [--explain]" >&2
        return 1
    fi
    configured_root=$(_gwt_require_worktree_storage --print-worktree-root) || return
    # Older login shells exported the internal default as though it were an override.
    if [[ -n "${DOTFILES_WORKTREES_ROOT:-}" && "$DOTFILES_WORKTREES_ROOT" != "$HOME/.codex/worktrees" ]]; then
        selected_root="$DOTFILES_WORKTREES_ROOT"
        selected_by=DOTFILES_WORKTREES_ROOT
    elif [[ -n "$configured_root" ]]; then
        selected_root="$configured_root"
        selected_by="storage guard"
    else
        selected_root="$HOME/.codex/worktrees"
        selected_by="built-in default"
    fi

    if (( $# == 0 )); then
        printf '%s\n' "$selected_root"
        return
    fi
    printf 'New shell GWT worktrees  %s\nSelected by  %s\n' "$selected_root" "$selected_by"
    if [[ -n "$configured_root" && "$selected_root" != "$configured_root" ]]; then
        printf 'Overridden storage root  %s\n' "$configured_root"
    fi
    printf '%s\n' \
        'Existing checkouts stay in place. Repository-native PR worktrees, dependency caches and tool scratch have separate placement.' \
        'Finish enrollment and cleanup consumer not checked.' \
        'For inventory, pass this path explicitly to agentrinse worktrees --root <path>.'
}

_gwt_codex_repo_worktree_root() {
    local repo_root="$1"
    local repo_slug root
    repo_slug=$(_gwt_repo_slug "$repo_root") || return 1
    root=$(_gwt_worktrees_root) || return
    printf '%s/%s\n' "$root" "$repo_slug"
}

_gwt_discover_worktree_paths() {
    local repo_root="${1:-}"
    local registry record worktree_path main_worktree=""

    if [[ -z "$repo_root" ]]; then
        repo_root=$(_gwt_git_probe rev-parse --show-toplevel 2>/dev/null) || return 1
    else
        repo_root=$(_gwt_git_probe -C "$repo_root" rev-parse --show-toplevel 2>/dev/null) || return 1
    fi

    # A failed registry read can emit partial rows. Check its exit before
    # presenting any paths, using the first record of the same read as main.
    registry=$(_gwt_git_probe -C "$repo_root" worktree list --porcelain) || return
    while IFS= read -r record; do
        [[ "$record" == "worktree "* ]] || continue
        worktree_path="${record#worktree }"
        if [[ -z "$main_worktree" ]]; then
            main_worktree="$worktree_path"
            continue
        fi
        [[ -n "$worktree_path" && -d "$worktree_path" ]] || continue
        [[ "$worktree_path" == "$main_worktree" ]] && continue
        printf '%s\n' "$worktree_path"
    done <<< "$registry"
    [[ -n "$main_worktree" ]] || {
        echo "gwt: Git returned no main worktree" >&2
        return 1
    }
}

_gwt_common_dir() {
    local repo_path="$1"
    local common_dir

    common_dir=$(_gwt_git_probe -C "$repo_path" rev-parse --path-format=absolute --git-common-dir 2>/dev/null) || return 1
    [[ -n "$common_dir" ]] || return 1
    (_gwt_path_cd -- "$common_dir" 2>/dev/null && builtin pwd -P)
}

_gwt_registered_worktree_path() {
    local repo_root="$1"
    local target_path="$2"
    local repo_common target_common registered_path

    target_path=$(_gwt_path_cd -- "$target_path" 2>/dev/null && builtin pwd -P) || return 1
    repo_common=$(_gwt_common_dir "$repo_root") || return 1
    target_common=$(_gwt_common_dir "$target_path") || return 1
    [[ "$repo_common" == "$target_common" ]] || return 1

    while IFS= read -r registered_path; do
        [[ -d "$registered_path" ]] || continue
        registered_path=$(_gwt_path_cd -- "$registered_path" 2>/dev/null && builtin pwd -P) || continue
        if [[ "$registered_path" == "$target_path" ]]; then
            printf '%s\n' "$target_path"
            return 0
        fi
    done < <(_gwt_git_probe -C "$repo_root" worktree list --porcelain 2>/dev/null | awk '/^worktree / {print substr($0, 10)}')

    return 1
}

_gwt_gitdir_for_path() {
    local worktree_path="$1"
    local gitfile gitdir_line gitdir

    if [[ -d "$worktree_path/.git" ]]; then
        printf '%s\n' "$worktree_path/.git"
        return 0
    fi

    gitfile="$worktree_path/.git"
    [[ -f "$gitfile" ]] || return 1

    IFS= read -r gitdir_line < "$gitfile" || return 1
    gitdir="${gitdir_line#gitdir: }"
    [[ -n "$gitdir" ]] || return 1

    if [[ "$gitdir" != /* ]]; then
        gitdir="$(_gwt_path_cd -- "$(dirname "$gitfile")" && _gwt_path_cd -- "$gitdir" && builtin pwd)"
    fi

    printf '%s\n' "$gitdir"
}

_gwt_worktree_branch_label() {
    local worktree_path="$1"
    local gitdir head_line branch

    gitdir=$(_gwt_gitdir_for_path "$worktree_path" 2>/dev/null || true)
    if [[ -n "$gitdir" && -f "$gitdir/HEAD" ]]; then
        IFS= read -r head_line < "$gitdir/HEAD" || head_line=""
        if [[ "$head_line" == ref:\ refs/heads/* ]]; then
            branch="${head_line#ref: refs/heads/}"
            printf '%s\n' "$branch"
            return 0
        fi
        printf '%s\n' "detached"
        return 0
    fi

    printf '%s\n' "unmanaged"
}

_gwt_tool_path() {
    local tool_name="$1"
    local candidate

    candidate="$DOTFILES_GWT_CHECKOUT_ROOT/bin/agent-worktree-ops/$tool_name"
    if ! _gwt_path_is_clouddocs "$DOTFILES_GWT_CHECKOUT_ROOT" && [[ -x "$candidate" ]]; then
        printf '%s\n' "$candidate"
        return 0
    fi

    candidate="$HOME/Library/Application Support/agent-worktree-ops/$tool_name"
    if [[ -x "$candidate" ]]; then
        printf '%s\n' "$candidate"
        return 0
    fi

    return 1
}

_gwt_require_worktree_storage() {
    local guard_path

    guard_path=$(_gwt_tool_path worktree-storage-guard) || {
        echo "gwt: worktree-storage-guard not found" >&2
        return 127
    }
    "$guard_path" "$@"
}

_gwt_finish_tool() {
    local finish_tool
    finish_tool=$(_gwt_tool_path agent-worktree-finish) || {
        echo "gwt: agent-worktree-finish not found" >&2
        return 127
    }
    "$finish_tool" "$@"
}

_gwt_claim_if_enrolled() {
    # Resume before entering so prior completion cannot survive gwt cd/new.
    local state="${DOTFILES_GWT_FINISH_STATE:-$HOME/.local/state/gwt-finish}"
    [[ -e "$state" || -L "$state" ]] || return 0
    _gwt_finish_tool resume --if-enrolled --worktree "$1"
}

_gwt_validate_cleanup_args() {
    local command_name="$1"
    shift
    local arg machine_mode=false

    for arg in "$@"; do
        case "$arg" in
            --repo|--repo=*|--codex-home|--codex-home=*)
                echo "gwt: $command_name controls repository scope; '$arg' is not allowed" >&2
                return 1
                ;;
            --apply|--apply=*|-a)
                if [[ "$command_name" == "audit" ]]; then
                    echo "gwt: audit is immutable; use 'gwt clean' for apply mode" >&2
                    return 1
                fi
                ;;
            --machine)
                machine_mode=true
                ;;
        esac
    done

    if [[ "$command_name" == "clean" && "$machine_mode" == true ]]; then
        echo "gwt: clean does not support audit-only --machine output" >&2
        return 1
    fi
}

_gwt_should_use_color() {
    local mode="${1:-auto}"

    case "$mode" in
        always) return 0 ;;
        never) return 1 ;;
    esac

    [[ -n "${NO_COLOR:-}" ]] && return 1
    [[ "${CLICOLOR_FORCE:-0}" == "1" ]] && return 0
    [[ -t 1 && "${CLICOLOR:-1}" != "0" ]]
}

_gwt_display_path() {
    local repo_root="$1"
    local worktree_path="$2"
    local display_path="$worktree_path"

    if [[ "$display_path" == "$repo_root" ]]; then
        display_path="."
    elif [[ "$display_path" == "$HOME/"* ]]; then
        display_path="~${display_path#$HOME}"
    fi

    printf '%s\n' "$display_path"
}

_gwt_truncate_cell() {
    local value="$1"
    local max_width="$2"

    if (( ${#value} <= max_width )); then
        printf '%s\n' "$value"
        return 0
    fi

    if (( max_width <= 3 )); then
        printf '%s\n' "${value:0:max_width}"
        return 0
    fi

    printf '%s\n' "...${value: -$((max_width - 3))}"
}

_gwt_render_ls() {
    local repo_root="$1"
    local table="$2"
    local color_mode="${3:-auto}"
    local path_width=72
    local mod_width=16
    local branch_width=36
    local reset="" bold="" dim="" cyan="" green="" magenta="" blue="" yellow="" red=""
    local epoch worktree_path human branch source display_path
    local path_color source_color
    local display_path_padded human_padded branch_padded source_padded

    if _gwt_should_use_color "$color_mode"; then
        reset=$'\033[0m'
        bold=$'\033[1m'
        dim=$'\033[2m'
        cyan=$'\033[36m'
        green=$'\033[32m'
        magenta=$'\033[35m'
        blue=$'\033[34m'
        yellow=$'\033[33m'
        red=$'\033[31m'
    fi

    printf '%b%-*s%b  %b%-*s%b  %b%-*s%b  %b%s%b\n' \
        "$bold" "$path_width" "PATH" "$reset" \
        "$bold" "$mod_width" "LAST MOD" "$reset" \
        "$bold" "$branch_width" "BRANCH" "$reset" \
        "$bold" "SOURCE" "$reset"

    while IFS=$'\t' read -r epoch worktree_path human branch source; do
        [[ -n "$worktree_path" ]] || continue
        display_path=$(_gwt_display_path "$repo_root" "$worktree_path")
        display_path=$(_gwt_truncate_cell "$display_path" "$path_width")
        branch=$(_gwt_truncate_cell "$branch" "$branch_width")

        display_path_padded=$(printf "%-${path_width}s" "$display_path")
        human_padded=$(printf "%-${mod_width}s" "$human")
        branch_padded=$(printf "%-${branch_width}s" "$branch")
        source_padded=$(printf "%s" "$source")

        case "$source" in
            main)
                path_color="$green"
                source_color="$green"
                ;;
            codex)
                path_color="$magenta"
                source_color="$magenta"
                ;;
            claude)
                path_color="$blue"
                source_color="$blue"
                ;;
            local)
                path_color="$yellow"
                source_color="$yellow"
                ;;
            *)
                path_color="$cyan"
                source_color="$cyan"
                ;;
        esac

        printf '%b%s%b  %b%s%b  %b%s%b  %b%s%b\n' \
            "$path_color" "$display_path_padded" "$reset" \
            "$dim" "$human_padded" "$reset" \
            "$yellow" "$branch_padded" "$reset" \
            "$source_color" "$source_padded" "$reset"
    done <<< "$table"
}

# Resolve a target (path, branch, or folder name) to a concrete worktree path.
_gwt_find_path() {
    local target="$1"
    local worktree_path branch repo_root

    if [[ -d "$target" ]]; then
        printf '%s\n' "$target"
        return 0
    fi

    repo_root=$(_gwt_git_probe rev-parse --show-toplevel 2>/dev/null) || return 1

    while IFS= read -r worktree_path; do
        branch=$(_gwt_worktree_branch_label "$worktree_path")
        if [[ "$worktree_path" == */"$target" || "$branch" == "$target" || "$(basename "$worktree_path")" == "$target" ]]; then
            printf '%s\n' "$worktree_path"
            return 0
        fi
    done < <(_gwt_discover_worktree_paths "$repo_root")

    return 1
}

# Build an fzf-friendly worktree table sorted by most recent commit timestamp.
_gwt_fzf_table() {
    local repo_root="${1:-}"
    local worktree_path branch epoch human source
    local stat_line codex_repo_root worktree_paths
    local table

    if [[ -z "$repo_root" ]]; then
        repo_root=$(_gwt_git_probe rev-parse --show-toplevel 2>/dev/null) || return 1
    else
        repo_root=$(_gwt_git_probe -C "$repo_root" rev-parse --show-toplevel 2>/dev/null) || return 1
    fi
    codex_repo_root=$(_gwt_codex_repo_worktree_root "$repo_root") || return
    worktree_paths=$(_gwt_discover_worktree_paths "$repo_root") || return
    [[ -n "$worktree_paths" ]] || return 0

    table=$(
    while IFS= read -r worktree_path; do
        if [[ "$OSTYPE" == "darwin"* ]]; then
            stat_line=$(stat -f $'%m\t%Sm' -t "%Y-%m-%d %H:%M" "$worktree_path" 2>/dev/null || printf '0\t-\n')
        else
            stat_line=$(stat -c $'%Y\t%y' "$worktree_path" 2>/dev/null || printf '0\t-\n')
        fi
        epoch="${stat_line%%$'\t'*}"
        human="${stat_line#*$'\t'}"
        [[ "$epoch" =~ ^[0-9]+$ ]] || epoch=0
        if [[ "$human" == "$stat_line" || -z "$human" || "$epoch" -le 0 ]]; then
            human="-"
        fi

        if [[ "$worktree_path" == "$repo_root" ]]; then
            source="main"
            branch=$(_gwt_worktree_branch_label "$worktree_path")
        elif [[ -n "$codex_repo_root" && "$worktree_path" == "$codex_repo_root/"* ]]; then
            source="codex"
            branch=$(basename "$worktree_path")
        elif [[ "$worktree_path" == "$repo_root/.claude/worktrees/"* ]]; then
            source="claude"
            branch=$(basename "$worktree_path")
        elif [[ "$worktree_path" == "$repo_root/.worktrees/"* ]]; then
            source="local"
            branch=$(basename "$worktree_path")
        else
            source="git"
            branch=$(_gwt_worktree_branch_label "$worktree_path")
        fi
        printf '%s\t%s\t%s\t%s\t%s\n' "$epoch" "$worktree_path" "$human" "$branch" "$source"
    done <<< "$worktree_paths" | /usr/bin/sort -t$'\t' -k1,1nr
    ) || return 1

    [[ -z "$table" ]] || printf '%s\n' "$table"
    return 0
}

_gwt_refresh_remote_ref() {
    local remote="$1" branch="$2"
    _gwt_git_probe config --get "remote.$remote.url" >/dev/null 2>&1 || return 1
    _gwt_git_probe check-ref-format "refs/heads/$branch" || return 1
    git -c maintenance.auto=false -c gc.auto=0 fetch --no-tags --no-prune \
        --no-prune-tags --no-write-fetch-head --recurse-submodules=no \
        --no-auto-maintenance --refmap= -- "$remote" \
        "+refs/heads/${branch}:refs/remotes/${remote}/${branch}" || {
        echo "gwt: ref refresh failed; pass a verified local commit explicitly to work offline" >&2
        return 1
    }
}

_gwt_default_start_point() {
    local requested="$1"
    if [[ -n "$requested" ]]; then
        printf '%s\n' "$requested"
        return 0
    fi

    local remote="origin"
    local remote_head=""
    if remote_head=$(_gwt_git_probe symbolic-ref --quiet --short "refs/remotes/$remote/HEAD" 2>/dev/null); then
        _gwt_refresh_remote_ref "$remote" "${remote_head#${remote}/}" || return 1
        if _gwt_git_probe show-ref --verify --quiet "refs/remotes/$remote_head"; then
            printf '%s\n' "$remote_head"
            return 0
        fi
    fi

    if _gwt_git_probe show-ref --verify --quiet "refs/remotes/$remote/main"; then
        _gwt_refresh_remote_ref "$remote" main || return 1
        printf '%s\n' "$remote/main"
        return 0
    fi

    local upstream=""
    if upstream=$(_gwt_git_probe rev-parse --abbrev-ref --symbolic-full-name "@{upstream}" 2>/dev/null); then
        local up_remote="${upstream%%/*}"
        local up_branch="${upstream#*/}"
        _gwt_refresh_remote_ref "$up_remote" "$up_branch" || return 1
        if _gwt_git_probe show-ref --verify --quiet "refs/remotes/$upstream"; then
            printf '%s\n' "$upstream"
            return 0
        fi
    fi

    printf 'HEAD\n'
}

_gwt_resolve_start_point() {
    local requested="$1"
    local candidate=""
    local remote=""
    local remote_branch=""
    local seen="|"
    local -a candidates

    if [[ -z "$requested" ]]; then
        _gwt_default_start_point ""
        return $?
    fi

    candidates=("$requested")
    if [[ "$requested" != */* && "$requested" != refs/* ]]; then
        candidates+=("origin/$requested")
    fi

    case "$requested" in
        main)
            candidates+=("master" "origin/main" "origin/master")
            ;;
        master)
            candidates+=("main" "origin/master" "origin/main")
            ;;
    esac

    for candidate in "${candidates[@]}"; do
        [[ -z "$candidate" ]] && continue
        if [[ "$seen" == *"|$candidate|"* ]]; then
            continue
        fi
        seen="${seen}${candidate}|"

        local remote_candidate="${candidate#refs/remotes/}"
        if [[ "$remote_candidate" == */* && "$remote_candidate" != refs/* ]]; then
            remote="${remote_candidate%%/*}"
            remote_branch="${remote_candidate#*/}"
            if _gwt_git_probe config --get "remote.$remote.url" >/dev/null 2>&1; then
                _gwt_refresh_remote_ref "$remote" "$remote_branch" || return 1
            fi
        fi

        if _gwt_git_probe rev-parse --verify --quiet "${candidate}^{commit}" >/dev/null 2>&1; then
            if [[ "$candidate" != "$requested" ]]; then
                echo "gwt: start-point '$requested' not found, using '$candidate'" >&2
            fi
            printf '%s\n' "$candidate"
            return 0
        fi
    done

    echo "gwt: start-point '$requested' is not a valid ref or commit" >&2
    return 1
}

_gwt_is_pnpm_repo() {
    local repo_root="$1"

    [[ -f "$repo_root/pnpm-lock.yaml" || -f "$repo_root/pnpm-workspace.yaml" ]] && return 0
    [[ -f "$repo_root/package.json" ]] || return 1

    grep -Eq '"packageManager"[[:space:]]*:[[:space:]]*"pnpm(@|")' "$repo_root/package.json"
}

_gwt_shared_install_source() {
    local repo_root="$1"
    local main_worktree=""
    local worktrees_root=""

    main_worktree=$(_gwt_main_worktree_path)
    if [[ -n "$main_worktree" && -d "$main_worktree/node_modules" ]]; then
        printf '%s\n' "$main_worktree"
        return 0
    fi

    worktrees_root=$(_gwt_worktrees_root) || return
    if [[ -d "$repo_root/node_modules" && "$repo_root" != "$worktrees_root/"* ]]; then
        printf '%s\n' "$repo_root"
        return 0
    fi

    return 1
}

_gwt_find_workspace_node_modules() {
    local repo_root="$1"
    local worktrees_root
    worktrees_root=$(_gwt_worktrees_root) || return

    if [[ -d "$repo_root/node_modules" ]]; then
        printf '%s\n' "$repo_root/node_modules"
    fi

    [[ "${DOTFILES_GWT_LINK_DEEP_NODE_MODULES:-0}" == "1" ]] || return 0

    find "$repo_root" \
        \( \
            -path "$repo_root/.git" -o \
            -path "$repo_root/node_modules" -o \
            \( -type d ! -path "$repo_root" \
                \( -name .git -o -name .worktrees -o \
                    -path "$worktrees_root" -o -path "$HOME/GIT/_Worktrees" -o \
                    -path '*/.codex/worktrees' -o -path '*/.claude/worktrees' -o \
                    -exec test -e '{}/.git' \; -o -exec test -L '{}/.git' \; \
                \) \
            \) \
        \) -prune -o \
        -type d -name node_modules -print -prune
}

# The explicit selector carries identities across Git checkout/profile work. The
# final symlink uses an open consumer directory and never treats a raced-in
# directory as an ln destination.
_gwt_explicit_dependency() {
    python3 - "$@" <<'PY'
import json
import os
import stat
import subprocess
import sys

mode, source, owner, target = sys.argv[1:5]

def fail(message):
    raise ValueError(message)

def directory(path):
    resolved = os.path.realpath(path)
    details = os.stat(path)
    if not stat.S_ISDIR(details.st_mode):
        fail("dependency path is not a directory: " + path)
    return [resolved, details.st_dev, details.st_ino]

def within(path, root):
    return os.path.commonpath([path, root]) == root

def owner_dependencies():
    path = os.path.join(owner, "node_modules")
    try:
        details = os.lstat(path)
    except FileNotFoundError:
        return None
    return [details.st_mode, details.st_dev, details.st_ino,
            os.readlink(path) if stat.S_ISLNK(details.st_mode) else None]

def owner_common():
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1")
    result = subprocess.run(["git", "-C", owner, "rev-parse", "--path-format=absolute",
                             "--git-common-dir"], env=env, capture_output=True, text=True)
    if result.returncode:
        fail("cannot resolve dependency owner common directory: " + result.stderr.strip())
    return directory(result.stdout.strip())

def snapshot():
    if not os.path.isabs(source):
        fail("dependency source must be an absolute install root")
    donor = directory(source)
    modules = directory(os.path.join(source, "node_modules"))
    source_owner = directory(owner)
    destination = os.path.abspath(target)
    if target != destination:
        fail("dependency target is not a normalized managed path")
    parent = os.path.dirname(destination)
    if os.path.realpath(parent) != parent:
        fail("dependency target parent escapes its managed path")
    for supplied in (donor[0], modules[0]):
        if within(supplied, destination) or within(destination, supplied):
            fail("dependency source overlaps the worktree")
    anchor = parent
    while not os.path.lexists(anchor):
        anchor = os.path.dirname(anchor)
    return {"source": donor, "modules": modules, "owner": source_owner,
            "common": owner_common(), "owner_dependencies": owner_dependencies(),
            "target": destination, "anchor": directory(anchor)}

def verify(saved):
    for key, path in (("source", source), ("modules", source + "/node_modules"),
                      ("owner", owner), ("anchor", saved["anchor"][0])):
        if directory(path) != saved[key]:
            fail("dependency " + key + " identity changed")
    if owner_common() != saved["common"] or owner_dependencies() != saved["owner_dependencies"]:
        fail("dependency owner common directory or node_modules entry changed")
    if os.path.abspath(target) != saved["target"]:
        fail("dependency target changed")
    if os.path.realpath(os.path.dirname(target)) != os.path.dirname(target):
        fail("dependency target parent escaped")

try:
    if mode == "snapshot":
        print(json.dumps(snapshot(), separators=(",", ":")))
    else:
        saved = json.loads(sys.argv[5])
        verify(saved)
        consumer = directory(target)
        if os.path.islink(target) or consumer[0] != saved["target"]:
            fail("dependency consumer is not the managed directory")
        if mode == "inspect":
            print(json.dumps(consumer, separators=(",", ":")))
        else:
            if consumer != json.loads(sys.argv[6]):
                fail("dependency consumer identity changed")
            fd = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                opened = os.fstat(fd)
                if [consumer[0], opened.st_dev, opened.st_ino] != consumer:
                    fail("dependency consumer changed while opening")
                verify(saved)
                if directory(target) != consumer:
                    fail("dependency consumer changed before binding")
                if mode == "validate":
                    entry = os.stat("node_modules", dir_fd=fd, follow_symlinks=False)
                    if not stat.S_ISLNK(entry.st_mode):
                        fail("explicit reuse requires a node_modules symlink")
                    if directory(target + "/node_modules") != saved["modules"]:
                        fail("dependency link does not resolve to selected source")
                elif mode == "link":
                    # symlinkat fails for every existing entry, including directories.
                    os.symlink(source + "/node_modules", "node_modules", dir_fd=fd)
                    print("gwt: created explicit node_modules link from absent target")
                else:
                    fail("unknown dependency operation")
                verify(saved)
                if directory(target) != consumer:
                    fail("dependency consumer changed after binding")
                if directory(target + "/node_modules") != saved["modules"]:
                    fail("dependency link changed after binding")
            finally:
                os.close(fd)
except (OSError, ValueError, KeyError) as error:
    print("gwt: explicit dependency binding refused: " + str(error), file=sys.stderr)
    sys.exit(1)
PY
}

_gwt_link_shared_node_modules() {
    local source_root="$1"
    local target_root="$2"
    local mode="${3:-link}"
    local binding_state="${4:-}" consumer_state="${5:-}" owner="${6:-}"

    if [[ -n "$binding_state" ]]; then
        _gwt_explicit_dependency "$mode" "$source_root" "$owner" "$target_root" "$binding_state" "$consumer_state"
        return $?
    fi
    local discovered target_parent
    local source_path relative_path target_path

    discovered=$(_gwt_find_workspace_node_modules "$source_root") || return 1
    while IFS= read -r source_path; do
        [[ -n "$source_path" ]] || continue

        relative_path="${source_path#$source_root/}"
        target_path="$target_root/$relative_path"
        target_parent="${target_path:h:A}"
        if [[ "$target_parent" != "${target_root:A}" && "$target_parent" != "${target_root:A}/"* ]]; then
            echo "gwt: refusing dependency path outside worktree: $target_path" >&2
            return 1
        fi

        if [[ -L "$target_path" ]]; then
            if [[ ! -d "$source_path" || ! -d "$target_path" || "${target_path:A}" != "${source_path:A}" ]]; then
                echo "gwt: dependency link does not resolve to $source_path: $target_path" >&2
                return 1
            fi
            continue
        fi

        # Reuse checks existing shared links only; it never repairs or replaces dependencies.
        [[ "$mode" == "validate" ]] && continue

        if [[ -e "$target_path" ]]; then
            echo "gwt: refusing to replace existing path $target_path" >&2
            return 1
        fi

        mkdir -p "$(dirname "$target_path")" || return 1
        python3 - "$source_path" "$target_path" <<'PYLINK' || return 1
import os, sys
os.symlink(sys.argv[1], sys.argv[2])
PYLINK
    done <<< "$discovered"
}

_gwt_dependency_compatible() {
    if [[ "${DOTFILES_GWT_LINK_DEEP_NODE_MODULES:-0}" == 1 ]]; then
        echo "gwt: deep dependency sharing requires separate install qualification; leaving paths unchanged" >&2
        return 1
    fi
    _gwt_storage dependencies check --source "$1" --target "$2"
}

_gwt_bootstrap_worktree() {
    local worktree_path="$1"
    local mode="${2:-link}"
    local install_source="${3:-}" binding_state="${4:-}" owner="${5:-}"
    local branch="${6:-}" expected_head="${7:-}"

    if [[ -n "$install_source" ]]; then
        local consumer_state registered actual_head
        _gwt_is_pnpm_repo "$worktree_path" || {
            echo "gwt: explicit dependency source requires a pnpm worktree" >&2
            return 1
        }
        _gwt_dependency_compatible "$install_source" "$worktree_path" || return 1
        consumer_state=$(_gwt_explicit_dependency inspect "$install_source" "$owner" "$worktree_path" "$binding_state") || return 1
        registered=$(_gwt_registered_worktree_path "$owner" "$worktree_path") || return 1
        [[ "$registered" == "${worktree_path:A}" && "$(_gwt_worktree_branch_label "$registered")" == "$branch" ]] || {
            echo "gwt: explicit dependency consumer registration changed" >&2
            return 1
        }
        actual_head=$(_gwt_git_probe -C "$worktree_path" rev-parse HEAD) || return 1
        [[ -z "$expected_head" || "$actual_head" == "$expected_head" ]] || {
            echo "gwt: explicit dependency consumer HEAD changed" >&2
            return 1
        }
        echo "gwt: explicit dependency $mode for $registered (identity $consumer_state; HEAD $actual_head) from $install_source"
        _gwt_link_shared_node_modules "$install_source" "$worktree_path" "$mode" "$binding_state" "$consumer_state" "$owner"
        return $?
    fi

    _gwt_is_pnpm_repo "$worktree_path" || return 0

    if [[ "$mode" == "validate" && ! -L "$worktree_path/node_modules" ]]; then
        if [[ ! -d "$worktree_path/node_modules" ]]; then
            echo "gwt: reusing code-only worktree without local dependencies; use remote validation or prepare dependencies explicitly"
        fi
        return 0
    fi

    if ! install_source=$(_gwt_shared_install_source "$worktree_path"); then
        if [[ "$mode" == "validate" ]]; then
            echo "gwt: cannot validate shared dependency link without a canonical install: $worktree_path/node_modules" >&2
            return 1
        fi
        echo "gwt: pnpm repo detected, but no canonical node_modules tree exists yet" >&2
        echo "gwt: created a code-only worktree; use remote validation or prepare dependencies explicitly" >&2
        return 0
    fi

    if [[ "$install_source" == "$worktree_path" ]]; then
        return 0
    fi

    local consumer_state
    owner="${owner:-$install_source}"
    binding_state=$(_gwt_explicit_dependency snapshot "$install_source" "$owner" "$worktree_path") || return 1
    consumer_state=$(_gwt_explicit_dependency inspect "$install_source" "$owner" "$worktree_path" "$binding_state") || return 1
    if ! _gwt_dependency_compatible "$install_source" "$worktree_path"; then
        [[ "$mode" == "validate" ]] && return 1
        echo "gwt: created a code-only worktree; qualify a compatible install before sharing" >&2
        return 0
    fi
    echo "gwt: validating shared pnpm install from $install_source"
    _gwt_link_shared_node_modules "$install_source" "$worktree_path" "$mode" "$binding_state" "$consumer_state" "$owner" || return 1
}

_gwt_tmux_sync_context() {
    [[ -n "${TMUX:-}" ]] || return 0
    command -v tt >/dev/null 2>&1 || return 0
    tt sync >/dev/null 2>&1 || true
}

_gwt_print_help() {
    command \cat <<'EOF'
Usage: gwt <command> [args]

Commands:
  gwt clone <repo> [dest] [--checkout <profile>|--full] [--history full|blobless]
  gwt new <branch> [start-point] [--finish-managed]  Create/add under the selected GWT root
  gwt new <branch> [start-point] [--profile <name>|--full] [--finish-managed]
                                    Select --finish-managed for new personal tasks and qualified managed closeout.
                                    Verify returned worktree, owners and retirement_state=enrolled.
                                    Enrollment is optional and creation-only. Never retrofit existing trees.
                                    Use --full for tasks that need every tracked path.
                                    Later sparse expansion uses Git without GWT sharing.
  gwt new|add <branch> [start-point] --dependency-source <absolute-install-root>
  gwt new <branch> [start-point] --cow-from <immutable-seed>  Experimental APFS sharing
  gwt ls [--raw|--plain|--color|--no-color]
  gwt audit [agent-worktree-clean args...]
  gwt clean [agent-worktree-maintain args...]  Run maintenance immediately (--force)
  gwt cd [branch|name|path]         Jump into a worktree (fzf picker when empty)
  gwt rm <branch|name|path> [--force] Remove a worktree safely
  gwt rm <absolute-path> --finalized [--discard-ignored <relative-root> ...] [--sudo-holder-scan]
                                    Manually close one finalized managed task
  gwt rm <absolute-path> --finalized --plan-submodule <relative-gitlink> ...
                                    Inspect selected private clones and retain the checkout
  gwt rm <absolute-path> --finalized [--preserve-ref refs/heads/<branch> ...]
                                    Bind additional local recovery branches
  gwt rm <absolute-path> --finalized --keep-local-checkpoint refs/heads/<branch>
                                    Close a cancelled, missing local checkpoint
  gwt rm <absolute-path> --finalized --acknowledge-device-renumbering
                                    Recorded owner: missing checkout after device-only renumbering
  gwt rm <absolute-path> --finalized --acknowledge-repository-rename <old>=<new>
                                    Recorded owner: missing checkout after a GitHub repo rename
  gwt finish --pr <URL> [--worktree <path>] [--target <branch>] [--wait-for <URL>...] [--release]
                                    Complete and sign off this owner's checkout use
  gwt finish --pr <URL> --stack-parent <URL>... [--worktree <path>] [--target <branch>]
                                    Sign off an exact published stack for foreground closeout
  gwt release [--worktree <path>]   Release this already-completed owner
  gwt cancel --reason <text> [--worktree <path>]
                                    End this owner's work without PR proof or removal
  gwt cancel --reason <text> --worktree <path> --acknowledge-device-renumbering
                                    Recorded owner: missing checkout after device-only renumbering
  gwt cancel --reason <text> --worktree <path> --keep-local-checkpoint refs/heads/<branch> --expected-head <sha> --index-sha256 <sha>
                                    Record a missing local-only checkpoint under its original owner
  gwt cancel --reason <text> --worktree <path> --acknowledge-repository-rename <old>=<new>
                                    Recorded owner: missing checkout after a GitHub repo rename
  gwt resume [--worktree <path>]    Resume an enrolled worktree
  gwt resume --acknowledge-device-renumbering [--worktree <path>]
                                    Recorded-owner acknowledgment for resume only
  gwt finish-pin --reason <text>    Pin recovery evidence or dependent work
  gwt finish-unpin --reason <text>  Clear this owner's exact pin
  gwt finish-status [--all] [--read-only]  Show local completion state
  gwt finish-status --all --read-only --inventory-json
                                           Export recorded identities and owner signoff counts
  gwt finish-status --worktree <path> --read-only --removal-receipt
                                    Inspect bounded removal facts and exact receipt hashes
  gwt finish-status --worktree <absolute-path> --read-only --compare-volumes
                                    Compare macOS filesystem UUIDs recorded at enrollment
  gwt recover-failed-creation --worktree <path> --worktree-id <id> --generation <n>
      --result-sha256 <hash> --creation-token <uuid> --expected-head <sha>
      --acknowledge-unrecorded-creation [--apply --recovery-sha256 <hash>]
      [--acknowledge-device-renumbering]
                                    Close one audited failed recreation; preserve prior history
  gwt recover-missing --worktree <path> --worktree-id <id> --generation <n>
    --expected-head <sha> --index-sha256 <sha256> [--apply --recovery-sha256 <sha256>]
                                    Plan or restore an exact missing enrolled checkout
  gwt finish-reconcile --worktree <path> --intent-id <id> --generation <n>
      --intent-sha256 <hash> --result-sha256 <hash>  Reconcile removed target; preserve original proof
      [--unstarted-removal]          Reconcile an eligible pre-unlock failure without removal
      [--pr <same recorded PR URL>]   Allow an open, ready primary PR for an explicit finalized attempt
  gwt finish-reconcile --external-removal --worktree <path> --worktree-id <id>
      --generation <n> --reason <text>           Record an already removed, finished checkout
  gwt finish-check [--all] [--policy <path>] [--apply]
                                    Report; --apply requires qualified host activation
  gwt finish-abandon-creation --worktree <path> --creation-token <uuid>
                                    Release the creation lock of a present checkout
                                    whose enrollment failed (no lifecycle record)
  gwt finish-compact [--keep-recent <n>] [--apply [--vacuum]]
                                    Digest sibling snapshots in terminal removal receipts
  gwt finish-compact --snapshots [--min-bytes <n>|--restore] [--apply [--vacuum]]
                                    Store large recovery snapshots compressed and
                                    content-addressed (--restore writes them back)
  gwt finish-compact --snapshots --write-mode on|off [--apply]
                                    Preview or set compression for future snapshots
  gwt finish-maintenance --report | --apply --expect <fingerprint>
                                    Owner maintenance hook (agentrinse-db-maintenance.v1)
  gwt prune                         Prune stale worktree metadata
  gwt prune --orphan-locks [--apply]
                                    List (or unlock and prune) missing gwt-locked
                                    registrations with no lifecycle record
  gwt prune --orphan-locks --path <absolute-path> --creation-token <uuid>
      --expected-head <sha> --missing-path-id <device:inode>
      [--allow-device-renumbering --prior-identity-file <absolute-json-path>]
      [--apply --recovery-sha256 <hash>]
                                    Plan or retire only the exact missing registration
  gwt reconcile-orphan --worktree <owner> --orphan-path <missing-path> <exact-orphan-proof>
      --intent-id <uuid> --intent-sha256 <hash> --result-sha256 <hash>
      [--apply --recovery-sha256 <hash>]
                                    Reconcile one proven unstarted orphan attempt; never remove
  gwt sparse status                 Show sparse-checkout state for the current worktree
  gwt sparse list                   List available sparse profiles for the current repo
  gwt sparse set <profile>          Apply a sparse profile to the current worktree
  gwt sparse add <path...>          Expand the current sparse checkout with extra paths
  gwt sparse full                   Disable sparse checkout for the current worktree
  gwt root [--explain]              Print the selected root or explain its scope
  gwt owner [--repo <path>]          Validate the preferred owner for new work
  gwt pack-audit [--pack <name>] [--json]
                                    Inspect the current Git store with AgentRinse (read-only)
  gwt dependencies check --source <install-root> --target <worktree>
  gwt dependencies record --source <install-root> --after-frozen-install
  gwt snapshot --task <id> --purpose <text> [--source <owner>] [--ref <commit>]
                                    Create one-commit history in ~/GIT/_Synthetic

Env:
  DOTFILES_GWT_LINK_DEEP_NODE_MODULES=1  Legacy discovery; unqualified deep sharing stays code-only
  GWT_OWNER_ID=<stable task id>       Required outside Codex for enrolled worktrees
EOF
}

_gwt_sparse_register_shell_hook

# gwt: opinionated wrapper around `git worktree`.
# oh-my-zsh git plugin defines `gwt` alias; remove it so the function can load cleanly.
unalias gwt 2>/dev/null
gwt() {
    local subcommand="${1:-}"
    local help_arg
    (( $# > 0 )) && shift

    case "$subcommand" in
        ""|help|-h|--help)
            _gwt_print_help
            return $?
            ;;
    esac

    for help_arg in "$@"; do
        case "$help_arg" in
            -h|--help)
                _gwt_print_help
                return $?
                ;;
        esac
    done

    if [[ "$subcommand" != rm && "$subcommand" != remove ]]; then
        for help_arg in "$@"; do
            if [[ "$help_arg" == --sudo-holder-scan ]]; then
                echo "gwt: --sudo-holder-scan requires rm --finalized" >&2
                return 1
            fi
            if [[ "$help_arg" == --preserve-ref || "$help_arg" == --preserve-ref=* ]]; then
                echo "gwt: --preserve-ref requires rm --finalized" >&2
                return 1
            fi
        done
    fi

    case "$subcommand" in
        owner|pack-audit|snapshot|dependencies)
            _gwt_storage "$subcommand" "$@"
            return $?
            ;;
        root)
            _gwt_worktrees_root "$@"
            return $?
            ;;
        recover-failed-creation|reconcile-orphan)
            _gwt_finish_tool "$subcommand" "$@"
            return $?
            ;;
        finish-status|finish-check|finish-reconcile|finish-abandon-creation|finish-compact|finish-maintenance)
            _gwt_finish_tool "${subcommand#finish-}" "$@"
            return $?
            ;;
        recover-missing)
            _gwt_finish_tool recover-missing "$@"
            return $?
            ;;
        finish|release|cancel|resume|finish-pin|finish-unpin)
            # Explicit --worktree is also valid from outside a checkout.
            ;;
        clone)
            local repo_url="" dest="" profile="" history=""
            local clone_slug="" clone_filter=""
            local clone_profile_dir=""
            local use_sparse=true
            local -a clone_args

            while [[ $# -gt 0 ]]; do
                case "$1" in
                    --profile|--checkout)
                        [[ $# -ge 2 && -n "$2" && "$2" != -* ]] || { echo "gwt: missing checkout profile" >&2; return 1; }
                        [[ -z "$profile" || "$profile" == "$2" ]] || { echo "gwt: conflicting checkout options" >&2; return 1; }
                        profile="$2"
                        shift 2
                        ;;
                    --full|--no-sparse)
                        [[ -z "$profile" || "$profile" == full ]] || { echo "gwt: conflicting checkout options" >&2; return 1; }
                        profile="full"
                        use_sparse=false
                        shift
                        ;;
                    --history)
                        [[ $# -ge 2 && ( "$2" == full || "$2" == blobless ) ]] || { echo "gwt: history must be full or blobless" >&2; return 1; }
                        [[ -z "$history" || "$history" == "$2" ]] || { echo "gwt: conflicting history options" >&2; return 1; }
                        history="$2"
                        shift 2
                        ;;
                    -*)
                        echo "Usage: gwt clone <repo> [dest] [--profile <name>|--full]"
                        return 1
                        ;;
                    *)
                        if [[ -z "$repo_url" ]]; then
                            repo_url="$1"
                        elif [[ -z "$dest" ]]; then
                            dest="$1"
                        else
                            echo "Usage: gwt clone <repo> [dest] [--profile <name>|--full]"
                            return 1
                        fi
                        shift
                        ;;
                esac
            done

            if [[ -z "$repo_url" ]]; then
                echo "Usage: gwt clone <repo> [dest] [--profile <name>|--full]"
                return 1
            fi

            clone_slug=$(_gwt_slug_from_origin "$repo_url" 2>/dev/null || _gwt_clone_dest_name "$repo_url")
            [[ -n "$dest" ]] || dest=$(_gwt_clone_dest_name "$repo_url")
            if [[ -e "$dest" ]]; then
                echo "gwt: destination already exists at $dest"
                return 1
            fi

            clone_args=(clone)
            clone_filter=$(_gwt_sparse_clone_filter "$clone_slug" 2>/dev/null || true)
            [[ "$history" == full ]] && clone_filter=""
            [[ "$history" == blobless ]] && clone_filter="blob:none"
            clone_profile_dir=$(_gwt_sparse_repo_dir_from_slug "$clone_slug")
            if [[ -n "$clone_filter" ]]; then
                clone_args+=("--filter=$clone_filter")
            fi

            if [[ -n "$profile" && "$profile" != "full" ]]; then
                clone_args+=(--sparse)
            elif [[ -z "$profile" && "$use_sparse" == true && -d "$clone_profile_dir" ]]; then
                clone_args+=(--sparse)
            fi

            git "${clone_args[@]}" -- "$repo_url" "$dest" || return 1
            dest=$(_gwt_path_cd -- "$dest" && builtin pwd) || return 1

            if [[ -n "$profile" ]]; then
                _gwt_sparse_apply_profile "$dest" "$profile" || return 1
            else
                _gwt_sparse_apply_default_profile "$dest" || return 1
            fi

            cd "$dest" || return 1
            _gwt_tmux_sync_context
            ;;
        *)
            if ! _gwt_git_probe rev-parse --is-inside-work-tree > /dev/null 2>&1; then
                echo "gwt: not inside a git repository"
                return 1
            fi
            ;;
    esac

    case "$subcommand" in
        clone)
            ;;
        finish|release|cancel|resume|finish-pin|finish-unpin)
            local lifecycle_command="${subcommand#finish-}"
            local lifecycle_target="$PWD" lifecycle_release=false
            local -a lifecycle_args
            lifecycle_args=("$@")
            [[ "$subcommand" == finish || "$subcommand" == release ]] && lifecycle_release=true
            local lifecycle_i
            for (( lifecycle_i=1; lifecycle_i <= ${#lifecycle_args}; lifecycle_i++ )); do
                if [[ "${lifecycle_args[$lifecycle_i]}" == --worktree ]]; then
                    lifecycle_target="${lifecycle_args[$((lifecycle_i + 1))]}"
                elif [[ "${lifecycle_args[$lifecycle_i]}" == --worktree=* ]]; then
                    lifecycle_target="${lifecycle_args[$lifecycle_i]#--worktree=}"
                fi
            done
            if [[ "$lifecycle_release" == true ]]; then
                lifecycle_target="${lifecycle_target:a}"
                local lifecycle_owner
                lifecycle_owner=$(_gwt_main_worktree_path -C "$lifecycle_target") || return
                [[ -n "$lifecycle_owner" ]] || return 1
                # This parks only this shell. A Codex parent holding the target
                # remains visible to native admission and blocks removal.
                builtin cd -- "$lifecycle_owner" || return
                _gwt_tmux_sync_context
                lifecycle_args+=(--worktree "$lifecycle_target")
            fi
            _gwt_finish_tool "$lifecycle_command" "${lifecycle_args[@]}" || return
            ;;
        ls|list)
            local repo_root list_table color_mode="auto"
            repo_root=$(_gwt_git_probe rev-parse --show-toplevel 2>/dev/null) || return 1
            while [[ $# -gt 0 ]]; do
                case "$1" in
                    --raw)
                        color_mode="raw"
                        shift
                        ;;
                    --plain|--no-color)
                        color_mode="never"
                        shift
                        ;;
                    --color)
                        color_mode="always"
                        shift
                        ;;
                    *)
                        echo "Usage: gwt ls [--raw|--plain|--color|--no-color]"
                        return 1
                        ;;
                esac
            done
            list_table=$(_gwt_fzf_table "$repo_root") || return
            if [[ "$color_mode" == "raw" ]]; then
                printf '%s\n' "$list_table"
            else
                _gwt_render_ls "$repo_root" "$list_table" "$color_mode"
            fi
            ;;
        audit)
            local repo_root cleaner_path audit_table worktree_count machine_mode=false arg
            _gwt_require_worktree_storage || return
            repo_root=$(_gwt_git_probe rev-parse --show-toplevel 2>/dev/null) || return 1
            _gwt_validate_cleanup_args audit "$@" || return 1
            cleaner_path=$(_gwt_tool_path agent-worktree-clean) || {
                echo "gwt: agent-worktree-clean not found" >&2
                return 1
            }
            for arg in "$@"; do
                if [[ "$arg" == "--machine" ]]; then
                    machine_mode=true
                    break
                fi
            done
            if [[ "$machine_mode" == true ]]; then
                GIT_OPTIONAL_LOCKS=0 GIT_NO_LAZY_FETCH=1 \
                    "$cleaner_path" --repo "$repo_root" "$@" || return 1
                return 0
            fi
            audit_table=$(_gwt_fzf_table "$repo_root") || return
            if [[ -n "$audit_table" ]]; then
                worktree_count=$(printf '%s\n' "$audit_table" | awk 'NF {count++} END {print count+0}')
            else
                worktree_count=0
            fi
            printf 'repo=%s\n' "$repo_root"
            printf 'free=%s\n' "$(df -h "$repo_root" | awk 'NR==2 {print $4}')"
            printf 'worktrees=%s\n' "$worktree_count"
            if [[ -n "$audit_table" ]]; then
                printf 'by_source=%s\n' "$(printf '%s\n' "$audit_table" | awk -F'\t' 'NF {count[$5]++} END { first=1; for (source in count) { if (!first) printf ", "; printf "%s=%d", source, count[source]; first=0 } }')"
                printf '\n'
                _gwt_render_ls "$repo_root" "$(printf '%s\n' "$audit_table" | sed -n '1,12p')" "auto"
            fi
            printf '\n'
            GIT_OPTIONAL_LOCKS=0 GIT_NO_LAZY_FETCH=1 \
                "$cleaner_path" --repo "$repo_root" "$@" || return 1
            ;;
        clean)
            local repo_root maintainer_path
            _gwt_require_worktree_storage || return
            repo_root=$(_gwt_git_probe rev-parse --show-toplevel 2>/dev/null) || return 1
            _gwt_validate_cleanup_args clean "$@" || return 1
            maintainer_path=$(_gwt_tool_path agent-worktree-maintain) || {
                echo "gwt: agent-worktree-maintain not found" >&2
                return 1
            }
            echo "gwt: running immediate forced maintenance for $repo_root"
            "$maintainer_path" --repo "$repo_root" --force "$@" || return 1
            ;;
        new|add)
            local branch=""
            local start_point=""
            local profile=""
            local cow_source=""
            local root repo_slug branch_slug worktree_parent worktree_path repo_root
            local use_sparse=false
            local share_files=false share_scope="${DOTFILES_GWT_COW:-}"
            local checkout_risk=""
            local finish_managed=false
            local finish_token=""
            local -a add_args
            local dependency_source="" binding_state="" expected_head=""
            local route_record="" route_tip=""
            [[ "${funcstack[2]:-}" == _gwt_routed_new ]] && route_record="$_gwt_route_record"

            _gwt_require_worktree_storage || return

            while [[ $# -gt 0 ]]; do
                case "$1" in
                    --finish-managed)
                        finish_managed=true
                        shift
                        ;;
                    --dependency-source)
                        [[ -z "$dependency_source" && $# -ge 2 && "$2" == /* ]] || {
                            echo "gwt: --dependency-source requires one absolute install root" >&2
                            return 1
                        }
                        dependency_source="$2"
                        shift 2
                        ;;
                    --cow-from)
                        [[ $# -ge 2 && -d "$2" ]] || { echo "gwt: missing CoW seed directory" >&2; return 1; }
                        cow_source=$(_gwt_path_cd -- "$2" && builtin pwd -P) || return 1
                        shift 2
                        ;;
                    --profile|--checkout)
                        [[ $# -ge 2 && -n "$2" && "$2" != -* ]] || { echo "gwt: missing checkout profile" >&2; return 1; }
                        [[ -z "$profile" || "$profile" == "$2" ]] || { echo "gwt: conflicting checkout options" >&2; return 1; }
                        profile="$2"
                        shift 2
                        ;;
                    --full|--no-sparse)
                        [[ -z "$profile" || "$profile" == full ]] || { echo "gwt: conflicting checkout options" >&2; return 1; }
                        profile="full"
                        shift
                        ;;
                    -*)
                        echo "gwt: unknown new option '$1'" >&2
                        return 1
                        ;;
                    *)
                        if [[ -z "$branch" ]]; then
                            branch="$1"
                        elif [[ -z "$start_point" ]]; then
                            start_point="$1"
                        else
                            echo "Usage: gwt new <branch> [start-point] [--profile <name>|--full] [--finish-managed]"
                            return 1
                        fi
                        shift
                        ;;
                esac
            done

            if [[ -z "$branch" ]]; then
                echo "Usage: gwt new <branch> [start-point] [--profile <name>|--full] [--finish-managed]"
                return 1
            fi

            if [[ -n "$dependency_source" && "$finish_managed" == true ]]; then
                echo "gwt: explicit dependency donors are not supported by managed finish; use a code-only managed checkout" >&2
                return 1
            fi
            if [[ -n "$dependency_source" && "${DOTFILES_GWT_LINK_DEEP_NODE_MODULES:-0}" == 1 ]]; then
                echo "gwt: --dependency-source supports root node_modules only" >&2
                return 1
            fi

            root=$(_gwt_worktrees_root) || return
            repo_root=$(_gwt_git_probe rev-parse --show-toplevel 2>/dev/null) || return 1
            repo_slug=$(_gwt_repo_slug) || return 1
            branch_slug=$(printf '%s' "$branch" | tr '/' '-' | tr -cd '[:alnum:]._-')
            [[ -z "$branch_slug" ]] && branch_slug="$branch"

            worktree_parent="$root/$repo_slug"
            worktree_path="$worktree_parent/$branch_slug"

            if [[ -n "$route_record" ]]; then
                route_tip=$(_gwt_storage check-route --record "$route_record" --repo "$repo_root" --branch "$branch") || return
            fi

            if [[ -e "$worktree_path" || -L "$worktree_path" ]]; then
                if [[ -n "$route_record" ]]; then
                    echo "gwt: routed destination appeared; existing worktree retained" >&2
                    return 1
                fi
                local existing_path existing_branch
                if [[ "$finish_managed" == true ]]; then
                    echo "gwt: --finish-managed only enrolls a newly created worktree; existing path retained" >&2
                    return 1
                fi
                if [[ ! -d "$worktree_path" ]]; then
                    echo "gwt: existing worktree path is not a directory: $worktree_path" >&2
                    return 1
                fi
                existing_path=$(_gwt_registered_worktree_path "$repo_root" "$worktree_path" 2>/dev/null) || {
                    echo "gwt: refusing existing path not registered to this repository: $worktree_path" >&2
                    return 1
                }
                existing_branch=$(_gwt_worktree_branch_label "$existing_path")
                if [[ "$existing_branch" != "$branch" ]]; then
                    echo "gwt: existing worktree branch '$existing_branch' does not match '$branch'" >&2
                    return 1
                fi
                if [[ -n "$dependency_source" ]]; then
                    binding_state=$(_gwt_explicit_dependency snapshot "$dependency_source" "$repo_root" "$existing_path") || return 1
                fi
                _gwt_bootstrap_worktree "$existing_path" validate "$dependency_source" "$binding_state" "$repo_root" "$branch" || return 1
                _gwt_claim_if_enrolled "$existing_path" || return
                echo "gwt: worktree already exists at $existing_path"
                cd "$existing_path" || return 1
                _gwt_tmux_sync_context
                return 0
            fi

            # Existing paths keep their current owner. Only new work may route.
            local selected_output selected_owner
            local -a selection
            if [[ -n "$route_record" ]]; then
                selected_owner="$repo_root"
            else
                selected_output=$(_gwt_storage route --repo "$repo_root" --branch "$branch" --start "$start_point") || return 1
                selection=("${(@f)selected_output}")
                selected_owner="${selection[1]}"
            fi
            if [[ "$selected_owner/.git" != "$(_gwt_common_dir "$repo_root")" ]]; then
                local -a routed_args
                routed_args=(new "$branch")
                [[ -n "${selection[2]:-}" ]] && routed_args+=("${selection[2]}")
                [[ -n "$profile" ]] && routed_args+=(--profile "$profile")
                [[ -n "$cow_source" ]] && routed_args+=(--cow-from "$cow_source")
                [[ "$finish_managed" == true ]] && routed_args+=(--finish-managed)
                [[ -n "$dependency_source" ]] && routed_args+=(--dependency-source "$dependency_source")
                (builtin cd -- "$selected_owner" && _gwt_routed_new "${selection[3]}" "${routed_args[@]}") || return
                repo_slug=$(_gwt_repo_slug "$selected_owner") || return 1
                worktree_path="$root/$repo_slug/$branch_slug"
                cd "$worktree_path" || return 1
                _gwt_tmux_sync_context
                return 0
            fi

            checkout_risk=$(_gwt_worktree_source_checkout_risk "$repo_root" 2>/dev/null || true)
            if [[ -n "$checkout_risk" ]]; then
                echo "gwt: refusing to create a worktree from an unsafe base repo ($checkout_risk)" >&2
                echo "gwt: repair the clone first or use a full non-promisor worktree source" >&2
                return 1
            fi

            _gwt_storage admit --repo "$selected_owner" --target "$worktree_path" || return
            mkdir -p "$worktree_parent" || return 1

            if [[ "$profile" != "full" ]]; then
                if [[ -n "$profile" ]]; then
                    use_sparse=true
                elif _gwt_sparse_default_profile "$repo_root" > /dev/null 2>&1; then
                    use_sparse=true
                fi
            fi

            # Keep full-checkout hook semantics on the original native route.
            # Sparse creation already performs its checkout as a separate step.
            if [[ -z "$share_scope" ]]; then
                if (( ${+DOTFILES_GWT_AGENT_COW} )); then
                    [[ "$DOTFILES_GWT_AGENT_COW" == 1 ]] && share_scope=agents || share_scope=0
                else
                    share_scope=all
                fi
            fi
            case "$share_scope" in
                1) share_scope=all ;;
                0|agents|all) ;;
                *) echo 'gwt: DOTFILES_GWT_COW must be 0, agents, or all' >&2; return 1 ;;
            esac
            if [[ "$share_scope" != 0 && -z "$cow_source" && ( "$share_scope" == all || ( -d "$repo_root/.agents" && ! -L "$repo_root/.agents" ) ) ]]; then
                local post_checkout_hook hooks_path
                hooks_path=$(_gwt_git_probe config --get core.hooksPath 2>/dev/null || true)
                if [[ "$use_sparse" == true || "$hooks_path" == /dev/null ]]; then
                    share_files=true
                elif [[ -z "$hooks_path" || "$hooks_path" == /* ]]; then
                    if post_checkout_hook=$(_gwt_git_probe rev-parse --path-format=absolute --git-path hooks/post-checkout 2>/dev/null) && [[ ! -x "$post_checkout_hook" ]]; then
                        share_files=true
                    fi
                fi
            fi

            if [[ -n "$dependency_source" ]]; then
                binding_state=$(_gwt_explicit_dependency snapshot "$dependency_source" "$repo_root" "$worktree_path") || return 1
            fi
            if [[ "$finish_managed" == true ]]; then
                # Historical paths cannot be enrolled again. Refuse before
                # Git creates a locked checkout that has no lifecycle owner.
                _gwt_finish_tool creation-check --worktree "$worktree_path" || return
                finish_token=$(_gwt_finish_tool creation-token) || return
                [[ "$finish_token" =~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' ]] || {
                    echo "gwt: invalid lifecycle creation token" >&2
                    return 1
                }
                add_args=(--lock --reason "gwt-finish.v2:$finish_token")
            fi
            if [[ "$use_sparse" == true || "$share_files" == true ]]; then
                add_args+=(--no-checkout)
            fi
            if [[ -n "$route_record" ]]; then
                [[ "$route_tip" == absent ]] || expected_head="$route_tip"
            elif _gwt_git_probe show-ref --verify --quiet "refs/heads/$branch"; then
                expected_head=$(_gwt_git_probe rev-parse --verify "refs/heads/$branch") || return 1
            fi
            if [[ -n "$expected_head" ]]; then
                add_args+=("$worktree_path" "$branch")
            else
                local resolved_start_point
                resolved_start_point=$(_gwt_resolve_start_point "$start_point") || return 1
                expected_head=$(_gwt_git_probe rev-parse --verify "$resolved_start_point^{commit}") || return 1
                [[ -z "$route_record" ]] || resolved_start_point="$expected_head"
                add_args+=(-b "$branch" "$worktree_path" "$resolved_start_point")
            fi
            # Ref refresh can consume capacity after the first admission.
            _gwt_storage admit --repo "$selected_owner" --target "$worktree_path" || return
            if [[ -n "$route_record" ]]; then
                _gwt_storage check-route --record "$route_record" --repo "$repo_root" --branch "$branch" >/dev/null || return
            fi
            (
                if [[ "$finish_managed" == true ]]; then umask 077; fi
                git worktree add "${add_args[@]}"
            ) || {
                # A failing post-checkout hook can leave the locked registration.
                # A path left on disk alone cannot establish who owns it.
                if [[ -n "$finish_token" && -e "$worktree_path" ]]; then
                    _gwt_creation_recovery "$worktree_path" "$finish_token"
                fi
                return 1
            }

            if [[ -n "$route_record" ]]; then
                _gwt_verify_routed_worktree "$route_record" "$repo_root" "$branch" "$worktree_path" "$expected_head" || {
                    _gwt_preserve_failed_worktree "$worktree_path" "$finish_token"
                    return 1
                }
            fi

            if [[ "$share_files" == true ]]; then
                local -a share_args
                share_args=(checkout --source "$repo_root" --target "$worktree_path" --scope "$share_scope")
                if [[ "$use_sparse" == true ]]; then
                    local share_profile="${profile:-$(_gwt_sparse_default_profile "$repo_root")}"
                    local share_profile_file
                    share_profile_file=$(_gwt_sparse_profile_file "$repo_root" "$share_profile") || {
                        _gwt_preserve_failed_worktree "$worktree_path" "$finish_token"
                        return 1
                    }
                    share_args+=(--profile-file "$share_profile_file")
                fi
                (
                    if [[ "$finish_managed" == true && "$use_sparse" == false ]]; then
                        umask 077
                    fi
                    GWT_NEW_WORKTREE="$worktree_path" _gwt_storage "${share_args[@]}"
                ) || {
                    _gwt_preserve_failed_worktree "$worktree_path" "$finish_token"
                    return 1
                }
            fi

            (
                if [[ "$finish_managed" == true && "$use_sparse" == false ]]; then
                    umask 077
                fi
                _gwt_sparse_apply_default_profile "$worktree_path" "$profile"
            ) || {
                _gwt_preserve_failed_worktree "$worktree_path" "$finish_token"
                return 1
            }
            if [[ "$use_sparse" == true || "$share_files" == true ]]; then
                (
                    if [[ "$finish_managed" == true && "$use_sparse" == false ]]; then
                        umask 077
                    fi
                    git -C "$worktree_path" checkout -f >/dev/null 2>&1 || git -C "$worktree_path" read-tree -mu HEAD
                ) || {
                    _gwt_preserve_failed_worktree "$worktree_path" "$finish_token"
                    return 1
                }
            fi
            if [[ -n "$cow_source" ]]; then
                GWT_NEW_WORKTREE="$worktree_path" _gwt_storage cow --source "$cow_source" --target "$worktree_path" || {
                    echo "gwt: CoW failed" >&2
                    _gwt_preserve_failed_worktree "$worktree_path" "$finish_token"
                    return 1
                }
            fi
            if [[ -n "$route_record" ]]; then
                _gwt_verify_routed_worktree "$route_record" "$repo_root" "$branch" "$worktree_path" "$expected_head" || {
                    _gwt_preserve_failed_worktree "$worktree_path" "$finish_token"
                    return 1
                }
            fi
            _gwt_bootstrap_worktree "$worktree_path" link "$dependency_source" "$binding_state" "$repo_root" "$branch" "$expected_head" || {
                _gwt_preserve_failed_worktree "$worktree_path" "$finish_token"
                return 1
            }
            if [[ -n "$route_record" ]]; then
                _gwt_verify_routed_worktree "$route_record" "$repo_root" "$branch" "$worktree_path" "$expected_head" || {
                    _gwt_preserve_failed_worktree "$worktree_path" "$finish_token"
                    return 1
                }
            fi
            if [[ "$finish_managed" == true ]]; then
                _gwt_finish_tool enroll --worktree "$worktree_path" --managed-root "$root" --new-token "$finish_token" || {
                    # No ledger row owns this creation lock. Release exactly it so the
                    # retained checkout is an ordinary unenrolled one, not a dead end.
                    if _gwt_finish_tool abandon-creation --worktree "$worktree_path" --creation-token "$finish_token" >/dev/null; then
                        echo "gwt: enrollment failed; creation lock released; unenrolled worktree retained at $worktree_path (ordinary gwt rm applies)" >&2
                    else
                        echo "gwt: enrollment failed; locked worktree retained at $worktree_path" >&2
                        _gwt_creation_recovery "$worktree_path" "$finish_token"
                    fi
                    return 1
                }
            fi
            cd "$worktree_path" || return 1
            _gwt_tmux_sync_context
            ;;
        cd)
            local target="${1:-}"
            local selected target_path picker_table

            if [[ -z "$target" ]]; then
                if command -v fzf > /dev/null 2>&1; then
                    picker_table=$(_gwt_fzf_table) || return
                    [[ -n "$picker_table" ]] || return 1
                    selected=$(fzf \
                        --delimiter=$'\t' \
                        --with-nth=2,3,4,5 \
                        --prompt='worktree> ' \
                        --header=$'PATH\tLAST MOD\tBRANCH\tSOURCE' <<< "$picker_table") || return 1
                    [[ -z "$selected" ]] && return 1
                    target=$(printf '%s\n' "$selected" | cut -f2)
                else
                    echo "Usage: gwt cd <branch|name|path> (install fzf for interactive picker)"
                    return 1
                fi
            fi

            if ! target_path=$(_gwt_find_path "$target"); then
                echo "gwt: no matching worktree found for '$target'"
                return 1
            fi

            _gwt_claim_if_enrolled "$target_path" || return
            cd "$target_path" || return 1
            _gwt_tmux_sync_context
            ;;
        rm|remove)
            local target=""
            local force_remove=false
            local finalized_remove=false
            local plan_submodules=false
            local sudo_holder_scan=false
            local -a discard_args
            local arg target_path main_worktree repo_root current_path worktree_status

            _gwt_require_worktree_storage || return

            while [[ $# -gt 0 ]]; do
                case "$1" in
                    --force|-f) force_remove=true ;;
                    --finalized) finalized_remove=true ;;
                    --sudo-holder-scan) sudo_holder_scan=true ;;
                    --acknowledge-device-renumbering) discard_args+=(--acknowledge-device-renumbering) ;;
                    --acknowledge-repository-rename)
                        [[ $# -ge 2 && "$2" == ?*/?*=?*/?* ]] || {
                            echo "gwt: --acknowledge-repository-rename needs <old-owner/old-name>=<new-owner/new-name>" >&2
                            return 1
                        }
                        discard_args+=(--acknowledge-repository-rename "$2")
                        shift
                        ;;
                    --discard-ignored|--preserve-ref|--keep-local-checkpoint|--plan-submodule)
                        [[ "$1" != --plan-submodule ]] || plan_submodules=true
                        [[ $# -ge 2 && -n "$2" && "$2" != -* ]] || return 1
                        discard_args+=("$1" "$2")
                        shift
                        ;;
                    -*) echo "gwt: unknown removal option: $1" >&2; return 1 ;;
                    *)
                        [[ -z "$target" ]] || { echo "gwt: remove one worktree at a time" >&2; return 1; }
                        target="$1"
                        ;;
                esac
                shift
            done
            if $finalized_remove; then
                [[ "$force_remove" == false && "$target" == /* ]] || {
                    echo "gwt: finalized removal needs one absolute path and cannot use --force" >&2
                    return 1
                }
            elif (( ${#discard_args} )); then
                echo "gwt: finalized removal options require --finalized" >&2
                return 1
            fi
            if $sudo_holder_scan && ! $finalized_remove; then
                echo "gwt: --sudo-holder-scan requires rm --finalized" >&2
                return 1
            fi

            if [[ -z "$target" ]]; then
                echo "Usage: gwt rm <branch|name|path> [--force]"
                return 1
            fi

            repo_root=$(_gwt_git_probe rev-parse --show-toplevel 2>/dev/null) || return 1
            if $finalized_remove; then
                # Finished checkouts can disappear before closeout. Match only
                # their literal registration; the native owner validates absence.
                local registered_path
                target_path=""
                while IFS= read -r registered_path; do
                    [[ "$registered_path" == "$target" ]] && target_path="$target"
                done < <(_gwt_git_probe worktree list --porcelain | awk '/^worktree / {print substr($0, 10)}')
                [[ -n "$target_path" ]] || {
                    echo "gwt: refusing path not registered to this repository: $target" >&2
                    return 1
                }
            else
                target_path=$(_gwt_find_path "$target") &&
                    target_path=$(_gwt_registered_worktree_path "$repo_root" "$target_path" 2>/dev/null) || {
                    echo "gwt: no matching registered worktree found for '$target'" >&2
                    return 1
                }
            fi
            if ! $finalized_remove; then
                _gwt_finish_tool guard --worktree "$target_path" || return
            fi
            main_worktree=$(_gwt_main_worktree_path)
            main_worktree=$(_gwt_path_cd -- "$main_worktree" 2>/dev/null && builtin pwd -P) || return 1
            if [[ "$target_path" == "$main_worktree" ]]; then
                echo "gwt: refusing to remove the main worktree ($target_path)"
                return 1
            fi

            current_path=$(builtin pwd -P) || return 1
            if [[ "$current_path/" == "$target_path/"* ]]; then
                echo "gwt: cannot remove the worktree you are currently in"
                return 1
            fi

            if $finalized_remove; then
                $sudo_holder_scan && discard_args+=(--sudo-holder-scan)
                _gwt_finish_tool remove --worktree "$target_path" --finalized "${discard_args[@]}" || return
                $plan_submodules || _gwt_tmux_sync_context
                return 0
            fi

            if ! $force_remove; then
                worktree_status=$(_gwt_git_probe -C "$target_path" status --porcelain=v1 --untracked-files=all --ignore-submodules=none) || {
                    echo "gwt: cannot verify worktree status; retained $target_path" >&2
                    return 1
                }
                if [[ -n "$worktree_status" ]]; then
                    echo "gwt: worktree has uncommitted changes. Re-run with --force to remove."
                    return 1
                fi
            fi

            if $force_remove; then
                git worktree remove --force "$target_path" || return 1
            else
                git worktree remove "$target_path" || return 1
            fi

            _gwt_tmux_sync_context
            ;;
        prune)
            _gwt_require_worktree_storage || return
            # Native registration may already be missing after partial removal.
            # The durable owner ledger, rather than that list, owns the hold.
            local prune_records prune_owner prune_orphans=false
            local -a prune_apply prune_exact
            while [[ $# -gt 0 ]]; do
                case "$1" in
                    --orphan-locks) prune_orphans=true ;;
                    --apply) prune_apply=(--apply) ;;
                    --allow-device-renumbering)
                        (( ${prune_exact[(Ie)$1]} == 0 )) || return 1
                        prune_exact+=("$1")
                        ;;
                    --path|--creation-token|--expected-head|--missing-path-id|--recovery-sha256|--prior-identity-file)
                        [[ $# -ge 2 && -n "$2" && "$2" != -* ]] || return 1
                        local option="$1"
                        [[ "$option" == --path ]] && option=--orphan-path
                        (( ${prune_exact[(Ie)$option]} == 0 )) || {
                            echo "gwt: duplicate orphan recovery option" >&2
                            return 1
                        }
                        prune_exact+=("$option" "$2")
                        shift
                        ;;
                    *) echo "Usage: gwt prune [--orphan-locks [--path <absolute-path> ...] [--apply]]" >&2; return 1 ;;
                esac
                shift
            done
            if (( ${#prune_apply} || ${#prune_exact} )) && ! $prune_orphans; then
                echo "gwt: orphan recovery options require prune --orphan-locks" >&2
                return 1
            fi
            if (( ${prune_exact[(Ie)--allow-device-renumbering]} || ${prune_exact[(Ie)--prior-identity-file]} )); then
                if (( ! ${prune_exact[(Ie)--orphan-path]} || ! ${prune_exact[(Ie)--allow-device-renumbering]} || ! ${prune_exact[(Ie)--prior-identity-file]} )); then
                    echo "gwt: device renumbering requires an exact orphan path and prior identity file" >&2
                    return 1
                fi
            fi
            prune_records=$(_gwt_git_probe worktree list --porcelain) || return
            prune_owner="${${(@f)prune_records}[1]}"
            [[ "$prune_owner" == 'worktree '* ]] || return 1
            if $prune_orphans; then
                # Only missing gwt-locked registrations with no lifecycle record;
                # dry-run unless --apply. Branches are never deleted.
                _gwt_finish_tool orphan-locks --worktree "${prune_owner#worktree }" "${prune_exact[@]}" "${prune_apply[@]}" || return
                _gwt_tmux_sync_context
                return 0
            fi
            _gwt_finish_tool guard --all --worktree "${prune_owner#worktree }" || return
            git worktree prune
            _gwt_tmux_sync_context
            ;;
        sparse)
            local sparse_action="${1:-status}"
            shift || true
            case "$sparse_action" in
                status|show)
                    _gwt_sparse_status || return 1
                    _gwt_tmux_sync_context
                    ;;
                list|profiles)
                    _gwt_sparse_list_profiles "$(_gwt_git_probe rev-parse --show-toplevel)" || return 1
                    _gwt_tmux_sync_context
                    ;;
                set)
                    [[ -n "$1" ]] || {
                        echo "Usage: gwt sparse set <profile>"
                        return 1
                    }
                    _gwt_claim_if_enrolled "$(_gwt_git_probe rev-parse --show-toplevel)" || return
                    _gwt_sparse_apply_profile "$(_gwt_git_probe rev-parse --show-toplevel)" "$1" || return 1
                    _gwt_sparse_sync_shell_env
                    _gwt_tmux_sync_context
                    ;;
                add|expand)
                    _gwt_claim_if_enrolled "$(_gwt_git_probe rev-parse --show-toplevel)" || return
                    _gwt_sparse_add_paths "$(_gwt_git_probe rev-parse --show-toplevel)" "$@" || return 1
                    _gwt_sparse_sync_shell_env
                    _gwt_tmux_sync_context
                    ;;
                full|disable)
                    _gwt_claim_if_enrolled "$(_gwt_git_probe rev-parse --show-toplevel)" || return
                    _gwt_sparse_apply_profile "$(_gwt_git_probe rev-parse --show-toplevel)" "full" || return 1
                    _gwt_sparse_sync_shell_env
                    _gwt_tmux_sync_context
                    ;;
                *)
                    echo "Usage: gwt sparse <status|list|set|add|full>"
                    return 1
                    ;;
            esac
            ;;
        *)
            echo "gwt: unknown command '$subcommand' (run 'gwt help')"
            return 1
            ;;
    esac
}
