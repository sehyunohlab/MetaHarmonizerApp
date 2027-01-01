#!/usr/bin/env bash
set -Eeuo pipefail

source_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
script="$source_root/scripts/tracking_issue.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/bin"

# gh stand-in: logs "gh <command>", keeps the texts it is given, and answers from
# files in $MOCK_GH_DIR, already shaped the way the script's --jq prints them.
cat >"$tmp/bin/gh" <<'EOF'
#!/usr/bin/env bash
set -Eeuo pipefail
dir=${MOCK_GH_DIR:?}
case "$*" in
  "issue list --state open --author github-actions[bot] "*) cat "$dir/issues" 2>/dev/null || true ;;
  "issue view 9 --json body --jq .body") cat "$dir/body" ;;
  "issue create --title "*)
    if [[ $* == *" --assignee "* && -f $dir/refuse_assign ]]; then exit 1; fi
    printf 'create %s [%s]\n%s\n' "$4" "${8:-}" "$6" >>"$dir/log"
    echo https://github.com/o/r/issues/12
    ;;
  "issue edit 9 --body "*) printf 'edit #9\n%s\n' "$5" >>"$dir/log" ;;
  "issue comment 9 --body "*) printf 'comment #9\n%s\n' "$5" >>"$dir/log" ;;
  "issue close 9 --comment "*) printf 'close #9: %s\n' "$5" >>"$dir/log" ;;
  *)
    echo "unexpected gh call: $*" >&2
    exit 64
    ;;
esac
EOF
chmod +x "$tmp/bin/gh"

export PATH="$tmp/bin:$PATH" GH_REPO=o/r
unset AUTOMATION_MAINTAINERS

fail() {
  printf 'FAIL [%s]: %s\n' "$case_name" "$*" >&2
  cat "$MOCK_GH_DIR"/{log,err} >&2
  exit 1
}
start() {
  case_name=$1
  export MOCK_GH_DIR="$tmp/$1" GITHUB_STEP_SUMMARY="$tmp/$1/summary"
  mkdir -p "$MOCK_GH_DIR"
  : >"$MOCK_GH_DIR/log"
  printf '3\tAnother problem\n' >"$MOCK_GH_DIR/issues"
}
is_open() {
  printf '9\tKnown problem\n' >>"$MOCK_GH_DIR/issues"
  printf '%s' "$1" >"$MOCK_GH_DIR/body"
}
track() { bash "$script" "$@" 2>"$MOCK_GH_DIR/err" || fail "exit $?"; }
logged() {
  diff -u <(printf '%s\n' "$1") "$MOCK_GH_DIR/log" >&2 || fail 'unexpected calls'
}

printf 'Two findings.\n\n| Package | Fixed in |\n| --- | --- |\n| idna | 3.7 |\n| urllib3 | 2.9 |\n\nRun 2.\n' >"$tmp/two.md"
two=$(<"$tmp/two.md")
# The same list before urllib3 was on it.
one=${two/$'\n'| urllib3 | 2.9 |/}
one=${one/Two findings/One finding}

start opens_the_issue_once_and_assigns_it
track open 'Known problem' "$tmp/two.md"
logged "create Known problem [AhmedOsamaAli]
@AhmedOsamaAli $two"

start comments_only_the_rows_that_are_new
is_open "@AhmedOsamaAli $one"
track open 'Known problem' "$tmp/two.md"
logged "edit #9
@AhmedOsamaAli $two
comment #9
@AhmedOsamaAli New in this list:

| Package | Fixed in |
| --- | --- |
| urllib3 | 2.9 |"

start rewrites_the_text_silently_when_no_row_is_new
is_open "@AhmedOsamaAli ${two/Run 2/Run 1}"
track open 'Known problem' "$tmp/two.md"
logged "edit #9
@AhmedOsamaAli $two"

start leaves_an_unchanged_issue_alone
is_open "@AhmedOsamaAli ${two//$'\n'/$'\r\n'}"
track open 'Known problem' "$tmp/two.md"
[[ ! -s $MOCK_GH_DIR/log ]] || fail 'touched an unchanged issue'

start opens_it_unassigned_when_assignment_fails
touch "$MOCK_GH_DIR/refuse_assign"
AUTOMATION_MAINTAINERS='alice, @bob' track open 'Known problem' "$tmp/two.md"
logged "create Known problem []
@alice @bob $two"
grep -qF "Couldn't assign alice bob" "$MOCK_GH_DIR/err" || fail 'no warning'

start closes_the_issue
is_open "$two"
track close 'Known problem' 'Nothing left.'
logged 'close #9: Nothing left.'

start closes_nothing_when_no_issue_is_open
track close 'Known problem' 'Nothing left.'
[[ ! -s $MOCK_GH_DIR/log ]] || fail 'touched another issue'

printf 'tracking issue tests passed\n'
