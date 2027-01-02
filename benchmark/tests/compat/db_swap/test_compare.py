"""Offline regression tests for DB swap reporting."""
import json
from pathlib import Path
import tempfile
import unittest

from compare import normalize, report


def copy_witness(label):
    shared = dict(postgres="180007", projects=2, issues=3, merge_requests=1, git_contents_equal=True)
    if label == "B":
        return dict(shared, project_id_type="bigint", sqlx_table_before=False, sqlx_table_after=False,
                    tables=1142, git_head_files=4)
    if label == "C":
        return dict(shared, project_id_type="uuid", sqlx_table_before=True, source_postgres="170012",
                    tables=227, git_head_files=2)
    raise ValueError(label)


CE_IDENTITY = {
    "project_storage_id_type": None, "rails_table_before": True, "migration_count": 2071,
    "migration_latest": "20261112221109", "migration_successful": True,
}


LATEST_NATIVE_VERSION = 415
NATIVE_HISTORY = [(version - 400, str(version)) for version in range(403, LATEST_NATIVE_VERSION + 1)]


def project_namespace_witness(label):
    witness = dict(copy_witness(label), namespace_settings=3, compliance_management_frameworks=0,
                   pg_trgm=True, namespace_details=5, namespaces=5, project_namespaces=2)
    if label == "B":
        return dict(witness, **CE_IDENTITY, namespaces=8)
    return dict(witness, project_id_type="bigint", project_storage_id_type="uuid",
                rails_table_before=False, migration_count=13, migration_latest="413", migration_successful=True)


def run():
    return {
        "started": True,
        "cases": {
            "projects.create": {"kind": "rest", "ok": True, "status": 201,
                                "body": {"name": "sample", "labels": ["abc"]},
                                "headers": {"X-Total": "1"}},
            "git": {"kind": "git", "ok": True},
            "readback": {"kind": "check", "ok": True},
        },
        "metrics": {"samples": 1, "scope": "application PSS", "p95_ms": 8.6},
    }


