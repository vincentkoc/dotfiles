#!/usr/bin/env bash
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
tt="$repo/bin/tt"
tmux_bin="${TT_TEST_REAL_TMUX_BIN:-$(command -v tmux || true)}"

if [[ -z "$tmux_bin" ]]; then
  printf 'tt_codex_snapshot_live_test=skipped (tmux unavailable)\n'
  exit 0
fi

# Use a short private path for the tmux socket on macOS.
temporary="$(mktemp -d "$HOME/.tt-snap.XXXXXX")"
socket="tt-codex-snapshot-test-$$"
wrapper="$temporary/tmux"
snapshot="$temporary/codex-cockpit.tsv"
unset TMUX TMUX_PANE SSH_AUTH_SOCK SSH_AGENT_PID BASH_ENV ENV CODEX_HOME
export HOME="$temporary/home" XDG_CONFIG_HOME="$temporary/config"
export XDG_STATE_HOME="$temporary/state" TMUX_TMPDIR="$temporary/sockets"
export TT_TMUX_BIN="$wrapper" TT_LOGIN_SHELL=/bin/sh
export TT_SNAPSHOT_HISTORY_MAX=-1
export TT_TEST_STOP="$temporary/stop"
work="$temporary/work"
mkdir -p "$HOME" "$TMUX_TMPDIR" "$work"
chmod 700 "$TMUX_TMPDIR"
stop="$TT_TEST_STOP"

cleanup() {
  touch "$stop"
  for _ in {1..100}; do
    "$tmux_bin" -L "$socket" list-sessions >/dev/null 2>&1 || break
    sleep 0.1
  done
  if "$tmux_bin" -L "$socket" list-sessions >/dev/null 2>&1; then
    printf 'fixture did not exit after its stop file\n' >&2
    return 1
  fi
  rm -rf "$temporary"
}
trap cleanup EXIT

cat >"$wrapper" <<SH
#!/usr/bin/env bash
exec $(printf '%q' "$tmux_bin") -L $(printf '%q' "$socket") -f /dev/null "\$@"
SH
chmod +x "$wrapper"

printf 'set -g base-index 1\nset -g pane-base-index 1\n' >"$temporary/tmux.conf"
"$tmux_bin" -L "$socket" -f "$temporary/tmux.conf" new-session -d -s snapshot-test -c "$work" \
  /bin/sh -c 'while [ ! -f "$1" ]; do sleep 0.1; done' sh "$stop"
"$wrapper" set-option -t snapshot-test @tt_profile studio
"$wrapper" split-window -t snapshot-test -c "$work" \
  /bin/sh -c 'while [ ! -f "$1" ]; do sleep 0.1; done' sh "$stop"
first="snapshot-test:1.1"
second="snapshot-test:1.2"
"$wrapper" select-pane -t "$first" -T 'agent working'
"$wrapper" set-option -pt "$first" @tt_base_title 0
"$wrapper" set-option -pt "$second" @tt_base_title $'review\t日本語\nrelease\rproof\034end\177 '

"$tt" titles on snapshot-test:1
border="$("$wrapper" show-option -wv -t snapshot-test:1 pane-border-format)"
[[ "$("$wrapper" display-message -p -t "$first" "$border")" == *' 0 ' ]]

"$repo/bin/tt-codex-snapshot-writer" --autosave "$snapshot"
awk -F '\t' -v first="$first" -v second="$second" '!/^#/ && NF {
  if (NF != 10 || $2 != "shell" || $9 != "shell" || $10 != "") exit 1
  if ($1 == first && $4 == "0") a++
  if ($1 == second && $4 == "review 日本語 release proof end  ") b++
  n++
} END { if (n != 2 || a != 1 || b != 1) exit 1 }' "$snapshot"
history=("$XDG_STATE_HOME"/tt/history/codex-cockpit/*.tsv)
cmp "$snapshot" "${history[0]}"
agent_snapshot="$XDG_STATE_HOME/tt/agent-cockpit.tsv"
grep -Fxq $'snapshot-test\t1\t'"$work"$'\t0\t' "$agent_snapshot"
grep -Fxq $'snapshot-test\t2\t'"$work"$'\treview 日本語 release proof end  \t' "$agent_snapshot"

printf 'snapshot-test\t1\t%s\tstale seed\t\n' "$work" >"$temporary/seed.tsv"
export TT_AGENT_COCKPIT_MANIFEST="$temporary/seed.tsv"
"$wrapper" set-option -pu -t "$first" @tt_base_title
literal='literal #{pane_id} #S 日本語'
"$tt" title "$second" "$literal"$'\tproof'
[[ "$("$wrapper" display-message -p -t "$second" '#{pane_title}')" == "$literal proof" ]]
grep -Fxq $'snapshot-test\t1\t'"$work"$'\tagent working\t' "$agent_snapshot"
saved="$XDG_STATE_HOME/tt/codex-cockpit.tsv"
grep -Fq "$second"$'\tshell\t'"$work"$'\t'"$literal proof"$'\t' "$saved"
"$tt" codex-snapshot "$snapshot" --quiet
awk -F '\t' -v first="$first" -v second="$second" -v title="$literal proof" '
  $1 == first && $4 == "agent working" { a++ }
  $1 == second && $4 == title { b++ }
  END { if (a != 1 || b != 1) exit 1 }' "$snapshot"

# Restore from the saved manifest in this fixture server under a fresh name.
awk -F '\t' 'BEGIN { OFS = "\t" } !/^#/ { $1 = "title-restore"; print }' \
  "$agent_snapshot" >"$temporary/restore.tsv"
cat >"$temporary/login-shell" <<'SH'
#!/bin/sh
set -eu
while [ ! -f "$TT_TEST_STOP" ]; do sleep 0.1; done
SH
chmod +x "$temporary/login-shell"
TT_ISOLATED_FIXTURE=1 TT_LOGIN_SHELL="$temporary/login-shell" \
  "$repo/bin/tt-codex-snapshot-writer" --recover-cold agents "$temporary/restore.tsv" title-restore 1 \
  >"$temporary/restore-proof.json"
[[ "$("$wrapper" display-message -p -t title-restore:1.2 '#{@tt_base_title}')" == "$literal proof" ]]
[[ "$("$wrapper" display-message -p -t title-restore:1.2 '#{pane_title}')" == "$literal proof" ]]

printf 'tt_codex_snapshot_live_test=passed\n'
