#!/usr/bin/env bash
# shellcheck disable=SC2016 # backticks in single quotes are Markdown code spans
set -Eeuo pipefail

source_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
script="$source_root/scripts/confirm_automation_pr.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/bin"

# gh stand-in: logs "gh <args>", keeps comment bodies, and answers from files in
# $MOCK_GH_DIR, already shaped the way the script's --jq filters print them.
# Each pull request query takes the next line of `pr`; the last line repeats.
cat >"$tmp/bin/gh" <<'EOF'
#!/usr/bin/env bash
set -Eeuo pipefail
dir=${MOCK_GH_DIR:?}
printf 'gh %s\n' "$*" >>"$dir/log"
case "$*" in
  "api repos/o/r/compare/"*patch*) cat "$dir/patch" ;;
  "api repos/o/r/compare/"*) cat "$dir/files" ;;
  "api repos/o/r/pulls/7 --jq .body"*) cat "$dir/body" 2>/dev/null || true ;;
  "api repos/o/r/pulls/7 "*)
    head -n 1 "$dir/pr"
    if (($(wc -l <"$dir/pr") > 1)); then sed -i 1d "$dir/pr"; fi
    ;;
  "api repos/o/r/commits/merged1 "*) echo parent1 ;;
  "api repos/o/r/issues/"*) cat "$dir/issue_${2##*/}" ;;
  "issue close "*) [[ ! -f $dir/refuse_close ]] ;;
  "api repos/o/r/git/matching-refs/heads/"*) cat "$dir/tip" 2>/dev/null || true ;;
  "api -X DELETE repos/o/r/git/refs/heads/"*) ;;
  "pr checks"*) cat "$dir/failed" 2>/dev/null || true ;;
  "pr comment 7 --body "*) printf '%s\n' "${@: -1}" >>"$dir/comments" ;;
  "pr merge 7 --auto"*) [[ ! -f $dir/refuse_merge ]] ;;
  "pr merge 7 --disable-auto" | "workflow run kb-refresh.yml"*) ;;
  *)
    echo "unexpected gh call: $*" >&2
    exit 64
    ;;
esac
EOF
chmod +x "$tmp/bin/gh"

export PATH="$tmp/bin:$PATH"
export GH_REPO=o/r GITHUB_SERVER_URL=https://github.com GITHUB_RUN_ID=99 POLL_SECONDS=0 WAIT_MINUTES=1
export HEAD_REPO=o/r BASE_REF=main HEAD_SHA=head1 PR=7 SENDER=AhmedOsamaAli SENDER_TYPE=User
unset AUTOMATION_MAINTAINERS

old_sha=$(printf 'a%.0s' {1..64})
new_sha=$(printf 'b%.0s' {1..64})

