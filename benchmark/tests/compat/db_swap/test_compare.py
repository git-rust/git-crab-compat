"""Offline regression tests for DB swap reporting."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from compare import ci_summary, normalize, report
from exchange import signatures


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

    def test_ci_summary_keeps_counts_numeric_samples_and_b_ledger_presence(self):
        run = dict(startup="started", counts=dict(passed=3, failed=0, skipped=0),
                   metrics=dict(samples=1, p95_ms=8.6), errors=0)
        counts = dict(passed=3, failed=0, skipped=0, missing=0, blocked=0)
        self.assertEqual(ci_summary(self.evaluate()), {
            "passed": True,
            "runs": {"ce": run, "rust": run, "B": dict(run, sqlx_table_after=False), "C": run},
            "pairs": {"seed": dict(counts=counts, failed_cases=[]), "replay": dict(counts=counts)},
        })

    def test_ci_summary_limits_b_ledger_presence_to_verified_startup_attempts(self):
        target = self.runs["B"]
        target.update(started=False, cases={})
        target["witness"].update(CE_IDENTITY)
        for present in (False, True):
            target["witness"]["sqlx_table_after"] = present
            result = self.evaluate()
            summary = ci_summary(result)
            self.assertIs(summary["runs"]["B"].get("sqlx_table_after"), present)
            self.assertFalse(summary["passed"])
            self.assertEqual(summary["pairs"]["replay"]["counts"]["blocked"], 3)
        for value in (0, 1, None, "false", "true", [], {}):
            with self.subTest(value=value):
                result["runs"]["B"]["witness"]["sqlx_table_after"] = value
                self.assertNotIn("sqlx_table_after", ci_summary(result)["runs"]["B"])
        target["started"] = None
        self.assertNotIn("sqlx_table_after", ci_summary(self.evaluate())["runs"]["B"])
        target["started"] = False
        self.runs["ce"]["runtime"] = dict(origin="ce", postgres=dict(
            project_id_type="bigint", project_storage_id_type=None, projects=True, successful=True,
            migrations=2071, latest=CE_IDENTITY["migration_latest"], server_version_num=180008))
        self.assertNotIn("sqlx_table_after", ci_summary(self.evaluate())["runs"]["B"])

    def test_ci_summary_excludes_details_and_unlisted_case_names_on_failure(self):
        marker = "synthetic-private-marker"
        self.runs["B"] = dict(started=False, errors=[marker])
        self.runs["rust"]["cases"]["projects.create"]["body"]["name"] = marker
        self.runs["ce"]["cases"][marker] = dict(kind="check", ok=False, reason=marker)
        self.runs["rust"]["cases"][marker] = dict(kind="check", ok=True)
        result = self.evaluate()
        result["details"] = marker
        result["runs"]["ce"]["metrics"][marker] = 123
        result["pairs"]["seed"]["counts"][marker] = 456
        summary = ci_summary(result)
        self.assertFalse(summary["passed"])
        self.assertNotIn(marker, json.dumps(summary))
        self.assertEqual(summary["runs"]["B"], dict(
            startup="startup failed", errors=1, counts=dict(passed=0, failed=0, skipped=0), metrics={}))
        self.assertEqual(summary["pairs"]["seed"]["failed_cases"], ["projects.create"])
        self.assertEqual(summary["pairs"]["seed"]["counts"]["failed"], 2)
        self.assertEqual(summary["pairs"]["replay"]["counts"]["blocked"], 3)

    def test_ci_summary_limits_one_sided_replay_to_planned_ids_and_outcomes(self):
        marker = "synthetic-private-marker"
        self.data["expected"] = json.loads(Path(__file__).with_name("cases.json").read_text())
        self.runs["B"] = dict(started=False, errors=[marker])
        self.runs["C"]["cases"] = {
            "fixture.ids": dict(kind="check", ok=True),
            "mr.read": dict(kind="rest", ok=False, status=503, headers={}, body=marker, schema_errors=[marker]),
            "perf.success": dict(kind="skip", reason=marker),
            **{name: dict(kind="check", ok=False) for name in
               (marker, "git", "issues", "replay.existing", "replay.write")},
        }
        result = self.evaluate()
        summary = ci_summary(result)
        self.assertEqual(summary["runs"]["C"].get("replay_cases"), {
            "fixture.ids": "passed", "mr.read": "failed", "perf.success": "skipped",
        })
        self.assertNotIn("replay_cases", summary["runs"]["B"])
        self.assertNotIn(marker, json.dumps(summary))
        self.assertEqual(summary["pairs"]["replay"]["counts"],
                         dict(blocked=125, passed=0, failed=0, skipped=0, missing=0))
        self.assertFalse(summary["passed"])
        result["pairs"]["replay"]["cases"]["mr.read"]["C"]["result"] = marker
        self.assertNotIn(marker, json.dumps(ci_summary(result)))

    def test_ci_summary_requires_started_peer_and_verified_copy_for_replay_ids(self):
        self.runs["C"]["started"] = False
        self.runs["B"]["cases"] = {"fixture.ids": dict(kind="check", ok=True)}
        result = self.evaluate()
        self.assertEqual(ci_summary(result)["runs"]["B"].get("replay_cases"), {"fixture.ids": "passed"})
        for key, value in (("startup", "startup failed"), ("witness", {})):
            invalid = deepcopy(result)
            invalid["runs"]["B"][key] = value
            self.assertNotIn("replay_cases", ci_summary(invalid)["runs"]["B"])
        del result["pairs"]["replay"]["cases"]
        self.assertNotIn("replay_cases", ci_summary(result)["runs"]["B"])

    def test_ci_summary_rejects_invalid_public_values(self):
        control = self.evaluate()
        for field, value in (("startup", "synthetic-marker"), ("samples", True),
                             ("p95_ms", float("nan")), ("rps", "synthetic-marker")):
            with self.subTest(field=field):
                result = deepcopy(control)
                ce = result["runs"]["ce"]
                target = ce if field == "startup" else ce["metrics"]
                target[field] = value
                with self.assertRaises(ValueError) as error:
                    ci_summary(result)
                self.assertNotIn("synthetic-marker", str(error.exception))

    def test_ci_summary_recognizes_only_exact_swap_diagnostics(self):
        migration = 'while executing migration 1: error returned from database: relation "projects" already exists'
        read = "column projects.path does not exist"
        write = "unknown attribute 'author_id' for SwapIssue"
        self.runs["B"] = dict(started=False, errors=[
            migration, "incompatible schema: projects.id is bigint, GitCrab requires UUID"])
        self.runs["C"] = dict(started=False, errors=[
            "Rails unavailable, last HTTP status 502", "ActiveRecord::StatementInvalid",
            "PG::UndefinedTable", 'relation "application_settings" does not exist'],
            probes=dict(read=["PG::UndefinedColumn", "SQLSTATE 42703", read],
                        write=["ActiveModel::UnknownAttributeError", write]))
        runs = ci_summary(self.evaluate())["runs"]
        self.assertEqual(runs["B"]["codes"], ["projects_already_exists", "projects_id_bigint"])
        self.assertEqual(runs["C"]["codes"], ["missing_application_settings", "missing_projects_path",
                                              "rails_502", "statement_invalid", "undefined_table", "unknown_issue_author"])

        marker = "synthetic-private-marker"
        self.runs["B"]["errors"] = [migration + marker, "PG::UndefinedTable"]
        self.runs["C"].update(errors=[migration, f'relation "{marker}" does not exist'],
                              probes=dict(read=[read + marker, write], write=[read]))
        summary = ci_summary(self.evaluate())
        self.assertNotIn(marker, json.dumps(summary))
        for label in ("B", "C"):
            self.assertNotIn("codes", summary["runs"][label])

    def test_ci_summary_classifies_only_known_rails_relations_on_target_c(self):
        pg = dict(project_id_type="bigint", project_storage_id_type="uuid", projects=True,
                  migrations=8, latest="408", successful=True, server_version_num=170012)
        self.runs["rust"]["runtime"] = dict(origin="rust", postgres=pg)
        self.runs["C"]["witness"].update(project_id_type="bigint", project_storage_id_type="uuid",
                                         rails_table_before=False, migration_count=8,
                                         migration_latest="408", migration_successful=True)
        self.assertTrue(self.evaluate()["passed"])
        self.runs["C"].update(started=False, cases={}, errors=[])
        result = self.evaluate()
        marker = "synthetic_private_42"
        for table in ("users", "application_setting_terms", "schema_migrations", "organizations",
                      "organization_isolations", "namespaces", "routes", "feature_gates"):
            errors = signatures('ActiveRecord::StatementInvalid: PG::UndefinedTable: '
                                f'relation "{table}" does not exist\n{marker}')
            result["runs"]["C"]["errors"] = errors + errors
            summary = ci_summary(result)
            self.assertEqual(summary["runs"]["C"]["codes"],
                             [f"missing_{table}", "statement_invalid", "undefined_table"])
            self.assertFalse(summary["passed"])
            self.assertNotIn(marker, json.dumps(summary))

        known = 'relation "users" does not exist'
        result["runs"]["C"]["errors"] = signatures(f'PG::UndefinedTable: ({known}).')
        self.assertEqual(ci_summary(result)["runs"]["C"]["codes"], ["missing_users", "undefined_table"])
        result["runs"]["B"]["errors"] = [known]
        result["runs"]["C"]["probes"] = {"read": [known]}
        result["runs"]["C"]["errors"] = signatures(
            f'PG::UndefinedTable: relation "{marker}" does not exist\n'
            f'relation "{marker}.users" does not exist\nrelation "users_{marker}" does not exist\n'
            f'{marker}{known}\n{known}{marker}'
        ) + [known + marker, marker + known]
        summary = ci_summary(result)
        self.assertNotIn("codes", summary["runs"]["B"])
        self.assertEqual(summary["runs"]["C"]["codes"], ["undefined_table"])
        self.assertNotIn(marker, json.dumps(summary))

        gates = 'relation "feature_gates" does not exist'
        settings = 'relation "namespace_settings" does not exist'
        self.runs["B"]["errors"] = [gates, settings]
        self.runs["C"]["probes"] = dict(read=[gates], write=[settings])
        for log, expected in (
            (gates+"\n"+settings, ["missing_feature_gates", "missing_namespace_settings"]),
            (settings, ["missing_namespace_settings"]),
            (gates, ["missing_feature_gates"]),
            ('column "name" of '+gates+'\nrelation "namespace_settings" already exists', []),
            ("", []),
        ):
            with self.subTest(expected=expected, log=log):
                self.runs["C"]["errors"] = signatures(log)
                summary = ci_summary(self.evaluate())
                self.assertEqual(summary["runs"]["C"].get("codes", []), expected)
                self.assertNotIn("codes", summary["runs"]["B"])
                self.assertFalse(summary["passed"])

    def test_ci_summary_distinguishes_project_schema_refusals(self):
        legacy = "incompatible schema: projects.id is bigint, GitCrab requires UUID"
        current = legacy + " storage_id and a verified migration history"
        marker = "synthetic-private-marker"
        for reason, code in ((current, "project_storage_and_history_required"), (legacy, "projects_id_bigint")):
            with self.subTest(code=code):
                errors = signatures(f"{marker}\nError: {reason}\r\n".encode())
                self.assertEqual(errors, [reason])
                self.runs["B"] = dict(started=False, errors=errors)
                summary = ci_summary(self.evaluate())
                self.assertFalse(summary["passed"])
                self.assertEqual(summary["runs"]["B"]["startup"], "startup failed")
                self.assertEqual(summary["runs"]["B"]["codes"], [code])
                self.assertNotIn(marker, json.dumps(summary))
        unknown = [legacy + " " + marker, current + marker, current.replace("projects.id", "projectsXid")]
        self.assertEqual(signatures("\n".join(unknown)), [])
        self.runs["B"] = dict(started=False, errors=unknown)
        summary = ci_summary(self.evaluate())
        self.assertNotIn("codes", summary["runs"]["B"])
        self.assertNotIn(marker, json.dumps(summary))

    def test_ci_summary_lists_only_known_seed_fields_without_values_or_indices(self):
        marker = "synthetic-private-marker"

        def replies(name, left, right, labels=("ce", "rust")):
            for label, body in zip(labels, (left, right)):
                self.runs[label]["cases"][name] = dict(kind="rest", ok=True, status=200, headers={}, body=body)

        replies("groups.read", {}, {"access_level": 50})
        replies("groups.read", {"access_level": 50}, {}, ("B", "C"))
        replies("groups.members", [{}, {"web_url": marker}, {"web_url": marker}], [{}, {}, {}])
        replies("projects.members", {marker: {"web_url": marker}}, {marker: {}})
        replies("mr.create", {"merge_status": marker, "author": {"bot": False}, "password": marker, marker: 1},
                {"merge_status": None, "author": {"bot": True}})
        summary = ci_summary(self.evaluate())
        self.assertEqual(summary["pairs"]["seed"]["fields"], {
            "groups.read": {"missing_ce": ["access_level"]},
            "groups.members": {"missing_rust": ["web_url"]},
            "mr.create": {"type": ["merge_status"], "value": ["author.bot"]},
        })
        self.assertNotIn("fields", summary["pairs"]["replay"])
        self.assertNotIn(marker, json.dumps(summary))

        replies("mr.read", {"detailed_merge_status": "preparing", "changes_count": None, "diff_refs": None},
                {"detailed_merge_status": "mergeable", "changes_count": marker, "diff_refs": {marker: marker}})
        replies("mr.close", {"merge_status": "unchecked", "detailed_merge_status": "not_open"},
                {"merge_status": "checking", "detailed_merge_status": "not_open"})
        replies("mr.reopen", {"prepared_at": marker, "diff_refs": [{marker: "checking"}]},
                {"diff_refs": [{marker: "unchecked"}]})
        replies("mr.repeat", {"changes_count": True}, {"changes_count": 1})
        replies("mr.anonymous", {"merge_status": "checking"}, {})
        replies("mr.read", {"merge_status": "checking"}, {}, ("B", "C"))
        result = self.evaluate()
        summary = ci_summary(result)
        self.assertEqual(summary["pairs"]["seed"]["mr_initial"], {
            "mr.create": {"merge_status": {"ce": "unknown", "rust": "unknown"}},
            "mr.read": {"detailed_merge_status": {"ce": "preparing", "rust": "mergeable"},
                        "changes_count": {"ce": "null", "rust": "string"},
                        "diff_refs": {"ce": "null", "rust": "object"}},
            "mr.close": {"merge_status": {"ce": "unchecked", "rust": "checking"}},
            "mr.reopen": {"prepared_at": {"ce": "string", "rust": "missing"}},
            "mr.repeat": {"changes_count": {"ce": "boolean", "rust": "integer"}},
        })
        self.assertNotIn(marker, json.dumps(summary))
        self.assertNotIn("mr_initial", summary["pairs"]["replay"])
        swapped = deepcopy(result)
        swapped["pairs"]["seed"].update(left="rust", right="ce")
        with self.assertRaises(ValueError):
            ci_summary(swapped)
        result["pairs"]["seed"]["cases"]["mr.close"]["result"] = "passed"
        self.assertNotIn("mr.close", ci_summary(result)["pairs"]["seed"]["mr_initial"])
        repeat = next(row for row in result["differences"] if row["case"] == "mr.repeat")
        for invalid in ("integer", marker):
            repeat["left"]["type"] = invalid
            with self.assertRaises(ValueError) as error:
                ci_summary(result)
            self.assertNotIn(marker, str(error.exception))

    def test_ci_summary_groups_unlisted_project_and_membership_fields(self):
        marker = "synthetic-private-marker"
        ce, rust = self.runs["ce"]["cases"], self.runs["rust"]["cases"]

        def response(body, status=200, headers=None):
            return dict(kind="rest", ok=True, status=status, headers=headers or {}, body=body)

        ce["projects.create"] = response({"auto_devops_enabled": False, "_links": {marker: marker},
                                          "permissions": {"group_access": {marker: marker, "notification_level": 1}}}, 201)
        rust["projects.create"] = response({"_links": {}, "permissions": {"group_access": {}}})
        ce["projects.read"] = response({"group_runners_enabled": True}, headers={marker: marker})
        rust["projects.read"] = response({"group_runners_enabled": marker})
        ce["projects.allowed"] = response({})
        rust["projects.allowed"] = response({marker: marker, "password": marker})
        ce["groups.members"] = response([{}, {"two_factor_enabled": False, marker: marker}])
        rust["groups.members"] = response([{}, {"two_factor_enabled": True}])
        ce[marker], rust[marker] = response({"auto_devops_enabled": False}), response({})
        summary = ci_summary(self.evaluate())
        self.assertFalse(summary["passed"])
        self.assertNotIn(marker, json.dumps(summary))
        seed = summary["pairs"]["seed"]
        self.assertNotIn("no_deltas", seed)
        self.assertEqual(seed.get("fields"), {
            "projects.create": {"missing_rust": ["auto_devops_enabled", "links", "permissions",
                                                 "permissions.group_access.notification_level"], "value": ["status"]},
            "projects.read": {"type": ["group_runners_enabled"], "missing_rust": ["headers"]},
            "projects.allowed": {"missing_ce": ["unknown"]},
            "groups.members": {"missing_rust": ["unknown"], "value": ["two_factor_enabled"]},
        })

    def test_ci_summary_limits_field_names_to_group_and_project_details(self):
        marker = "synthetic-private-marker"
        groups = ("groups.create", "groups.read")
        projects = ("projects.create", "projects.read", "projects.allowed", "projects.repeat")
        ce, rust = self.runs["ce"]["cases"], self.runs["rust"]["cases"]
        for case in groups:
            ce[case] = dict(kind="rest", ok=True, status=200, headers={marker: marker},
                            body={"description": marker, "request_access_enabled": True, "issues_enabled": False,
                                  "merge_method": marker, marker: [{"description": marker}]})
            rust[case] = dict(kind="rest", ok=True, status=201, headers={},
                              body={"description": None, "request_access_enabled": False, marker: [{}]})
        for case in projects:
            ce[case] = dict(kind="rest", ok=True, status=200, headers={},
                            body={"issues_enabled": True, "merge_method": marker})
            rust[case] = dict(kind="rest", ok=True, status=200, headers={},
                              body={"issues_enabled": False, "merge_method": "merge",
                                    "subgroup_creation_level": marker, marker: [marker]})
        summary = ci_summary(self.evaluate())
        self.assertFalse(summary["passed"])
        self.assertNotIn(marker, json.dumps(summary))
        group = {"type": ["description"], "value": ["request_access_enabled", "status"],
                 "missing_rust": ["headers", "unknown"]}
        project = {"value": ["issues_enabled", "merge_method"], "missing_ce": ["unknown"]}
        expected = dict.fromkeys(groups, group) | dict.fromkeys(projects, project)
        self.assertEqual(summary["pairs"]["seed"]["fields"], expected)

        group_keys = ("runners_token", "step_up_auth_required_oauth_provider")
        project_keys = (
            "runners_token", "ci_config_path", "ci_id_token_sub_claim_components", "ci_job_token_scope_enabled",
            "ci_push_repository_for_job_token_allowed", "cicd_catalog_enabled", "import_error", "import_type",
            "import_url", "readme_url", "restrict_user_defined_variables", "runner_token_expiration_interval",
            "service_desk_address", "updated_at",
        )
        expected = {}
        for cases, keys, foreign in ((groups, group_keys, "import_url"), (projects, project_keys, group_keys[1])):
            for case in cases:
                left = dict.fromkeys(keys, marker) | {marker: marker, "nested": {"runners_token": marker}}
                right = {foreign: marker, marker: "other", "nested": {"runners_token": None}}
                ce[case] = dict(kind="rest", ok=True, status=200, headers={}, body=left)
                rust[case] = dict(kind="rest", ok=True, status=200, headers={}, body=right)
                expected[case] = {"missing_rust": sorted(keys), "missing_ce": ["unknown"],
                                  "value": ["unknown"], "type": ["unknown"]}
        summary = ci_summary(self.evaluate())
        self.assertNotIn(marker, json.dumps(summary))
        self.assertEqual(summary["pairs"]["seed"]["fields"], expected)

    def test_ci_summary_distinguishes_failed_checks_without_response_differences(self):
        for label in ("ce", "rust", "B", "C"):
            cases = self.runs[label]["cases"]
            cases["projects.repeat"] = dict(cases["projects.create"], ok=label != "rust")
            for case in ("issues.create", "groups.create", "groups.read"):
                cases[case] = dict(cases["projects.repeat"])
        self.runs["B"]["cases"]["projects.repeat"]["status"] = 200
        summary = ci_summary(self.evaluate())
        self.assertFalse(summary["passed"])
        self.assertEqual(summary["pairs"]["seed"].get("no_deltas"), ["groups.create", "groups.read", "projects.repeat"])
        self.assertNotIn("fields", summary["pairs"]["seed"])
        self.assertNotIn("no_deltas", summary["pairs"]["replay"])
        self.assertNotIn("fields", summary["pairs"]["replay"])

    def test_mr_followup_never_repairs_repeat_or_changes_the_verdict(self):
        ready = dict(state="ready", changes_count="string", prepared_at="string", diff_refs="object",
                     merge_status="can_be_merged", detailed_merge_status="mergeable")
        for label, status in (("ce", "preparing"), ("rust", "mergeable")):
            self.runs[label]["cases"]["mr.repeat"] = dict(
                kind="rest", ok=True, status=200, headers={}, body={"detailed_merge_status": status})
        control = self.evaluate()
        self.assertFalse(control["passed"])
        for label in self.runs:
            self.runs[label]["mr_followup"] = [ready]
        result = self.evaluate()
        summary = ci_summary(result)
        for label in ("ce", "rust"):
            self.assertEqual(result["runs"][label].pop("mr_followup"), [ready])
            self.assertEqual(summary["runs"][label].pop("mr_followup"), [ready])
        self.assertEqual(result, control)
        self.assertEqual(summary, ci_summary(control))

    def test_mr_followup_rechecks_public_fields_and_drops_raw_data(self):
        marker = "synthetic-private-marker"
        row = dict(state="pending", changes_count="null", prepared_at="missing", diff_refs="object",
                   merge_status=marker, detailed_merge_status=marker, token=marker, path="/body/21/" + marker)
        expected = dict(state="pending", changes_count="null", prepared_at="missing", diff_refs="object",
                        merge_status="unknown", detailed_merge_status="unknown")
        self.runs["ce"]["mr_followup"] = [row, {"state": "timeout", "error": marker}]
        result = self.evaluate()
        self.assertEqual(result["runs"]["ce"]["mr_followup"], [expected, {"state": "timeout"}])
        self.assertNotIn(marker, json.dumps(result))
        result["runs"]["ce"]["mr_followup"] = [row, {"state": "error", "body": marker}]
        result["runs"]["B"]["mr_followup"] = [row]
        summary = ci_summary(result)
        self.assertTrue(summary["passed"])
        self.assertEqual(summary["runs"]["ce"]["mr_followup"], [expected, {"state": "error"}])
        self.assertNotIn("mr_followup", summary["runs"]["B"])
        self.assertNotIn(marker, json.dumps(summary))

    def test_mr_followup_rejects_unrecognized_state_or_type(self):
        marker = "synthetic-private-marker"
        row = dict(state="pending", changes_count="null", prepared_at="null", diff_refs="null",
                   merge_status="unchecked", detailed_merge_status="preparing")
        result = self.evaluate()
        for key in ("state", "changes_count", "prepared_at", "diff_refs"):
            with self.subTest(key=key):
                result["runs"]["rust"]["mr_followup"] = [row | {key: marker}]
                with self.assertRaises(ValueError) as error:
                    ci_summary(result)
                self.assertNotIn(marker, str(error.exception))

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
                bad["sqlx_table_after"] = (0, 1, "false", "true", None, [], {})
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
        histories = [(version - 400, str(version)) for version in range(403, 413)]
        settings = dict(namespace_settings=3, compliance_management_frameworks=0, pg_trgm=True)
        for origin in histories:
            pg["migrations"], pg["latest"] = origin
            for copied in histories:
                with self.subTest(origin=origin, copied=copied):
                    witness["migration_count"], witness["migration_latest"] = copied
                    self.runs["C"]["witness"] = witness | settings if int(copied[1]) >= 410 else witness
                    self.runs["B"]["witness"] = copy_witness("B")
                    if max(int(origin[1]), int(copied[1])) >= 410:
                        self.runs["B"]["witness"].update(settings)
                    if copied[1] == "412":
                        self.runs["C"]["witness"].update(namespace_details=4, namespaces=4)
                    if "412" in (origin[1], copied[1]):
                        self.runs["B"]["witness"].update(CE_IDENTITY, namespace_details=5, namespaces=8)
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

    def test_numeric_gitcrab_id_requires_storage_and_complete_history(self):
        self.runs["B"]["witness"].update(CE_IDENTITY, namespace_settings=4, compliance_management_frameworks=1,
                                         pg_trgm=True, namespace_details=5, namespaces=8)
        witness = self.runs["C"]["witness"]
        witness["project_id_type"] = "bigint"
        self.assert_copy_blocked("C", "project_id_type")
        witness.update(project_storage_id_type="uuid", rails_table_before=False,
                       migration_count=3, migration_latest="403", migration_successful=True)
        for field, values in (("project_storage_id_type", (None, "bigint")),
                              ("migration_count", (2, 4, 5, 6, 7, 8, 9, 10, 11, 12, 3.0)),
                              ("migration_latest", ("400", "402", "404", "405", "406", "407", "408", "409", "410", "411", "412", 403)),
                              ("migration_successful", (False, 1)),
                              ("rails_table_before", (True, 0))):
            valid = witness.pop(field)
            self.assert_copy_blocked("C", "copy")
            for value in values:
                with self.subTest(field=field, value=value):
                    witness[field] = value
                    self.assert_copy_blocked("C", "copy")
            witness[field] = valid

        for count, latest in ((7, "408"), (8, "407"), (8, "409"), (9, "408"),
                              (9, "410"), (10, "409"), (10, "411"), (11, "410"),
                              (11, "412"), (12, "411"), (13, "413")):
            with self.subTest(count=count, latest=latest):
                witness.update(migration_count=count, migration_latest=latest)
                self.assert_copy_blocked("C", "copy")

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
