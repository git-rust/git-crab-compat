"""Orchestration and safety checks. No Docker daemon or network required."""
import base64
import copy
from email.message import Message
import hashlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, call, patch

import bench
import client
import compare
import exchange
import lab
import regression
import scope
import swap_samples
import upstream
from test_compare import copy_witness
from test_samples import PAYLOADS


class ContractScope(unittest.TestCase):
    def setUp(self):
        plan = scope.read(scope.HERE / "cases.json")
        self.runs = {name: {"phase": phase, "started": phase == "seed", "cases": {}}
                     for phase, targets in compare.PAIRS.items() for name in targets}
        for label in compare.PAIRS["replay"]:
            self.runs[label]["witness"] = copy_witness(label)
        self.runs["C"]["probes"] = {"read": ["transaction completed"], "write": ["transaction completed"]}
        self.data = {"ce": lab.PIN, "image": lab.IMAGE, "version": "19.6.2", "source_dirty": False, "schemas": "offline",
                     "gitcrab": "a" * 40, "binary_sha256": "b" * 64, "expected": plan, "runs": self.runs}

    @staticmethod
    def response(status=200):
        return {"kind": "rest", "ok": True, "status": status, "headers": {},
                "body": {"description": "private-fixture-body"}}

    def test_reviewed_case_map_and_inventory(self):
        # Even a blocked replay needs its original route assignments. Review changes alongside the workload.
        mapping = scope.read(scope.HERE / "rest-cases.json")
        canonical = json.dumps(mapping, sort_keys=True).encode()
        self.assertEqual(hashlib.sha256(canonical).hexdigest(),
                         "8d665755cf5d90e1cfa6b23a4b51c37214d100d98d27d00ff1cd820e8f480ea6")
        self.assertEqual({name: len(set(cases) & mapping.keys()) for name, cases in self.data["expected"].items()},
                         {"seed": 58, "replay": 50})
        self.assertEqual({kind: len(keys) for kind, keys in scope.catalog().items()},
                         {"rest": 1544, "graphql_operations": 991, "graphql_roots": 953,
                          "qa": 368, "page_entry": 358, "web_state": 149})

    def test_inventory_and_multiple_roles(self):
        for name in ("ce", "rust"):
            self.runs[name]["cases"].update({"auth.owner": self.response(), "auth.reader": self.response()})
        self.runs["rust"]["cases"]["auth.reader"]["status"] = 403
        self.data["passed"] = True
        index = scope.assess(self.data)
        self.assertEqual(index["inventory"]["rest"], 1544)
        self.assertNotIn("private-fixture-body", json.dumps(index))
        seed = index["phases"]["seed"]
        self.assertEqual(seed["observed_routes"], 1)
        self.assertEqual(seed["routes_with_failures"], 1)
        self.assertEqual(seed["rest_cases"]["passed"], 1)
        self.assertEqual(seed["rest_cases"]["failed"], 1)
        self.assertNotIn("GET /user", seed["without_paired_response"])
        self.assertEqual(len(seed["without_paired_response"]), 1543)
        replay = index["phases"]["replay"]
        self.assertEqual(replay["observed_routes"], 0)
        self.assertGreater(replay["rest_cases"]["blocked"], 0)

    def test_incomplete_pairs_do_not_count(self):
        for name in ("ce", "rust"):
            self.runs[name]["cases"].update({"auth.owner": self.response(), "auth.reader": self.response(),
                                             "auth.invalid": self.response(), "auth.guest": self.response()})
        self.runs["ce"]["cases"]["auth.reader"] = {"kind": "skip"}
        del self.runs["ce"]["cases"]["auth.guest"]
        self.runs["rust"]["cases"]["auth.owner"]["status"] = 0
        self.runs["rust"]["cases"]["auth.invalid"] = {"kind": "check", "ok": True}
        seed = scope.assess(self.data)["phases"]["seed"]
        self.assertEqual(seed["observed_routes"], 0)
        self.assertEqual(seed["rest_cases"]["incomplete"], 2)
        self.assertEqual(seed["rest_cases"]["skipped"], 1)
        self.assertGreater(seed["rest_cases"]["missing"], 0)

    def test_matching_substitutes_for_a_replay_response_cannot_pass(self):
        mapping = scope.read(scope.HERE / "rest-cases.json")
        for run in self.runs.values():
            run.update(started=True, errors=[])
            run["cases"] = {case: self.response() if case in mapping else {"kind": "check", "ok": True}
                            for case in self.data["expected"][run["phase"]]}
        for name in ("B", "C"):
            self.runs[name]["cases"]["issues.next"] = self.response(201)
        incomplete = self.response(201)
        del incomplete["headers"]
        with tempfile.TemporaryDirectory() as work:
            self.assertTrue(bench.save(self.data, Path(work))["passed"])
            for substitute in ({"kind": "check", "ok": True}, {"kind": "git", "ok": True},
                               incomplete, incomplete | {"headers": []}):
                with self.subTest(substitute=substitute):
                    for name in ("B", "C"):
                        self.runs[name]["cases"]["issues.next"] = substitute
                    result = bench.save(self.data, Path(work))
                    self.assertFalse(result["passed"])
                    stored = scope.read(Path(work) / "results.json")
                    self.assertEqual(stored, self.data)
                    index = scope.assess(stored)
                    self.assertEqual(index["workload_counts"]["replay"]["failed"], 1)
                    self.assertEqual(index["phases"]["replay"]["rest_cases"]["incomplete"], 1)

    def test_replay_does_not_imply_seed_coverage(self):
        mapping = scope.read(scope.HERE / "rest-cases.json")
        case = next(name for name in self.data["expected"]["replay"] if name in mapping)
        for name in ("B", "C"):
            self.runs[name].update(started=True, cases={case: self.response()})
        index = scope.assess(self.data)["phases"]
        self.assertEqual(index["replay"]["observed_routes"], 1)
        self.assertEqual(index["seed"]["observed_routes"], 0)

    def test_failed_project_lookup_preserves_the_planned_index(self):
        credentials = dict(owner="one", reader="two", temporary="three")
        with tempfile.TemporaryDirectory() as work, patch("client.request", return_value=(404, {}, {})), \
                patch("upstream.root", return_value=None):
            for run in self.runs.values():
                run.update(started=True, errors=[])
                bench.exercise(run, "http://127.0.0.1:1", credentials, 22, Path(work), 4, None)
            self.assertFalse(bench.save(self.data, Path(work))["passed"])
            data = scope.read(Path(work) / "results.json")
        self.assertIn("replay.write", data["runs"]["B"]["cases"])
        index = scope.assess(data)
        for phase, count in (("seed", 58), ("replay", 50)):
            self.assertEqual(sum(index["workload_counts"][phase].values()), len(data["expected"][phase]))
            self.assertEqual(sum(index["phases"][phase]["rest_cases"].values()), count)
        writes = index["phases"]["replay"]["cases_by_route"]["POST /projects/:/issues"]
        self.assertEqual(writes, [{"case": "issues.next", "outcome": "missing"}])
        diagnostics = data["runs"]["B"]["cases"]
        diagnostics["replay.write"].update(status=0, ok=False, body=None)
        diagnostics["git.ssh"] = diagnostics["git"]
        self.assertEqual(scope.assess(data), index)
        diagnostics["issues.next"] = self.response()
        with self.assertRaises(ValueError):
            scope.assess(data)

    def test_mismatched_pin_plan_and_unsupported_cases(self):
        for key, value in (("image", "other"), ("source_dirty", True), ("expected", {}), ("ce", "x"),
                           ("version", "19.6.1"), ("gitcrab", "main"), ("binary_sha256", "")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                scope.assess({**self.data, key: value})
        for case in ("unmapped", "git.ssh", "replay.existing"):
            self.runs["ce"]["cases"] = {case: self.response()}
            with self.subTest(case=case), self.assertRaises(ValueError):
                scope.assess(self.data)

    def test_duplicate_keys_are_rejected(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "run.json"
            path.write_text('{"ce": {"status": 201, "status": 200}}', encoding="utf-8")
            with self.assertRaises(ValueError):
                scope.read(path)


class Orchestration(unittest.TestCase):
    def test_probe_needs_explicit_confirmation_after_rollback(self):
        instance = Mock()
        instance.cmd.return_value = b"PROBE read completed\nPROBE write RuntimeError rollback not completed\n"
        self.assertEqual(exchange.active_record(instance),
                         {"read": ["transaction completed"], "write": ["probe error"]})
        instance.cmd.return_value = b"PROBE read completed\nPROBE write completed\n"
        self.assertEqual(exchange.active_record(instance)["write"], ["transaction completed"])

    def test_probe_rejects_ambiguous_or_missing_diagnostics(self):
        for output in (
            b"PROBE read completed\nPROBE write RuntimeError failed\nPROBE write completed\n",
            b"PROBE read completed\nPROBE write completed\nPROBE read completed\n",
            b"PROBE read completed\n",
            b"PROBE read completed\nPROBE \n",
        ):
            instance = Mock()
            instance.cmd.return_value = output
            with self.subTest(output=output), self.assertRaises(RuntimeError):
                exchange.active_record(instance)

    def test_log_classification_does_not_copy_values(self):
        log = r'''PG::UndefinedTable: ERROR: relation \"application_settings\" does not exist
        ActiveRecord::StatementInvalid: PG::UndefinedColumn: column projects.path does not exist
        SQLSTATE 42703
        while executing migration 1: error returned from database: relation "projects" already exists
        relation "projects" already exists
        unknown attribute 'iid' for SwapIssue.
        secret=never-return-this
        invalid input syntax for type uuid: 'never-return-this'
        '''
        self.assertEqual(exchange.signatures(log), sorted([
            "PG::UndefinedTable", "ActiveRecord::StatementInvalid", "PG::UndefinedColumn",
            'relation "application_settings" does not exist', "column projects.path does not exist",
            "SQLSTATE 42703", "invalid input syntax for type uuid", "unknown attribute 'iid' for SwapIssue",
            'while executing migration 1: error returned from database: relation "projects" already exists',
        ]))

    def test_missing_column_is_not_a_missing_table(self):
        missing = 'column "author_id" of relation "issues" does not exist'
        table = 'relation "issues" does not exist'
        self.assertEqual(exchange.signatures("ERROR: "+missing), [missing])
        self.assertEqual(exchange.signatures(missing+"\nERROR: "+table), [missing, table])

    def test_constraint_errors_omit_data_and_sql(self):
        log = rb"""ERROR: null value in column \"title\" of relation \"issues\" violates not-null constraint
        DETAIL: Failing row contains (1, never-return-this, null).
        ERROR: duplicate key value violates unique constraint "issues_pkey"
        DETAIL: Key (id)=(never-return-this) already exists.
        STATEMENT: INSERT INTO issues VALUES (1, 'never-return-this', NULL);
        """
        self.assertEqual(exchange.signatures(log), [
            'duplicate key value violates unique constraint "issues_pkey"',
            'null value in column "title" of relation "issues" violates not-null constraint',
        ])

    def test_reject_unsafe_or_oversized_postgres_identifiers(self):
        for name in ("unsafe value", "x"*64):
            with self.subTest(name=name):
                self.assertEqual(exchange.signatures(
                    f'column "{name}" of relation "issues" does not exist\n'
                    f'null value in column "title" of relation "{name}" violates not-null constraint\n'
                    f'duplicate key value violates unique constraint "{name}"'), [])

    def test_refuse_foreign_container_and_nonlocal_connections(self):
        instance = lab.Lab()
        instance.cid = "a"*64
        inspect = [dict(Id=instance.cid, Image=lab.DIGEST, Config=dict(Labels={"org.gitcrab.swap": "other"}))]
        with patch.object(lab, "docker", return_value=json.dumps(inspect)):
            with self.assertRaisesRegex(RuntimeError, "foreign container"):
                instance.verify()
        with patch("client.http.client.HTTPConnection") as connector:
            for origin in ("https://example.com", "http://127.0.0.1:8080@host", "http://127.0.0.1:1/path"):
                with self.assertRaises(ValueError):
                    client.request(origin, "", "GET", "/projects")
            connector.assert_not_called()

    def test_status_and_schema_are_independent(self):
        target = bench.record("seed")
        session = client.Client("http://127.0.0.1:1", dict(owner="one", reader="two", temporary="three"), 22, target)
        with patch("client.request", return_value=(200, {}, {"message": "401 Unauthorized"})):
            session.api("auth.guest", "GET", "/user", actor="guest", expect=(401,))
            session.api("auth.owner", "GET", "/user")
        self.assertFalse(target["cases"]["auth.guest"]["ok"])
        self.assertIn("$.username missing", target["cases"]["auth.owner"]["schema_errors"])

    def test_storage_manifest_compares_relative_paths_and_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"HEAD").write_text("ref: refs/heads/main\n")
            remote = Mock()
            remote.cmd.return_value = exchange.subprocess.check_output(
                ["bash", "-c", exchange.MANIFEST, "swap", root])
            self.assertTrue(exchange.check_storage(remote, root)["git_contents_equal"])
            (root/"HEAD").write_text("ref: refs/heads/changed\n")
            with self.assertRaisesRegex(RuntimeError, "mismatch"):
                exchange.check_storage(remote, root)

    def test_percentile_and_scope(self):
        self.assertEqual(client.percentile(range(1, 101), 99), 99)
        self.assertEqual(bench.pss(b"Rss: 4096 kB\nPss: 2048 kB\n"), 2.0)
        target = bench.record("seed")
        session = client.Client("http://127.0.0.1:1", dict(owner="one", reader="two", temporary="three"), 22, target)
        with patch("client.request", side_effect=[(200, {}, {})]*7 + [(500, {}, {})]) as fetch:
            session.measure(4, lambda: 25.0)
        self.assertEqual(fetch.call_count, 8)
        self.assertEqual(target["metrics"]["failures"], 1)
        self.assertEqual(target["metrics"]["peak_mib"], 25)
        self.assertFalse(target["cases"]["perf.success"]["ok"])

    def test_manifest_includes_all_upstream_cases(self):
        cases = json.loads(Path(__file__).with_name("cases.json").read_text())
        self.assertEqual(set(cases), set(compare.PAIRS))
        for phase in cases.values():
            self.assertEqual(len(set(phase)), len(phase))
        self.assertTrue(set(upstream.SCHEMAS).issubset(cases["replay"]))
        self.assertIn("git.ssh.push", cases["seed"])
        self.assertIn("issues.sequence", cases["replay"])

    def test_conflicting_docker_context_fails_before_container_creation(self):
        with patch.dict("os.environ", DOCKER_HOST="unix:///var/run/docker.sock", DOCKER_CONTEXT="other"):
            with patch.object(lab, "docker") as call, self.assertRaises(ValueError):
                with lab.Lab().clean():
                    self.fail("unexpected container")
            call.assert_not_called()

    def test_standalone_lab_cancellation_finishes_owned_container_cleanup(self):
        self.addCleanup(signal.signal, signal.SIGTERM, signal.signal(signal.SIGTERM, bench.interrupt))
        self.enterContext(patch.dict(os.environ, DOCKER_HOST="unix:///synthetic.sock", clear=True))
        cid = "a"*64

        def cancel():
            signal.raise_signal(signal.SIGTERM)

        def exercise(phase):
            with patch.object(lab, "free_port", side_effect=[4201, 4202]):
                instance = lab.Lab()
            stopped = []

            def verify():
                self.assertEqual(instance.cid, cid)
                if phase == "verify":
                    cancel()
                return dict(cid=cid, label=instance.label, http=instance.port, ssh=instance.ssh,
                            image=lab.DIGEST, auto_remove=True)

            def docker(operation, *args, **kwargs):
                if operation == "stop":
                    if phase == "stop":
                        cancel()
                    stopped.append(args[-1])
                else:
                    self.assertEqual(operation, "run")
                return cid.encode()

            with (patch.object(lab, "docker", side_effect=docker),
                  patch.object(instance, "verify", side_effect=verify),
                  patch.object(instance, "wait", side_effect=cancel) as wait,
                  self.assertRaises(lab.Terminated)):
                with instance.clean():
                    self.fail("cancelled allocation yielded a container")
            self.assertEqual(wait.call_count, int(phase == "stop"))
            self.assertEqual(stopped, [cid])
            self.assertIs(signal.getsignal(signal.SIGTERM), bench.interrupt)

        for phase in ("verify", "stop"):
            with self.subTest(phase=phase):
                exercise(phase)

    def test_evidence_stays_outside_both_checkouts(self):
        benchmark = Path(__file__).resolve().parents[3]
        for checkout in (benchmark.parent, (benchmark / "server").resolve()):
            with self.subTest(checkout=checkout):
                argv = ["bench.py", "--out", str(checkout / "evidence")]
                with (patch("sys.argv", argv), patch("sys.stderr", new_callable=io.StringIO) as stderr,
                      patch("bench.os.umask", side_effect=AssertionError), self.assertRaises(SystemExit) as result):
                    bench.main()
                self.assertEqual(result.exception.code, 2)
                self.assertIn("outside", stderr.getvalue())

    def test_startup_error_writes_blocked_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)/"evidence"
            with patch("sys.argv", ["bench.py", "--out", str(out)]), \
                 patch.object(bench.smoke, "BINARY", bench.sys.executable), \
                 patch.dict("os.environ", BASE_URL="", SWAP_CE_SOURCE=""), \
                 patch("bench.os.umask"), patch("bench.signal.signal"), \
                 patch.object(lab.Lab, "clean", side_effect=TimeoutError("fixture")):
                self.assertEqual(bench.main(), 2)
            result = json.loads((out/"diff.json").read_text())
            self.assertFalse(result["passed"])
            self.assertEqual(result["totals"]["startup_failed"], 1)
            self.assertEqual(result["totals"]["startup_blocked"], 3)
            self.assertTrue((out/"compat_report.md").is_file())


