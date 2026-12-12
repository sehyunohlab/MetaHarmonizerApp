#!/usr/bin/env bash
# Print the GitHub logins in AUTOMATION_MAINTAINERS (default: AhmedOsamaAli) on
# one line, separated by spaces. Automation issues assign and @mention them
# (scripts/open_automation_pr.sh), and only they confirm automation pull
# requests (scripts/confirm_automation_pr.sh).
#
# The variable separates logins with spaces or commas. A leading @ is dropped;
# anything that isn't a GitHub login is skipped with a warning.
set -Eeuo pipefail

IFS=$' \t\n,' read -rd '' -a words <<<"${AUTOMATION_MAINTAINERS:-AhmedOsamaAli}" || true
logins=()
for word in "${words[@]}"; do
  login=${word#@}
  if ((${#login} <= 39)) && [[ $login =~ ^[A-Za-z0-9]+(-[A-Za-z0-9]+)*$ ]]; then
    logins+=("$login")
  elif [[ -n $word ]]; then
    echo "::warning::Skipping '$word' in AUTOMATION_MAINTAINERS: it isn't a GitHub login." >&2
  fi
done
echo "${logins[*]}"
