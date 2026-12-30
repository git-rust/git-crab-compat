#!/usr/bin/env bash
# Targeted recovery must never select a running lab or a different workflow.
set -euo pipefail
if [[ ! $FINISHED_ID =~ ^[1-9][0-9]{0,19}$ || ! $FINISHED_ATTEMPT =~ ^[1-9][0-9]{0,9}$ ]]; then
    echo "Provide both a numeric run ID and attempt for targeted cleanup." >&2
    exit 2
fi
case "$GITHUB_REPOSITORY" in
    git-rust/git-crab-compat) workflow=benchmark ;;
    git-rust/git-crab)
        [[ ${GITHUB_EVENT_NAME:-} == workflow_run ]] || exit 1
        workflow=dockerhub ;;
    *) exit 1 ;;
esac
gh api "repos/$GITHUB_REPOSITORY/actions/runs/$FINISHED_ID/attempts/$FINISHED_ATTEMPT" 2>/dev/null |
    jq -e --arg repo "$GITHUB_REPOSITORY" --arg id "$FINISHED_ID" --arg attempt "$FINISHED_ATTEMPT" --arg workflow "$workflow" '
        .status == "completed" and .event == "workflow_dispatch" and .head_branch == "main" and
        .head_repository.full_name == $repo and .path == ".github/workflows/\($workflow).yml" and
        ($workflow == "benchmark" or
         (.name == "Docker Hub" and (.conclusion | type == "string" and length > 0 and . != "success"))) and
        (.id | tostring) == $id and (.run_attempt | tostring) == $attempt
    ' >/dev/null 2>&1 || { echo "Expected a completed benchmark attempt on main." >&2; exit 1; }
