#!/usr/bin/env bash
# The daily sweep of the Dependency Auto-Merge workflow.
#
#   sweep_repository.sh merged-branches
#     A merge that auto-merge makes for the workflow token doesn't delete the
#     head branch. This deletes the repository's branches whose pull requests
#     are all merged or closed and that still point at one of those pull
#     requests' heads. It never deletes the default branch, a protected branch,
#     a branch an open pull request uses, or a branch without a pull request: an
#     automation branch waits there until a maintainer opens its pull request.
#
# Uses GH_REPO (owner/name) and GH_TOKEN.
set -Eeuo pipefail

repo=${GH_REPO:?GH_REPO is not set}
summary=${GITHUB_STEP_SUMMARY:-/dev/null}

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
  merged-branches) merged_branches ;;
  *)
    echo "usage: $0 merged-branches" >&2
    exit 2
    ;;
esac
