#!/usr/bin/env bash
set -euo pipefail

# Select once so an incomplete qa/ cannot borrow scripts from a legacy deploy/.
if [[ -d server/qa ]]; then
    readonly server_qa=qa
else
    readonly server_qa=deploy
fi

bench_prepare_qa() (
    cd -P server
    GITHUB_SHA="$SERVER_SHA" GITHUB_WORKSPACE="$PWD" RUNNER_TEMP="$1" QA_BROWSER=chrome \
        bash "$server_qa/prepare-ce-qa.sh" native
)

bench_server_qa() (
    cd -P server
    export GITHUB_WORKSPACE="$PWD" GITHUB_SHA="$SERVER_SHA" CARGO_TARGET_DIR="$PWD/target"
    stage smoke
    python3 -B "$server_qa/test-ce-import.py"
    python3 -B "$server_qa/test-ce-ci-history.py"
    python3 -B "$server_qa/test-rollback-evidence.py"
    initdb --no-locale -D "$LAB/pg-smoke" -A trust
    if [[ $MODE == compatibility || $MODE == full ]]; then
        stage build
        cargo test --locked --package forge-server --test server --no-run
        stage import
        python3 -B "$server_qa/ce_import.py"
        stage reviews
        python3 -B "$server_qa/ce_external_review.py"
        stage history
        python3 -B "$server_qa/ce_ci_history.py"
        stage rollback
        cargo test --locked --test server --no-run
        python3 -B "$server_qa/test-ce-rollback.py" baseline
        python3 -B "$server_qa/test-ce-rollback.py" expanded
    fi
)
