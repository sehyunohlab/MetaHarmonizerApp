#!/usr/bin/env bash
# Merge an automation pull request that a maintainer confirmed by opening it,
# then start what follows the merge. .github/workflows/automation-confirm.yml
# runs this from the base branch; the pull request's code is never checked out.
#
# Usage: confirm_automation_pr.sh check|merge
#
# check  prints the pull request's kind (kb, schema or engine) when someone in
#        AUTOMATION_MAINTAINERS opened it from this repository and its head
#        commit changes only what that automation writes. Otherwise it prints
#        nothing and says why in the step summary.
# merge  waits for the merge (at most WAIT_MINUTES, default 180). It checks the
#        head the same way and turns on squash auto-merge for exactly that
#        commit; it comments whenever the pull request needs a maintainer.
#        An auto-merge by the workflow token pushes as github-actions, which
#        starts no workflows, so after a schema or engine merge this starts
#        Knowledge Base Refresh itself. Nor does GitHub close the issue the
#        pull request's "Closes #N" line names, or delete its branch, after
#        such a merge, so this does both; if either fails, the run fails after
#        Knowledge Base Refresh has started.
#
# Environment: GH_TOKEN, GH_REPO (owner/name), HEAD_REPO, HEAD_REF, BASE_REF,
# SENDER, SENDER_TYPE and AUTOMATION_MAINTAINERS; check also HEAD_SHA; merge
# also PR and REGRESSION (the real-engine regression's result).
# shellcheck disable=SC2016 # backticks in single quotes are Markdown code spans
set -Eeuo pipefail

