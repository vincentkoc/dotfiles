#!/usr/bin/env zsh
set -euo pipefail

root="${0:A:h:h}"
temporary="$(mktemp -d)"
trap 'rm -rf "$temporary"' EXIT

home="$temporary/home"
repo="$temporary/repo"
fixture="$temporary/gwt-fixture"
gwt_source="$fixture/functions/gwt/gwt.zsh"
maintainer="$fixture/bin/agent-worktree-ops/agent-worktree-maintain"
storage_guard="$fixture/bin/agent-worktree-ops/worktree-storage-guard"
fake_bin="$temporary/bin"
broken_bin="$temporary/broken-bin"
mkdir -p "$home" "$repo" "${gwt_source:h}" "${maintainer:h}" "$fake_bin" "$broken_bin"
cp "$root/functions/gwt/gwt.zsh" "$gwt_source"

printf '#!/bin/sh\nexit 73\n' >"$broken_bin/cat"
chmod +x "$broken_bin/cat"

cat >"$maintainer" <<'EOF'
#!/bin/sh
printf '%s\n' "$*" >>"$TEST_MAINTAIN_LOG"
EOF
chmod +x "$maintainer"

real_git="$(command -v git)"
export TEST_REAL_GIT="$real_git"
export TEST_GIT_PATH="$PATH"
export TEST_GIT_LOG="$temporary/git.log"
export TEST_MAINTAIN_LOG="$temporary/maintain.log"
export TEST_STORAGE_LOG="$temporary/storage.log"
export TEST_TT_LOG="$temporary/tt.log"
cat >"$fake_bin/git" <<'EOF'
#!/bin/sh
printf '%s\n' "$*" >>"$TEST_GIT_LOG"
# A Git shim may discover its backend on PATH. Keep it out of this recorder.
export PATH="$TEST_GIT_PATH"
exec "$TEST_REAL_GIT" "$@"
EOF
cat >"$fake_bin/tt" <<'EOF'
#!/bin/sh
printf '%s\n' "$*" >>"$TEST_TT_LOG"
EOF
chmod +x "$fake_bin/git" "$fake_bin/tt"
cat >"$storage_guard" <<'EOF'
#!/bin/sh
printf '%s\n' "$*" >>"$TEST_STORAGE_LOG"
EOF
chmod +x "$storage_guard"

git init -b main "$repo" >/dev/null
git -C "$repo" config user.name "GWT Help Test"
git -C "$repo" config user.email "gwt-help@example.test"
print fixture >"$repo/README.md"
git -C "$repo" add README.md
git -C "$repo" commit -m fixture >/dev/null

tree_snapshot() {
  python3 - "$1" <<'PY'
import hashlib
import json
import os
import stat
import sys
from pathlib import Path

root = Path(sys.argv[1])
snapshot = {}
for path in [root, *sorted(root.rglob("*"))]:
    details = path.lstat()
    if path.is_symlink():
        kind = "symlink"
        content = os.readlink(path).encode()
    elif path.is_dir():
        kind = "directory"
        content = b""
    else:
        kind = "file"
        content = path.read_bytes()
    relative = "." if path == root else str(path.relative_to(root))
    snapshot[relative] = {
        "type": kind,
        "mode": stat.S_IMODE(details.st_mode),
        "size": details.st_size,
        "mtime_ns": details.st_mtime_ns,
        "sha256": hashlib.sha256(content).hexdigest(),
    }
print(json.dumps(snapshot, sort_keys=True, separators=(",", ":")))
PY
}

typeset -a cases
cases=(
  'empty|'
  'help|help'
  'aliased-help|help'
  'aliased-new|new --help'
  'top-short|-h'
  'top-long|--help'
  'help-short|help -h'
  'help-long|help --help'
  'help-help|help help'
  'root|root --help'
  'root-explain|root --explain --help'
  'clone|clone https://example.invalid/repo.git clone-dest --help'
  'ls|ls --help'
  'list-alias|list -h'
  'audit|audit --help'
  'pack-audit|pack-audit --help'
  'clean|clean -h'
  'new|new help-branch --help'
  'add-alias|add help-branch -h'
  'new-managed|new help-branch --finish-managed --help'
  'add-managed|add help-branch --finish-managed -h'
  'new-selector|new help-branch --dependency-source /fixture/install --help'
  'add-selector|add help-branch --dependency-source /fixture/install -h'
  'missing-selector|new help-branch --dependency-source --help'
  'duplicate-selector|add help-branch --dependency-source relative --dependency-source --help'
  'malformed-selector|new help-branch --dependency-source=relative --help'
  'cd|cd remove-me --help'
  'rm|rm remove-me -h'
  'remove-alias|remove remove-me --help'
  'prune|prune -h'
  'rm-rename|rm /fixture --finalized --acknowledge-repository-rename a/b=c/d --help'
  'rm-preserve-ref|rm /fixture --finalized --preserve-ref refs/heads/branch --help'
  'cancel-rename|cancel --reason r --acknowledge-repository-rename a/b=c/d -h'
  'prune-orphans|prune --orphan-locks --help'
  'prune-orphans-apply|prune --orphan-locks --apply -h'
  'sparse|sparse --help'
  'sparse-status|sparse status --help'
  'sparse-show-alias|sparse show -h'
  'sparse-list|sparse list --help'
  'sparse-profiles-alias|sparse profiles -h'
  'sparse-set|sparse set profile --help'
  'sparse-add|sparse add path -h'
  'sparse-expand-alias|sparse expand path --help'
  'sparse-full|sparse full --help'
  'sparse-disable-alias|sparse disable -h'
)

