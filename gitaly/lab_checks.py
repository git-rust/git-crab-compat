"""Run the CE adapter checks in the supervisor's disposable container."""

import json
import re
import subprocess
from pathlib import Path

FAILURES = ("gitaly-read", "gitaly-branch", "work-item-rollback")
READS = {
    "native_exact": 4,
    "fallback_exact": 3,
    "native_history_exact": 8,
    "native_list_commits_exact": 7,
    "samples_per_server": 100,
}
RACES = {
    "concurrent_creates": 2,
    "concurrent_winners": 1,
    "tag_concurrent_winners": 1,
    "annotation_concurrent_winners": 1,
}
EXPECTED = {**READS, **RACES, "work_item_rollback": True}


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def checked(stdout, counts, **checks):
    report = json.loads(stdout, object_pairs_hook=unique)
    if not isinstance(report, dict):
        raise TypeError
    for name, value in (counts | checks).items():
        if type(report.get(name)) is not type(value) or report[name] != value:
            raise ValueError
    return {key: report[key] for key in counts}


def run(script, args, env):
    command = ["bash", Path(__file__).with_name(script), *args]
    result = subprocess.run(
        command,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=300,
        check=False,
    )
    result.check_returncode()
    return result.stdout


def exercise(cid, fixture, target):
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "DOCKER_HOST": "unix:///var/run/docker.sock",
        "GITALY_BIN": str(target / "forge-gitaly"),
    }
    stage = "gitaly-read"
    try:
        reads = run("gitaly_lab.sh", [cid, fixture["first"], fixture["second"]], env)
        counts = checked(
            reads,
            READS,
            gitaly="19.6.2-g0682947",
            native_commit_stats_exact=2,
            list_fallback_exact=2,
            warmups_per_server=10,
            streamed_fallback_exact=True,
            cross_project_stats_delegated=True,
            valid_token_uses_rust=True,
            absent_invalid_and_stale_tokens_denied=True,
        )

        stage = "gitaly-branch"
        args = [cid, fixture["first"], fixture["project"], str(fixture["id"])]
        branch_env = dict(
            env,
            GITALY_TEST_OWNER=fixture["owner"],
            GITALY_TEST_PEER=fixture["peer"],
            GITALY_TEST_RACE_REF="refs/heads/race",
        )
        branches = run("gitaly_branch_lab.sh", args, branch_env)
        counts.update(
            checked(
                branches,
                RACES,
                project=fixture["project"],
                native_create_recorded=True,
                reporter_denied=True,
                fast_forward_stale_ref_denied=True,
                non_fast_forward_denied=True,
                delete_stale_ref_denied=True,
                native_delete_recorded=True,
                lightweight_tag_matches_stock=True,
                protected_tag_denied=True,
                tag_duplicate_conflict=True,
                tag_delete_stale_oid_denied=True,
                tag_delete_protected_denied=True,
                tag_delete_matching_oid_succeeded=True,
                annotated_tag_and_nested_tag_match_stock_oid_and_response=True,
                protected_annotation_never_published=True,
            )
        )

        stage = "work-item-rollback"
        work_env = dict(
            branch_env,
            GITALY_TEST_BROWSER="1",
            GITALY_TEST_WORK_ITEM_CREATE="1",
            FORGE_CE_WORK_ITEM_LIB=str(target / "libforge_ce_work_items.so"),
        )
        output = run("gitaly_branch_lab.sh", args, work_env)
        (marker,) = [
            line for line in output.splitlines() if line.startswith(b"CE_WEB_ADDRESS=")
        ]
        address = re.fullmatch(
            rb"CE_WEB_ADDRESS=http://127\.0\.0\.1:([1-9][0-9]{0,4})", marker
        )
        if not address or int(address[1]) > 65535:
            raise ValueError
        return dict(counts, work_item_rollback=True)
    except (OSError, TypeError, ValueError, subprocess.SubprocessError):
        raise RuntimeError(stage) from None
