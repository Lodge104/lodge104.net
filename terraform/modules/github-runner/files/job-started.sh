#!/bin/bash
# Stops jobs triggered by fork pull requests before any step runs. This backs up
# the GitHub fork-approval settings; it does not replace them.
export PATH=/usr/bin:/bin

if ! jq -e '
  .repository.full_name as $repo
  | ((has("pull_request") | not) or .pull_request.head.repo.full_name == $repo)
    and ((has("workflow_run") | not) or .workflow_run.head_repository.full_name == $repo)
' "$GITHUB_EVENT_PATH" >/dev/null; then
  echo "::error::Fork pull requests are not allowed on this runner."
  # Failing the hook would still run `if: always()` steps, so kill the runner.
  sleep 5
  pkill -KILL -u "$(id -u)"
  exit 1
fi
