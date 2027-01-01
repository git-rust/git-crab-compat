"""Offline checks for the three supervised adapter lab invocations."""

import json
import os
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from gitaly import lab_checks

CID = "b" * 64
TARGET = Path("/isolated build/debug")
FIXTURE = {
    "first": "first.git",
    "second": "second.git",
    "project": "owner/fixture",
    "id": 21,
    "owner": "owner",
    "peer": "peer",
}
READ = {
    "gitaly": "19.6.2-g0682947",
    "native_exact": 4,
    "fallback_exact": 3,
    "native_history_exact": 8,
    "native_commit_stats_exact": 2,
    "native_list_commits_exact": 7,
    "list_fallback_exact": 2,
    "cross_project_stats_delegated": True,
    "streamed_fallback_exact": True,
    "samples_per_server": 100,
    "warmups_per_server": 10,
    "valid_token_uses_rust": True,
    "absent_invalid_and_stale_tokens_denied": True,
}
BRANCH = {
    "project": FIXTURE["project"],
    "native_create_recorded": True,
    "reporter_denied": True,
    "concurrent_creates": 2,
    "concurrent_winners": 1,
    "fast_forward_stale_ref_denied": True,
    "non_fast_forward_denied": True,
    "delete_stale_ref_denied": True,
    "native_delete_recorded": True,
    "lightweight_tag_matches_stock": True,
    "protected_tag_denied": True,
    "tag_duplicate_conflict": True,
    "tag_concurrent_winners": 1,
    "tag_delete_stale_oid_denied": True,
    "tag_delete_protected_denied": True,
    "tag_delete_matching_oid_succeeded": True,
    "annotated_tag_and_nested_tag_match_stock_oid_and_response": True,
    "protected_annotation_never_published": True,
    "annotation_concurrent_winners": 1,
}
MARKER = b"CE_WEB_ADDRESS=http://127.0.0.1:4567\n"


def response(stdout, code=0):
    if isinstance(stdout, dict):
        stdout = json.dumps(stdout, indent=2).encode()
    return subprocess.CompletedProcess(["private"], code, stdout, b"private diagnostic")


class AdapterChecks(unittest.TestCase):
    def setUp(self):
        self.runner = self.enterContext(patch.object(subprocess, "run"))

    def invoke(self, index, reply):
        replies = [response(READ), response(BRANCH), response(MARKER)]
        replies[index] = reply
        self.runner.reset_mock()
        self.runner.side_effect = replies
        return lab_checks.exercise(CID, FIXTURE, TARGET)

    def rejected(self, index, reply):
        with self.assertRaises(RuntimeError) as error:
            self.invoke(index, reply)
        self.assertEqual(
            error.exception.args,
            (("gitaly-read", "gitaly-branch", "work-item-rollback")[index],),
        )
        self.assertEqual(self.runner.call_count, index + 1)

    def test_runs_both_read_modes_races_and_insert_rollback_without_disclosing_fixture(
        self,
    ):
        with patch.dict(
            os.environ,
            GITALY_TEST_PROFILE_ID="private",
            DOCKER_HOST="tcp://example.test",
        ):
            result = self.invoke(2, response(b"Rails starting\n" + MARKER))
        self.assertEqual(
            result,
            {
                "native_exact": 4,
                "fallback_exact": 3,
                "native_history_exact": 8,
                "native_list_commits_exact": 7,
                "samples_per_server": 100,
                "concurrent_creates": 2,
                "concurrent_winners": 1,
                "tag_concurrent_winners": 1,
                "annotation_concurrent_winners": 1,
                "work_item_rollback": True,
            },
        )
        self.assertEqual(result, lab_checks.EXPECTED)
        self.assertEqual(self.runner.call_count, 3)
        for index, call in enumerate(self.runner.call_args_list):
            cmd = call.args[0]
            script = "gitaly_branch_lab.sh" if index else "gitaly_lab.sh"
            self.assertEqual(cmd[0], "bash")
            self.assertEqual(
                Path(cmd[1]).resolve(), Path(lab_checks.__file__).with_name(script)
            )
            self.assertEqual(
                list(cmd[2:]),
                [CID, "first.git", "owner/fixture", "21"]
                if index
                else [CID, "first.git", "second.git"],
            )
            opts = call.kwargs
            self.assertEqual(opts["stdin"], subprocess.DEVNULL)
            self.assertTrue(opts["capture_output"])
            self.assertTrue(0 < opts["timeout"] <= 300)
            env = dict(opts["env"])
            self.assertTrue(env.pop("PATH"))
            expected = {
                "DOCKER_HOST": "unix:///var/run/docker.sock",
                "GITALY_BIN": str(TARGET / "forge-gitaly"),
            }
            if index:
                expected.update(
                    GITALY_TEST_OWNER="owner",
                    GITALY_TEST_PEER="peer",
                    GITALY_TEST_RACE_REF="refs/heads/race",
                )
            if index == 2:
                expected.update(
                    GITALY_TEST_BROWSER="1",
                    GITALY_TEST_WORK_ITEM_CREATE="1",
                    FORGE_CE_WORK_ITEM_LIB=str(TARGET / "libforge_ce_work_items.so"),
                )
            self.assertEqual(env, expected)

    def test_rejects_bad_read_results(self):
        for change in (
            {"native_exact": 0},
            {"fallback_exact": 3.0},
            {"valid_token_uses_rust": 1},
            {"absent_invalid_and_stale_tokens_denied": False},
            {"samples_per_server": 99},
        ):
            with self.subTest(change=change):
                self.rejected(0, response(READ | change))
        self.rejected(
            0, response({k: v for k, v in READ.items() if k != "valid_token_uses_rust"})
        )

    def test_rejects_wrong_project_failed_protection_and_invalid_race_counts(self):
        for change in (
            {"project": "other/private"},
            {"tag_duplicate_conflict": False},
            {"concurrent_creates": 1},
            {"concurrent_winners": True},
            {"tag_concurrent_winners": 2},
            {"annotation_concurrent_winners": 0},
        ):
            with self.subTest(change=change):
                self.rejected(1, response(BRANCH | change))

    def test_rejects_malformed_and_duplicate_records(self):
        for index, row in enumerate((READ, BRANCH)):
            for bad in (
                b"[]",
                b"private",
                json.dumps(row).encode()[:-1]
                + b', "native_exact":1, "native_exact":4}',
            ):
                with self.subTest(index=index):
                    self.rejected(index, response(bad))

    def test_requires_exactly_one_local_listener(self):
        for marker in (
            b"",
            MARKER * 2,
            b"unexpected " + MARKER,
            MARKER.replace(b"127.0.0.1", b"0.0.0.0"),
            MARKER.replace(b"4567", b"0"),
            MARKER.replace(b"4567", b"65536"),
        ):
            with self.subTest(marker=marker):
                self.rejected(2, response(marker))

    def test_stops_on_process_failure_even_with_successful_output(self):
        for index, data in enumerate((READ, BRANCH, MARKER)):
            for failure in (
                response(data, 1),
                OSError("private"),
                subprocess.TimeoutExpired(["private"], 300),
            ):
                with self.subTest(index=index):
                    self.rejected(index, failure)