class MergeRequestFollowup(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.manifest = self.work / "fixture-ids.json"
        self.ids = {"projects.id": 71, "mr.id": 81, "mr.iid": 9, "auth.owner": 18}
        self.manifest.write_text(json.dumps(self.ids))
        self.base = "http://127.0.0.1:1"
        self.tokens = dict(owner="synthetic-owner", reader="synthetic-reader", temporary="temporary")
        self.pending = dict(project_id=71, id=81, iid=9, state="opened", title="Review guide",
                            source_branch="topic", target_branch="main", author=dict(id=18, username="swapowner"),
                            changes_count=None, prepared_at=None, diff_refs=None,
                            merge_status="unchecked", detailed_merge_status="preparing")
        self.ready = dict(self.pending, sha="b"*40, changes_count="12", prepared_at="2026-01-01T10:00:00Z",
                          diff_refs=dict(base_sha="a"*40, head_sha="b"*40, start_sha="c"*40),
                          merge_status="can_be_merged", detailed_merge_status="mergeable")
        self.run_data = bench.record("seed")
        self.run_data["target"] = "ce"
        self.run_data["cases"] = {
            "projects.private": dict(kind="check", ok=True),
            "mr.repeat": dict(kind="rest", ok=True, status=200, headers={}, body=compare.normalize(self.pending, "")),
        }
        self.fetch = self.enterContext(patch.object(client, "request"))
        self.sleep = self.enterContext(patch("time.sleep"))
        self.enterContext(patch.object(bench.workload, "run"))
        self.enterContext(patch.object(upstream, "root"))
        self.enterContext(patch.object(upstream, "check"))

    def exercise(self):
        bench.exercise(self.run_data, self.base, self.tokens, 22, self.work, 4, None)

    def test_owner_get_follows_measurement_without_replacing_cases_or_metrics(self):
        before = copy.deepcopy(self.run_data)
        before.update(metrics={"samples": 4}, latency_ms=[1, 2, 3, 4])
        before["cases"]["perf.success"] = dict(kind="check", ok=True)

        def measure(session, samples, memory):
            session.record.update(metrics={"samples": samples}, latency_ms=[1, 2, 3, 4])
            session.check("perf.success", True)

        def fetch(*args, **kwargs):
            self.assertEqual(self.run_data, before)
            return 200, {}, self.ready

        self.fetch.side_effect = fetch
        with patch.object(client.Client, "measure", measure):
            self.exercise()
        self.fetch.assert_called_once_with(self.base, self.tokens["owner"], "GET",
                                           "/projects/71/merge_requests/9", timeout=5)
        self.assertEqual(self.run_data.pop("mr_followup"), [
            dict(state="ready", changes_count="string", prepared_at="string", diff_refs="object",
                 merge_status="can_be_merged", detailed_merge_status="mergeable")])
        self.assertEqual(self.run_data, before)
        self.sleep.assert_not_called()

    def test_no_followup_without_seed_repeat_or_on_replay(self):
        with patch.object(client.Client, "measure"):
            self.run_data.update(phase="replay", target="B")
            self.run_data["cases"]["issues.next"] = dict(ok=True)
            self.exercise()
            self.assertNotIn("mr_followup", self.run_data)
            self.run_data.update(phase="seed")
            del self.run_data["target"]
            self.exercise()
            self.assertNotIn("mr_followup", self.run_data)
            self.run_data["target"] = "rust"
            del self.run_data["cases"]["mr.repeat"]
            self.exercise()
        self.assertNotIn("mr_followup", self.run_data)
        self.fetch.assert_not_called()

    def test_missing_or_invalid_seed_ids_never_issue_a_request(self):
        self.manifest.unlink()
        session = client.Client(self.base, self.tokens, 22, self.run_data)
        for value in (None, {}, self.ids | {"mr.iid": True}, self.ids | {"projects.id": "71/other"}):
            with self.subTest(value=value):
                if value is not None:
                    self.manifest.write_text(json.dumps(value))
                self.assertEqual(bench.mr_followup(session, self.work), [{"state": "error"}])
        self.fetch.assert_not_called()

    def test_pending_reads_stop_at_three_or_on_first_ready(self):
        session = client.Client(self.base, self.tokens, 22, self.run_data)
        pending = dict(state="pending", changes_count="null", prepared_at="null", diff_refs="null",
                       merge_status="unchecked", detailed_merge_status="preparing")
        self.fetch.side_effect = [(200, {}, self.pending)] * 3
        self.assertEqual(bench.mr_followup(session, self.work), [pending] * 3)
        self.assertEqual(self.fetch.call_count, 3)
        self.assertEqual(self.sleep.call_args_list, [call(1), call(1)])
        self.sleep.reset_mock()
        self.fetch.side_effect = [(200, {}, self.pending), (200, {}, self.ready)]
        observed = bench.mr_followup(session, self.work)
        self.assertEqual([row["state"] for row in observed], ["pending", "ready"])
        self.sleep.assert_called_once_with(1)

    def test_wrong_identity_and_transport_failures_are_terminal_diagnostics_only(self):
        session = client.Client(self.base, self.tokens, 22, self.run_data)
        before = copy.deepcopy(self.run_data)
        for field in ("project_id", "id", "iid", "state"):
            with self.subTest(field=field):
                self.fetch.return_value = (200, {}, self.ready | {field: "closed" if field == "state" else 99})
                self.assertEqual(bench.mr_followup(session, self.work), [{"state": "error"}])
        self.manifest.write_text(json.dumps(self.ids | {"mr.iid": 1}))
        self.fetch.return_value = (200, {}, self.ready | {"iid": True})
        self.assertEqual(bench.mr_followup(session, self.work), [{"state": "error"}])
        self.fetch.side_effect = [(503, {}, self.ready), OSError("private-marker"), TimeoutError("private-marker")]
        for state in ("error", "error", "timeout"):
            self.assertEqual(bench.mr_followup(session, self.work), [{"state": state}])
        self.sleep.assert_not_called()
        self.assertEqual(self.run_data, before)

    def test_followup_requires_complete_current_refs_and_known_statuses(self):
        refs = self.ready["diff_refs"]
        session = client.Client(self.base, self.tokens, 22, self.run_data)
        for invalid in ({"head_sha": "d"*40}, {"head_sha": None}, {"base_sha": "x"*40}, {"start_sha": ""}):
            with self.subTest(field=next(iter(invalid))):
                first = self.ready | {"diff_refs": refs | invalid}
                self.fetch.side_effect = [(200, {}, first), (200, {}, self.ready)]
                observed = bench.mr_followup(session, self.work)
                self.assertEqual([row["state"] for row in observed], ["pending", "ready"])
        marker = "synthetic-private-marker"
        unknown = self.ready | dict(merge_status=marker, detailed_merge_status=marker, path=marker)
        self.fetch.side_effect = [(200, {}, unknown), (200, {}, self.ready)]
        observed = bench.mr_followup(session, self.work)
        self.assertEqual(observed[0], dict(state="pending", changes_count="string", prepared_at="string",
                                           diff_refs="object", merge_status="unknown", detailed_merge_status="unknown"))
        self.assertNotIn(marker, json.dumps(observed))


class ClosedMergeRequest(unittest.TestCase):
    def setUp(self):
        import mr_closed

        self.observe = mr_closed.observe
        self.fetch = self.enterContext(patch.object(client, "request"))
        self.enterContext(patch("time.sleep"))
        self.fixtures, self.opened = {}, {}
        main, topic = "a"*40, "b"*40
        for n, side in enumerate(("ce", "rust"), 1):
            tokens = dict(owner=side, reader=side+"-reader", temporary="")
            session = client.Client(f"http://127.0.0.1:{n}", tokens, 22, {})
            ids = {"auth.owner": n, "projects.id": 70+n, "mr.id": 80+n, "mr.iid": n}
            self.fixtures[side] = session, ids, main, topic
            self.opened[side] = dict(
                id=80+n, iid=n, project_id=70+n, author=dict(id=n, username="swapowner"),
                state="opened", title="Review guide", source_branch="topic", target_branch="main",
                sha=topic, diff_refs=dict(base_sha=main, start_sha=main, head_sha=topic),
                changes_count="1", prepared_at="2026-01-01T10:00:00Z",
                merge_status="can_be_merged", detailed_merge_status="mergeable")

    def test_wait_for_both_before_close_and_preserve_distinct_statuses(self):
        expected, calls = {}, {}
        for side, opened in self.opened.items():
            closed = dict(opened, state="closed", merge_status="cannot_be_merged", detailed_merge_status="not_open")
            reader = dict(closed, merge_status="unchecked") if side == "ce" else dict(opened, state="closed")
            replies = dict(before=opened, close=closed, owner=dict(closed, merge_status="checking"), reader=reader)
            expected[side] = {}
            session, ids, _, _ = self.fixtures[side]
            path = f"/projects/{ids['projects.id']}/merge_requests/{ids['mr.iid']}"
            pending = dict(opened, prepared_at=None, diff_refs=None, detailed_merge_status="preparing")
            calls[session.base] = [(session.token, "GET", path, None, pending)]
            for stage, reply in replies.items():
                observation = compare.mr_observation(reply)
                del observation["state"]
                expected[side][stage] = observation
                actor = session.reader_token if stage == "reader" else session.token
                method, data = ("PUT", {"state_event": "close"}) if stage == "close" else ("GET", None)
                calls[session.base].append((actor, method, path, data, reply))

        def fetch(base, token, method, path, body=None, timeout=None):
            if method == "PUT":
                self.assertTrue(all(len(queue) <= 3 for queue in calls.values()))
            actor, verb, route, payload, reply = calls[base].pop(0)
            self.assertEqual((token, method, path, body, timeout), (actor, verb, route, payload, 5))
            return 200, {}, reply

        self.fetch.side_effect = fetch
        self.assertEqual(self.observe(self.fixtures), expected)
        self.assertFalse(any(calls.values()))

    def test_unready_peer_or_invalid_fixture_never_closes(self):
        pending = dict(self.opened["rust"], prepared_at=None, diff_refs=None, detailed_merge_status="preparing")
        replies = self.opened | {"rust": pending}
        self.fetch.side_effect = lambda base, token, *a, **kw: (200, {}, replies[token])
        with self.assertRaises(ValueError):
            self.observe(self.fixtures)
        self.assertEqual(sum(c.args[1] == "rust" for c in self.fetch.call_args_list), 3)
        replies["rust"] = self.opened["rust"]
        session, ids, main, topic = self.fixtures["ce"]
        invalid = [(ids, "c"*40, topic), (ids, main, "d"*40), (ids, main, main)]
        invalid += [(ids | {key: value}, main, topic) for key in ids for value in (True, 0, "1")]
        for fields, base, head in invalid:
            refs = dict(base_sha=base, head_sha=head, start_sha=base)
            replies["ce"] = dict(self.opened["ce"], sha=head, diff_refs=refs)
            with self.subTest(ids=fields, base=base, head=head), self.assertRaises(ValueError):
                self.observe(self.fixtures | {"ce": (session, fields, base, head)})
        self.assertTrue(all(c.args[2] == "GET" for c in self.fetch.call_args_list))

    def test_reject_wrong_identity_refs_status_or_lifecycle(self):
        refs = self.opened["ce"]["diff_refs"]
        invalid = [dict(id=99), dict(iid=True), dict(project_id=99), dict(author=dict(id=99)),
                   dict(source_branch="other"), dict(target_branch="other"), dict(sha="c"*40)]
        invalid += [dict(diff_refs=refs | {key: "c"*40}) for key in refs]

        def reject(stage, status, change):
            counts = dict(ce=0, rust=0)

            def fetch(base, token, method, path, body=None, timeout=None):
                side = token.removesuffix("-reader")
                index = counts[side]
                counts[side] += 1
                if stage == 0:
                    self.assertEqual(method, "GET")
                    index = 0
                reply = dict(self.opened[side], state="opened" if index == 0 else "closed")
                if side == "ce" and index == stage:
                    return status, {}, reply | change
                return 200, {}, reply

            self.fetch.side_effect = fetch
            with self.subTest(stage=stage, status=status, change=change), self.assertRaises(ValueError):
                self.observe(self.fixtures)

        for change in invalid:
            reject(0, 200, change)
        reject(0, 200, dict(merge_status="cannot_be_merged", detailed_merge_status="conflict"))
        reject(0, 503, {})
        reject(0, 200, dict(state="closed"))
        reject(1, 200, dict(state="opened"))
        reject(2, 200, dict(id=99))
        reject(3, 200, dict(state="opened"))
        reject(3, 403, {})


class SeedMeasurements(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.out = root / "report"
        self.argv = ["bench.py", "--out", str(self.out), "--samples", "4"]
        self.enterContext(patch("sys.argv", self.argv))
        self.enterContext(patch.dict(os.environ, BASE_URL="", SWAP_CE_SOURCE="", SWAP_LAB_JOURNAL=str(root / "journal")))
        self.enterContext(patch("bench.os.umask"))
        self.enterContext(patch("bench.signal.signal"))
        self.enterContext(patch("sys.stdout", new_callable=io.StringIO))
        ce = self.enterContext(patch.object(lab, "Lab")).return_value.clean.return_value.__enter__.return_value
        ce.label = "a" * 24
        self.enterContext(patch.object(bench.smoke, "BINARY", sys.executable))
        self.enterContext(patch.object(bench.subprocess, "check_output", side_effect=["b" * 40, ""]))
        self.enterContext(patch.object(bench.smoke, "cluster"))
        self.enterContext(patch.object(bench.smoke, "run")).return_value.stdout = b"synthetic"
        self.enterContext(patch.object(bench.runtime_probe, "omnibus", return_value={}))
        self.enterContext(patch.object(bench.runtime_probe, "workers", return_value={}))
        self.isolate = self.enterContext(patch.object(bench.runtime_probe, "separate"))
        self.tokens = self.enterContext(patch.object(client, "token_set", return_value={"owner": "synthetic"}))
        self.enterContext(patch.object(bench, "puma"))
        self.ce = self.enterContext(patch.object(bench, "exercise", side_effect=self.measure))
        self.rust = self.enterContext(patch.object(bench, "rust_run", side_effect=self.measure))
        self.fence = self.enterContext(patch.object(exchange, "fence"))
        self.replay_b = self.enterContext(patch.object(bench, "run_b", side_effect=self.replay))
        self.replay_c = self.enterContext(patch.object(bench, "run_c", side_effect=self.replay))
        self.events = []
        self.samples = self.enterContext(patch.object(bench, "swap_samples"))
        self.samples.begin.side_effect = self.begin
        self.samples.bind.side_effect = self.bind
        save = bench.save

        def checkpoint(data, out):
            self.events.append("save")
            return save(data, out)

        self.enterContext(patch.object(bench, "save", side_effect=checkpoint))

    def begin(self, data, count):
        self.events.append(("begin", data["origin_label"], count))
        swap_samples.begin(data, count)

    def measure(self, run, *args, **kwargs):
        self.events.append(run["target"])
        run["started"] = True
        tokens = dict(owner="one", reader="two", temporary="three")
        session = client.Client("http://127.0.0.1:1", tokens, 22, run)
        bodies = iter(PAYLOADS * 2)

        def fetch(*args, trace, **kwargs):
            if run["target"] == "rust":
                raise TimeoutError
            body = next(bodies)
            trace["received_bytes"] = len(json.dumps(body))
            return 200, {}, body

        with patch.object(client, "request", side_effect=fetch):
            session.measure(4, lambda: 10.0)
        return {"owner": "synthetic"}

    def replay(self, ce, run, *args):
        run["witness"] = copy_witness(run["target"])
        if run["target"] == "C":
            run["probes"] = {"read": ["transaction completed"], "write": ["transaction completed"]}
        self.measure(run)

    def bind(self, data, name):
        self.events.append("bind-" + name)
        swap_samples.bind(data, name)

    def results(self):
        return json.loads((self.out / "results.json").read_text())

    def test_journal_binds_each_seed_before_its_checkpoint(self):
        self.assertEqual(bench.main(), 1)
        self.assertEqual(self.events, [("begin", "a" * 24, 4), "ce", "bind-ce", "save",
                                       "rust", "bind-rust", "save", "B", "bind-B", "save", "C", "bind-C", "save"])
        data = self.results()
        records = swap_samples.records(data, 4)
        self.assertEqual(len(records), 16)
        self.assertTrue(all(event["state"] == "observed" for event, _ in records))
        self.assertEqual([body["completed"] for _, body in records], [True] * 8 + [False] * 8)
        for leg in ("B", "C"):
            profile, = swap_samples.profile(4, leg=leg)
            self.assertEqual(profile["legs"], [leg])
            replay = swap_samples.records(data, 4, leg=leg)
            self.assertEqual([(event["leg"], event["side"], event["state"]) for event, _ in replay],
                             [(leg, "reference", "missing")] * 8 + [(leg, "candidate", "observed")] * 8)
        for name in ("diff.json", "compat_report.md"):
            report = (self.out / name).read_text()
            self.assertNotIn(data["f02"]["run_id"], report)
            for digest in data["f02"]["bindings"].values():
                self.assertNotIn(digest, report)

    def test_failed_seed_still_binds_absence(self):
        self.ce.side_effect = self.rust.side_effect = ValueError("fixture")
        self.assertEqual(bench.main(), 1)
        data = self.results()
        for name in ("ce", "rust"):
            self.assertTrue(data["runs"][name]["errors"])
        records = swap_samples.records(data, 4)
        self.assertEqual(len(records), 16)
        self.assertTrue(all(event["state"] == "missing" for event, _ in records))
        self.replay_c.assert_not_called()
        self.assertNotIn("bind-C", self.events)
        self.assertNotIn("C", data["f02"]["bindings"])

    def test_failed_b_still_binds_missing_measurements_and_runs_c(self):
        def startup_failure(ce, run, *args):
            run.update(started=False, witness=copy_witness("B"))
            raise TimeoutError("fixture")

        self.replay_b.side_effect = startup_failure
        self.assertEqual(bench.main(), 1)
        data = self.results()
        self.assertTrue(data["runs"]["B"]["errors"])
        self.assertEqual(self.events[-5:], ["bind-B", "save", "C", "bind-C", "save"])
        for leg, state in (("B", "missing"), ("C", "observed")):
            records = swap_samples.records(data, 4, leg=leg)
            self.assertEqual([e["state"] for e, _ in records if e["side"] == "candidate"], [state] * 8)

    def test_failed_fence_does_not_bind_unattempted_replays(self):
        self.fence.side_effect = ValueError("fixture")
        self.assertEqual(bench.main(), 1)
        self.replay_b.assert_not_called()
        self.replay_c.assert_not_called()
        self.assertEqual(self.samples.bind.call_count, 2)
        self.assertEqual(set(self.results()["f02"]["bindings"]), {"ce", "rust"})

    def test_missing_ce_credentials_skip_only_b(self):
        self.tokens.side_effect = ValueError("fixture")
        self.assertEqual(bench.main(), 1)
        self.replay_b.assert_not_called()
        self.replay_c.assert_called_once()
        self.assertNotIn("bind-B", self.events)
        self.assertEqual(set(self.results()["f02"]["bindings"]), {"ce", "rust", "C"})

    def test_binding_failure_preserves_primary_evidence(self):
        self.samples.bind.side_effect = ValueError("private-measurement")
        self.assertEqual(bench.main(), 1)
        data = self.results()
        for name in ("ce", "rust", "B", "C"):
            self.assertEqual(len(data["runs"][name]["performance"]["raw"]["requests"]), 8)
            self.assertTrue(any("F02 measurement ValueError" in error for error in data["runs"][name]["errors"]))
        self.assertNotIn("private-measurement", (self.out / "diff.json").read_text())

    def test_isolation_failure_does_not_bind_unattempted_seeds(self):
        self.isolate.side_effect = ValueError("fixture")
        self.assertEqual(bench.main(), 1)
        self.samples.begin.assert_called_once()
        self.samples.bind.assert_not_called()

    def test_unjournalled_exchange_has_no_measurement_binding(self):
        del os.environ["SWAP_LAB_JOURNAL"]
        self.assertEqual(bench.main(), 1)
        self.assertNotIn("f02", self.results())
        self.assertEqual(self.samples.mock_calls, [])

    def test_standalone_probe_has_no_measurement_binding(self):
        self.argv.extend(["--base-url", "http://127.0.0.1:1", "--disposable"])
        self.ce.side_effect = None
        with patch.object(client, "from_env"):
            self.assertEqual(bench.main(), 0)
        self.assertNotIn("f02", self.results())
        self.assertEqual(self.samples.mock_calls, [])


class Regression(unittest.TestCase):
    def summary(self, mismatch=False):
        runs = {target: dict(started=True, cases={"a": {"kind": "check", "ok": True}},
                             metrics=dict(samples=100, failures=0, scope="PSS",
                                          **dict.fromkeys(regression.MEASURES, 5)))
                for target in compare.TARGETS}
        for target in compare.PAIRS["replay"]:
            runs[target]["witness"] = copy_witness(target)
        runs["C"]["probes"] = {"read": ["transaction completed"], "write": ["transaction completed"]}
        if mismatch:
            runs["rust"]["cases"]["a"]["body"] = "changed"
        data = dict(ce=lab.PIN, image=lab.IMAGE, schemas="full", version="19.6.2", runs=runs,
                    gitcrab="a"*40, binary_sha256="b"*64, source_dirty=False)
        with tempfile.TemporaryDirectory() as tmp:
            return compare.report(data, tmp)

    def test_failed_candidate_is_comparable_but_not_verified(self):
        complete = self.summary()
        after = copy.deepcopy(complete)
        after["pairs"]["seed"]["cases"]["a"]["result"] = "failed"
        report = regression.compare_runs(complete, after)
        self.assertTrue(report["phases"]["seed"]["comparable"])
        self.assertEqual(report["phases"]["seed"]["changes"], {"a": ["passed", "failed"]})
        self.assertFalse(report["verified"])

    def test_inconsistent_candidate_evidence_cannot_pass(self):
        complete = self.summary()
        for path, value in (
            ("passed", "false"), ("passed", 1), ("passed", None),
            ("differences", None), ("differences", [{"phase": "seed", "case": "a", "path": "/body"}]),
            ("totals", None), ("totals.failed", 1), ("totals.passed", 1), ("totals.startup_failed", False),
            ("pairs.seed.passed", 1), ("pairs.seed.ready", "false"), ("pairs.seed.counts.passed", True),
            ("pairs.seed.counts.missing", None), ("pairs.seed.cases.a.ce.result", "failed"),
            ("pairs.seed.cases.a.differences", 1), ("pairs.replay.cases.a.C", None),
            ("pairs.replay.cases.a.B.schema_errors", ["synthetic"]),
            ("runs.B.errors", ["synthetic"]), ("runs.C.errors", None), ("runs.B.startup", "startup failed"),
            ("runs.rust.counts.failed", 1), ("runs.ce.counts.passed", 1.0),
        ):
            with self.subTest(path=path, value=value):
                after = copy.deepcopy(complete)
                *keys, field = path.split(".")
                row = after
                for key in keys:
                    row = row[key]
                if value is None:
                    del row[field]
                else:
                    row[field] = value
                self.assertFalse(regression.compare_runs(complete, after)["verified"])

    def test_saved_copy_evidence_is_required_on_both_sides(self):
        complete = self.summary()
        for target, peer in (("B", "C"), ("C", "B")):
            for mode in ("missing", "null", "failed", "incomplete", "null run", "wrong direction"):
                damaged = copy.deepcopy(complete)
                run = damaged["runs"][target]
                if mode == "missing":
                    del run["witness"]
                elif mode == "null":
                    run["witness"] = None
                elif mode == "failed":
                    run["witness"]["git_contents_equal"] = False
                elif mode == "incomplete":
                    run["witness"]["project_id_type"] = None
                elif mode == "null run":
                    damaged["runs"][target] = None
                else:
                    run["witness"] = copy_witness(peer)
                for before, after in ((damaged, complete), (complete, damaged)):
                    with self.subTest(target=target, mode=mode, baseline=before is damaged):
                        report = regression.compare_runs(before, after)
                        self.assertFalse(report["verified"])
                        self.assertFalse(report["phases"]["replay"]["comparable"])
                        self.assertIsNone(report["metrics"][target])
                        self.assertIsNotNone(report["metrics"][peer])
                        self.assertTrue(report["phases"]["seed"]["comparable"])

    def test_require_clean_source_on_both_sides(self):
        complete = self.summary()
        for value in (True, "false", 0, None):
            with self.subTest(source_dirty=value):
                other = {**complete, "source_dirty": value}
                self.assertFalse(regression.compare_runs(complete, other)["verified"])
                self.assertFalse(regression.compare_runs(other, complete)["verified"])

    def test_cli_accepts_a_fixed_baseline_and_rejects_a_stale_pass(self):
        fixed, failed = self.summary(), self.summary(mismatch=True)
        self.assertFalse(failed["passed"])
        with tempfile.TemporaryDirectory() as tmp:
            before, after = Path(tmp)/"before", Path(tmp)/"after"
            before.mkdir()
            after.mkdir()
            for old, new, code in ((failed, fixed, 0), (fixed, {**failed, "passed": True}, 1)):
                (before/"diff.json").write_text(json.dumps(old))
                (after/"diff.json").write_text(json.dumps(new))
                result = subprocess.run([sys.executable, "-B", regression.__file__, before, after],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, code, result.stderr)
                report = json.loads(result.stdout)
                self.assertIs(report["verified"], code == 0)
                paths = "removed" if code == 0 else "added"
                self.assertEqual(report["phases"]["seed"][paths], [["a", "/body"]])

    def test_incomplete_or_slower_cannot_pass(self):
        complete = self.summary()
        self.assertTrue(regression.compare_runs(complete, complete)["verified"])
        # Older summaries could set passed despite an incomplete or failed Phase C diagnostic.
        for probes in (None, {"read": ["transaction completed"], "write": ["probe error"]},
                       {"read": ["SQLSTATE 42703"], "write": ["transaction completed"]}):
            legacy = copy.deepcopy(complete)
            if probes is None:
                del legacy["runs"]["C"]["probes"]
            else:
                legacy["runs"]["C"]["probes"] = probes
            for before, after in ((legacy, complete), (complete, legacy), (legacy, legacy)):
                with self.subTest(probes=probes, baseline=before is legacy, candidate=after is legacy):
                    report = regression.compare_runs(before, after)
                    self.assertFalse(report["verified"])
                    self.assertFalse(report["phases"]["replay"]["comparable"])
                    self.assertIsNone(report["metrics"]["C"])
                    self.assertTrue(report["phases"]["seed"]["comparable"])
                    self.assertIsNotNone(report["metrics"]["rust"])
        for field, value in (("samples", -4), ("samples", 6), ("samples", True), ("samples", 4.0),
                             ("failures", False), ("scope", " "), ("rps", -1), ("rps", "5"), ("p95_ms", True),
                             ("p99_ms", float("nan")), ("rps", float("inf")), ("rps", 10**400), ("mean_mib", 6),
                             ("p50_ms", 6), ("p99_ms", 4)):
            # Two matching invalid summaries must not look like a stable measurement.
            with self.subTest(field=field, value=value):
                invalid = copy.deepcopy(complete)
                invalid["runs"]["C"]["metrics"][field] = value
                for pair in ((invalid, invalid), (complete, invalid), (invalid, complete)):
                    report = regression.compare_runs(*pair)
                    self.assertFalse(report["verified"])
                    self.assertIsNone(report["metrics"]["C"])
        for old, new in ((1e-320, 5), (5, 1e308)):
            with self.subTest(old=old, new=new):
                before, after = copy.deepcopy(complete), copy.deepcopy(complete)
                before["runs"]["C"]["metrics"]["rps"] = old
                after["runs"]["C"]["metrics"]["rps"] = new
                report = regression.compare_runs(before, after)
                self.assertFalse(report["verified"])
                self.assertIsNone(report["metrics"]["C"])
                json.dumps(report, allow_nan=False)
        absent = copy.deepcopy(complete)
        del absent["runs"]["C"]["metrics"]
        self.assertIsNone(regression.compare_runs(complete, absent)["metrics"]["C"])
        for kind in ("missing", "blocked", "skipped"):
            after = copy.deepcopy(complete)
            after["pairs"]["seed"]["cases"]["a"]["result"] = kind
            self.assertFalse(regression.compare_runs(complete, after)["verified"])
        for cases in ({}, {"b": {"result": "passed"}}):
            after = copy.deepcopy(complete)
            after["pairs"]["seed"]["cases"] = cases
            report = regression.compare_runs(complete, after)
            self.assertFalse(report["verified"])
            self.assertEqual(report["phases"]["seed"]["changes"]["a"], ["passed", "missing"])
        for field in regression.MEASURES:
            after = copy.deepcopy(complete)
            after["runs"]["rust"]["metrics"][field] = 4 if field == "rps" else 6
            self.assertFalse(regression.compare_runs(complete, after)["verified"])
        for missing in ("samples", "p99_ms", "scope"):
            after = copy.deepcopy(complete)
            del after["runs"]["C"]["metrics"][missing]
            self.assertFalse(regression.compare_runs(complete, after)["verified"])
        after["ce"] = "unrelated"
        with self.assertRaises(ValueError):
            regression.compare_runs(complete, after)

    def test_preparing_mr_is_classified_separately(self):
        cases = {"mr.read": {"body": {"detailed_merge_status": "preparing", "changes_count": None}},
                 "mr.repeat": {"body": {"detailed_merge_status": "mergeable", "changes_count": "1",
                                        "user_notes_count": 1}}}
        self.assertEqual(compare._preparation({"cases": cases}), ["changes_count", "detailed_merge_status"])


class NativeCancellation(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, SWAP_LAB_JOURNAL=str(self.root / "journal")))
        self.addCleanup(signal.signal, signal.SIGTERM, signal.signal(signal.SIGTERM, bench.interrupt))
        self.spawn = subprocess.Popen
        self.children = []

    def child(self, argv, **kwargs):
        child = self.spawn([sys.executable, "-B", "-c", "import time; time.sleep(30)"], **kwargs)
        self.addCleanup(self.reap, child)
        self.children.append((argv[0], child))
        return child

    def launch(self, argv, **kwargs):
        child = self.child(argv, **kwargs)
        signal.raise_signal(signal.SIGTERM)
        return child

    @staticmethod
    def reap(child):
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)

    def check_reaped(self, executable):
        self.assertEqual([name for name, _ in self.children], [executable])
        self.assertIsNotNone(self.children[0][1].returncode)
        self.assertIs(signal.getsignal(signal.SIGTERM), bench.interrupt)

    def test_cancellation_between_starting_postgres_and_receiving_its_handle(self):
        with (patch.object(bench.smoke, "run"), patch.object(subprocess, "Popen", side_effect=self.launch),
              patch.object(bench.smoke, "wait_for") as ready, self.assertRaises(lab.Terminated)):
            bench.run(None, self.root, None, 4, dict(runs={}))
        ready.assert_not_called()
        self.check_reaped("postgres")

    def test_cancellation_between_starting_gitcrab_and_receiving_its_handle(self):
        target = bench.record("seed")
        with (patch.object(subprocess, "Popen", side_effect=self.launch),
              patch.object(bench.smoke, "wait_for") as ready, self.assertRaises(lab.Terminated)):
            bench.rust_run(target, self.root, {}, self.root, 4, admin="seed")
        ready.assert_not_called()
        self.assertIs(target["started"], False)
        self.check_reaped(bench.smoke.BINARY)

    def test_cancellation_during_readiness_and_again_during_stop(self):
        def cancel(_, child, log):
            send = child.send_signal

            def again(sig):
                signal.raise_signal(signal.SIGTERM)
                send(sig)

            self.addCleanup(setattr, child, "send_signal", send)
            child.send_signal = again
            self.assertIs(signal.getsignal(signal.SIGTERM), bench.interrupt)
            signal.raise_signal(signal.SIGTERM)

        with (patch.object(subprocess, "Popen", side_effect=self.child),
              patch.object(bench.smoke, "wait_for", side_effect=cancel), self.assertRaises(lab.Terminated)):
            bench.rust_run(bench.record("replay"), self.root, {}, self.root, 4, credentials={})
        self.check_reaped(bench.smoke.BINARY)


