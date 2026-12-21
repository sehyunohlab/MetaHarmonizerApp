#!/usr/bin/env bash
# shellcheck disable=SC2016 # backticks in single quotes are Markdown code spans
set -Eeuo pipefail

source_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
script="$source_root/scripts/report_automatic_failure.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/bin"

# gh stand-in: logs "gh <args>", keeps issue and comment bodies, and answers
# from files in $MOCK_GH_DIR, already shaped the way the script's --jq prints them.
cat >"$tmp/bin/gh" <<'EOF'
#!/usr/bin/env bash
set -Eeuo pipefail
dir=${MOCK_GH_DIR:?}
printf 'gh %s\n' "$*" >>"$dir/log"
case "$*" in
  "issue list --state open --author github-actions[bot] "*) cat "$dir/issues" 2>/dev/null || true ;;
  "issue create --title "*)
    if [[ $* == *" --assignee "* && -f $dir/refuse_assign ]]; then exit 1; fi
    printf 'new %s: %s\n' "$4" "$6" >>"$dir/posted"
    echo https://github.com/o/r/issues/12
    ;;
  "issue comment "*)
    printf '#%s %s\n' "$3" "$5" >>"$dir/posted"
    echo "https://github.com/o/r/issues/$3#issuecomment-1"
    ;;
  *)
    echo "unexpected gh call: $*" >&2
    exit 64
    ;;
esac
EOF
chmod +x "$tmp/bin/gh"

export PATH="$tmp/bin:$PATH"
export GH_REPO=o/r WORKFLOW='Application CI' RUN_URL=https://github.com/o/r/actions/runs/5
export HEAD_SHA=0123456789abcdef0123456789abcdef01234567
unset AUTOMATION_MAINTAINERS

fail() {
  printf 'FAIL [%s]: %s\n' "$case_name" "$*" >&2
  for file in log out err posted summary; do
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
report() { bash "$script" >"$MOCK_GH_DIR/out" 2>"$MOCK_GH_DIR/err"; }
has() { grep -qF -- "$2" "$MOCK_GH_DIR/$1" || fail "$1 lacks: $2"; }
lacks() { ! grep -qF -- "$2" "$MOCK_GH_DIR/$1" 2>/dev/null || fail "$1 has: $2"; }

start opens_an_issue_for_the_first_failure
printf '3\tAutomatic run failed: Security Gates\n' >"$MOCK_GH_DIR/issues"
report || fail "exit $?"
has posted 'new Automatic run failed: Application CI: @AhmedOsamaAli The automatic run of **Application CI** on `main` failed at `0123456789ab`: https://github.com/o/r/actions/runs/5'
has posted 'Fix the cause, then close this issue.'
has log '--assignee AhmedOsamaAli'
lacks log 'issue comment'
has summary 'Reported the failed automatic run in https://github.com/o/r/issues/12.'

start comments_while_the_issue_is_open
printf '3\tAutomatic run failed: Security Gates\n9\tAutomatic run failed: Application CI\n' >"$MOCK_GH_DIR/issues"
report || fail "exit $?"
has posted '#9 @AhmedOsamaAli The automatic run of **Application CI** on `main` failed at `0123456789ab`'
lacks log 'issue create'

start opens_it_unassigned_when_assignment_fails
touch "$MOCK_GH_DIR/refuse_assign"
report || fail "exit $?"
has err "Couldn't assign AhmedOsamaAli; the issue only @mentions them."
[[ $(grep -c '^gh issue create' "$MOCK_GH_DIR/log") == 2 ]] || fail 'did not open it without the assignee'
has posted 'new Automatic run failed: Application CI: @AhmedOsamaAli The automatic run'

start mentions_the_logins_in_the_variable
AUTOMATION_MAINTAINERS='alice, @bob' report || fail "exit $?"
has log '--assignee alice,bob'
has posted ': @alice @bob The automatic run'

# Automatic Run Alert watches workflows by name: every workflow with a schedule
# is on its list, and every name on it is a workflow's. A run the automation
# starts with `gh workflow run` sends no workflow_run event, so that workflow
# has a job that reports its own failure: one that runs on failure and files
# an issue.
start every_automatic_run_reports_its_failure
workflows="$source_root/.github/workflows"
watched=$(awk '{sub(/\r$/, "")} /^    workflows:/ {list = 1; next} list && sub(/^      - /, "") {print; next} {list = 0}' \
  "$workflows/automatic-run-alert.yml")
[[ -n $watched ]] || fail 'automatic-run-alert.yml lists no workflows'
name_of() { sed -n 's/^name:[[:space:]]*//p' "$1" | tr -d "\"'\r"; }
names=''
for file in "$workflows"/*.yml "$workflows"/*.yaml; do
  [[ -f $file ]] || continue
  name=$(name_of "$file")
  names+="$name"$'\n'
  if awk '/^"?on"?:/ {on = 1; next} on && /^[^[:space:]#]/ {on = 0} on && /^  schedule:/ {found = 1} END {exit !found}' "$file"; then
    grep -qxF -- "$name" <<<"$watched" || fail "$(basename "$file") runs on a schedule, but Automatic Run Alert doesn't watch '$name'"
  fi
done
started=$(grep -ohE 'gh workflow run [A-Za-z0-9._-]+\.ya?ml' "$source_root"/scripts/*.sh "$workflows"/*.y*ml |
  awk '{print $4}' | sort -u) || fail 'found no workflow the automation starts'
while IFS= read -r file; do
  awk '{sub(/\r$/, "")} /^jobs:/ {jobs = 1; next}
    jobs && /^  [A-Za-z0-9_-]+:/ {reports = reports || (on_failure && files); on_failure = files = 0}
    jobs && /failure\(\)|needs\.\*\.result/ {on_failure = 1}
    jobs && /report_automatic_failure\.sh|gh issue create/ {files = 1}
    END {exit !(reports || (on_failure && files))}' "$workflows/$file" ||
    fail "the automation starts $file, but no job of it reports its failure"
done <<<"$started"
while IFS= read -r name; do
  grep -qxF -- "$name" <<<"$names" || fail "Automatic Run Alert watches '$name', which no workflow is named"
done <<<"$watched"

printf 'automatic failure report tests passed\n'