class Comparison(unittest.TestCase):
    def setUp(self):
        self.runs = {key: run() for key in ("ce", "rust", "B", "C")}
        for label in ("B", "C"):
            self.runs[label]["witness"] = copy_witness(label)
        self.runs["C"]["probes"] = {"read": ["transaction completed"], "write": ["transaction completed"]}
        self.data = {"runs": self.runs, "gitcrab": "sample", "ce": "reference", "version": "19.6.2"}
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.out = Path(directory.name)

    def evaluate(self):
        result = report(self.data, self.out)
        self.assertEqual(result, json.loads((self.out / "diff.json").read_text()))
        self.markdown = (self.out / "compat_report.md").read_text()
        return result

    def test_normalization_keeps_stable_data_and_structure(self):
        def body(port, number, commit):
            base = f"http://127.0.0.1:{port}"
            raw = {"id": number, "created_at": str(number), "author": {"id": number},
                   "name": "sample", "empty": None, "path": f"{base}/projects/{number}/commits/{commit}",
                   "labels": ["one", "two"], "items": [True, 1, 0.1]}
            return normalize(raw, base)
        a = body(1234, 1, "a" * 40)
        self.assertEqual(a, body(4321, 2, "b" * 40))
        self.assertEqual(a["name"], "sample")
        self.assertIsNone(a["empty"])
        self.assertIs(type(a["id"]), int)
        self.assertIs(type(a["created_at"]), str)
        self.assertEqual(a["labels"], ["one", "two"])
        self.assertEqual([type(i) for i in a["items"]], [bool, int, float])

    def test_private_values_absent_from_both_files(self):
        case = self.runs["ce"]["cases"]["projects.create"]
        case["body"] = {"username": "private-user", "name": "private-name",
                        "author_email": "private@example.invalid",
                        "runners_token": "private-token", "password": ["private-entry"],
                        "fingerprint_sha256": "private-fingerprint",
                        "ssh_url_to_repo": "ssh://git@127.0.0.1:39111/sample.git"}
        case["headers"] = {"Authorization": "Basic private-auth", "Set-Cookie": "private-cookie"}
        self.runs["ce"]["errors"] = ["GET /user glpat-private-error", "Authorization: Basic private-value"]
        result = self.evaluate()
        output = json.dumps(result) + self.markdown
        self.assertNotIn("private", output)
        self.assertNotIn("39111", output)
        self.assertIn("/body/username", output)

    def test_ip_lists_and_work_item_ids_keep_structure_and_route(self):
        body = {"last_used_ips": ["192.0.2.1", "2001:db8::1", None, 17],
                "web_url": "/sample/-/work_items/44"}
        clean = normalize(body, "")
        self.assertEqual(clean["last_used_ips"], ["<redacted>", "<redacted>", None, 0])
        self.assertEqual(clean["web_url"], "/sample/-/work_items/<id>")
        self.runs["ce"]["cases"]["projects.create"]["body"] = body
        self.runs["rust"]["cases"]["projects.create"]["body"] = {
            "last_used_ips": ["198.51.100.1", 1, None], "web_url": "/sample/-/issues/10"}
        result = self.evaluate()
        self.assertEqual([(d["path"], d["kind"]) for d in result["differences"]],
                         [("/body/last_used_ips/1", "type"), ("/body/last_used_ips/3", "missing"),
                          ("/body/web_url", "value")])
        self.assertNotIn("192.0.2.1", self.markdown + json.dumps(result))

    def test_complete_run_ignores_timing_and_header_case(self):
        case = self.runs["ce"]["cases"]["projects.create"]
        case.update(ms=4.2, headers={"x-total": "1"})
        result = self.evaluate()
        self.assertTrue(result["passed"])
        self.assertEqual(result["differences"], [])
        self.assertIn("application PSS", self.markdown)
        self.assertIn("8.60", self.markdown)

    def test_explicit_pat_expiry_survives_recording_and_comparison(self):
        for side, expiry in (("ce", "2028-02-29"), ("rust", "2028-03-01")):
            body = {"expires_at": expiry, "created_at": side, "last_used_at": side}
            self.runs[side]["cases"]["auth.owner.self"] = {
                "kind": "rest", "ok": True, "status": 200, "body": normalize(body, ""),
            }
        result = self.evaluate()
        self.assertFalse(result["passed"])
        self.assertEqual([(d["case"], d["path"], d["left"]["value"], d["right"]["value"])
                          for d in result["differences"]],
                         [("auth.owner.self", "/body/expires_at", "2028-02-29", "2028-03-01")])
        self.assertIn("2028-02-29", self.markdown)

    def test_only_canonical_nonprivate_expiry_dates_are_retained(self):
        for value in ("2027-02-29", "2028-W01-1", "20280301", "2028-03-01T10:00:00Z",
                      "2028-03-01\n", "2028-03-01 private-value"):
            self.assertEqual(normalize({"expires_at": value}, "")["expires_at"], "<dynamic>")
        self.assertIsNone(normalize({"expires_at": None}, "")["expires_at"])
        private = normalize({"token": {"expires_at": "2028-03-01"}}, "")
        self.assertEqual(private["token"]["expires_at"], "<redacted>")

    def test_differences_by_pointer_and_failure_by_case(self):
        a = self.runs["ce"]["cases"]["projects.create"]
        a["body"]["a/~b"] = True
        b = self.runs["rust"]["cases"]["projects.create"]
        b.update(status=200, body={"name": "other", "labels": ["abc", None], "a/~b": 1},
                 headers={"X-Total": "2"})
        result = self.evaluate()
        self.assertFalse(result["passed"])
        self.assertEqual(result["pairs"]["seed"]["counts"]["failed"], 1)
        diffs = {d["path"]: d for d in result["differences"]}
        self.assertEqual(len(result["differences"]), 5)
        self.assertEqual(diffs["/body/a~1~0b"]["kind"], "type")
        self.assertEqual(diffs["/body/labels/1"]["left"], {"type": "missing"})
        self.assertEqual(diffs["/body/labels/1"]["right"], {"type": "null", "value": None})
        self.assertEqual(diffs["/body/name"]["right"]["value"], "other")
        self.assertEqual(diffs["/headers/x-total"]["left"]["value"], "1")
        self.assertEqual(diffs["/status"]["left"]["value"], 201)
        appendix = self.markdown.split("## Appendix of response differences")[1]
        for path in diffs:
            self.assertIn(path, appendix)
        self.assertIn("boolean ` true ` | integer ` 1 `", appendix)
        self.assertIn("missing | null", appendix)

    def test_appendix_groups_identical_diffs_and_only_shortens_compounds(self):
        text = "stable string " * 20
        for side in ("ce", "rust"):
            cases = self.runs[side]["cases"]
            cases["projects.read"] = cases["projects.create"]
        self.runs["ce"]["cases"]["projects.create"]["body"].update(
            title=text, extra={"summary": text + "compound end"})
        result = self.evaluate()
        self.assertEqual(len(result["differences"]), 4)
        appendix = self.markdown.split("## Appendix of response differences")[1]
        self.assertEqual(appendix.count("projects.create, projects.read"), 2)
        self.assertIn(text, appendix)
        self.assertIn("…", appendix)
        self.assertNotIn("compound end", appendix)
        self.assertIn("compound end", json.dumps(result))

    def test_schema_errors_fail_even_with_equal_payloads(self):
        errors = ["$.namespace.kind missing", "$.name expected string"]
        self.runs["rust"]["cases"]["projects.create"]["schema_errors"] = errors
        result = self.evaluate()
        self.assertFalse(result["passed"])
        self.assertEqual(result["differences"], [])
        self.assertEqual(result["runs"]["rust"]["counts"]["failed"], 1)
        case = result["pairs"]["seed"]["cases"]["projects.create"]
        self.assertEqual(case["rust"]["schema_errors"], errors)
        for message in errors:
            self.assertIn(message, self.markdown)

    def test_failures_independent_of_missing_skipped_and_blocked(self):
        for side in ("ce", "rust"):
            self.runs[side]["cases"]["readback"]["ok"] = False
        self.runs["ce"]["cases"].pop("git")
        self.runs["rust"]["cases"]["projects.create"] = {"kind": "skip", "reason": "no credentials"}
        self.runs["B"] = {"started": False, "errors": ["migration failed"]}
        del self.runs["C"]
        result = self.evaluate()
        self.assertFalse(result["passed"])
        self.assertEqual(result["runs"]["ce"]["counts"]["failed"], 1)
        self.assertEqual(result["pairs"]["seed"]["counts"],
                         dict(passed=0, failed=1, skipped=1, missing=1, blocked=0))
        self.assertEqual(result["runs"]["B"]["startup"], "startup failed")
        self.assertEqual(result["runs"]["C"]["startup"], "blocked")
        self.assertEqual(result["pairs"]["replay"]["counts"]["failed"], 0)
        self.assertEqual(result["totals"]["failed"], 1)
        self.assertEqual(result["totals"]["startup_failed"], 1)
        self.assertEqual(result["totals"]["startup_blocked"], 1)
        self.assertIn("no credentials", self.markdown)
        self.assertIn("migration failed", self.markdown)

    def test_replay_differences_and_errors_fail_independently(self):
        self.runs["B"]["cases"]["git"]["ok"] = False
        result = self.evaluate()
        self.assertFalse(result["passed"])
        self.assertEqual(result["pairs"]["replay"]["counts"]["failed"], 1)
        self.runs["B"]["cases"]["git"]["ok"] = True
        self.runs["B"]["errors"] = ["interrupted"]
        self.assertFalse(self.evaluate()["passed"])

    def test_one_failed_startup_preserves_independent_peer_outcomes(self):
        self.runs["B"] = {"started": False, "errors": ["migration failed"]}
        self.runs["C"]["cases"]["git"]["ok"] = False
        self.runs["C"]["cases"]["readback"] = {"kind": "skip", "reason": "missing fixture"}
        result = self.evaluate()
        self.assertFalse(result["passed"])
        self.assertEqual(result["differences"], [])
        self.assertEqual(result["runs"]["C"]["counts"], dict(passed=1, failed=1, skipped=1))
        self.assertEqual(result["pairs"]["replay"]["counts"]["blocked"], 3)
        self.assertIn("| C · CE on GitCrab data | started | 2 | 1 | 1 | 1 | 0 |", self.markdown)
        self.assertIn("| replay | blocked | — | — | — | — | 3 |", self.markdown)
        self.assertIn("| git | blocked | failed | blocked | — |", self.markdown)
        self.assertIn("missing fixture", self.markdown)

    def test_copy_and_probe_evidence_survives_two_failed_startups(self):
        self.runs["B"] = {"started": False, "witness": {"project_id_type": "bigint", "projects": 1}}
        self.runs["C"] = {
            "started": False,
            "witness": {"project_id_type": "integer", "projects": 2, "issues": 0},
            "probes": {"read": ["transaction completed"],
                       "write": ["PG::UndefinedColumn", "SQLSTATE 42703", "glpat-private"]},
        }
        result = self.evaluate()
        self.assertFalse(result["passed"])
        self.assertEqual(result["totals"]["startup_failed"], 2)
        self.assertEqual(result["totals"]["failed"], 0)
        self.assertEqual(result["runs"]["C"]["counts"]["passed"], 0)
        self.assertEqual(result["runs"]["C"]["witness"], self.runs["C"]["witness"])
        self.assertEqual(result["runs"]["C"]["probes"]["read"], ["transaction completed"])
        self.assertIn("**Replay blocked.**", self.markdown)
        self.assertIn("Paired contracts evaluated **3**", self.markdown)
        self.assertIn("| replay | blocked | — | — | — | — | — |", self.markdown)
        self.assertIn("| Field | B | C |", self.markdown)
        self.assertIn("| project_id_type | bigint | integer |", self.markdown)
        self.assertIn("| issues | — | 0 |", self.markdown)
        self.assertIn("| C | read | transaction completed |", self.markdown)
        self.assertIn("| C | write | PG::UndefinedColumn, SQLSTATE 42703", self.markdown)
        self.assertNotIn("glpat-private", self.markdown + json.dumps(result))

    def test_no_evidence_cannot_pass(self):
        for label in ("B", "C"):
            self.runs[label]["cases"] = {}
        self.assertFalse(self.evaluate()["passed"])
        self.data["expected"] = {"replay": ["git"]}
        self.assertEqual(self.evaluate()["pairs"]["replay"]["counts"]["missing"], 1)

    def test_seed_evidence_cannot_substitute_for_replay(self):
        self.runs["C"]["phase"] = "seed"
        self.assertFalse(self.evaluate()["passed"])

    def assert_copy_blocked(self, label, reason):
        result = self.evaluate()
        self.assertFalse(result["passed"])
        self.assertTrue(result["pairs"]["seed"]["passed"])
        replay = result["pairs"]["replay"]
        self.assertFalse(replay["ready"])
        self.assertEqual(replay["counts"]["blocked"], 3)
        self.assertEqual(replay["counts"]["passed"], 0)
        self.assertEqual(replay["cases"]["git"][label]["result"], "blocked")
        other = "C" if label == "B" else "B"
        self.assertEqual(replay["cases"]["git"][other]["result"], "passed")
        self.assertEqual(result["runs"][label]["startup"], "started")
        error, = result["runs"][label]["errors"]
        self.assertIn(reason, error)
        self.assertIn(f"- {label} — {error}", self.markdown)
        self.assertNotIn("Recorded cases passed", self.markdown)

    def test_copy_witness_required_on_each_replay_target(self):
        for label in ("B", "C"):
            run = self.runs[label]
            del run["witness"]
            self.assert_copy_blocked(label, "witness")
            for malformed in (None, {}, ["bad"], 1, "invalid"):
                with self.subTest(label=label, malformed=malformed):
                    run["witness"] = malformed
                    self.assert_copy_blocked(label, "witness")
            run["witness"] = copy_witness(label)
        self.assertTrue(self.evaluate()["passed"])

    def test_git_copy_requires_true_and_a_positive_head_count(self):
        for label in ("B", "C"):
            for key, bad in (("git_contents_equal", (False, 1, "true", None)),
                             ("git_head_files", (0, -1, True, 1.5, "1", None))):
                witness = self.runs[label]["witness"] = copy_witness(label)
                del witness[key]
                self.assert_copy_blocked(label, key)
                for value in bad:
                    with self.subTest(label=label, key=key, value=value):
                        witness[key] = value
                        self.assert_copy_blocked(label, key)
            self.runs[label]["witness"] = copy_witness(label)

    def test_database_copy_requires_typed_counts_versions_and_ledger_state(self):
        for label in ("B", "C"):
            bad = dict.fromkeys(("tables", "projects", "issues", "merge_requests"), (0, -1, True, 1.0, "1"))
            bad["postgres"] = (180007, True, "unknown", "")
            bad["sqlx_table_before"] = (label == "B", int(label == "C"), "false")
            if label == "B":
                bad["sqlx_table_after"] = (0, "false", None)
            else:
                bad["source_postgres"] = (170012, "invalid", None)
            for key, values in bad.items():
                witness = self.runs[label]["witness"] = copy_witness(label)
                del witness[key]
                self.assert_copy_blocked(label, key)
                for value in values:
                    with self.subTest(label=label, key=key, value=value):
                        witness[key] = value
                        self.assert_copy_blocked(label, key)
            self.runs[label]["witness"] = copy_witness(label)

    def test_database_copy_rejects_wrong_origin_and_mixed_witnesses(self):
        for label, other, foreign_key in (("B", "C", "source_postgres"), ("C", "B", "sqlx_table_after")):
            run = self.runs[label]
            run["witness"] = copy_witness(other)
            self.assert_copy_blocked(label, "project_id_type")
            run["witness"] = copy_witness(label)
            run["witness"][foreign_key] = copy_witness(other)[foreign_key]
            self.assert_copy_blocked(label, foreign_key)
            run["witness"] = copy_witness(label)

    def test_replay_distinguishes_numeric_project_ids_by_origin(self):
        ce = self.runs["B"]["witness"]
        ce.update(project_storage_id_type=None, rails_table_before=True, migration_count=125,
                  migration_latest="20261112221109", migration_successful=True)
        rust = self.runs["C"]["witness"]
        rust.update(project_id_type="bigint", project_storage_id_type="uuid", rails_table_before=False,
                    migration_count=3, migration_latest="403", migration_successful=True)
        self.assertTrue(self.evaluate()["passed"])
        for label, other in (("B", rust), ("C", ce)):
            original = self.runs[label]["witness"]
            self.runs[label]["witness"] = other
            self.assert_copy_blocked(label, "copy")
            self.runs[label]["witness"] = original

    def test_gitcrab_403_origin_rejects_both_forms_of_uuid_copy(self):
        pg = dict(project_id_type="bigint", project_storage_id_type="uuid", projects=True,
                  migrations=3, latest="403", successful=True, server_version_num=170012)
        self.runs["rust"]["runtime"] = dict(origin="rust", postgres=pg)
        witness = self.runs["C"]["witness"]
        with self.subTest(witness="legacy"):
            self.assert_copy_blocked("C", "origin")
        witness.update(project_storage_id_type=None, rails_table_before=False,
                       migration_count=348, migration_latest="400", migration_successful=True)
        with self.subTest(witness="extended"):
            self.assert_copy_blocked("C", "origin")
        witness.update(project_id_type="bigint", project_storage_id_type="uuid",
                       migration_count=3, migration_latest="403")
        self.assertTrue(self.evaluate()["passed"])

    def test_numeric_gitcrab_copy_requires_the_same_complete_history_as_its_origin(self):
        pg = dict(project_id_type="bigint", project_storage_id_type="uuid", projects=True,
                  successful=True, server_version_num=170012)
        self.runs["rust"]["runtime"] = dict(origin="rust", postgres=pg)
        witness = self.runs["C"]["witness"]
        witness.update(project_id_type="bigint", project_storage_id_type="uuid",
                       rails_table_before=False, migration_successful=True)
        settings = dict(namespace_settings=3, compliance_management_frameworks=0, pg_trgm=True)
        for origin in NATIVE_HISTORY:
            pg["migrations"], pg["latest"] = origin
            for copied in NATIVE_HISTORY:
                with self.subTest(origin=origin, copied=copied):
                    witness["migration_count"], witness["migration_latest"] = copied
                    self.runs["C"]["witness"] = witness | settings if int(copied[1]) >= 410 else witness
                    self.runs["B"]["witness"] = copy_witness("B")
                    if max(int(origin[1]), int(copied[1])) >= 410:
                        self.runs["B"]["witness"].update(settings)
                    if int(copied[1]) >= 412:
                        self.runs["C"]["witness"].update(namespace_details=4, namespaces=4)
                    if max(int(origin[1]), int(copied[1])) >= 412:
                        self.runs["B"]["witness"].update(CE_IDENTITY, namespace_details=5, namespaces=8)
                    if int(copied[1]) >= 413:
                        self.runs["C"]["witness"]["project_namespaces"] = 2
                    if max(int(origin[1]), int(copied[1])) >= 413:
                        self.runs["B"]["witness"]["project_namespaces"] = 2
                    if origin == copied:
                        self.assertTrue(self.evaluate()["passed"])
                    else:
                        self.assert_copy_blocked("C", "Copy does not match the origin database")

    def test_copy_history_matches_the_corresponding_seed_runtime(self):
        for origin, target, key, count, latest, version in (
                ("ce", "B", "bigint", 2071, "20261112221109", 180007),
                ("rust", "C", "uuid", 348, "400", 170012)):
            pg = dict(project_id_type=key, projects=True, migrations=count, latest=latest,
                      successful=True, server_version_num=version)
            self.runs[origin]["runtime"] = dict(origin=origin, postgres=pg)
            self.assertTrue(self.evaluate()["passed"])
            witness = self.runs[target]["witness"]
            witness.update(project_storage_id_type=None, rails_table_before=origin == "ce",
                           migration_count=count, migration_latest=latest, migration_successful=True)
            self.assertTrue(self.evaluate()["passed"])
            for field, value in (("migrations", count - 1), ("latest", str(int(latest) - 1)),
                                 ("successful", False), ("server_version_num", version + 1)):
                with self.subTest(target=target, field=field):
                    self.runs[origin]["runtime"]["postgres"] = dict(pg, **{field: value})
                    self.assert_copy_blocked(target, "origin")
            self.runs[origin]["runtime"]["postgres"] = pg

    def test_gitcrab_410_requires_ce_settings_even_when_the_whole_set_is_absent(self):
        witness = self.runs["C"]["witness"]
        witness.update(project_id_type="bigint", project_storage_id_type="uuid",
                       rails_table_before=False, migration_successful=True,
                       namespace_settings=3, compliance_management_frameworks=0, pg_trgm=True)
        self.runs["B"]["witness"].update(CE_IDENTITY)
        for latest in (410, 411, 412):
            with self.subTest(source="copy", latest=latest):
                witness.update(migration_count=latest - 400, migration_latest=str(latest))
                if latest == 412:
                    witness.update(namespace_details=4, namespaces=4)
                self.assert_copy_blocked("B", "namespace settings")
        del self.runs["C"]
        for latest in (410, 411, 412):
            with self.subTest(source="runtime", latest=latest):
                self.runs["rust"]["runtime"] = dict(origin="rust", postgres=dict(
                    project_id_type="bigint", project_storage_id_type="uuid", projects=True,
                    migrations=latest - 400, latest=str(latest), successful=True, server_version_num=170012))
                result = self.evaluate()
                self.assertIn("namespace settings", " ".join(result["runs"]["B"]["errors"]))
                self.assertEqual(result["pairs"]["replay"]["cases"]["git"]["B"]["result"], "blocked")

    def test_412_requires_namespace_details_counts_on_both_copies(self):
        ce = self.runs["B"]["witness"]
        ce.update(CE_IDENTITY, namespace_settings=3, compliance_management_frameworks=0, pg_trgm=True,
                  namespace_details=4, namespaces=8)
        native = self.runs["C"]["witness"]
        native.update(project_id_type="bigint", project_storage_id_type="uuid", rails_table_before=False,
                      migration_count=12, migration_latest="412", migration_successful=True,
                      namespace_settings=3, compliance_management_frameworks=0, pg_trgm=True,
                      namespace_details=5, namespaces=5)
        self.assertTrue(self.evaluate()["passed"])
        for label in ("B", "C"):
            witness = self.runs[label]["witness"]
            for field in ("namespace_details", "namespaces"):
                valid = witness.pop(field)
                self.assert_copy_blocked(label, "namespace_details")
                for count in (True, 0, -1, 4.0, None, "5"):
                    with self.subTest(label=label, field=field, count=count):
                        witness[field] = count
                        self.assert_copy_blocked(label, "namespace_details")
                witness[field] = valid
        with self.subTest(case="more CE details than namespaces"):
            self.runs["B"]["witness"] = ce | {"namespace_details": ce["namespaces"] + 1}
            self.assert_copy_blocked("B", "namespace_details")
        with self.subTest(case="new counts without CE history"):
            self.runs["B"]["witness"] = {k: v for k, v in ce.items() if k not in CE_IDENTITY}
            self.assert_copy_blocked("B", "migration history")
        self.runs["B"]["witness"] = ce
        native["namespace_details"] = 4
        self.assert_copy_blocked("C", "namespace_details")
        for version in (410, 411):
            native.update(migration_count=version - 400, migration_latest=str(version), namespace_details=5)
            self.assert_copy_blocked("C", "Unexpected namespace_details")
        del self.runs["C"], ce["namespaces"], ce["namespace_details"]
        self.runs["rust"]["runtime"] = {"origin": "rust", "postgres": {
            "project_id_type": "bigint", "project_storage_id_type": "uuid", "projects": True,
            "migrations": 12, "latest": "412", "successful": True, "server_version_num": 170012}}
        result = self.evaluate()
        self.assertIn("namespace_details", " ".join(result["runs"]["B"]["errors"]))
        self.assertEqual(result["pairs"]["replay"]["cases"]["git"]["B"]["result"], "blocked")

    def test_413_requires_one_project_namespace_per_project_on_both_copies(self):
        for label in ("B", "C"):
            self.runs[label]["witness"] = project_namespace_witness(label)
        self.assertTrue(self.evaluate()["passed"])
        for label in ("B", "C"):
            witness = self.runs[label]["witness"]
            valid = witness.pop("project_namespaces")
            self.assert_copy_blocked(label, "project_namespaces")
            for count in (True, 0, 1, 3, 2.0, None, "2"):
                with self.subTest(label=label, count=count):
                    witness["project_namespaces"] = count
                    self.assert_copy_blocked(label, "project_namespaces")
            witness["project_namespaces"] = valid
        witness.update(migration_latest="412", migration_count=12)
        self.assert_copy_blocked("C", "Unexpected project_namespaces")
        del self.runs["C"], self.runs["B"]["witness"]["project_namespaces"]
        self.runs["rust"]["runtime"] = {"origin": "rust", "postgres": {
            "project_id_type": "bigint", "project_storage_id_type": "uuid", "projects": True,
            "migrations": 13, "latest": "413", "successful": True, "server_version_num": 170012}}
        result = self.evaluate()
        self.assertIn("project_namespaces", " ".join(result["runs"]["B"]["errors"]))
        self.assertEqual(result["pairs"]["replay"]["cases"]["git"]["B"]["result"], "blocked")

    def test_numeric_gitcrab_id_requires_storage_and_complete_history(self):
        self.runs["B"]["witness"].update(CE_IDENTITY, namespace_settings=4, compliance_management_frameworks=1,
                                         pg_trgm=True, namespace_details=5, namespaces=8, project_namespaces=2)
        witness = self.runs["C"]["witness"]
        witness["project_id_type"] = "bigint"
        self.assert_copy_blocked("C", "project_id_type")
        witness.update(project_storage_id_type="uuid", rails_table_before=False,
                       migration_count=3, migration_latest="403", migration_successful=True)
        for field, values in (("project_storage_id_type", (None, "bigint")),
                              ("migration_count", (2, *(count for count, _ in NATIVE_HISTORY[1:]), 3.0)),
                              ("migration_latest", ("400", "402", *(v for _, v in NATIVE_HISTORY[1:]), 403)),
                              ("migration_successful", (False, 1)),
                              ("rails_table_before", (True, 0))):
            valid = witness.pop(field)
            self.assert_copy_blocked("C", "copy")
            for value in values:
                with self.subTest(field=field, value=value):
                    witness[field] = value
                    self.assert_copy_blocked("C", "copy")
            witness[field] = valid

        for count, latest in NATIVE_HISTORY:
            for wrong in (count - 1, count + 1):
                with self.subTest(count=wrong, latest=latest):
                    witness.update(migration_count=wrong, migration_latest=latest)
                    self.assert_copy_blocked("C", "migration history")

        future = LATEST_NATIVE_VERSION + 1
        witness.update(migration_count=future - 400, migration_latest=str(future))
        self.assert_copy_blocked("C", "migration history")

        base = witness
        for latest in (410, 411, 412):
            witness = dict(base, migration_count=latest - 400, migration_latest=str(latest))
            self.runs["C"]["witness"] = witness
            if latest == 412:
                witness.update(namespace_details=4, namespaces=4)
            self.assert_copy_blocked("C", "copy")
            witness.update(namespace_settings=3, compliance_management_frameworks=0, pg_trgm=True)
            self.assertTrue(self.evaluate()["passed"])
            for field, values in (("namespace_settings", (False, None, -1, "1")),
                                  ("compliance_management_frameworks", (True, None, -1, 0.0)),
                                  ("pg_trgm", (False, None, 1))):
                valid = witness.pop(field)
                self.assert_copy_blocked("C", "copy")
                for value in values:
                    with self.subTest(latest=latest, field=field, value=value):
                        witness[field] = value
                        self.assert_copy_blocked("C", "copy")
                witness[field] = valid

    def test_native_ce_and_uuid_gitcrab_require_consistent_origin_evidence(self):
        for label, latest in (("B", "20261112221109"), ("C", "400")):
            witness = self.runs[label]["witness"]
            witness.update(project_storage_id_type=None, rails_table_before=label == "B",
                           migration_count=125, migration_latest=latest, migration_successful=True)
            self.assertTrue(self.evaluate()["passed"])
            witness["migration_latest"] = "0" * 14
            self.assert_copy_blocked(label, "copy")
            witness["migration_latest"] = latest
            for field, bad in (("project_storage_id_type", "uuid"), ("rails_table_before", label != "B"),
                               ("migration_count", True), ("migration_latest", "403"),
                               ("migration_successful", False)):
                with self.subTest(label=label, field=field):
                    valid = witness.pop(field)
                    self.assert_copy_blocked(label, "copy")
                    witness[field] = bad
                    self.assert_copy_blocked(label, "copy")
                    witness[field] = valid

    def test_matching_workload_requires_both_active_record_probes(self):
        control = self.evaluate()
        self.assertTrue(control["passed"])
        good = self.runs["C"].pop("probes")
        for probes in (None, {}, {"read": good["read"]}, {"write": good["write"]},
                       {**good, "write": ["probe error"]}, {**good, "read": ["SQLSTATE 42703"]},
                       {**good, "write": ["transaction completed", "probe error"]}):
            with self.subTest(probes=probes):
                if probes is not None:
                    self.runs["C"]["probes"] = probes
                result = self.evaluate()
                self.assertFalse(result["passed"])
                self.assertEqual(result["totals"], control["totals"])
                self.assertEqual(result["runs"]["C"]["probes"], probes or {})
                self.assertIn("ActiveRecord", self.markdown)
                self.assertNotIn("Recorded cases passed", self.markdown)

    def test_failed_or_empty_sample_series_cannot_pass(self):
        for metrics in [{"samples": 1, "failures": 1}, {"samples": 0}]:
            with self.subTest(metrics=metrics):
                self.runs["B"]["metrics"] = metrics
                result = self.evaluate()
                self.assertFalse(result["passed"])
                self.assertEqual(result["totals"]["failed"], 0)

    def test_missing_body_is_different_from_recorded_null(self):
        for label in ("ce", "rust"):
            self.runs[label]["cases"]["projects.create"]["body"] = None
        self.assertTrue(self.evaluate()["passed"])
        for label in ("ce", "rust"):
            del self.runs[label]["cases"]["projects.create"]["body"]
        self.assertFalse(self.evaluate()["passed"])


if __name__ == "__main__":
    unittest.main()