class NativeRepositories(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.repos = self.root / "repos"
        self.key = self.repos / ".forge-ssh-host-key"
        self.blob = b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + bytes(range(32))
        fingerprint = base64.b64encode(hashlib.sha256(self.blob).digest()).decode().rstrip("=")
        self.line = f"SSH listening on 127.0.0.1:23456 (SHA256:{fingerprint})\n"
        self.app = self.enterContext(patch.object(bench.smoke, "application"))
        self.app.return_value.__enter__.side_effect = self.start
        self.keygen = self.enterContext(patch.object(bench.subprocess, "run"))
        self.keygen.return_value.stdout = b"ssh-ed25519 " + base64.b64encode(self.blob) + b"\n"
        self.enterContext(patch.object(bench.runtime_probe, "native", return_value={}))
        self.enterContext(patch.object(bench.runtime_probe, "workers", return_value={}))
        self.tokens = self.enterContext(patch.object(client, "token_set"))
        self.exercise = self.enterContext(patch.object(bench, "exercise"))
        self.target = bench.record("seed")

    def start(self):
        (self.root / "app.log").write_text(self.line)
        self.key.touch(mode=0o600)
        return "http://127.0.0.1:23457", Mock()

    def seed(self):
        bench.rust_run(self.target, self.root, {}, self.root, 4, admin="synthetic")

    def test_seed_records_only_the_verified_public_digest(self):
        self.seed()
        self.assertEqual(self.target["runtime"]["repository_host_key_sha256"], hashlib.sha256(self.blob).hexdigest())
        self.assertNotIn("ssh-ed25519", json.dumps(self.target))
        self.tokens.assert_called_once()
        self.exercise.assert_called_once()

    def test_existing_repository_blocks_seed_before_launch_but_allows_exchange_replay(self):
        self.repos.mkdir()
        with self.assertRaises(FileExistsError):
            self.seed()
        self.app.assert_not_called()
        self.tokens.assert_not_called()
        bench.rust_run(bench.record("replay"), self.root, {}, self.root, 4, credentials={})
        self.exercise.assert_called_once()
        self.keygen.assert_not_called()

    def test_mismatched_host_key_blocks_credentials(self):
        self.keygen.return_value.stdout = b"ssh-ed25519 " + base64.b64encode(self.blob[:-1]+b"x")
        with self.assertRaises(ValueError):
            self.seed()
        self.tokens.assert_not_called()
        self.exercise.assert_not_called()

    def test_shared_key_is_rejected_before_public_key_derivation(self):
        def link():
            instance = self.start()
            (self.root / "other-key").hardlink_to(self.key)
            return instance
        self.app.return_value.__enter__.side_effect = link
        with self.assertRaises(ValueError):
            self.seed()
        self.keygen.assert_not_called()
        self.tokens.assert_not_called()

    def test_replacing_storage_during_the_workload_invalidates_its_proof(self):
        def replace(*args):
            previous = self.repos.rename(self.root / "previous")
            self.repos.mkdir()
            (previous / self.key.name).rename(self.key)
        self.exercise.side_effect = replace
        with self.assertRaises(ValueError):
            self.seed()
        self.assertNotIn("repository_host_key_sha256", self.target["runtime"])


class ApplicationReadiness(unittest.TestCase):
    base = "http://127.0.0.1:24444"

    def setUp(self):
        self.connect = self.enterContext(patch.object(lab.http.client, "HTTPConnection"))
        self.conn = self.connect.return_value
        self.response = self.conn.getresponse.return_value
        self.response.status = 200
        self.response.headers = Message()
        self.response.headers["Content-Type"] = "application/json; charset=utf-8"

    def test_complete_response_has_one_deadline_for_headers_and_body(self):
        for origin, target, payload in (
            ("ce", self.conn.getresponse, b"[]"),
            ("rust", self.response.read, b'{"database":true,"storage":true}'),
        ):
            previous = signal.getsignal(signal.SIGALRM)

            def expire(*_):
                self.assertTrue(callable(signal.getsignal(signal.SIGALRM)))
                self.assertTrue(0 < signal.getitimer(signal.ITIMER_REAL)[0] <= 5)
                signal.raise_signal(signal.SIGALRM)

            with self.subTest(origin=origin):
                self.conn.reset_mock()
                target.side_effect = expire
                with self.assertRaises(TimeoutError):
                    lab.check_application(self.base, origin)
                self.conn.close.assert_called_once()
                self.assertEqual(signal.getsignal(signal.SIGALRM), previous)
                self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0, 0))
                target.side_effect = None
                self.response.read.return_value = payload
                self.assertTrue(all(lab.check_application(self.base, origin).values()))

    def test_late_valid_response_cannot_start_the_workload(self):
        self.response.read.return_value = b"[]"
        with patch("lab.time.monotonic", side_effect=[100, 105]), self.assertRaises(TimeoutError):
            lab.check_application(self.base, "ce")
        self.conn.close.assert_called_once()

    def test_external_timer_blocks_before_bootstrap_without_retrying(self):
        with patch.object(signal, "getitimer", return_value=(2, 0)), patch.object(signal, "setitimer") as arm, \
                patch("lab.time.sleep") as pause, self.assertRaises(ValueError):
            lab.Lab.wait(Mock(url=self.base))
        arm.assert_not_called()
        pause.assert_not_called()
        self.connect.assert_not_called()

    def test_interrupted_response_disarms_timer_and_restores_handler(self):
        self.response.read.side_effect = KeyboardInterrupt
        previous = signal.getsignal(signal.SIGALRM)
        with self.assertRaises(KeyboardInterrupt):
            lab.check_application(self.base, "rust")
        self.conn.close.assert_called_once()
        self.assertEqual(signal.getsignal(signal.SIGALRM), previous)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0, 0))

    def test_only_local_origins_and_fixed_paths(self):
        for base in ("https://127.0.0.1:24444", "http://localhost:24444", self.base + "/",
                     "http://127.0.0.1:80", "http://127.0.0.1:65536"):
            with self.subTest(base=base), self.assertRaises(ValueError):
                lab.check_application(base, "ce")
        with self.assertRaises(ValueError):
            lab.check_application(self.base, "other")
        self.connect.assert_not_called()

    def test_native_requires_both_real_booleans(self):
        self.response.read.return_value = b'{"database":true,"storage":true}'
        self.assertEqual(lab.check_application(self.base, "rust"), {"database": True, "storage": True})
        self.connect.assert_called_once_with("127.0.0.1", 24444, timeout=5)
        self.conn.request.assert_called_once_with("GET", "/health/ready", headers={"Accept": "application/json"})
        self.response.read.assert_called_once_with(4097)
        for raw in (b'{"database":true}', b'{"database":true,"storage":1}', b'{"database":false,"storage":true}',
                    b'{"database":true,"storage":false}', b'{"database":true,"storage":false,"storage":true}',
                    b'[]', b'{}', b'not json', b'{"database":true,"storage":true}' + b' ' * 4096):
            self.response.read.return_value = raw
            with self.subTest(raw=raw[:64]), self.assertRaises(ValueError):
                lab.check_application(self.base, "rust")

    def test_worker_credentials_only_go_to_fixed_loopback_endpoints(self):
        for base in ("http://example.invalid:24444", self.base+"/redirect", "http://localhost:24444"):
            with self.assertRaises(ValueError):
                lab.fetch_status(base, "ce", admin="synthetic")
        for token in ("", "test\nheader", True):
            with self.assertRaises(ValueError):
                lab.fetch_status(self.base, "rust", admin=token)
        self.connect.assert_not_called()
        self.response.read.return_value = b"{}"
        for origin, path in (("ce", "/api/v4/sidekiq/process_metrics"), ("rust", "/api/v4/admin/worker_status")):
            self.assertEqual(lab.fetch_status(self.base, origin, admin="synthetic"), {})
            self.conn.request.assert_called_with("GET", path, headers={"Accept": "application/json",
                                                                      "PRIVATE-TOKEN": "synthetic"})

    def test_worker_credentials_never_follow_redirects(self):
        self.response.status = 302
        self.response.headers["Location"] = "http://example.invalid/"
        with self.assertRaises(ValueError):
            lab.fetch_status(self.base, "ce", admin="synthetic")
        self.conn.request.assert_called_once()
        self.conn.close.assert_called_once()

    def test_ce_projects_are_checked_then_discarded(self):
        self.response.read.return_value = b'[{"name":"private"}]'
        self.assertEqual(lab.check_application(self.base, "ce"), {"projects": True})
        self.conn.request.assert_called_once_with("GET", "/api/v4/projects", headers={"Accept": "application/json"})
        self.response.read.assert_called_once_with(65537)
        self.response.read.return_value = b'{"database":true,"storage":true}'
        with self.assertRaises(ValueError):
            lab.check_application(self.base, "ce")

    def test_valid_json_in_truncated_or_ambiguous_response_is_rejected(self):
        self.response.read.return_value = b"[]"
        for sizes, chunked in ((["5"], False), (["2", "2"], False), (["2"], True), (["-1"], False)):
            del self.response.headers["Content-Length"]
            for size in sizes:
                self.response.headers["Content-Length"] = size
            self.response.chunked = chunked
            with self.subTest(sizes=sizes, chunked=chunked), self.assertRaises(ValueError):
                lab.check_application(self.base, "ce")

    def test_no_redirect_or_stale_http_error(self):
        for status in (301, 302, 307, 401, 500, 503):
            self.response.status = status
            with self.subTest(status=status), self.assertRaises(ValueError):
                lab.check_application(self.base, "ce")
        self.response.read.assert_not_called()
        self.assertEqual(self.conn.request.call_count, 6)
        self.assertEqual(self.conn.close.call_count, 6)

    def test_reject_html_duplicate_header_and_broken_transport(self):
        for media in ([], ["text/html"], ["application/json"] * 2):
            self.response.headers = Message()
            for value in media:
                self.response.headers["Content-Type"] = value
            with self.subTest(media=media), self.assertRaises(ValueError):
                lab.check_application(self.base, "rust")
        self.conn.getresponse.side_effect = lab.http.client.BadStatusLine("private")
        with self.assertRaises(ValueError) as caught:
            lab.check_application(self.base, "rust")
        self.assertNotIn("private", str(caught.exception))
        self.assertEqual(self.conn.close.call_count, 4)


