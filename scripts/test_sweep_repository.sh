#!/usr/bin/env bash
set -Eeuo pipefail

source_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
script="$source_root/scripts/sweep_repository.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/bin"

# gh stand-in: logs "gh <args>" and answers from files in $MOCK_GH_DIR, already
# shaped the way the script's --jq filters print them.
cat >"$tmp/bin/gh" <<'EOF'
#!/usr/bin/env bash
set -Eeuo pipefail
dir=${MOCK_GH_DIR:?}
printf 'gh %s\n' "$*" >>"$dir/log"
case "$*" in
  "api repos/o/r --jq .default_branch") echo main ;;
  "api repos/o/r/pulls?"*) cat "$dir/prs" ;;
  "api repos/o/r/branches?"*) cat "$dir/branches" ;;
  "api -X DELETE repos/o/r/git/refs/heads/"*)
    [[ ${4#repos/o/r/git/refs/heads/} != "$(cat "$dir/refuse_delete" 2>/dev/null)" ]]
    ;;
  *)
    echo "unexpected gh call: $*" >&2
    exit 64
    ;;
esac
EOF
chmod +x "$tmp/bin/gh"

export PATH="$tmp/bin:$PATH"
export GH_REPO=o/r

fail() {
  printf 'FAIL [%s]: %s\n' "$case_name" "$*" >&2
  for file in log out err summary; do
    if [[ -f $MOCK_GH_DIR/$file ]]; then printf -- '--- %s\n' "$file" >&2; cat "$MOCK_GH_DIR/$file" >&2; fi
  done
  exit 1
}
start() {
  case_name=$1
  export MOCK_GH_DIR="$tmp/$1"
  export GITHUB_STEP_SUMMARY="$MOCK_GH_DIR/summary"
  mkdir -p "$MOCK_GH_DIR"
  : >"$MOCK_GH_DIR/log"
}
sweep() { bash "$script" "$@" >"$MOCK_GH_DIR/out" 2>"$MOCK_GH_DIR/err"; }
has() { grep -qF -- "$2" "$MOCK_GH_DIR/$1" || fail "$1 lacks: $2"; }
lacks() { ! grep -qF -- "$2" "$MOCK_GH_DIR/$1" 2>/dev/null || fail "$1 has: $2"; }

start deletes_only_branches_of_finished_prs
printf '%s\n' \
  $'closed\tmerged-fix\tsha1\tmain\to/r' \
  $'closed\tclosed-idea\tsha2\tmain\to/r' \
  $'open\tactive\tsha3\tmain\to/r' \
  $'open\tfeature-x\tsha4\tstack-base\to/r' \
  $'closed\tstack-base\tsha5\tmain\to/r' \
  $'closed\tmoved-on\tsha6\tmain\to/r' \
  $'closed\tforked\tsha7\tmain\tfork/r' \
  $'closed\tmain\tsha8\tother\to/r' \
  $'closed\tlocked\tsha9\tmain\to/r' >"$MOCK_GH_DIR/prs"
printf '%s\n' \
  $'main\tsha8\tfalse' \
  $'merged-fix\tsha1\tfalse' \
  $'closed-idea\tsha2\tfalse' \
  $'active\tsha3\tfalse' \
  $'feature-x\tsha4\tfalse' \
  $'stack-base\tsha5\tfalse' \
  $'moved-on\tsha6-newer\tfalse' \
  $'forked\tsha7\tfalse' \
  $'kb-refresh/sha-abc\tshaX\tfalse' \
  $'locked\tsha9\ttrue' >"$MOCK_GH_DIR/branches"
sweep merged-branches || fail "exit $?"
[[ $(grep -c 'api -X DELETE' "$MOCK_GH_DIR/log") == 2 ]] || fail "deleted other than 2 branches"
has log 'gh api -X DELETE repos/o/r/git/refs/heads/merged-fix'
has log 'gh api -X DELETE repos/o/r/git/refs/heads/closed-idea'
has summary 'Deleted 2 branch(es) of merged or closed pull requests.'

start keeps_the_default_branch
# Its pull request is closed and no open one targets it, but it is the default branch.
printf 'closed\tmain\tsha8\tother\to/r\n' >"$MOCK_GH_DIR/prs"
printf 'main\tsha8\tfalse\n' >"$MOCK_GH_DIR/branches"
sweep merged-branches || fail "exit $?"
lacks log 'DELETE'

start keeps_a_branch_whose_name_needs_encoding
printf 'closed\todd#name\tsha1\tmain\to/r\n' >"$MOCK_GH_DIR/prs"
printf 'odd#name\tsha1\tfalse\n' >"$MOCK_GH_DIR/branches"
sweep merged-branches || fail "exit $?"
lacks log 'DELETE'
has err "Not deleting branch 'odd#name'"

start fails_after_trying_every_branch
printf '%s\n' $'closed\tfirst\tsha1\tmain\to/r' $'closed\tsecond\tsha2\tmain\to/r' >"$MOCK_GH_DIR/prs"
printf '%s\n' $'first\tsha1\tfalse' $'second\tsha2\tfalse' >"$MOCK_GH_DIR/branches"
echo first >"$MOCK_GH_DIR/refuse_delete"
if sweep merged-branches; then fail "a failed deletion must fail the run"; fi
has err "::error::Couldn't delete branch 'first'."
has log 'gh api -X DELETE repos/o/r/git/refs/heads/second'
has summary 'Deleted 1 branch(es)'

start rejects_bad_usage
if sweep; then fail "accepted no command"; fi
has err 'usage:'

printf 'repository sweep tests passed\n'
