#!/usr/bin/env bash
# The daily sweep of the Dependency Auto-Merge workflow.
#
#   sweep_repository.sh behind-dependency-prs
#     Branch protection merges only branches that are up to date with their
#     base, and Dependabot ignores `@dependabot rebase` from the workflow token.
#     So when a labeled Dependabot pull request with auto-merge on has been
#     behind its base for more than a day, it is assigned to the
#     AUTOMATION_MAINTAINERS logins and @mentions them, which emails them: one
#     click on "Update branch" lets it merge itself. Once per head commit.
#
#   sweep_repository.sh merged-branches
#     A merge that auto-merge makes for the workflow token doesn't delete the
#     head branch. This deletes the repository's branches whose pull requests
#     are all merged or closed and that still point at one of those pull
#     requests' heads. It never deletes the default branch, a protected branch,
#     a branch an open pull request uses, or a branch without a pull request: an
#     automation branch waits there until a maintainer opens its pull request.
#
# Uses GH_REPO (owner/name) and GH_TOKEN; AUTOMATION_MAINTAINERS is optional.
# shellcheck disable=SC2016 # backticks in single quotes are Markdown code spans
set -Eeuo pipefail

repo=${GH_REPO:?GH_REPO is not set}
summary=${GITHUB_STEP_SUMMARY:-/dev/null}

behind_dependency_prs() {
  local -a maintainers
  local mention assignees cutoff prs number head base since comments marker body
  read -ra maintainers <<<"$(bash "$(dirname "${BASH_SOURCE[0]}")/automation_maintainers.sh")"
  if ((${#maintainers[@]} == 0)); then
    echo "::warning::AUTOMATION_MAINTAINERS has no valid login, so nobody can be asked." >&2
    return 0
  fi
  mention=$(printf '@%s, ' "${maintainers[@]}")
  mention=${mention%, }
  assignees=$(IFS=,; echo "${maintainers[*]}")
  cutoff=$(($(date -u +%s) - 24 * 60 * 60))

  prs=$(gh pr list --state open --author app/dependabot --label automerge --limit 100 \
    --json number,isDraft,mergeStateStatus,autoMergeRequest,headRefOid,baseRefName \
    --jq '.[] | select((.isDraft | not) and .mergeStateStatus == "BEHIND" and .autoMergeRequest != null)
      | "\(.number)\t\(.headRefOid)\t\(.baseRefName)"' </dev/null)
  while IFS=$'\t' read -r number head base; do
    [[ -n $number ]] || continue
    # The base's oldest commit missing from the head is when the branch fell behind.
    since=$(gh api "repos/$repo/compare/$head...$base" \
      --jq '[.commits[].commit.committer.date] | min // empty' </dev/null)
    if [[ -z $since ]] || (($(date -u -d "$since" +%s) > cutoff)); then
      continue
    fi
    marker="<!-- behind-reminder $head -->"
    comments=$(gh api "repos/$repo/issues/$number/comments" --paginate --jq '.[].body' </dev/null)
    if [[ $comments == *"$marker"* ]]; then
      continue
    fi
    if ! gh pr edit "$number" --add-assignee "$assignees" </dev/null >/dev/null; then
      echo "::warning::Couldn't assign #$number to $assignees; the comment still mentions them." >&2
    fi
    body="$mention, this dependency update has been behind \`$base\` for more than a day, and branch protection merges only up-to-date branches. Click **Update branch** once; it merges itself when checks pass."
    gh pr comment "$number" --body "$body"$'\n\n'"$marker" </dev/null >/dev/null
    echo "- Asked $mention to update #$number, behind \`$base\` since $since." >>"$summary"
  done <<<"$prs"
}

merged_branches() {
  local -A in_use=() finished_tips=()
  local default prs branches state head sha base head_repo name tip protected deleted=0 failed=0
  default=$(gh api "repos/$repo" --jq .default_branch </dev/null)
  prs=$(gh api "repos/$repo/pulls?state=all&per_page=100" --paginate \
    --jq '.[] | "\(.state)\t\(.head.ref)\t\(.head.sha)\t\(.base.ref)\t\(.head.repo.full_name // "")"' </dev/null)
  while IFS=$'\t' read -r state head sha base head_repo; do
    [[ -n $state ]] || continue
    if [[ $state == open ]]; then
      in_use[$base]=1
      if [[ $head_repo == "$repo" ]]; then in_use[$head]=1; fi
    elif [[ $head_repo == "$repo" ]]; then
      finished_tips["$head $sha"]=1
    fi
  done <<<"$prs"

  branches=$(gh api "repos/$repo/branches?per_page=100" --paginate \
    --jq '.[] | "\(.name)\t\(.commit.sha)\t\(.protected)"' </dev/null)
  while IFS=$'\t' read -r name tip protected; do
    [[ -n $name ]] || continue
    if [[ $name == "$default" || $protected == true || -n ${in_use[$name]:-} ]]; then
      continue
    fi
    # No pull request, or commits pushed after the last one ended: keep it.
    [[ -n ${finished_tips["$name $tip"]:-} ]] || continue
    if [[ ! $name =~ ^[A-Za-z0-9._/-]+$ ]]; then
      echo "::warning::Not deleting branch '$name': its name would need URL encoding." >&2
      continue
    fi
    if gh api -X DELETE "repos/$repo/git/refs/heads/$name" </dev/null >/dev/null; then
      echo "- Deleted \`$name\`: its pull requests are merged or closed." >>"$summary"
      deleted=$((deleted + 1))
    else
      echo "::error::Couldn't delete branch '$name'." >&2
      failed=1
    fi
  done <<<"$branches"
  echo "Deleted $deleted branch(es) of merged or closed pull requests." >>"$summary"
  return "$failed"
}

case ${1:-} in
  behind-dependency-prs) behind_dependency_prs ;;
  merged-branches) merged_branches ;;
  *)
    echo "usage: $0 behind-dependency-prs|merged-branches" >&2
    exit 2
    ;;
esac
