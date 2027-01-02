"""Offline negative controls for D06 native allocation and API readback."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import migration_allocation as allocation
import snapshot

PROJECTS = [dict(id=42, path="alice/demo", source=42), dict(id=43, path="crew/core/lib", source=43),
            dict(id=44, path="bob/demo", source=44), dict(id=45, path="bob/fresh-after-import", source=None)]
ROWS = [dict(kind=kind, project=project, iid=iid, id=local, source=source, author=author, title=title, last_iid=2)
        for kind, project, iid, local, source, author, title in (
            ("issues", 42, 1, 7, 400, "alice", "Issue 400"),
            ("issues", 42, 2, 9, None, "bob", "New issues for 42"),
            ("issues", 43, 1, 8, 401, "bob", "Issue 401"),
            ("issues", 43, 2, 10, None, "bob", "New issues for 43"),
            ("merge_requests", 42, 1, 7, 87, "bob", "Proposal from fork"),
            ("merge_requests", 42, 2, 9, None, "bob", "New merge_requests for 42"),
        )]
USERS = {"alice": dict(username="alice", id=2), "bob": dict(username="bob", id=1)}
COMMITS = {1: "a"*40, 2: "b"*40}


def responses():
    data = {"/projects/"+str(p["id"]): dict(id=p["id"], path_with_namespace=p["path"], visibility="private")
            for p in PROJECTS}
    for r in ROWS:
        path = f"/projects/{r['project']}/{r['kind']}/{r['iid']}"
        body = dict(id=r["id"], project_id=r["project"], iid=r["iid"], author=USERS[r["author"]],
                    title=r["title"], state="opened")
        if r["kind"] == "merge_requests":
            body.update(source_project_id=44 if r["iid"] == 1 else 42, target_project_id=42,
                        source_branch="topic" if r["iid"] == 1 else "d06-followup", target_branch="main",
                        sha=COMMITS[r["iid"]])
        data[path] = body
    for pid, local, source, user in ((42, 7, 400, "bob"), (43, 8, 401, "alice")):
        data[f"/projects/{pid}/issues/1/notes"] = [dict(noteable_id=local, body=f"Note {source}",
                                                       author=USERS[user])]
    return data


class Allocation(unittest.TestCase):
    def setUp(self):
        self.graph = allocation.reconcile(ROWS, PROJECTS, 45)

    def test_source_account_id_must_not_override_an_existing_mapping(self):
        actors = [dict(source=1, **USERS["alice"]), dict(source=20, **USERS["bob"])]
        self.assertEqual(allocation.identities(actors), USERS)
        for key, value in (("id", 1), ("source", 2), ("username", "bob")):
            with self.assertRaises(snapshot.CheckpointError):
                allocation.identities([dict(actors[0], **{key: value}), actors[1]])

    def test_project_sequence_follows_the_numeric_column_of_each_profile(self):
        for profile in ("legacy_0239", *allocation.schema.PROJECT_PROFILES):
            column = "api_id" if profile == "legacy_0239" else "id"
            sequence = f"public.projects_{column}_seq"
            rows = [[dict(relation=sequence)], [dict(last_value=44, is_called=True)]]
            with patch.object(allocation.migration, "records", side_effect=rows) as records:
                self.assertEqual(allocation.next_project({}, profile), 45)
                self.assertIn(f"pg_get_serial_sequence('public.projects','{column}')", records.call_args_list[0].args[1])
                self.assertEqual(records.call_args.args[1], f"SELECT last_value,is_called FROM {sequence}")
        for invalid in (None, "other.projects_id_seq", "public.projects_id_seq;"):
            with patch.object(allocation.migration, "records", return_value=[dict(relation=invalid)]) as records:
                with self.assertRaises(snapshot.CheckpointError):
                    allocation.next_project({}, "baseline_401_403")
                records.assert_called_once()

    def test_item_joins_use_storage_ids_and_validate_the_author_mapping(self):
        old = allocation.item_query("legacy_0239")
        self.assertNotIn("storage_id", old)
        self.assertNotIn("author_id", old)
        fresh = allocation.item_query("baseline_401_403")
        paired = fresh.replace("FROM issues i", "FROM public.forge_issues i")
        self.assertNotEqual(paired, fresh)
        for profile, sources in allocation.schema.PROJECT_PROFILES.items():
            self.assertEqual(allocation.item_query(profile), paired if 408 in sources else fresh)
        self.assertEqual(fresh.count("storage_id AS id,id AS api_id"), 2)
        self.assertIn("a.api_id=i.author_id", fresh)
        self.assertIn("a.username=i.author", fresh)
        with self.assertRaises(snapshot.CheckpointError):
            allocation.reconcile([dict(ROWS[0], author=None), *ROWS[1:]], PROJECTS, 45)

    def test_project_sequence_accounts_for_is_called_and_bounds(self):
        for value, called in ((44, True), (45, False), (50, True)):
            self.assertEqual(allocation.first_project(dict(last_value=value, is_called=called)), value+int(called))
        for value, called in ((44, False), (2, True), (2**63-1, True), (45, 0), (45.0, False)):
            with self.subTest(value=value, called=called), self.assertRaises(snapshot.CheckpointError):
                allocation.first_project(dict(last_value=value, is_called=called))

    def test_source_links_and_project_route_are_not_interchangeable(self):
        for key in ("id", "path", "source"):
            changed = deepcopy(PROJECTS)
            changed[0][key], changed[1][key] = changed[1][key], changed[0][key]
            with self.subTest(key=key), self.assertRaises(snapshot.CheckpointError):
                allocation.reconcile(ROWS, changed, 45)

    def test_duplicate_iids_must_still_have_correct_receipts_and_global_ids(self):
        self.assertEqual(len(self.graph), 6)
        for key, value in (("iid", True), ("iid", 2), ("project", 43), ("id", 8), ("id", True), ("source", 401),
                           ("last_iid", 1), ("author", "bob")):
            with self.subTest(key=key), self.assertRaises(snapshot.CheckpointError):
                allocation.reconcile([dict(ROWS[0], **{key: value}), *ROWS[1:]], PROJECTS, 45)

    def test_initial_review_counter_required_even_before_writes(self):
        imported = [dict(r, last_iid=1) for r in ROWS if r["iid"] == 1]
        self.assertEqual(len(allocation.reconcile(imported, PROJECTS[:3])), 3)
        for value in (None, True, 2):
            imported[-1]["last_iid"] = value
            with self.assertRaises(snapshot.CheckpointError):
                allocation.reconcile(imported, PROJECTS[:3])

    def test_readback_binds_imported_note_to_native_id_and_correct_actor(self):
        data = responses()
        allocation.read(data.__getitem__, self.graph, PROJECTS, COMMITS, USERS)
        for change in (dict(noteable_id=400), dict(author=dict(username="bob", id=20)), dict(body="Note 401")):
            altered = deepcopy(data)
            altered["/projects/42/issues/1/notes"][0].update(change)
            with self.assertRaises(snapshot.CheckpointError):
                allocation.read(altered.__getitem__, self.graph, PROJECTS, COMMITS, USERS)

    def test_api_drift_with_unchanged_counts_and_valid_project_numbers(self):
        for change in (dict(id=87), dict(iid=True), dict(project_id=44), dict(author=dict(username="alice")),
                       dict(source_project_id=42), dict(sha=COMMITS[2]), dict(source_branch="main")):
            data = responses()
            data["/projects/42/merge_requests/1"].update(change)
            with self.assertRaises(snapshot.CheckpointError):
                allocation.read(data.__getitem__, self.graph, PROJECTS, COMMITS, USERS)

    def test_create_checks_target_project_sequence_before_more_writes(self):
        paths = []

        def post(path, payload):
            paths.append(path)
            return dict(id=44, path_with_namespace="bob/fresh-after-import")

        with self.assertRaisesRegex(snapshot.CheckpointError, "first project"):
            allocation.write(post, 45)
        self.assertEqual(paths, ["/projects"])

    def test_unavailable_build_stops_before_database(self):
        with tempfile.TemporaryDirectory() as work, patch.object(snapshot, "cluster", side_effect=AssertionError):
            binary = Path(work)/"candidate"
            binary.write_bytes(b"fixture")
            with patch.object(allocation.schema, "git", return_value=b"source"), self.assertRaisesRegex(
                    snapshot.CheckpointError, "executable"):
                allocation.run(binary, "0"*64, "a"*40)

    def test_cannot_promote_an_import_only_receipt(self):
        with (patch.object(allocation.schema, "git", return_value=b"source"),
              patch.object(allocation.migration, "run", return_value={"database": "170012"}),
              self.assertRaisesRegex(snapshot.CheckpointError, "post-import proof")):
            allocation.run(None, "0"*64, "a"*40)


if __name__ == "__main__":
    unittest.main()