summary=${GITHUB_STEP_SUMMARY:-/dev/null}
maintainers=$(bash "$(dirname "${BASH_SOURCE[0]}")/automation_maintainers.sh")
mention=${maintainers:+@${maintainers// / @}}
run_url="${GITHUB_SERVER_URL:-https://github.com}/$GH_REPO/actions/runs/${GITHUB_RUN_ID:-}"

is_maintainer() {
  local login
  for login in $maintainers; do
    if [[ ${login,,} == "${1,,}" ]]; then return 0; fi
  done
  return 1
}

# Set kind to the automation whose writes are all that commit $1 changes,
# or kind to '' and why to the reason.
classify() {
  local allowed count file lines patch
  local -a changed
  kind='' why=''
  if [[ $HEAD_REPO != "$GH_REPO" ]]; then
    why='it comes from a fork'
    return
  fi
  if [[ $SENDER_TYPE != User ]]; then
    why="@$SENDER opened it, and only a person can confirm an automation pull request"
    return
  fi
  if ! is_maintainer "$SENDER"; then
    why="@$SENDER opened it, and only AUTOMATION_MAINTAINERS confirm automation pull requests"
    return
  fi
  if [[ $HEAD_REF =~ ^kb-refresh/sha-[0-9a-f]+$ ]]; then
    allowed='^\.env\.example$'
  elif [[ $HEAD_REF == chore/schema-registry-sync ]]; then
    allowed='^backend/data/schema/registry/'
  elif [[ $HEAD_REF =~ ^engine-bump/[0-9a-f]+$ ]]; then
    allowed='^(backend/vendor/|backend/requirements\.txt$)'
  else
    why="\`$HEAD_REF\` isn't an automation branch"
    return
  fi
  lines=$(gh api "repos/$GH_REPO/compare/$BASE_REF...$1" \
    --jq '.files // [] | length, (.[] | .filename, (.previous_filename // empty))')
  count=${lines%%$'\n'*}
  if ((count == 0)); then
    why='it changes no files'
    return
  fi
  if ((count >= 300)); then
    why='it changes more files than GitHub lists for a check'
    return
  fi
  while IFS= read -r file; do
    if [[ ! $file =~ $allowed ]]; then
      why="it changes \`$file\`, which its automation doesn't write"
      return
    fi
  done < <(tail -n +2 <<<"$lines")
  if [[ $HEAD_REF == kb-refresh/* ]]; then
    patch=$(gh api "repos/$GH_REPO/compare/$BASE_REF...$1" --jq '.files[0].patch // ""')
    mapfile -t changed < <(grep -E '^[-+]' <<<"$patch")
    if ((${#changed[@]} != 2)) || [[ ${changed[0]} != -KB_BUNDLE_SHA256=* ]] ||
      ! [[ ${changed[1]} =~ ^\+KB_BUNDLE_SHA256=[0-9a-f]{64}([[:space:]]|$) ]]; then
      why='it changes more of `.env.example` than the `KB_BUNDLE_SHA256=` line'
      return
    fi
    kind=kb
  elif [[ $HEAD_REF == engine-bump/* ]]; then
    kind=engine
  else
    kind=schema
  fi
}

check() {
  classify "$HEAD_SHA"
  if [[ -z $kind ]]; then
    printf 'Not merged automatically: %s.\n' "$why" | tee -a "$summary" >&2
    return
  fi
  printf 'A maintainer confirmed this %s update by opening it.\n' "$kind" >>"$summary"
  printf '%s\n' "$kind"
}

say() { gh pr comment "$PR" --body "$1" >/dev/null; }

# Tell the maintainers why the pull request won't merge itself, and fail.
stop() {
  say "$mention $1 [This run]($run_url) has the details."
  echo "::error::$1" >&2
  exit 1
}

turn_off_auto_merge() {
  [[ $auto != true ]] || gh pr merge "$PR" --disable-auto >/dev/null ||
    echo '::warning::Could not turn auto-merge off.' >&2
}

# Stop unless the current head changes only what its automation writes.
check_head() {
  if [[ $head == "$checked" ]]; then return; fi
  classify "$head"
  if [[ -z $kind ]]; then
    stop "Its branch changed after it was opened, and now $why, so it won't merge itself. Review it and merge it yourself, or close it."
  fi
  checked=$head
}

# Turn on auto-merge for exactly the current head.
turn_on_auto_merge() {
  local tries=0
  check_head
  until gh pr merge "$PR" --auto --squash --delete-branch --match-head-commit "$head"; do
    ((++tries < 3)) || stop "GitHub didn't turn on auto-merge, so this pull request won't merge itself. Merge it yourself, or close and reopen it to try again."
    sleep "$poll"
  done
  pinned=$head
}

pr_state() {
  info=$(gh api "repos/$GH_REPO/pulls/$PR" --jq '"\(.state) \(.merged) \(.merged_by.login // "-") \(.mergeable_state) \(.auto_merge != null) \(.head.sha) \(.merge_commit_sha // "-")"') &&
    read -r state merged merged_by merge_state auto head merge_sha <<<"$info"
}

# Close the issues the "Closes #N" lines name (open_automation_pr.sh writes
# one) and delete the branch if it still holds the merged head. Reports each
# step that failed, and fails if one did.
tidy_up() {
  local body number issue_state tip problem
  local -a problems=()
  if body=$(gh api "repos/$GH_REPO/pulls/$PR" --jq '.body // ""'); then
    for number in $(sed -nE 's/^[[:space:]]*Closes #([0-9]+)[[:space:]]*$/\1/p' <<<"$body"); do
      if ! issue_state=$(gh api "repos/$GH_REPO/issues/$number" --jq .state); then
        problems+=("Couldn't read issue #$number, so it may still be open.")
      elif [[ $issue_state == open ]]; then
        if gh issue close "$number" --comment "Merged in #$PR." >/dev/null; then
          echo "Closed #$number." >>"$summary"
        else
          problems+=("Couldn't close issue #$number.")
        fi
      fi
    done
  else
    problems+=("Couldn't read the pull request, so the issue it closes may still be open.")
  fi
  if ! tip=$(gh api "repos/$GH_REPO/git/matching-refs/heads/$HEAD_REF" \
    --jq ".[] | select(.ref == \"refs/heads/$HEAD_REF\") | .object.sha"); then
    problems+=("Couldn't look up the branch \`$HEAD_REF\`, so it may still exist.")
  elif [[ $tip == "$head" ]]; then
    if gh api -X DELETE "repos/$GH_REPO/git/refs/heads/$HEAD_REF" >/dev/null; then
      echo "Deleted the branch \`$HEAD_REF\`." >>"$summary"
    else
      problems+=("Couldn't delete the branch \`$HEAD_REF\`.")
    fi
  elif [[ -n $tip ]]; then
    echo "Kept the branch \`$HEAD_REF\`: it was pushed again after the merge." >>"$summary"
  fi
  for problem in "${problems[@]}"; do
    echo "::warning::$problem" >&2
    echo "$problem" >>"$summary"
  done
  ((${#problems[@]} == 0))
}

merge() {
  local wait_minutes=${WAIT_MINUTES:-180} parent='' deadline failed note tidied=0
  poll=${POLL_SECONDS:-60} checked='' pinned='' announced=''
  pr_state
  check_head
  if [[ $kind == engine && ${REGRESSION:-} != success ]]; then
    if [[ ${REGRESSION:-} == cancelled ]]; then
      echo 'The real-engine regression was cancelled, so nothing merges.' >>"$summary"
      return
    fi
    stop "The real-engine regression didn't pass, so this pull request won't merge itself. Fix the upgrade and merge it yourself, or close it."
  fi

  note='Auto-merge is on: this pull request merges itself when the required checks pass.'
  case $kind in
    kb) note+=' Production then switches to the new knowledge base within about an hour, with no deploy. If the new bundle fails its checks on the server, production keeps the current one.' ;;
    schema) note+=' This workflow then starts Knowledge Base Refresh: if a data dictionary changed, it rebuilds those corpora and sends you the new knowledge base to confirm the same way. Production gets the new schemas at the next app deploy.' ;;
    engine) note="The real-engine regression passed. $note This workflow then starts Knowledge Base Refresh, which rebuilds the knowledge base only if upstream changed code it depends on. Production runs the new engine only after the next app deploy." ;;
  esac
  # Auto-merge only ever stays on for a head checked here: it is pinned again
  # when the head moves under it.
  deadline=$((SECONDS + wait_minutes * 60))
  while :; do
    if pr_state; then
      if [[ $merged == true ]]; then break; fi
      if [[ $state == closed ]]; then
        stop 'It was closed without merging, so nothing changes. Reopen it to confirm it again.'
      fi
      failed=$(gh pr checks "$PR" --required --json name,bucket \
        --jq '[.[] | select(.bucket == "fail" or .bucket == "cancel") | .name] | join(", ")' 2>/dev/null) || failed=''
      if [[ -n $failed ]]; then
        turn_off_auto_merge
        stop "Required checks failed ($failed), so auto-merge is off now. Fix them and merge it yourself, or close and reopen it to try again."
      fi
      case $merge_state in
        dirty)
          turn_off_auto_merge
          stop "It conflicts with \`$BASE_REF\`, so auto-merge is off now. Resolve the conflict and merge it yourself, or close it."
          ;;
        behind | blocked | clean | unstable | has_hooks)
          if [[ $auto == true ]]; then
            if [[ $head != "${pinned:-$checked}" ]]; then
              turn_off_auto_merge
              turn_on_auto_merge
            fi
            pinned=$head
            if [[ -z $announced ]]; then
              say "$note"
              announced=1
            fi
          elif [[ $head == "$pinned" ]]; then
            stop "Auto-merge was turned off, so it won't merge itself. Merge it yourself, or close and reopen it to confirm it again."
          else
            turn_on_auto_merge
          fi
          ;;
      esac
    fi
    if ((SECONDS >= deadline)); then
      if pr_state && [[ $merged == true ]]; then break; fi
      turn_off_auto_merge
      stop "It hasn't merged after $wait_minutes minutes, so auto-merge is off now. Check its checks, then merge it yourself, or close and reopen it to try again."
    fi
    sleep "$poll"
  done

  echo "Merged as $merge_sha by @$merged_by." >>"$summary"
  tidy_up || tidied=1
  if [[ $kind != kb && $merged_by != 'github-actions[bot]' ]]; then
    echo "A person merged it, so its push to \`$BASE_REF\` starts Knowledge Base Refresh." >>"$summary"
  elif [[ $kind != kb ]]; then
    if ! parent=$(gh api "repos/$GH_REPO/commits/$merge_sha" --jq '.parents[0].sha') ||
      ! gh workflow run kb-refresh.yml --ref "$BASE_REF" -f compare_to="$parent"; then
      stop "It merged, but Knowledge Base Refresh didn't start. Start it from the Actions tab with \`compare_to\` set to the commit before the merge${parent:+ (\`$parent\`)}."
    fi
    echo "Started Knowledge Base Refresh with compare_to=$parent." >>"$summary"
  fi
  if ((tidied)); then
    echo "::error::It merged, but its issue or branch wasn't cleaned up; the warnings above say what failed." >&2
    exit 1
  fi
}

case ${1:-} in
  check) check ;;
  merge) merge ;;
  *)
    echo "usage: $0 check|merge" >&2
    exit 2
    ;;
esac
