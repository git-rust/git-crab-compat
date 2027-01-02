"""D06. Import receipt, trace and job linkage controls without a database."""
from collections import Counter
from copy import deepcopy
import gzip
import io
from itertools import permutations
import unittest
from unittest.mock import patch
import zipfile

import conversion
import ledger
import migration_ci as ci
import snapshot

TIPS = {"refs/heads/main": "a"*40, "refs/heads/feature-02": "b"*40}
USERS = {"owner": 2, "reporter": 3}


class History(unittest.TestCase):
    def setUp(self):
        self.rows, self.files = ci.fixture(TIPS)
        self.initial = ci.receipt(self.rows, "imported")

    def test_equal_size_distinct_payloads_include_the_pending_trace_and_two_junit_members(self):
        one, two = self.rows
        self.assertEqual(len(self.files), 6)
        self.assertEqual([x["type"] for x in one["jobs"][0]["artifacts"]], [1, 3, 4])
        self.assertEqual([x["type"] for x in two["jobs"][0]["artifacts"]], [1, 4])
        self.assertEqual(two["jobs"][0]["unarchived_trace"], dict(project_id=42, partition_id=100,
                         pipeline_id=52, job_id=72, size=len(self.files["72.log"]),
                         sha256=ledger.digest(self.files["72.log"])))
        for a, b in (("101.bin", "201.bin"), ("103.bin", "72.log"), ("104.bin", "204.bin")):
            self.assertEqual(len(self.files[a]), len(self.files[b]))
            self.assertNotEqual(self.files[a], self.files[b])
        for i in (1, 2):
            with zipfile.ZipFile(io.BytesIO(self.files[f"{i}01.bin"])) as archive:
                self.assertEqual(archive.read("proof.txt"), f"result for run {i}\n".encode())
            self.assertEqual(gzip.decompress(self.files[f"{i}04.bin"]).count(b"</testsuite>"), 2)

    def test_receipt_requires_fresh_ids_scope_and_the_exact_job_target(self):
        for key, value in (("source_id", 52), ("target_id", True), ("target_id", 51), ("action", "matched"),
                           ("jobs", {"72": 1}), ("jobs", {"71": 2}), ("jobs", {"71": 1.0})):
            observed = deepcopy(self.initial)
            observed["pipelines"][0][key] = value
            with self.subTest(key=key), self.assertRaises(snapshot.CheckpointError):
                ci.verify_receipt(observed, self.rows, "imported")
        with self.assertRaises(snapshot.CheckpointError):
            ci.verify_receipt(self.initial, self.rows, "matched")

    def test_preview_requires_the_selected_blocker_and_source_id(self):
        clean = dict(counts=dict(archived_traces=1, artifacts=5, jobs=2, pipelines=2,
                                 unarchived_traces=1, matched_receipts=2), passed=True, blockers={}, examples=[])
        ci.check_preview(clean, True)
        reason = "invalid_artifact_bytes"
        blocked = dict(clean, passed=False, blockers={reason: 1}, examples=[dict(reason=reason, source_id=101)])
        ci.check_preview(blocked, True, (reason, 101))
        for bad in (clean, dict(blocked, blockers={reason: 2}),
                    dict(blocked, examples=[dict(reason=reason, source_id=201)]), dict(blocked, passed=0)):
            with self.assertRaises(snapshot.CheckpointError):
                ci.check_preview(bad, True, (reason, 101))
        with self.assertRaises(snapshot.CheckpointError):
            ci.check_preview(clean, False)

    def test_ci_receipt_binds_only_the_selected_migration_sources(self):
        candidate = "a"*40
        old = "migrations/0239_import_ci_history.sql"
        legacy = {239: dict(source=old, sha384="1"*96)}

        def pins(sources):
            def blob(repo, action, kind, ref):
                self.assertEqual((repo, action, kind), (ci.schema.ROOT / "server", "cat-file", "blob"))
                self.assertTrue(ref.startswith(candidate+":"))
                return ref.encode()

            with patch.object(ci.schema, "native_sources", return_value=sources), patch.object(ci.schema, "git", blob):
                profile, files = ci.candidate_sources(candidate)
            return profile, {path: digest for path, digest in files.items() if path.startswith("migrations/")}

        self.assertEqual(pins(legacy), ("legacy_0239", {old: ledger.digest(f"{candidate}:{old}".encode())}))
        fresh = conversion.BASELINE_SOURCES
        paths = ("migrations/0401_schema.sql", "migrations/0402_integrity.sql", "migrations/0403_defaults.sql")
        self.assertEqual(pins(fresh), ("baseline_401_403", {
            path: ledger.digest(f"{candidate}:{path}".encode()) for path in paths}))
        settings = conversion.SETTINGS_SOURCES
        settings_paths = (*paths, "migrations/0404_application_settings.sql")
        self.assertEqual(pins(settings), ("baseline_401_404", {
            path: ledger.digest(f"{candidate}:{path}".encode()) for path in settings_paths}))
        references = ci.schema.REFERENCE_SOURCES
        reference_paths = (*settings_paths, "migrations/0405_project_references.sql")
        self.assertEqual(pins(references), ("baseline_401_405", {
            path: ledger.digest(f"{candidate}:{path}".encode()) for path in reference_paths}))
        for version in references:
            with self.subTest(changed=version), self.assertRaises(ValueError):
                pins(references | {version: dict(references[version], sha384="0"*96)})
        for invalid in ({}, legacy | fresh, {401: fresh[401], 402: fresh[402]},
                        references | {405: dict(references[405], source="migrations/0405_other.sql")},
                        {n: item for n, item in references.items() if n != 404},
                        settings | {404: dict(settings[404], sha384="0"*96)},
                        settings | {404: dict(settings[404], source="migrations/0404_other.sql")},
                        {n: item for n, item in settings.items() if n != 403},
                        fresh | {402: dict(fresh[402], sha384="0"*96)}, {239: dict(legacy[239], source="other.sql")}):
            with self.subTest(versions=sorted(invalid)), self.assertRaises(ValueError):
                pins(invalid)

    def test_ci_rejects_an_installed_baseline_from_a_different_candidate(self):
        for candidate, installed in permutations((403, 404, 405), 2):
            with (self.subTest(candidate=candidate, installed=installed), patch.object(ci.lab, "operator"),
                  patch.object(ci.git, "project_profile", return_value=f"baseline_401_{installed}"),
                  patch.object(ci.lab.local, "create", side_effect=AssertionError),
                  self.assertRaisesRegex(snapshot.CheckpointError, "project schema does not match candidate")):
                ci.setup(None, {}, None, f"baseline_401_{candidate}")

    def test_restart_cannot_change_the_candidate_profile(self):
        observations = {(i, kind): ledger.digest(data)
                        for i in (1, 2) for kind, data in ci.payloads(i).items()}

        def observe(home, env, binary, tokens, rows, fault, totals):
            totals.update(api_starts=1, execution_denials=8, downloads=8, download_denials=16)
            return ci.dispositions(rows, observations)

        receipt = ledger.encode(ci.receipt(self.rows, "matched"))
        for candidate, restarted in permutations((403, 404, 405), 2):
            profile = f"baseline_401_{candidate}"
            with (self.subTest(candidate=candidate, restarted=restarted), patch.object(ci.lab, "cluster") as cluster,
                  patch.object(ci.lab.local, "verify_database"), patch.object(ci.migration, "verify_binary"),
                  patch.object(ci, "candidate_sources", return_value=(profile, {})),
                  patch.object(ci, "setup", return_value=({}, TIPS)),
                  patch.object(ci, "import_history", return_value=([], {})),
                  patch.object(ci, "read"), patch.object(ci, "attempt"),
                  patch.object(ci.snapshot, "invoke", return_value=receipt),
                  patch.object(ci, "observe", side_effect=observe) as starts,
                  patch.object(ci.git, "histories", return_value={"repo": TIPS}),
                  patch.object(ci.git, "project_profile", side_effect=[profile, f"baseline_401_{restarted}"])):
                cluster.return_value.__enter__.return_value = (None, {})
                with self.assertRaisesRegex(snapshot.CheckpointError, "project schema does not match candidate"):
                    ci.run(None, "0"*64, "a"*40)
                self.assertEqual(starts.call_count, 2)

    def test_ci_history_matches_numeric_source_and_repository_uuid_for_each_profile(self):
        ids = [2, True]
        counts = [2, 2, 4, 2, 18, ids, ids] + [0]*8 + [False]*3
        observed = [ci.expected(row, i) for i, row in enumerate(self.rows, 1)]
        empty = [0]*4 + [None, [1, False], [1, False]] + [0]*8 + [False]*3
        with patch.object(ci.lab.local, "pg", return_value=ledger.encode(empty)) as pg:
            ci.read({})
            pg.assert_called_once_with({}, ci.COUNTS)
        for profile in ("legacy_0239", "baseline_401_403", "baseline_401_404", "baseline_401_405"):
            with (patch.object(ci.git, "project_profile", return_value=profile),
                  patch.object(ci.lab.local, "pg", side_effect=[ledger.encode(counts), ledger.encode(observed)]) as pg):
                ci.read({}, self.rows)
            query = pg.call_args.args[1]
            self.assertIn("x.id=p.project_id AND x.api_id=r.source_project AND x.ready", query)
            self.assertIn("public.projects", query)
            if profile != "legacy_0239":
                self.assertIn("storage_id AS id", query)
                self.assertIn("id AS api_id", query)
            else:
                self.assertNotIn("storage_id", query)

    def test_sql_projection_includes_history_actor_git_and_receipt(self):
        row = ci.expected(self.rows[0], 1)
        for group, items in row.items():
            for i in range(len(items)):
                changed = deepcopy(row)
                changed[group][i] = "different"
                with self.subTest(group=group, index=i), self.assertRaises(snapshot.CheckpointError):
                    ci.verify_row(changed, self.rows[0], 1)

    def test_sibling_swap_breaks_binding_even_with_matching_cached_digests(self):
        for fault in ci.SWAPS:
            for i, row in enumerate(self.rows, 1):
                changed = ci.expected(row, i, fault)
                with self.subTest(kind=fault, index=i), self.assertRaises(snapshot.CheckpointError):
                    ci.verify_row(changed, row, i)
                ci.verify_row(changed, row, i, fault)
                with self.assertRaises(snapshot.CheckpointError):
                    ci.verify_row(ci.expected(row, i), row, i, fault)

    def test_paused_or_busy_worker_cannot_be_idle(self):
        normal = dict(depth=0, last_success_unix_seconds=5)
        body = dict(phase="serving", workers_paused=False, queues=dict(ci=normal, schedule=normal))
        self.assertIs(ci.idle(body), True)
        pending = dict(normal, last_success_unix_seconds=None)
        self.assertIs(ci.idle(dict(body, queues=dict(ci=normal, schedule=pending))), False)
        for changed in (dict(body, workers_paused=True), dict(body, phase="starting"),
                        dict(body, queues=dict(schedule=normal, ci=dict(normal, depth=1)))):
            with self.assertRaises(snapshot.CheckpointError):
                ci.idle(changed)

    def test_downloads_require_authorized_bytes_and_both_denials(self):
        payload = ci.payloads(1)
        tokens = dict(reporter="allowed", outsider="unrelated")
        for fault in (None, "sibling", "leak", "anonymous", "forbidden"):
            def request(origin, token, method, path, body):
                if token == "allowed":
                    return (403 if fault == "forbidden" else 200), {}, (
                        ci.payloads(2)["trace"] if fault == "sibling" else payload["trace"])
                if token:
                    return 404, {}, payload["trace"] if fault == "leak" else b'{"message":"Not found"}'
                return (404 if fault == "anonymous" else 401), {}, b'{"message":"Credentials required"}'

            with patch.object(ci.client, "resource_exchange", side_effect=request) as transport:
                if fault is None:
                    ci.download(None, tokens, "/jobs/1/trace", payload["trace"], Counter())
                    self.assertEqual(transport.call_count, 3)
                else:
                    with self.subTest(fault=fault), self.assertRaises(snapshot.CheckpointError):
                        ci.download(None, tokens, "/jobs/1/trace", payload["trace"], Counter())

    def test_retry_refusal_requires_the_history_reason(self):
        for code, body in ((403, b"Forbidden"), (200, b"Imported CI history cannot be executed")):
            with patch.object(ci.client, "resource_exchange", return_value=(code, {}, body)):
                with self.assertRaises(snapshot.CheckpointError):
                    ci.deny_actions(None, None, "pipeline", "job", Counter())

    def test_per_file_receipts_never_hide_equal_count_swaps(self):
        for fault in (None, *ci.SWAPS):
            observed = {(i, kind): ledger.digest(ci.payloads(3-i if fault == kind else i)[kind])
                        for i in (1, 2) for kind in ci.SWAPS}
            report = ci.dispositions(self.rows, observed)
            self.assertEqual(len(report), 6)
            changed = [item["kind"] for item in report if item["disposition"] != "restored"]
            self.assertEqual(changed, [fault]*2 if fault else [])
            for text in (b"historical run", b"proof.txt", b"owner", b"reporter"):
                self.assertNotIn(text, ledger.encode(report))

    def test_one_missing_digest_or_a_switched_job_fails(self):
        observations = {(i, kind): ledger.digest(data)
                        for i in (1, 2) for kind, data in ci.payloads(i).items()}
        for digest in (None, "", "0"*63):
            changed = observations | {(1, "trace"): digest}
            with self.assertRaises(ValueError):
                ci.dispositions(self.rows, changed)
        with self.assertRaises(snapshot.CheckpointError):
            ci.dispositions(self.rows, observations | {(3, "trace"): "f"*64})

    def test_junit_totals_cannot_replace_the_actual_cases_and_build_link(self):
        cases = [dict(name="1-test"), dict(name="1-unit")]
        detail = dict(total_count=2, success_count=2, total_time=.375, error_count=0, failed_count=0,
                      skipped_count=0, test_suites=[dict(test_cases=cases, suite_error=None)])
        summary = dict(total=dict(success=2, time=.375), test_suites=[dict(build_ids=[1])])
        responses = {"run/test_report": detail, "run/test_report_summary": summary}
        ci.report(responses.__getitem__, "run", 1, 1)
        for job, case in ((2, 1), (1, 2)):
            with self.assertRaises(snapshot.CheckpointError):
                ci.report(responses.__getitem__, "run", job, case)
        detail["test_suites"][0]["suite_error"] = "invalid"
        with self.assertRaises(snapshot.CheckpointError):
            ci.report(responses.__getitem__, "run", 1, 1)

    def test_http_identity_and_parent_are_validated_in_both_job_views(self):
        path = ci.PROJECT+"/pipelines/1"
        source = self.rows[0]
        parent = dict(id=1, iid=17, project_id=42, sha=source["sha"], ref=ci.REF, status="success", source="api")
        common = dict(id=1, tag=False, ref=ci.REF, status="success", user=dict(username="owner", id=2),
                      created_at=ci.START, started_at=ci.START, finished_at=ci.END)
        job = dict(common, pipeline=parent, name="verify", runner=None, runner_manager=None,
                   tag_list=["alpha", "zeta"], stage="test")
        responses = {path: dict(common | parent, before_sha=source["before_sha"]),
                     ci.PROJECT+"/jobs/1": deepcopy(job), path+"/jobs": [deepcopy(job)]}

        def read():
            with patch.object(ci, "report"):
                return ci.check_job(responses.__getitem__, source, 1, USERS, 1)

        self.assertEqual(read(), (path, ci.PROJECT+"/jobs/1"))
        for row in (responses[ci.PROJECT+"/jobs/1"], responses[path+"/jobs"][0]):
            for key, value in (("pipeline", dict(parent, id=2)), ("user", dict(username="owner", id=11)),
                               ("status", "running"), ("tag_list", ["zeta", "alpha"]), ("runner", {"id": 2})):
                initial = row[key]
                row[key] = value
                with self.subTest(key=key), self.assertRaises(snapshot.CheckpointError):
                    read()
                row[key] = initial

    def test_action_and_download_totals_come_from_the_observed_requests(self):
        totals = Counter()
        denial = (403, {}, b"Imported CI history cannot be executed")
        with patch.object(ci.client, "resource_exchange", return_value=denial):
            ci.deny_actions(None, None, "pipeline", "job", totals)
        denied = (404, {}, b'{"message":"Not found"}')
        with patch.object(ci.client, "resource_exchange", side_effect=[(200, {}, b"artifact"), denied, denied]):
            ci.download(None, dict(reporter=1, outsider=2), "archive", b"artifact", totals)
        self.assertEqual(totals, dict(execution_denials=4, downloads=1, download_denials=2))
