#!/bin/bash
# shellcheck disable=SC2016 # The child shell expands its own positional arguments.
set -eu

repo="$(cd -P -- "${BASH_SOURCE[0]%/*}/.." && pwd)"
fixture="$(mktemp -d)"
trap 'rm -rf "$fixture"' EXIT
home="$fixture/operator home"
bin="$home/bin"
registered="$home/.local/bin/clawsweeper"
shim="$bin/clawsweeper-macos/clawsweeper"
profile="$home/.codex"
standalone="$profile/packages/standalone"
mkdir -p "$bin/clawsweeper-macos" "${registered%/*}" "$fixture/projected"
ln -s "$repo/bin/codex" "$bin/codex"
ln -s "$repo/bin/clawsweeper-macos/clawsweeper" "$shim"
# Force Darwin's wrapper branch in the Linux regression job as well.
printf '#!/bin/sh\nprintf "Darwin\\n"\n' >"$bin/uname"
chmod +x "$bin/uname"

for release in A B; do
  mkdir -p "$standalone/releases/$release/bin"
  cat >"$standalone/releases/$release/bin/codex" <<'NATIVE'
#!/bin/bash
printf '%s' "${0%/bin/codex}"
printf '[%s]' "$@"
printf '\n'
NATIVE
  chmod +x "$standalone/releases/$release/bin/codex"
done
ln -s releases/A "$standalone/current"
cat >"$registered" <<'CLI'
#!/bin/bash
set -eu
case "$1" in
  --help|--version) printf 'metadata %s\n' "$1" ;;
  other) exit 63 ;;
  raw)
    [[ -z "${DOTFILES_CODEX_REVIEW_BINARY+x}" ]]
    exec "$CODEX_BIN" "$@"
    ;;
  *)
    [[ "$CODEX_BIN_ARGS" == '["--constrained-network"]' ]]
    launcher="${CODEX_BIN:-codex}"
    if [[ -n "${TARGET_DIR:-}" ]]; then cd "$TARGET_DIR"; fi
    "$launcher" --version
    if [[ "${ROTATE:-}" == yes ]]; then
      rm "$CODEX_HOME/packages/standalone/current"
      ln -s releases/B "$CODEX_HOME/packages/standalone/current"
    fi
    CODEX_HOME="$PROJECTED" "$launcher" --constrained-network "$@"
    ;;
esac
CLI
chmod +x "$registered"
cp "$standalone/releases/B/bin/codex" "$home/raw"

run() {
  env -i HOME="$home" CODEX_HOME="${PROFILE_HOME:-$profile}" CODEX_BIN="${CHOICE-$bin/codex}" \
    CODEX_BIN_ARGS='["--constrained-network"]' PROJECTED="$fixture/projected" \
    DOTFILES_CODEX_REVIEW_BINARY="$fixture/checkout/bin/codex" \
    TARGET_DIR="${TARGET_DIR:-}" PATH_ONLY="${PATH_ONLY:-}" ROTATE="${ROTATE:-}" PATH=/usr/bin:/bin /bin/bash -c '
      OSTYPE=darwin
      source "$1/.exports"
      source "$1/.exports"
      [[ "$(command -v clawsweeper)" == "$HOME/bin/clawsweeper-macos/clawsweeper" ]] || exit 88
      if [[ "$PATH_ONLY" == yes ]]; then unset CODEX_BIN; fi
      shift
      exec clawsweeper "$@"
    ' fixture "$repo" "$@"
}

# The same native release answers settings and review even when current moves.
# A later invocation resolves the newly selected release.
release_a="$(cd -P "$standalone/releases/A" && pwd)"
release_b="${release_a%/*}/B"
expected() {
  printf '%s[--version]\n%s[--disable][unbounded_connection_retries][%s][][two words]\n' \
    "$1" "$1" "$2"
}
[[ "$(ROTATE=yes run review '' 'two words')" == "$(expected "$release_a" review)" ]]
[[ "$(PATH_ONLY=yes run --base '' 'two words')" == "$(expected "$release_b" --base)" ]]
mkdir -p "$fixture/target"
[[ "$(TARGET_DIR="$fixture/target" CHOICE='../operator home/bin/codex' run review '' 'two words')" == "$(expected "$release_b" review)" ]]
[[ "$(CHOICE="$home/raw" run raw 'two words')" == "$home/raw[raw][two words]" ]]
# With an empty preference .exports selects the native CLI before dispatch.
[[ "$(CHOICE='' run raw)" == "$standalone/current[raw]" ]]
PROFILE_HOME="$fixture/missing" run --help >"$fixture/out" 2>"$fixture/err"
[[ ! -s "$fixture/err" && "$(cat "$fixture/out")" == 'metadata --help' ]]

# A reviewed executable cannot supply the release, directly or via a symlink.
mkdir -p "$fixture/checkout/bin"
printf '#!/bin/sh\ntouch "%s"\n' "$fixture/candidate-ran" >"$fixture/checkout/bin/codex"
chmod +x "$fixture/checkout/bin/codex"
for link in "$standalone/current" "$standalone/releases/B/bin/codex"; do
  rm "$link"
  if [[ "$link" == "$standalone/current" ]]; then
    ln -s "$fixture/checkout" "$link"
  else
    ln -s "$fixture/checkout/bin/codex" "$link"
  fi
  status=0
  run review >"$fixture/out" 2>"$fixture/err" || status=$?
  [[ $status == 127 && ! -e "$fixture/candidate-ran" ]]
  [[ "$(run --help)" == 'metadata --help' && "$(run --version)" == 'metadata --version' ]]
  if [[ "$link" == "$standalone/current" ]]; then
    rm "$link"
    ln -s releases/B "$link"
  fi
done
status=0
run other || status=$?
[[ $status == 63 ]]
rm "$registered"
ln -s "$shim" "$registered"
status=0
run --help >"$fixture/out" 2>"$fixture/err" || status=$?
[[ $status == 127 ]]
grep -q 'expected the registered CLI' "$fixture/err"

# Existing Linux/WSL PATH registration still uses the installed command.
env -i HOME="$home" PATH=/usr/bin:/bin /bin/bash -c '
  OSTYPE=linux-gnu
  source "$1/.exports"
  [[ "$(command -v clawsweeper)" == "$HOME/.local/bin/clawsweeper" ]]
' fixture "$repo"

rm "$registered"
mkdir "$registered" "$fixture/alternate"
cp "$home/raw" "$fixture/alternate/clawsweeper"
env -i HOME="$home" PATH="$fixture/alternate:/usr/bin:/bin" /bin/bash -c '
  OSTYPE=darwin
  source "$1/.exports"
  [[ "$(command -v clawsweeper)" == "$2/clawsweeper" ]]
' fixture "$repo" "$fixture/alternate"
