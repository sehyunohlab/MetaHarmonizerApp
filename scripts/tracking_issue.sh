#!/usr/bin/env bash
# Keep one open issue about a problem for as long as the problem lasts.
#
# Usage: tracking_issue.sh open TITLE BODY_FILE
#        tracking_issue.sh close TITLE COMMENT
#
# open   opens the issue, assigned to the AUTOMATION_MAINTAINERS logins (default:
#        AhmedOsamaAli) and @mentioning them, so GitHub emails them. If it is
#        open already, this only replaces its text, which emails nobody, unless
#        the text has table rows that weren't there before: those also go into a
#        comment that mentions them.
# close  closes the issue with the comment, if it is open.
#
# Only an issue the workflow token opened counts, so an issue someone else opens
# with the same title can't take its place.
#
# Environment: GH_TOKEN, GH_REPO (owner/name) and, optionally,
# AUTOMATION_MAINTAINERS.
set -Eeuo pipefail

usage() {
  echo "usage: $0 open TITLE BODY_FILE | close TITLE COMMENT" >&2
  exit 2
}
(($# == 3)) || usage
action=$1 title=$2
summary=${GITHUB_STEP_SUMMARY:-/dev/null}

number=''
while IFS=$'\t' read -r found found_title; do
  if [[ $found_title == "$title" ]]; then number=$found; fi
done < <(gh issue list --state open --author 'github-actions[bot]' --limit 100 --json number,title \
  --jq '.[] | "\(.number)\t\(.title)"' </dev/null)

open_issue() {
  local body old rows maintainers mention url
  maintainers=$(bash "$(dirname "${BASH_SOURCE[0]}")/automation_maintainers.sh")
  mention=${maintainers:+@${maintainers// / @} }
  body=$mention$(<"$1")
  if [[ -n $number ]]; then
    old=$(gh issue view "$number" --json body --jq .body </dev/null)
    old=${old//$'\r'/}
    if [[ $old != "$body" ]]; then
      gh issue edit "$number" --body "$body" </dev/null >/dev/null
    fi
    # The first two rows are the table's heading, which both texts have.
    rows=$(grep '^|' "$1" | grep -vxF -- "$old" || true)
    if [[ -n $rows ]]; then
      gh issue comment "$number" --body "${mention}New in this list:"$'\n\n'"$(grep -m2 '^|' "$1")"$'\n'"$rows" </dev/null >/dev/null
    fi
    echo "Updated #$number: $title." >>"$summary"
    return
  fi
  if [[ -z $maintainers ]] || ! url=$(gh issue create --title "$title" --body "$body" \
    --assignee "${maintainers// /,}" </dev/null); then
    [[ -z $maintainers ]] || echo "::warning::Couldn't assign $maintainers; the issue only @mentions them." >&2
    url=$(gh issue create --title "$title" --body "$body" </dev/null)
  fi
  echo "Opened $url." >>"$summary"
}

case $action in
  open) open_issue "$3" ;;
  close)
    [[ -n $number ]] || exit 0
    gh issue close "$number" --comment "$3" </dev/null >/dev/null
    echo "Closed #$number: $title." >>"$summary"
    ;;
  *) usage ;;
esac
