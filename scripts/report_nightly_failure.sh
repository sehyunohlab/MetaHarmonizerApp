#!/usr/bin/env bash
# Tell the AUTOMATION_MAINTAINERS logins (default: AhmedOsamaAli) that a nightly
# run of main failed. .github/workflows/nightly-alert.yml runs this.
#
# The first failed night of a workflow opens an issue titled "Nightly run
# failed: <workflow>", assigned to the maintainers and @mentioning them, so
# GitHub emails them. While that issue is open, each later failure of the same
# workflow comments on it and mentions them again. Only issues the workflow
# token opened count, so an issue someone else opens with that title can't take
# the alerts over.
#
# Environment: GH_TOKEN, GH_REPO (owner/name), WORKFLOW, RUN_URL, HEAD_SHA and,
# optionally, AUTOMATION_MAINTAINERS.
set -Eeuo pipefail

title="Nightly run failed: ${WORKFLOW:?WORKFLOW is not set}"
sha=${HEAD_SHA:?HEAD_SHA is not set}
summary=${GITHUB_STEP_SUMMARY:-/dev/null}
maintainers=$(bash "$(dirname "${BASH_SOURCE[0]}")/automation_maintainers.sh")
failed="${maintainers:+@${maintainers// / @} }The nightly run of **$WORKFLOW** on \`main\` failed at \`${sha:0:12}\`: ${RUN_URL:?RUN_URL is not set}"

number=''
while IFS=$'\t' read -r found found_title; do
  if [[ $found_title == "$title" ]]; then number=$found; fi
done < <(gh issue list --state open --author 'github-actions[bot]' --limit 100 --json number,title \
  --jq '.[] | "\(.number)\t\(.title)"' </dev/null)

if [[ -n $number ]]; then
  url=$(gh issue comment "$number" --body "$failed" </dev/null)
else
  body="$failed"$'\n\n'"Fix \`main\`, then close this issue. Until then, each failed nightly run of $WORKFLOW comments here."
  if [[ -z $maintainers ]] || ! url=$(gh issue create --title "$title" --body "$body" \
    --assignee "${maintainers// /,}" </dev/null); then
    [[ -z $maintainers ]] || echo "::warning::Couldn't assign $maintainers; the issue only @mentions them." >&2
    url=$(gh issue create --title "$title" --body "$body" </dev/null)
  fi
fi
echo "Reported the failed nightly run in $url." >>"$summary"
