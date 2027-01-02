"""Offline checks for the D02 inventory comparator."""
import hashlib
import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import schema
from snapshot import CheckpointError


class SchemaTests(unittest.TestCase):
    def test_project_profile_distinguishes_exact_histories(self):
        histories = tuple(schema.PROJECT_PROFILES.values())
        self.assertEqual([max(history) for history in histories], [403, 404, 405, 406, 407, 408, 409, 410, 411, 412])
        for end, expected in enumerate(histories, 403):
            self.assertEqual(list(expected), list(range(401, end+1)))
            self.assertEqual({k: histories[-1][k] for k in expected}, expected)
            self.assertEqual(schema.baseline_profile(expected), f"baseline_401_{end}")
            rows = [[version, True, row["sha384"]] for version, row in expected.items()]
            with patch.object(schema, "run_sql", return_value=json.dumps(["bigint", "uuid", rows])):
                self.assertEqual(schema.project_profile({}, expected), f"baseline_401_{end}")
                self.assertEqual(schema.project_relation({}), "public.forge_projects")
                with self.assertRaises(CheckpointError):
                    schema.project_profile({}, expected | {end: dict(expected[end], source="unreviewed.sql")})
                for other in histories:
                    if other != expected:
                        with self.assertRaises(CheckpointError):
                            schema.project_profile({}, other)
            for row in rows:
                updated = [r if r is not row else [r[0], True, "f"*96] for r in rows]
                with (patch.object(schema, "run_sql", return_value=json.dumps(["bigint", "uuid", updated])),
                      self.assertRaises(ValueError)):
                    schema.project_profile({})

    def test_candidate_migrations_come_from_the_linked_server_commit(self):
        with tempfile.TemporaryDirectory() as work:
            benchmark = Path(work) / "companion/benchmark"
            server = Path(work) / "gitcrab"
            benchmark.mkdir(parents=True)
            (benchmark / "server").symlink_to(server)
            (server / "migrations").mkdir(parents=True)
            path = "migrations/0001_demo.sql"
            (server / path).write_bytes(b"SELECT 1;")
            schema.git(server, "init", "-q", "--object-format=sha1")
            schema.git(server, "add", path)
            schema.git(server, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                       "commit", "-qm", "schema")
            candidate = schema.git(server, "rev-parse", "HEAD").decode().strip()
            (server / path).write_bytes(b"uncommitted")
            with patch.object(schema, "ROOT", benchmark):
                self.assertEqual(schema.native_sources(candidate), {
                    1: dict(source=path, sha384=hashlib.sha384(b"SELECT 1;").hexdigest())})

    def test_exact_identity_includes_schema_and_relation(self):
        key = ("column", "public", "issues", "name")
        facts = dict(type="text")
        other = ("column", "archive", "issues", "name")
        out = schema.compare({key: facts, other: facts}, {key: facts})
        self.assertEqual(out["totals"]["column"], {"same_projection": 1, "ce_only": 1})
        self.assertEqual(out["changes"][0]["schema"], "archive")

    def test_type_and_default_drift_are_distinct(self):
        key = ("column", "public", "projects", "id")
        out = schema.compare({key: dict(type="bigint", nullable=False, default=None)},
                             {key: dict(type="uuid", nullable=0)})
        self.assertEqual(out["changes"][0]["fields"], ["default", "nullable", "type"])

    def test_duplicate_catalog_names_do_not_overwrite(self):
        row = b'["database","","","",{}]\n'
        with patch.object(schema, "run_sql", return_value=row*2), self.assertRaisesRegex(CheckpointError, "identity"):
            schema.inventory({})

    def test_baseline_maps_physical_names_and_nullable_columns_without_view_fallback(self):
        ce = {("column", "public", "projects", name): dict(type="character varying", nullable=True)
              for name in ("name", "path")}
        rust = {("column", "public", "projects", "name"): dict(type="character varying", nullable=True),
                ("column", "public", "projects", "id"): dict(type="bigint", nullable=False),
                ("column", "public", "projects", "storage_id"): dict(type="uuid", nullable=False),
                ("view_column", "public", "forge_projects", "name"): dict(type="character varying", nullable=True),
                ("view_column", "public", "issues", "author_id"): dict(type="bigint", nullable=True)}
        mapped = {item["rust"]: item for item in schema.map_fields(ce, rust, baseline=True)}
        self.assertIs(mapped["projects.name"]["rust_nullable"], True)
        self.assertIs(mapped["projects.id"]["rust_nullable"], False)
        self.assertEqual(mapped["projects.id"]["rust_type"], "bigint")
        self.assertEqual(mapped["projects.storage_id"]["rust_type"], "uuid")
        self.assertIs(mapped["projects.path"]["ce_nullable"], True)
        for field in ("projects.path", "issues.author_id"):
            self.assertIsNone(mapped[field]["rust_type"])
            self.assertIsNone(mapped[field]["rust_nullable"])
        self.assertNotIn("projects.api_id", mapped)
        self.assertTrue(all(item["state"] == "unverified" for item in mapped.values()))

    def test_baseline_issue_needs_both_project_keys_and_matching_author_number(self):
        key = "00000000-0000-0000-0000-000000000001"
        ce = dict(projects=[dict(id=11)], users=[dict(id=2, username="reporter")],
                  issues=[dict(project_id=11, iid=1, author_id=2)])
        issue = dict(project_id=key, iid=1, author="reporter", author_id=2)
        rust = dict(projects=[dict(storage_id=key, id=11)], accounts=[dict(api_id=2, username="reporter")],
                    issues=[issue])
        schema.check_issue_attribution(ce, rust, baseline=True)
        for changed in (dict(projects=[dict(id=key, api_id=11)]), dict(issues=[dict(issue, project_id=11)]),
                        dict(issues=[dict(issue, author_id=3)]), dict(issues=[dict(issue, author_id=None)]),
                        dict(issues=[{k: v for k, v in issue.items() if k != "author_id"}])):
            with self.subTest(changed=changed), self.assertRaises(CheckpointError):
                schema.check_issue_attribution(ce, rust | changed, baseline=True)

    def test_physical_issue_pair_must_resolve_to_one_project(self):
        projects = [dict(id=n, storage_id=f"00000000-0000-0000-0000-{n:012}") for n in (1, 2)]
        ce = dict(projects=[dict(id=p["id"]) for p in projects], users=[dict(id=7, username="reporter")],
                  issues=[dict(project_id=p["id"], iid=1, author_id=7) for p in projects])
        first, second = [dict(project_id=p["id"], project_storage_id=p["storage_id"], iid=1,
                              author="reporter", author_id=7) for p in projects]
        rust = dict(projects=projects, accounts=[dict(api_id=7, username="reporter")], issues=[first, second])
        schema.check_issue_attribution(ce, rust, baseline=True)
        old = {k: v for k, v in first.items() if k != "project_storage_id"}
        for changed in (dict(first, project_id=2), dict(first, project_id=True),
                        dict(first, project_storage_id=second["project_storage_id"]),
                        dict(first, project_storage_id=None), old, dict(old, project_id=first["project_storage_id"])):
            with self.subTest(changed=changed), self.assertRaises(CheckpointError):
                schema.check_issue_attribution(ce, dict(rust, issues=[changed, second]), baseline=True)

    def test_altered_failed_missing_and_extra_history(self):
        expected = {version: dict(sha384="a"*96) for version in (1, 3, 5)}
        self.assertEqual(schema.check_history(expected, [(n, True, "a"*96) for n in expected]), [])
        applied = [(1, True, "b"*96), (3, 1, "a"*96), (6, True, "a"*96)]
        self.assertEqual([x["problem"] for x in schema.check_history(expected, applied)],
                         ["checksum", "failed", "missing", "unknown"])
        with self.assertRaisesRegex(CheckpointError, "ambiguous"):
            schema.check_history(expected, applied + applied)

    def test_completed_and_unfinished_background_migrations_with_identical_counts(self):
        complete = dict(ledger=[], migrations=[[3, None], [6, None]], jobs=[[3, 3, 2]])
        active = dict(complete, migrations=[[1, None], [6, None]], jobs=[[1, 3, 1], [6, 2, 1]])
        before, after = [schema.summarize_background(sample, {}) for sample in (complete, active)]
        for key in ("schema_migrations", "background_rows"):
            self.assertEqual(before[key], after[key])
        self.assertEqual(before["risks"], [])
        self.assertEqual((after["unfinished"], after["terminal_unsettled_jobs"]), (1, 1))
        self.assertEqual(len(after["risks"]), 2)

    def test_job_status_totals_cannot_prove_the_finished_parent_is_consistent(self):
        facts = dict(ledger=[], migrations=[[1, None], [3, None]])
        results = [schema.summarize_background(dict(facts, jobs=rows), {}) for rows in (
            [[1, 1, 1], [3, 3, 1]], [[3, 1, 1], [1, 3, 1]], [[None, 1, 1], [3, 3, 1]])]
        self.assertTrue(all(r["jobs"] == {"running": 1, "succeeded": 1} for r in results))
        self.assertEqual([(r["terminal_unsettled_jobs"], r["orphan_jobs"]) for r in results],
                         [(0, 0), (1, 0), (0, 1)])
        self.assertEqual([len(r["risks"]) for r in results], [1, 2, 2])

    def test_unreviewed_background_state_machine_is_rejected(self):
        with patch.object(schema, "git", return_value=b"  state :finished, value: 2\n"), self.assertRaisesRegex(
                CheckpointError, "unreviewed background"):
            schema.background_sources(Path("."))

    def test_empty_ddl_stays_unknown_and_a_pending_migration_fails_collection(self):
        comparison = dict(metadata={}, totals={}, integrity={}, behavior="not_measured")
        for rows, expected in (([], 0), ([[0, None]], 1)):
            background = schema.summarize_background(dict(ledger=[], migrations=rows, jobs=[]), {})
            archive = dict(ce_ddl_background=background, deployed_rails_state="unknown",
                           sqlx_errors=[], sqlx_applied=[])
            with tempfile.TemporaryDirectory() as work, patch("builtins.print") as output:
                status = schema.save(Path(work)/"report", (comparison, archive, [{}, {}]))
                self.assertEqual(status, expected)
                summary = json.loads(output.call_args.args[0])
                self.assertEqual(summary["deployed_rails_state"], "unknown")
                self.assertEqual(summary["ce_ddl_background"]["unfinished"], expected)

    def test_missing_allocator_on_empty_projects_is_unresolved(self):
        empty = dict(sequence=None, projects=0, maximum=None, duplicate_iids=0, orphans=0,
                     null_ids=0, duplicate_ids=0, issues=0, iids_in_multiple_projects=0)
        with patch.object(schema, "sql", side_effect=[b"on", json.dumps(empty)]):
            facts = schema.scope({}, "api_id")
        self.assertEqual(facts, dict(empty, next=None, occupied=None, risks=[
            "projects.api_id missing owned sequence"]))

    def test_unmatched_inputs_fail_before_bootstrap(self):
        with tempfile.TemporaryDirectory() as work, patch.object(schema, "cluster", side_effect=AssertionError):
            binary = Path(work)/"binary"
            binary.write_bytes(b"fixture")
            with self.assertRaisesRegex(CheckpointError, "binary mismatch"):
                schema.experiment(Path(work), "a"*40, binary, "f"*64)
            with patch.object(schema, "git", return_value=b"other"), self.assertRaisesRegex(
                    CheckpointError, "unexpected CE"):
                schema.sources(Path(work), "a"*40)

    def test_mapping_is_unverified_even_with_identical_types(self):
        rows = {("column", "public", "issues", "iid"): {"type": "integer"}}
        mapping = schema.map_fields(rows, rows)
        self.assertTrue(all(item["state"] == "unverified" for item in mapping))
        self.assertTrue(any(item["rust_type"] == item["ce_type"] == "integer" for item in mapping))
        fields = {(item["ce"], item["rust"]) for item in mapping}
        self.assertLessEqual({("projects.id", "projects.api_id"), ("users.id", "accounts.api_id"),
                              ("issues.project_id", "issues.project_id"), ("issues.iid", "issues.iid"),
                              ("issues.author_id", "issues.author")}, fields)

        # Both projects use IID 1. Preserve public IDs while changing physical project keys and row order.
        left, right = "00000000-0000-0000-0000-000000000001", "00000000-0000-0000-0000-000000000002"
        ce = dict(projects=[dict(id=11), dict(id=22)],
                  users=[dict(id=1, username="owner"), dict(id=2, username="reporter")],
                  issues=[dict(project_id=11, iid=1, author_id=1), dict(project_id=22, iid=1, author_id=2)])
        rust = dict(projects=[dict(id=right, api_id=22), dict(id=left, api_id=11)],
                    accounts=[dict(api_id=2, username="reporter"), dict(api_id=1, username="owner")],
                    issues=[dict(project_id=right, iid=1, author="reporter"),
                            dict(project_id=left, iid=1, author="owner")])
        schema.check_issue_attribution(ce, rust)
        first, second = rust["issues"]
        for changed in (
            dict(rust, issues=[dict(first, author="owner"), second]),
            dict(rust, issues=[dict(first, author="owner"), dict(second, author="reporter")]),
            dict(rust, accounts=[dict(api_id=1, username="reporter"), dict(api_id=2, username="owner")]),
        ):
            with self.subTest(changed=changed), self.assertRaisesRegex(CheckpointError, "issue author"):
                schema.check_issue_attribution(ce, changed)
        with self.assertRaisesRegex(CheckpointError, "duplicate issue"):
            schema.check_issue_attribution(ce, dict(rust, issues=[first, first]))
        with self.assertRaisesRegex(CheckpointError, "unresolved issue relationship"):
            schema.check_issue_attribution(ce, dict(rust, issues=[dict(first, author="missing"), second]))
        with self.assertRaisesRegex(CheckpointError, "invalid issue mapping ID"):
            bad = [dict(ce["issues"][0], author_id=True), ce["issues"][1]]
            schema.check_issue_attribution(dict(ce, issues=bad), rust)


if __name__ == "__main__":
    unittest.main()