class Readiness(unittest.TestCase):
    def test_lab_timeout_chains_the_last_network_error(self):
        with patch("lab.check_application", side_effect=ConnectionRefusedError), patch("lab.time.sleep"):
            with self.assertRaises(TimeoutError) as exc:
                lab.Lab().wait()
        self.assertIsInstance(exc.exception.__cause__, ConnectionRefusedError)

    def test_readiness_does_not_reuse_stale_gateway_status(self):
        get = Mock(side_effect=[(502, {}, None), ConnectionRefusedError()])
        clock = Mock(return_value=0)

        def resume(seconds):
            self.assertEqual(seconds, 3 if get.call_count == 1 else 1)
            clock.return_value = 119 if get.call_count == 1 else 120

        with patch("exchange.time.monotonic", clock), patch("exchange.time.sleep", side_effect=resume):
            self.assertEqual(exchange.restart_ce(Mock(), get), 0)
        self.assertEqual(get.call_count, 2)
        self.assertEqual(get.call_args.kwargs["timeout"], 1)

    def test_restart_retries_a_stalled_probe_with_a_new_timer(self):
        def read(*args, timeout):
            self.assertTrue(0 < signal.getitimer(signal.ITIMER_REAL)[0] <= timeout)
            if get.call_count == 1:
                signal.raise_signal(signal.SIGALRM)
            return 200, {}, []

        get = Mock(side_effect=read)
        with patch("exchange.time.sleep") as pause:
            self.assertEqual(exchange.restart_ce(Mock(), get), 200)
        self.assertEqual(get.call_count, 2)
        pause.assert_called_once_with(3)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0, 0))

    def test_restart_does_not_accept_http_200_after_its_total_budget(self):
        clock = Mock(return_value=0)

        def late(*args, **kwargs):
            clock.return_value = 121
            return 200, {}, []

        with patch("exchange.time.monotonic", clock), patch("exchange.time.sleep"):
            self.assertEqual(exchange.restart_ce(Mock(), late), 0)