fail() {
  printf 'FAIL [%s]: %s\n' "$case_name" "$*" >&2
  for file in log out err comments summary; do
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
kb_files() {
  printf '1\n.env.example\n' >"$MOCK_GH_DIR/files"
  printf '@@ -26,7 +26,7 @@\n KB_BUNDLE_URL=x\n-KB_BUNDLE_SHA256=%s  # integrity check\n+KB_BUNDLE_SHA256=%s  # integrity check\n ENGINE_CACHE_VOLUME=y\n' \
    "$old_sha" "$new_sha" >"$MOCK_GH_DIR/patch"
}
schema_files() {
  printf '2\nbackend/data/schema/registry/REGISTRY_REF.json\nbackend/data/schema/registry/cmd/cmd_schema.csv\n' >"$MOCK_GH_DIR/files"
}
pr_lines() { printf '%s\n' "$@" >"$MOCK_GH_DIR/pr"; }
check() {
  HEAD_REF=$1 bash "$script" check >"$MOCK_GH_DIR/out" 2>"$MOCK_GH_DIR/err"
}
merge() {
  HEAD_REF=$1 bash "$script" merge >"$MOCK_GH_DIR/out" 2>"$MOCK_GH_DIR/err"
}
has() { grep -qF -- "$2" "$MOCK_GH_DIR/$1" || fail "$1 lacks: $2"; }
lacks() { ! grep -qF -- "$2" "$MOCK_GH_DIR/$1" 2>/dev/null || fail "$1 has: $2"; }
prints() { [[ $(cat "$MOCK_GH_DIR/out") == "$1" ]] || fail "printed '$(cat "$MOCK_GH_DIR/out")', want '$1'"; }
rejects() {
  check "$1" || fail "exit $?"
  prints ''
  has summary "Not merged automatically: $2"
}

start accepts_a_kb_checksum
kb_files
check kb-refresh/sha-0123456789ab || fail "exit $?"
prints kb
has log 'gh api repos/o/r/compare/main...head1 --jq'

start accepts_a_schema_sync
schema_files
check chore/schema-registry-sync || fail "exit $?"
prints schema

start accepts_an_engine_bump
printf '3\nbackend/vendor/metaharmonizer-0.5.0-py3-none-any.whl\nbackend/vendor/metaharmonizer-0.4.1-py3-none-any.whl\nbackend/requirements.txt\n' >"$MOCK_GH_DIR/files"
check engine-bump/0123456789ab || fail "exit $?"
prints engine

start accepts_maintainers_from_the_variable_in_any_case
schema_files
SENDER=Alice AUTOMATION_MAINTAINERS='@bob, alice' check chore/schema-registry-sync || fail "exit $?"
prints schema

start rejects_a_fork
schema_files
HEAD_REPO=fork/r rejects chore/schema-registry-sync 'it comes from a fork'

start rejects_a_bot_sender
schema_files
SENDER_TYPE=Bot rejects chore/schema-registry-sync '@AhmedOsamaAli opened it, and only a person can confirm'

start rejects_a_sender_who_is_not_a_maintainer
schema_files
SENDER=someone rejects chore/schema-registry-sync '@someone opened it, and only AUTOMATION_MAINTAINERS confirm'

start rejects_other_branches
schema_files
rejects feature/kb-refresh '`feature/kb-refresh` isn'"'"'t an automation branch'
lacks log 'gh api'

start rejects_an_extra_file
printf '2\nbackend/data/schema/registry/cmd/cmd_schema.csv\n.github/workflows/ci.yml\n' >"$MOCK_GH_DIR/files"
rejects chore/schema-registry-sync 'it changes `.github/workflows/ci.yml`'

start rejects_a_rename_from_elsewhere
printf '1\nbackend/vendor/ENGINE_REF\nbackend/app/main.py\n' >"$MOCK_GH_DIR/files"
rejects engine-bump/0123456789ab 'it changes `backend/app/main.py`'

start rejects_a_kb_patch_that_changes_another_line
kb_files
printf -- '-KB_BUNDLE_URL=x\n+KB_BUNDLE_URL=https://evil.example/kb.tar.gz\n' >>"$MOCK_GH_DIR/patch"
rejects kb-refresh/sha-0123456789ab 'it changes more of `.env.example` than the `KB_BUNDLE_SHA256=` line'

start merges_a_kb_update_when_its_checks_pass
kb_files
pr_lines 'open false - blocked false head1 -' 'open false - blocked false head1 -' 'open false - blocked true head1 -' \
  'closed true github-actions[bot] clean true head1 merged1'
merge kb-refresh/sha-0123456789ab || fail "exit $?"
has log 'gh pr merge 7 --auto --squash --delete-branch --match-head-commit head1'
has comments 'Auto-merge is on: this pull request merges itself when the required checks pass. Production then switches to the new knowledge base within about an hour, with no deploy.'
lacks comments '@AhmedOsamaAli'
lacks log 'workflow run'
has summary 'Merged as merged1 by @github-actions[bot].'

start starts_the_kb_refresh_after_a_schema_auto_merge
schema_files
pr_lines 'open false - blocked true head1 -' 'closed true github-actions[bot] clean true head1 merged1'
merge chore/schema-registry-sync || fail "exit $?"
lacks log 'gh pr merge 7 --auto'
has log 'gh workflow run kb-refresh.yml --ref main -f compare_to=parent1'
has summary 'Started Knowledge Base Refresh with compare_to=parent1.'

start leaves_the_refresh_to_the_push_when_a_person_merges
printf '1\nbackend/vendor/ENGINE_REF\n' >"$MOCK_GH_DIR/files"
pr_lines 'open false - blocked true head1 -' 'open false - blocked true head1 -' 'closed true AhmedOsamaAli clean true head1 merged1'
REGRESSION=success merge engine-bump/0123456789ab || fail "exit $?"
has comments 'The real-engine regression passed.'
lacks log 'workflow run'
has summary 'A person merged it, so its push to `main` starts Knowledge Base Refresh.'

start closes_the_issue_and_deletes_the_branch_after_an_auto_merge
kb_files
pr_lines 'open false - blocked true head1 -' 'closed true github-actions[bot] clean true head1 merged1'
printf 'The new knowledge base.\r\n\r\nCloses #12\r\n' >"$MOCK_GH_DIR/body"
echo open >"$MOCK_GH_DIR/issue_12"
echo head1 >"$MOCK_GH_DIR/tip"
merge kb-refresh/sha-0123456789ab || fail "exit $?"
has log 'gh issue close 12 --comment Merged in #7.'
has log 'gh api -X DELETE repos/o/r/git/refs/heads/kb-refresh/sha-0123456789ab'
has summary 'Closed #12.'
has summary 'Deleted the branch `kb-refresh/sha-0123456789ab`.'

start leaves_a_closed_issue_and_a_deleted_branch_alone
schema_files
pr_lines 'open false - blocked true head1 -' 'closed true github-actions[bot] clean true head1 merged1'
printf 'Closes #12\n' >"$MOCK_GH_DIR/body"
echo closed >"$MOCK_GH_DIR/issue_12"
merge chore/schema-registry-sync || fail "exit $?"
lacks log 'issue close'
lacks log 'DELETE'
has log 'gh workflow run kb-refresh.yml --ref main -f compare_to=parent1'

start keeps_a_branch_pushed_again_after_the_merge
schema_files
pr_lines 'open false - blocked true head1 -' 'closed true github-actions[bot] clean true head1 merged1'
echo head2 >"$MOCK_GH_DIR/tip"
merge chore/schema-registry-sync || fail "exit $?"
lacks log 'DELETE'
has summary 'Kept the branch `chore/schema-registry-sync`: it was pushed again after the merge.'

start starts_the_kb_refresh_even_when_closing_the_issue_fails
schema_files
pr_lines 'open false - blocked true head1 -' 'closed true github-actions[bot] clean true head1 merged1'
printf 'Closes #12\n' >"$MOCK_GH_DIR/body"
echo open >"$MOCK_GH_DIR/issue_12"
touch "$MOCK_GH_DIR/refuse_close"
if merge chore/schema-registry-sync; then fail "must fail when the issue stays open"; fi
has log 'gh workflow run kb-refresh.yml --ref main -f compare_to=parent1'
has summary 'Started Knowledge Base Refresh with compare_to=parent1.'
has err "::warning::Couldn't close issue #12."
has err '::error::It merged, but its issue or branch'

start stops_when_the_regression_fails
printf '1\nbackend/vendor/ENGINE_REF\n' >"$MOCK_GH_DIR/files"
pr_lines 'open false - blocked false head1 -'
if REGRESSION=failure merge engine-bump/0123456789ab; then fail "must fail when the regression failed"; fi
has comments "@AhmedOsamaAli The real-engine regression didn't pass"
has comments '[This run](https://github.com/o/r/actions/runs/99)'
lacks log 'pr merge'

start turns_on_auto_merge_for_a_branch_behind_main
kb_files
pr_lines 'open false - behind false head1 -' 'open false - behind false head1 -' 'open false - behind true head1 -' \
  'closed true github-actions[bot] clean true head1 merged1'
merge kb-refresh/sha-0123456789ab || fail "exit $?"
has log 'gh pr merge 7 --auto --squash --delete-branch --match-head-commit head1'
has comments 'Auto-merge is on'
lacks comments 'Update branch'

start pins_auto_merge_again_when_the_head_moves
schema_files
pr_lines 'open false - blocked true head1 -' 'open false - blocked true head1 -' 'open false - blocked false head2 -' \
  'closed true github-actions[bot] clean true head2 merged1'
merge chore/schema-registry-sync || fail "exit $?"
has log 'gh api repos/o/r/compare/main...head2'
has log 'gh pr merge 7 --auto --squash --delete-branch --match-head-commit head2'

start pins_again_when_the_head_moves_under_auto_merge
schema_files
pr_lines 'open false - blocked true head1 -' 'open false - blocked true head1 -' 'open false - blocked true head2 -' \
  'closed true github-actions[bot] clean true head2 merged1'
merge chore/schema-registry-sync || fail "exit $?"
has log 'gh pr merge 7 --disable-auto'
has log 'gh api repos/o/r/compare/main...head2'
has log 'gh pr merge 7 --auto --squash --delete-branch --match-head-commit head2'
[[ $(grep -c 'Auto-merge is on' "$MOCK_GH_DIR/comments") == 1 ]] || fail 'announced auto-merge more than once'

start follows_a_merge_that_lands_at_the_deadline
schema_files
pr_lines 'open false - blocked false head1 -' 'open false - blocked false head1 -' \
  'closed true github-actions[bot] clean true head1 merged1'
WAIT_MINUTES=0 merge chore/schema-registry-sync || fail "exit $?"
has log 'gh workflow run kb-refresh.yml --ref main -f compare_to=parent1'
lacks comments "hasn't merged"

start stops_when_a_required_check_fails
schema_files
pr_lines 'open false - blocked true head1 -'
echo 'Backend Tests' >"$MOCK_GH_DIR/failed"
if merge chore/schema-registry-sync; then fail "must fail when a required check failed"; fi
has log 'gh pr merge 7 --disable-auto'
has comments '@AhmedOsamaAli Required checks failed (Backend Tests), so auto-merge is off now.'

start stops_when_it_is_closed
schema_files
pr_lines 'open false - blocked true head1 -' 'closed false - blocked true head1 -'
if merge chore/schema-registry-sync; then fail "must fail when closed"; fi
has comments '@AhmedOsamaAli It was closed without merging'
lacks log 'workflow run'

start stops_when_auto_merge_is_turned_off
schema_files
pr_lines 'open false - blocked true head1 -' 'open false - blocked true head1 -' 'open false - blocked false head1 -'
if merge chore/schema-registry-sync; then fail "must fail when auto-merge is off"; fi
has comments '@AhmedOsamaAli Auto-merge was turned off'
lacks log 'pr merge 7 --auto'

start stops_after_waiting_too_long
schema_files
pr_lines 'open false - unknown false head1 -'
if WAIT_MINUTES=0 merge chore/schema-registry-sync; then fail "must fail after the wait"; fi
has comments "@AhmedOsamaAli It hasn't merged after 0 minutes"
lacks log 'disable-auto'

start stops_when_the_branch_changed
printf '2\nbackend/data/schema/registry/cmd/cmd_schema.csv\nbackend/app/main.py\n' >"$MOCK_GH_DIR/files"
pr_lines 'open false - blocked false head2 -'
if merge chore/schema-registry-sync; then fail "must fail when the branch changed"; fi
has log 'gh api repos/o/r/compare/main...head2'
has comments 'Its branch changed after it was opened, and now it changes `backend/app/main.py`'
lacks log 'pr merge'

start stops_when_auto_merge_cannot_be_turned_on
schema_files
pr_lines 'open false - blocked false head1 -'
touch "$MOCK_GH_DIR/refuse_merge"
if merge chore/schema-registry-sync; then fail "must fail when auto-merge can't be turned on"; fi
[[ $(grep -c 'pr merge 7 --auto' "$MOCK_GH_DIR/log") == 3 ]] || fail 'tried other than 3 times'
has comments "GitHub didn't turn on auto-merge"

start rejects_bad_usage
if bash "$script" >/dev/null 2>"$MOCK_GH_DIR/err"; then fail "accepted no command"; fi
has err 'usage:'

printf 'confirm automation PR tests passed\n'
