"""Offline D04 controls for native row identity and PostgreSQL transaction evidence."""
from contextlib import nullcontext
import unittest
from unittest.mock import MagicMock, patch

import direct_c_commit as commit
from snapshot import CheckpointError

PROJECT = ("sample-uuid", 8)
SEED = {"issues.1": 60, "issues.2": 60, "notes.1": 60, "counter.1": 60}
WRITTEN = {**SEED, "issues.3": 64, "counter.1": 64, "notes.2": 63}


def records():
    return dict(projects=[["sample-uuid", 8, "owner", "sample", True]],
                issues=[[1, "sample-uuid", 1, "Verify guide", "owner", 60, "committed"],
                        [2, "sample-uuid", 2, "Check permissions", "owner", 60, "committed"],
                        [4, "sample-uuid", 3, "Retest permissions", "owner", 64, "committed"]],
                notes=[[1, 1, "Confirmed before exchange", "reporter", 60, "committed"],
                       [2, 1, "Confirmed after exchange", "reporter", 63, "committed"]],
                counter=[["sample-uuid", 3, 64, "committed"]], sequences=[[4, True], [2, True]])


class Commit(unittest.TestCase):
    def test_project_read_requires_the_pinned_migrations_and_matching_key(self):
        baseline = commit.schema.BASELINE_SOURCES
        legacy = {400: dict(sha384="a"*96)}
        for expected, key, storage, relation in ((legacy, "uuid", None, "public.projects"),
                                                  (baseline, "bigint", "uuid", "public.forge_projects")):
            rows = [[n, True, item["sha384"]] for n, item in sorted(expected.items())]
            with patch.object(commit.schema, "run_sql", return_value=commit.ledger.encode([key, storage, rows])):
                self.assertEqual(commit.schema.project_relation({}, expected), relation)
                with self.assertRaises(CheckpointError):
                    commit.schema.project_relation({}, baseline if expected is legacy else legacy)
            with patch.object(commit.local, "pg", return_value=commit.ledger.encode(records())) as pg:
                self.assertEqual(commit.read({}, PROJECT, "written", relation), WRITTEN)
                self.assertIn(f"FROM {relation})", pg.call_args.args[1])
                self.assertNotIn("project_storage_id", pg.call_args.args[1])
        with patch.object(commit.local, "pg", return_value=commit.ledger.encode(records())) as pg:
            self.assertEqual(commit.read({}, PROJECT, "written", "public.forge_projects", paired=True), WRITTEN)
            sql = pg.call_args.args[1]
            self.assertIn("p.id=issues.project_id", sql)
            self.assertIn("p.storage_id=issues.project_storage_id", sql)
            self.assertIn("FROM issues)", sql)

    def test_recheck_original_uses_the_same_issue_keys_after_cold_replay(self):
        uid = "11111111-1111-1111-1111-111111111111"
        seed = commit.expected((uid, 8), "seed")
        for table in ("issues", "notes", "counter"):
            for row in seed[table]:
                row.extend([60, "committed"])
        for sources in commit.schema.PROJECT_PROFILES.values():
            with (self.subTest(version=max(sources)), patch.object(commit, "lab") as lab,
                  patch.object(commit, "local") as local, patch.object(commit, "cold") as cold,
                  patch.object(commit.migration, "verify_binary"),
                  patch.object(commit.schema, "native_sources", return_value=sources),
                  patch.object(commit.schema, "project_relation", return_value="public.forge_projects"),
                  patch.object(commit.schema, "git", return_value=b"a"*40),
                  patch.object(commit, "seed", return_value=(8, "head")),
                  patch.object(commit, "replay", return_value=[]) as replay):
                lab.cluster.side_effect = [nullcontext((MagicMock(), {})), nullcontext((MagicMock(), {}))]
                local.create.side_effect = ["owner", "reporter"]
                local.pg.side_effect = [uid.encode(), commit.ledger.encode(seed), commit.ledger.encode(seed)]
                cold.storage.side_effect = [{"system": "original"}, {"system": "restored"}]
                cold.load.return_value = "restored"
                cold.save.return_value = {"volume": "source", "layers": {"repositories": "digest"}}
                cold.tree.return_value = "digest"
                commit.run(None, "b"*64, "c"*40)
                paired = 408 in sources
                self.assertIs(replay.call_args.kwargs["paired"], paired)
                _, initial, final = local.pg.call_args_list
                self.assertEqual("issues.project_storage_id" in initial.args[1], paired)
                self.assertEqual(initial, final)

    def test_committed_rows_and_independent_local_iid(self):
        actual = commit.versions(records(), PROJECT, "written")
        self.assertEqual(actual, WRITTEN)
        commit.validate_commit(SEED, 61, actual)
        self.assertEqual(commit.expected(PROJECT, "rollback")["sequences"], [[3, True], [1, True]])
        self.assertEqual(commit.expected(PROJECT, "rollback")["issues"], commit.expected(PROJECT, "seed")["issues"])

    def test_equal_counts_and_changed_links_or_sequence(self):
        for kind, row, field, value in (("notes", 1, 1, 2), ("notes", 0, 3, "owner"),
                                        ("issues", 2, 0, 3), ("issues", 2, 2, 4),
                                        ("issues", 0, 1, "other-uuid"), ("counter", 0, 1, 4),
                                        ("sequences", 0, 1, 1), ("sequences", 1, 0, 3)):
            observed = records()
            observed[kind][row][field] = value
            with self.subTest(kind=kind, field=field), self.assertRaises(CheckpointError):
                commit.versions(observed, PROJECT, "written")

    def test_every_visible_row_needs_a_committed_version(self):
        for kind in ("issues", "notes", "counter"):
            for xid, status in ((True, "committed"), (2, "committed"), (2**32, "committed"),
                                (77, "in progress"), (77, "aborted"), (77, None)):
                observed = records()
                observed[kind][-1][-2:] = [xid, status]
                with self.subTest(kind=kind, status=status), self.assertRaises(CheckpointError):
                    commit.versions(observed, PROJECT, "written")

    def test_split_counter_rewritten_seed_and_reused_transactions(self):
        for key, version in (("counter.1", 65), ("notes.1", 63), ("issues.1", 64),
                             ("notes.2", 61), ("notes.2", 64), ("notes.2", 65)):
            with self.subTest(key=key), self.assertRaises(CheckpointError):
                commit.validate_commit(SEED, 61, {**WRITTEN, key: version})
        with self.assertRaises(CheckpointError):
            commit.validate_commit(SEED, 61, SEED)

    def test_matching_uncommitted_returning_is_insufficient(self):
        for paired, column in ((False, "project_id"), (True, "project_storage_id")):
            with patch.object(commit.local, "pg", side_effect=[b"[3,3,61]", b"aborted"]) as pg:
                self.assertEqual(commit.aborted({}, paired=paired), 61)
                self.assertEqual(pg.call_count, 2)
                self.assertIn(f"INSERT INTO issues({column},", pg.call_args_list[0].args[1])
                self.assertIn("pg_xact_status", pg.call_args.args[1])
        for status in (b"committed", b"in progress", b""):
            with patch.object(commit.local, "pg", side_effect=[b"[3,3,61]", status]), self.assertRaises(CheckpointError):
                commit.aborted({})

        written = records()
        self.assertEqual(self.replay(written, written, written), [])
        rewritten = records()
        rewritten["notes"][1][-2] = 65
        self.assertEqual(self.replay(written, written, rewritten), ["notes.2"])
        # A later correct read cannot replace evidence lost before the restart.
        with self.assertRaises(CheckpointError):
            self.replay(written, rewritten, written)
        discarded = records()
        discarded["issues"][2][-2:] = [61, "aborted"]
        for phase, phases in (("written", (discarded, written, written)),
                              ("restarted", (written, written, discarded))):
            with self.subTest(phase=phase), self.assertRaisesRegex(CheckpointError, "uncommitted row"):
                self.replay(*phases)

    def replay(self, written, stopped, restarted):
        seed = records()
        seed["issues"].pop()
        seed["notes"].pop()
        seed["counter"] = [[PROJECT[0], 2, 60, "committed"]]
        seed["sequences"] = [[2, True], [1, True]]
        rolled_back = dict(seed, sequences=[[3, True], [1, True]])
        encode = commit.ledger.encode
        replies = [encode(seed), b"[3,3,61]", b"aborted", encode(rolled_back), encode(rolled_back),
                   encode(written), encode(stopped), encode(restarted), encode(restarted)]
        head = "a"*40
        with (patch.object(commit.local, "pg", side_effect=replies),
              patch.object(commit.lab, "application", side_effect=[nullcontext("first"), nullcontext("restart")]),
              patch.object(commit, "reread", return_value=head),
              patch.object(commit, "post_note"), patch.object(commit, "post_issue")):
            return commit.replay(None, {}, None, dict(admin=None), PROJECT, head, None, "public.projects")

    def test_api_issue_accepts_exact_global_and_project_ids(self):
        response = dict(id=4, iid=3, project_id=8, title="Retest permissions", state="opened",
                        author={"username": "owner"})
        commit.issue(response, 8, 3)
        for key, value in (("id", 3), ("iid", 4), ("project_id", 9), ("title", "Discarded issue")):
            with self.subTest(key=key), self.assertRaises(CheckpointError):
                commit.issue({**response, key: value}, 8, 3)

    def test_new_note_must_link_to_the_original_issue(self):
        response = dict(id=2, project_id=8, noteable_type="Issue", noteable_id=1, noteable_iid=1,
                        author={"username": "reporter"}, body="Confirmed after exchange", system=False)
        commit.note(response, 8, 2)
        for key, value in (("id", 1), ("noteable_id", True), ("noteable_iid", 2), ("project_id", 4),
                           ("noteable_type", "MergeRequest"), ("author", {"username": "owner"})):
            with self.subTest(key=key), self.assertRaises(CheckpointError):
                commit.note({**response, key: value}, 8, 2)


if __name__ == "__main__":
    unittest.main()