repo_before="$(tree_snapshot "$repo")"
home_before="$(tree_snapshot "$home")"
reference_output="$temporary/reference.out"
for test_case in "${cases[@]}"; do
  label="${test_case%%|*}"
  invocation="${test_case#*|}"
  output="$temporary/$label.out"

  PATH="$fake_bin:$PATH" \
  HOME="$home" \
  TMUX=test \
  zsh -f -c '
    # .zshrc loads aliases before the GWT functions are parsed.
    if [[ "$4" == aliased-* ]]; then
      cat() { return 71; }
      bat() { return 72; }
      alias cat="bat --paging=never"
    fi
    source "$1"
    cd "$2"
    before="$PWD"
    gwt ${(z)3} || exit $?
    if [[ "$4" == aliased-* ]]; then
      PATH="$5:$PATH" gwt ${(z)3} >/dev/null
      [[ $? == 73 ]] || exit 1
    fi
    [[ "$PWD" == "$before" ]]
  ' zsh "$gwt_source" "$repo" "$invocation" "$label" "$broken_bin" >"$output"

  grep -Fq 'Usage: gwt <command> [args]' "$output"
  grep -Fq 'gwt root [--explain]' "$output"
  grep -Fq 'gwt new <branch> [start-point] [--finish-managed]  Create/add' "$output"
  grep -Fq 'gwt new <branch> [start-point] [--profile <name>|--full] [--finish-managed]' "$output"
  grep -Fq 'Select --finish-managed for new personal tasks and qualified managed closeout.' "$output"
  grep -Fq 'Verify returned worktree, owners and retirement_state=enrolled.' "$output"
  grep -Fq 'Enrollment is optional and creation-only. Never retrofit existing trees.' "$output"
  grep -Fq -- '--dependency-source <absolute-install-root>' "$output"
  grep -Fq 'gwt pack-audit [--pack <name>] [--json]' "$output"
  grep -Fq -- 'gwt prune --orphan-locks [--apply]' "$output"
  grep -Fq -- '--acknowledge-repository-rename <old>=<new>' "$output"
  grep -Fq -- '--preserve-ref refs/heads/<branch>' "$output"
  grep -Fq -- '--stack-parent <URL>' "$output"
  if [[ -e "$reference_output" ]]; then
    cmp -s "$reference_output" "$output"
  else
    cp "$output" "$reference_output"
  fi
  [[ "$repo_before" == "$(tree_snapshot "$repo")" ]]
  [[ "$home_before" == "$(tree_snapshot "$home")" ]]
  [[ ! -e "$TEST_GIT_LOG" ]]
  [[ ! -e "$TEST_MAINTAIN_LOG" ]]
  [[ ! -e "$TEST_STORAGE_LOG" ]]
  [[ ! -e "$TEST_TT_LOG" ]]
done

if PATH="$fake_bin:$PATH" \
  HOME="$home" \
  TMUX=test \
  zsh -f -c '
    source "$1"
    cd "$2"
    before="$PWD"
    if gwt unknown-command; then
      exit 1
    fi
    [[ "$PWD" == "$before" ]]
  ' zsh "$gwt_source" "$repo" >"$temporary/unknown.out" 2>&1; then
  :
else
  print -u2 'unknown command compatibility check failed'
  exit 1
fi
grep -Fxq "gwt: unknown command 'unknown-command' (run 'gwt help')" \
  "$temporary/unknown.out"
grep -Fxq 'rev-parse --is-inside-work-tree' "$TEST_GIT_LOG"
[[ "$repo_before" == "$(tree_snapshot "$repo")" ]]
[[ "$home_before" == "$(tree_snapshot "$home")" ]]
[[ ! -e "$TEST_MAINTAIN_LOG" ]]
[[ ! -e "$TEST_TT_LOG" ]]

typeset -a invalid_new_cases
invalid_new_cases=(
  'new-missing-branch|new'
  'new-extra-positional|new help-branch main extra'
  'add-managed-missing-branch|add --finish-managed'
  'add-managed-extra-positional|add help-branch main extra --finish-managed'
)
for test_case in "${invalid_new_cases[@]}"; do
  label="${test_case%%|*}"
  invocation="${test_case#*|}"
  output="$temporary/$label.out"
  PATH="$fake_bin:$PATH" HOME="$home" TMUX=test \
    zsh -f -c '
      source "$1"
      cd "$2"
      before="$PWD"
      gwt ${(z)3}
      gwt_status=$?
      [[ "$gwt_status" -eq 1 && "$PWD" == "$before" ]]
    ' zsh "$gwt_source" "$repo" "$invocation" >"$output" 2>"$output.err"
  [[ "$(cat "$output")" == 'Usage: gwt new <branch> [start-point] [--profile <name>|--full] [--finish-managed]' ]]
  [[ ! -s "$output.err" ]]
  [[ "$repo_before" == "$(tree_snapshot "$repo")" ]]
  [[ "$home_before" == "$(tree_snapshot "$home")" ]]
  [[ ! -e "$TEST_MAINTAIN_LOG" ]]
  [[ ! -e "$TEST_TT_LOG" ]]
done
[[ "$(wc -l <"$TEST_STORAGE_LOG")" -eq 4 ]]
[[ "$(wc -l <"$TEST_GIT_LOG")" -eq 5 ]]
[[ "$(grep -Fxc 'rev-parse --is-inside-work-tree' "$TEST_GIT_LOG")" -eq 5 ]]

print 'gwt help tests passed'
