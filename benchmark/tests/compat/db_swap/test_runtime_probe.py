"""Offline checks for the two origin probes."""
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import unittest
from unittest.mock import Mock, patch

import exchange
import runtime_probe as probe


def captured(origin):
    ce = origin == "ce"
    extensions = {"plpgsql": "1.0"}
    if ce:
        extensions.update(amcheck="1.4", btree_gist="1.7", pg_trgm="1.6")
    return dict(database="gitlabhq_production" if ce else "postgres", server_version_num=170003,
                encoding="UTF8", collate="C", ctype="C", timezone="UTC", projects=True, project_id_type="bigint" if ce else "uuid",
                migrations=3, latest="20260101000000" if ce else "3", successful=True,
                cluster_sha256=("1" if ce else "2")*64, extensions=extensions, **({} if ce else {"sqlx_sha256": "e"*64}))


def receipt(origin):
    flags = {service: True for service in probe.SERVICES} if origin == "ce" else {}
    readiness = {"projects": True} if origin == "ce" else {"database": True, "storage": True}
    return dict(origin=origin, postgres=captured(origin), services=flags, ssh=True, readiness=readiness)


def worker_receipt(origin):
    if origin == "ce":
        digest = hashlib.sha256(b'[[4,["default","mailers"]]]').hexdigest()
        return dict(processes=1, concurrency=4, queues=2, assignment_sha256=digest)
    return dict(sample_age=1, lease_age=2, heartbeats=dict.fromkeys(probe.GRACE, 3),
                workload=dict(depth=0, running=0, uncertain=0, retries=0, terminal_failures=0,
                              active_transfers=0, transfer_limit=8))


class Workers(unittest.TestCase):
    def setUp(self):
        self.base = "http://127.0.0.1:24444"
        self.sidekiq = dict(hostname="private-box", tag="private-tag", pid=9876,
                            concurrency=4, busy=1, queues=["default", "mailers"])
        self.ce = dict(processes=[self.sidekiq])
        self.rust = dict(phase="serving", workers_paused=False, checkpoint=None, sampled_at_unix_seconds=2000,
                         lease_last_success_unix_seconds=1998, active_transfers=0, transfer_limit=8,
                         queues={key: dict(state="idle", last_success_unix_seconds=1997, cycle_errors=0,
                                           depth=0, running=0, uncertain=0, retries=0, terminal_failures=0,
                                           oldest_pending_age_seconds=None, oldest_uncertain_age_seconds=None,
                                           truncated=False) for key in probe.GRACE})
        self.fetch = self.enterContext(patch.object(probe.lab, "fetch_status"))
        self.enterContext(patch.object(probe.time, "time", return_value=2001))
        self.pause = self.enterContext(patch.object(probe.time, "sleep"))

    def read(self, origin, data):
        self.fetch.return_value = data
        return probe.workers(self.base, origin, "synthetic")

    def test_registration_is_aggregate_and_typed(self):
        result = self.read("ce", self.ce)
        self.assertEqual(result, worker_receipt("ce"))
        self.assertNotIn("private", json.dumps(result))
        self.fetch.assert_called_once_with(self.base, "ce", admin="synthetic", timeout=5)

    def test_registration_order_and_volatile_fields_do_not_change_queue_assignments(self):
        extra = dict(self.sidekiq, pid=11, queues=["private-other"], concurrency=2)
        result = self.read("ce", dict(processes=[self.sidekiq, extra]))
        changed = [dict(extra, busy=0, hostname="other-host"), dict(self.sidekiq, busy=2, pid=12)]
        self.assertEqual(self.read("ce", dict(processes=changed)), result)
        self.assertNotIn("private", json.dumps(result))
        self.assertNotIn("other-host", json.dumps(result))
        self.assertNotIn("mailers", json.dumps(result))

    def test_concurrency_stays_bound_to_ordered_queues_at_equal_totals(self):
        second = dict(self.sidekiq, pid=11, queues=["private-other"], concurrency=2)
        baseline = self.read("ce", dict(processes=[self.sidekiq, second]))
        for rows in ([dict(self.sidekiq, queues=["private-new", "mailers"]), second],
                     [dict(self.sidekiq, queues=["mailers", "default"]), second],
                     [dict(self.sidekiq, concurrency=2), dict(second, concurrency=4)],
                     [dict(self.sidekiq, queues=["default"]), dict(second, queues=["mailers", "private-other"])]):
            changed = self.read("ce", dict(processes=rows))
            for key in ("processes", "concurrency", "queues"):
                self.assertEqual(changed[key], baseline[key])
            self.assertNotEqual(changed, baseline)

    def test_assignment_multiplicity_survives_normalization(self):
        one = dict(self.sidekiq, pid=11, queues=["one"])
        two = dict(self.sidekiq, pid=12, queues=["two"])
        self.assertNotEqual(self.read("ce", dict(processes=[one, two, dict(one, pid=13)])),
                            self.read("ce", dict(processes=[one, two, dict(two, pid=13)])))

    def test_aggregate_only_and_invalid_queue_assignment_fingerprints_are_rejected(self):
        counts = dict(processes=1, concurrency=4, queues=2)
        with self.assertRaises(ValueError):
            probe.verify_workers(counts, "ce")
        for value in (None, True, 1, "b"*63, "0"*64, "D"*64, "z"*64):
            with self.subTest(digest=value), self.assertRaises(ValueError):
                probe.verify_workers(dict(counts, assignment_sha256=value), "ce")

    def test_corrupt_or_duplicate_registrations_never_count(self):
        for edits in ({"queues": []}, {"queues": ["default", "default"]}, {"queues": [None]},
                      {"pid": True}, {"hostname": ""}, {"concurrency": False}, {"concurrency": 0},
                      {"busy": 5}, {"busy": -1}, {"busy": 1.0}):
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                self.read("ce", dict(processes=[self.sidekiq | edits]))
        with self.assertRaises(ValueError):
            self.read("ce", dict(processes=[self.sidekiq] * 2))

    def test_initialization_retries_within_the_budget(self):
        self.fetch.side_effect = [dict(processes=[]), self.ce]
        self.assertEqual(self.read("ce", None), worker_receipt("ce"))
        self.pause.assert_called_once()
        self.fetch.side_effect = [self.starting(), self.rust]
        self.assertEqual(self.read("rust", None), worker_receipt("rust"))

    def starting(self):
        queues = self.rust["queues"]
        push = dict(queues["push"], state="starting", last_success_unix_seconds=None)
        return dict(self.rust, queues=queues | {"push": push})

    def test_starting_queue_cannot_hide_a_bad_snapshot_until_the_next_poll(self):
        for queue, edits in (("push", dict(cycle_errors=1)), ("push", dict(truncated=True)),
                             ("push", dict(last_success_unix_seconds=1998)), ("mail", dict(state="stalled")),
                             ("mail", dict(cycle_errors=1)), ("mail", dict(last_success_unix_seconds=1939)),
                             ("mail", dict(last_success_unix_seconds=2001))):
            self.fetch.reset_mock()
            starting = self.starting()
            starting["queues"][queue] = starting["queues"][queue] | edits
            self.fetch.side_effect = [starting, self.rust]
            with self.subTest(queue=queue, edits=edits), self.assertRaises(ValueError):
                self.read("rust", None)
            self.fetch.assert_called_once()
        self.pause.assert_not_called()

    def test_starting_queue_requires_current_sample_and_lease(self):
        incomplete = self.starting()
        del incomplete["queues"]["push"]["last_success_unix_seconds"]
        self.fetch.side_effect = [incomplete, self.rust]
        with self.assertRaises(ValueError):
            self.read("rust", None)
        for edits in (dict(sampled_at_unix_seconds=2002), dict(lease_last_success_unix_seconds=1969),
                      dict(lease_last_success_unix_seconds=2001)):
            self.fetch.side_effect = [self.starting() | edits, self.rust]
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                self.read("rust", None)
        self.pause.assert_not_called()

    def test_interrupt_during_startup_retry_releases_alarm_before_next_probe(self):
        previous = signal.getsignal(signal.SIGALRM)
        self.fetch.side_effect = [self.starting(), self.rust]
        self.pause.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.read("rust", None)
        self.fetch.assert_called_once()
        self.assertEqual(signal.getsignal(signal.SIGALRM), previous)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0, 0))
        self.assertEqual(self.read("rust", None), worker_receipt("rust"))

    def test_expired_probe_cannot_become_ready(self):
        with patch.object(probe.time, "monotonic", side_effect=[0, 0, 30]), self.assertRaises(TimeoutError):
            self.read("rust", self.rust)
        self.pause.assert_not_called()

    def test_interrupt_a_stalled_read_and_restore_the_alarm(self):
        previous = signal.getsignal(signal.SIGALRM)
        self.fetch.side_effect = lambda *a, **kw: signal.raise_signal(signal.SIGALRM)
        with self.assertRaises(TimeoutError):
            self.read("ce", self.ce)
        self.assertEqual(signal.getsignal(signal.SIGALRM), previous)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL), (0, 0))

    def test_never_replace_an_unrelated_timer(self):
        with patch.object(signal, "getitimer", return_value=(1, 0)), self.assertRaises(ValueError):
            self.read("ce", self.ce)
        self.fetch.assert_not_called()

    def test_all_queues_report_a_recent_success_except_optional_registry(self):
        self.assertEqual(self.read("rust", self.rust), worker_receipt("rust"))
        self.rust["queues"]["registry_cleanup"].update(state="disabled", last_success_unix_seconds=None)
        result = self.read("rust", self.rust)
        self.assertIsNone(result["heartbeats"]["registry_cleanup"])
        self.assertNotIn("synthetic", json.dumps(result))

    def test_paused_stale_or_future_sampler_is_not_healthy(self):
        for edits in (dict(phase="validate"), dict(workers_paused=0), dict(workers_paused=True),
                      dict(checkpoint="frozen"), dict(sampled_at_unix_seconds=1970),
                      dict(sampled_at_unix_seconds=2002), dict(lease_last_success_unix_seconds=2001),
                      dict(lease_last_success_unix_seconds=1900), dict(lease_last_success_unix_seconds=True)):
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                self.read("rust", self.rust | edits)

    def test_recent_cycles_do_not_prove_a_clean_origin(self):
        queues = self.rust["queues"]
        for edits in (dict(state="pending", depth=1, oldest_pending_age_seconds=0),
                      dict(state="running", running=1), dict(state="pending"), dict(state="running"),
                      dict(uncertain=1), dict(retries=1), dict(terminal_failures=1),
                      dict(oldest_uncertain_age_seconds=0), dict(oldest_pending_age_seconds=0)):
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                self.read("rust", dict(self.rust, queues=queues | {"ci": queues["ci"] | edits}))

    def test_startup_and_disabled_registry_cannot_hide_work(self):
        for name, edits in (("push", dict(depth=1)), ("ci", dict(running=1)),
                            ("registry_cleanup", dict(state="disabled", last_success_unix_seconds=None, retries=1))):
            first = self.starting()
            first["queues"][name] = first["queues"][name] | edits
            self.fetch.side_effect = [first, self.rust]
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.read("rust", None)
        self.pause.assert_not_called()

    def test_all_queues_require_complete_typed_counters_before_summing(self):
        queues = self.rust["queues"]
        for key in ("depth", "running", "uncertain", "retries", "terminal_failures",
                    "oldest_pending_age_seconds", "oldest_uncertain_age_seconds"):
            row = queues["ci"].copy()
            del row[key]
            for bad in (row, row | {key: False}, row | {key: 0.0}):
                with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                    self.read("rust", dict(self.rust, queues=queues | {"ci": bad}))
        queues["ci"]["depth"], queues["mail"]["depth"] = 1, -1
        with self.assertRaises(ValueError):
            self.read("rust", self.rust)

    def test_transfer_capacity_must_be_idle_before_any_retry(self):
        limited = self.read("rust", dict(self.rust, transfer_limit=7))
        self.assertEqual(limited["workload"]["transfer_limit"], 7)
        for edits in (dict(active_transfers=1), dict(active_transfers=False), dict(active_transfers=None),
                      dict(transfer_limit=0), dict(transfer_limit=True), dict(transfer_limit=None)):
            self.fetch.side_effect = [self.starting() | edits, self.rust]
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                self.read("rust", None)
        self.pause.assert_not_called()

    def test_replay_requires_complete_idle_workload(self):
        result = worker_receipt("rust")
        workload = result.pop("workload")
        with self.assertRaises(ValueError):
            probe.verify_workers(result, "rust")
        for key in workload:
            missing = workload.copy()
            del missing[key]
            invalid = 0 if key == "transfer_limit" else 1
            for bad in (missing, missing | {key: False}, missing | {key: invalid}):
                with self.subTest(key=key, bad=bad), self.assertRaises(ValueError):
                    probe.verify_workers(dict(result, workload=bad), "rust")

    def test_bad_worker_states_and_typed_clock_values_stop_the_run(self):
        for edits in (dict(state="disabled"), dict(state="stalled"), dict(state="partial"),
                      dict(cycle_errors=1), dict(cycle_errors=False), dict(truncated=True),
                      dict(last_success_unix_seconds=1939), dict(last_success_unix_seconds=2001),
                      dict(last_success_unix_seconds=1999.0), dict(last_success_unix_seconds=None)):
            with self.subTest(edits=edits), self.assertRaises(ValueError):
                queues = self.rust["queues"]
                changed = queues | {"mail": queues["mail"] | edits}
                self.read("rust", self.rust | dict(queues=changed))

    def test_replay_rejects_swapped_incomplete_or_raw_metadata(self):
        for origin, other in (("rust", "ce"), ("ce", "rust")):
            result = worker_receipt(origin)
            probe.verify_workers(result, origin)
            for stale in (None, {}, worker_receipt(other), result | dict(hostname="private")):
                with self.assertRaises(ValueError):
                    probe.verify_workers(stale, origin)
        for age in (None, 61, -1, True):
            result = worker_receipt("rust")
            result["heartbeats"]["mail"] = age
            with self.assertRaises(ValueError):
                probe.verify_workers(result, "rust")
        for edits in (dict(processes=True), dict(concurrency=0), dict(queues=-1)):
            with self.assertRaises(ValueError):
                probe.verify_workers(worker_receipt("ce") | edits, "ce")


class Runtime(unittest.TestCase):
    baselines = [(version - 400, str(version)) for version in range(403, 416)]

    def setUp(self):
        self.socket = self.enterContext(patch.object(probe.socket, "create_connection"))
        self.channel = self.socket.return_value.__enter__.return_value
        self.channel.recv.side_effect = [b"SSH-2.", b"0-fixture\r\n"]
        self.ce = Mock(ssh=2222, url="http://127.0.0.1:12345")
        self.base = "http://127.0.0.1:23456"
        self.http = self.enterContext(patch.object(probe.lab, "check_application"))
        self.http.side_effect = lambda base, origin: receipt(origin)["readiness"]
        self.ce.pg.return_value = json.dumps(captured("ce"))
        self.services = [f"run: {name}: (pid 42) 6s, normally up; run: log: (pid 44) 7s"
                         for name in sorted(probe.SERVICES)]
        self.ce.cmd.return_value = "\n".join(self.services + ["down: optional: 6s"]).encode()

    def test_ce_captures_flags_without_pids_or_banner(self):
        result = probe.omnibus(self.ce)
        self.assertEqual(result["services"].pop("optional"), False)
        self.assertEqual(result, receipt("ce"))
        self.http.assert_called_once_with(self.ce.url, "ce")
        self.ce.cmd.assert_called_once_with("gitlab-ctl", "status", timeout=30)
        self.socket.assert_called_once_with(("127.0.0.1", 2222), timeout=5)

    def test_missing_stopped_or_duplicate_worker_is_not_ready(self):
        for change in ([], ["down: sidekiq: 1s"], ["run: sidekiq: (pid 35) 3s"] * 2):
            rows = [s for s in self.services if "sidekiq" not in s] + change
            self.ce.cmd.return_value = "\n".join(rows).encode()
            self.channel.recv.side_effect = [b"SSH-2.0-fixture\r\n"]
            with self.subTest(change=change), self.assertRaises(ValueError):
                probe.omnibus(self.ce)

    def test_native_uses_the_owned_database(self):
        env = {"DATABASE_URL": "local"}
        result = subprocess.CompletedProcess([], 0, stdout=json.dumps(captured("rust")).encode())
        with patch.object(subprocess, "run", return_value=result) as run:
            self.assertEqual(probe.native(env, 2223, self.base), receipt("rust"))
        self.http.assert_called_once_with(self.base, "rust")
        args, kwargs = run.call_args
        self.assertIn("local", args[0])
        self.assertIn("public._sqlx_migrations", args[0][-1])
        self.assertIn("max(version) BETWEEN 403 AND 415", args[0][-1])
        for query in (args[0][-1], probe.CE_QUERY, exchange.WITNESS, exchange.RUST_WITNESS):
            self.assertIn("to_regclass('public.namespace_details')", query)
            self.assertIn("attname='project_namespace_id'", query)
            self.assertIn("relkind IN ('r','p') AND relpersistence='p'", query)
        self.assertEqual(kwargs["env"], env)
        self.assertEqual(kwargs["timeout"], 20)

    def test_supervised_seed_requires_a_matching_pin_before_token_creation(self):
        result = subprocess.CompletedProcess([], 0, stdout=json.dumps(captured("rust")).encode())
        with (patch.object(subprocess, "run", return_value=result),
              patch.dict(os.environ, {"SWAP_LAB_JOURNAL": "private", "SWAP_POSTGRES_VERSION_NUM": "170003"}, clear=True)):
            for value in (None, "0"*64, "e"*64):
                if value is not None:
                    os.environ["SWAP_SQLX_SHA256"] = value
                self.channel.recv.side_effect = [b"SSH-2.0-test\r\n"]
                if value == "e"*64:
                    self.assertEqual(probe.native({"DATABASE_URL": "local"}, 2223, self.base), receipt("rust"))
                else:
                    with self.assertRaisesRegex(ValueError, "SQLx history"):
                        probe.native({"DATABASE_URL": "local"}, 2223, self.base)

    def test_supervised_native_server_matches_preflight_exactly(self):
        result = subprocess.CompletedProcess([], 0, stdout=json.dumps(captured("rust")).encode())
        with (patch.object(subprocess, "run", return_value=result),
              patch.dict(os.environ, {"SWAP_LAB_JOURNAL": "private", "SWAP_SQLX_SHA256": "e"*64}, clear=True)):
            for value in (None, "170004", "0170003", "170003"):
                if value is not None:
                    os.environ["SWAP_POSTGRES_VERSION_NUM"] = value
                self.channel.recv.side_effect = [b"SSH-2.0-test\r\n"]
                if value == "170003":
                    self.assertEqual(probe.native({"DATABASE_URL": "local"}, 2223, self.base), receipt("rust"))
                else:
                    with self.assertRaisesRegex(ValueError, "PostgreSQL version"):
                        probe.native({"DATABASE_URL": "local"}, 2223, self.base)

    def test_database_identity_required_and_must_not_overlap(self):
        for origin in ("ce", "rust"):
            for bad in (None, "", "A"*64, "0"*63, "0"*64):
                item = receipt(origin)
                item["postgres"]["cluster_sha256"] = bad
                with self.assertRaises(ValueError):
                    probe.verify(item, origin)
        self.ce.pg.return_value = "1"*64
        for key in ("1", "2"):
            with patch.object(subprocess, "run", return_value=Mock(stdout=(key*64+"\n").encode())):
                args = {"DATABASE_URL": "local"}, {"runtime": receipt("ce")}, self.ce
                if key == "1":
                    with self.assertRaises(ValueError):
                        probe.separate(*args)
                else:
                    self.assertEqual(probe.separate(*args), key*64)
                    with self.assertRaisesRegex(ValueError, "native PostgreSQL cluster changed"):
                        probe.separate(*args, expected="3"*64)
                    self.ce.pg.return_value = "4"*64
                    with self.assertRaisesRegex(ValueError, "CE PostgreSQL cluster changed"):
                        probe.separate(*args)

    def test_native_cluster_switch_after_bootstrap(self):
        result = Mock(stdout=json.dumps(captured("rust")).encode())
        with patch.object(subprocess, "run", return_value=result), self.assertRaisesRegex(ValueError, "changed"):
            probe.native({"DATABASE_URL": "local"}, 2223, self.base, expected="9"*64)

    def test_fingerprint_belongs_only_to_the_native_origin(self):
        for value in ("", "A"*64, "0"*63):
            item = receipt("rust")
            item["postgres"]["sqlx_sha256"] = value
            with self.assertRaises(ValueError):
                probe.verify(item, "rust")
        item = receipt("ce")
        item["postgres"]["sqlx_sha256"] = "e"*64
        with self.assertRaises(ValueError):
            probe.verify(item, "ce")

    def test_stale_or_retyped_readiness_is_rejected(self):
        for origin in ("ce", "rust"):
            data = receipt(origin)
            key = next(iter(data["readiness"]))
            for fields in (None, {}, receipt("rust" if origin == "ce" else "ce")["readiness"],
                           data["readiness"] | {key: 1}, data["readiness"] | {key: False},
                           data["readiness"] | {"extra": True}):
                with self.subTest(origin=origin, fields=fields), self.assertRaises(ValueError):
                    probe.verify(dict(data, readiness=fields), origin)

    def test_required_extensions_are_specific_to_each_origin(self):
        for origin in ("ce", "rust"):
            original = receipt(origin)
            probe.verify(original, origin)
            for name in original["postgres"]["extensions"]:
                item = receipt(origin)
                del item["postgres"]["extensions"][name]
                with self.subTest(origin=origin, name=name), self.assertRaises(ValueError):
                    probe.verify(item, origin)

    def test_optional_extensions_do_not_replace_required_ones(self):
        item = receipt("ce")
        extensions = item["postgres"]["extensions"]
        extensions["pg_stat_statements"] = "1.11"
        probe.verify(item, "ce")
        del extensions["amcheck"]
        with self.assertRaises(ValueError):
            probe.verify(item, "ce")

    def test_invalid_extension_data_does_not_count_as_installed(self):
        for name, version in (("pg_trgm", "  "), ("amcheck", "1.4\n"), ("plpgsql", 1),
                              ("btree_gist", "1.0 1.1"), ("", "1.0"), (1, "1.0")):
            item = receipt("ce")
            item["postgres"]["extensions"][name] = version
            with self.subTest(name=name, version=version), self.assertRaises(ValueError):
                probe.verify(item, "ce")

    def test_reject_missing_or_exchanged_project_id_type(self):
        for origin, wrong in (("ce", "uuid"), ("rust", "bigint")):
            item = receipt(origin)
            del item["postgres"]["project_id_type"]
            with self.assertRaises(ValueError):
                probe.verify(item, origin)
            item["postgres"]["project_id_type"] = wrong
            with self.assertRaises(ValueError):
                probe.verify(item, origin)

    def test_numeric_gitcrab_ids_need_uuid_storage_and_complete_baseline(self):
        for count, latest in self.baselines:
            item = receipt("rust")
            db = item["postgres"]
            db.update(project_id_type="bigint", project_storage_id_type="uuid", latest=latest, migrations=count)
            if int(latest) >= 410:
                with self.assertRaisesRegex(ValueError, "extensions"):
                    probe.verify(item, "rust")
                db["extensions"]["pg_trgm"] = "1.6"
            probe.verify(item, "rust")
            for change in (dict(project_storage_id_type=None), dict(project_storage_id_type="bigint"),
                           dict(project_id_type="uuid"), dict(latest="400"), dict(latest="20261112221109"),
                           dict(migrations=2), dict(migrations=float(count)),
                           *(dict(migrations=wrong) for wrong, _ in self.baselines if wrong != count),
                           dict(successful=False), dict(project_id_type="uuid", project_storage_id_type=None),
                           dict(latest="416", migrations=16)):
                with self.subTest(latest=latest, change=change), self.assertRaises(ValueError):
                    probe.verify(item | {"postgres": db | change}, "rust")
            del db["project_storage_id_type"]
            with self.assertRaises(ValueError):
                probe.verify(item, "rust")

    def test_rust_copy_requires_the_same_migration_history_on_both_sides(self):
        self.ce.cid = "disposable"
        row = dict(postgres="160016", projects=2, project_id_type="bigint", project_storage_id_type="uuid",
                   sqlx_table_before=True, rails_table_before=False, migration_successful=True)
        versions = [dict(row, migration_count=count, migration_latest=latest) for count, latest in self.baselines]

        def settings_for(version):
            latest = int(version["migration_latest"])
            if latest < 410:
                return {}
            settings = {"namespace_settings": 3, "compliance_management_frameworks": 0, "pg_trgm": True}
            if latest >= 412:
                settings.update(namespaces=4, namespace_details=4)
            if latest >= 413:
                settings.update(project_namespaces=2, project_links_sha256="a"*64)
            if latest >= 414:
                settings["features_sha256"] = "c"*64
            if latest >= 415:
                settings["issue_links_sha256"] = "e"*64
            return settings

        for source in versions:
            settings = settings_for(source)
            extra = [json.dumps(settings)] if settings else []
            for dest in versions:
                with (self.subTest(source=source["migration_latest"], dest=dest["migration_latest"]),
                      patch.object(exchange.subprocess, "check_output", side_effect=[json.dumps(source), *extra, b"dump"]),
                      patch.object(exchange, "docker") as docker, patch.object(exchange, "check_storage", return_value={})):
                    copied = settings_for(dest)
                    restored = [json.dumps(copied)] if copied else []
                    self.ce.pg.side_effect = [None, None, json.dumps(dest), *restored]
                    if source == dest:
                        result = exchange.copy_rust(self.ce, Path("fixture"), "local", {})
                        expected = dest | {"source_postgres": source["postgres"]}
                        settings.pop("project_links_sha256", None)
                        settings.pop("features_sha256", None)
                        settings.pop("issue_links_sha256", None)
                        self.assertEqual(result, expected | settings)
                    else:
                        with self.assertRaisesRegex(RuntimeError, "Rust copy mismatch"):
                            exchange.copy_rust(self.ce, Path("fixture"), "local", {})
                        docker.assert_not_called()

        for source in versions:
            settings = settings_for(source)
            if not settings:
                continue
            changes = [{"namespace_settings": 2}, {"compliance_management_frameworks": 2}]
            if "namespace_details" in settings:
                changes.append({"namespace_details": 3, "namespaces": 3})
            if "project_namespaces" in settings:
                changes.append({"project_links_sha256": "b"*64})
            if "features_sha256" in settings:
                changes.append({"features_sha256": "d"*64})
            if "issue_links_sha256" in settings:
                changes.append({"issue_links_sha256": "f"*64})
            for change in changes:
                with (self.subTest(version=source["migration_latest"], change=change),
                      patch.object(exchange.subprocess, "check_output",
                                   side_effect=[json.dumps(source), json.dumps(settings), b"dump"]),
                      patch.object(exchange, "docker") as docker):
                    self.ce.pg.side_effect = [None, None, json.dumps(source), json.dumps(settings | change)]
                    with self.assertRaisesRegex(RuntimeError, "Rust copy mismatch"):
                        exchange.copy_rust(self.ce, Path("fixture"), "local", {})
                    docker.assert_not_called()

    def test_issue_namespace_links_checked_on_ce_and_native_415_only(self):
        for sql in (probe.NATIVE_QUERY, probe.CE_QUERY, exchange.WITNESS, exchange.RUST_WITNESS):
            self.assertIn("to_regclass('public.issues')", sql)
            self.assertIn("attname='namespace_id'", sql)
        self.assertIn("max(version)<415", probe.NATIVE_QUERY)
        native = dict(project_id_type="bigint", project_storage_id_type="uuid", projects=2,
                      sqlx_table_before=True, rails_table_before=False, migration_successful=True,
                      migration_count=15, migration_latest="415")
        ce = dict(native, project_storage_id_type=None, sqlx_table_before=False, rails_table_before=True,
                  migration_count=2071, migration_latest="20261112221109")
        settings = dict(namespace_settings=3, compliance_management_frameworks=0, pg_trgm=True,
                        namespace_details=4, namespaces=4, project_namespaces=2,
                        project_links_sha256="a"*64, features_sha256="c"*64)
        prior = dict(native, migration_count=14, migration_latest="414")
        query = Mock(side_effect=[json.dumps(prior), json.dumps(settings)])
        self.assertEqual(exchange.read_witness(query, "rust"), prior | settings)
        self.assertNotIn("FROM public.issues", query.call_args.args[0])
        for origin, row in (("ce", ce), ("rust", native)):
            for change in ({}, dict(issue_links_sha256=None), dict(issue_links_sha256="invalid")):
                query.side_effect = [json.dumps(row), json.dumps(settings | change)]
                with self.subTest(origin=origin, change=change), self.assertRaisesRegex(RuntimeError, "issue_links"):
                    exchange.read_witness(query, origin)
            sql = query.call_args.args[0]
            self.assertIn("LEFT JOIN public.projects p ON p.id=i.project_id", sql)
            self.assertIn("i.namespace_id=p.project_namespace_id", sql)
            self.assertIn("IS NOT TRUE)=0", sql)
            self.assertEqual("i.project_id IS NULL" in sql, origin == "ce")
            self.assertEqual("n.type='Group'" in sql, origin == "ce")
            self.assertEqual("i.project_storage_id=p.storage_id" in sql, origin == "rust")

    def test_feature_tables_and_private_copy_check_on_ce_and_native_414(self):
        for sql in (probe.NATIVE_QUERY, probe.CE_QUERY, exchange.WITNESS, exchange.RUST_WITNESS):
            self.assertIn("to_regclass('public.features')", sql)
            self.assertIn("to_regclass('public.feature_gates')", sql)
        self.assertIn("max(version)<414", probe.NATIVE_QUERY)
        native = dict(project_id_type="bigint", project_storage_id_type="uuid", projects=2,
                      sqlx_table_before=True, rails_table_before=False, migration_successful=True,
                      migration_count=14, migration_latest="414")
        ce = dict(native, project_storage_id_type=None, sqlx_table_before=False, rails_table_before=True,
                  migration_count=2071, migration_latest="20261112221109")
        settings = dict(namespace_settings=3, compliance_management_frameworks=0, pg_trgm=True,
                        namespace_details=4, namespaces=4, project_namespaces=2, project_links_sha256="a"*64)
        for origin, row in (("ce", ce), ("rust", native)):
            for change in ({}, dict(features_sha256=None), dict(features_sha256="invalid")):
                query = Mock(side_effect=[json.dumps(row), json.dumps(settings | change)])
                with self.subTest(origin=origin, change=change), self.assertRaisesRegex(RuntimeError, "features"):
                    exchange.read_witness(query, origin)
                self.assertIn("FROM public.features", query.call_args.args[0])

    def test_project_namespace_links_checked_on_ce_and_native_413(self):
        native = dict(project_id_type="bigint", project_storage_id_type="uuid", projects=2,
                      sqlx_table_before=True, rails_table_before=False, migration_successful=True,
                      migration_count=13, migration_latest="413")
        ce = dict(native, project_storage_id_type=None, sqlx_table_before=False, rails_table_before=True,
                  migration_count=2071, migration_latest="20261112221109")
        settings = dict(namespace_settings=3, compliance_management_frameworks=0, pg_trgm=True,
                        namespace_details=4, namespaces=4, project_namespaces=2, project_links_sha256="a"*64)
        for origin, row, kind in (("ce", ce, "n.type='Project'"), ("rust", native, "n.kind='project'")):
            counts = dict(settings, features_sha256="c"*64, issue_links_sha256="e"*64) if origin == "ce" else settings
            query = Mock(side_effect=[json.dumps(row), json.dumps(counts)])
            self.assertEqual(exchange.read_witness(query, origin), row | counts)
            sql = query.call_args.args[0]
            self.assertEqual("FROM public.features" in sql, origin == "ce")
            for clause in ("count(DISTINCT n.id)", "n.id=p.project_namespace_id", "n.parent_id=p.namespace_id",
                           "parent.id=p.namespace_id", kind):
                self.assertIn(clause, sql)
            for change in (dict(project_namespaces=1), dict(project_namespaces=True),
                           dict(project_links_sha256=None), dict(project_links_sha256="invalid")):
                query.side_effect = [json.dumps(row), json.dumps(counts | change)]
                with self.subTest(origin=origin, change=change), self.assertRaises(RuntimeError):
                    exchange.read_witness(query, origin)

    def test_namespace_details_checked_only_for_ce_and_native_412(self):
        native = {"project_id_type": "bigint", "project_storage_id_type": "uuid", "sqlx_table_before": True,
                  "projects": 2,
                  "rails_table_before": False, "migration_count": 12, "migration_latest": "412",
                  "migration_successful": True}
        ce = native | {"project_storage_id_type": None, "sqlx_table_before": False, "rails_table_before": True,
                       "migration_count": 2071, "migration_latest": "20261112221109"}
        settings = {"namespace_settings": 3, "compliance_management_frameworks": 0, "pg_trgm": True}
        for origin, row in (("rust", native), ("ce", ce)):
            counts = {"namespaces": 5, "namespace_details": 4 if origin == "ce" else 5}
            if origin == "ce":
                counts.update(project_namespaces=2, project_links_sha256="a"*64, features_sha256="c"*64,
                              issue_links_sha256="e"*64)
            query = Mock(side_effect=[json.dumps(row), json.dumps(settings | counts)])
            self.assertEqual(exchange.read_witness(query, origin), row | settings | counts)
            self.assertIn("public.namespace_details", query.call_args.args[0])
            self.assertEqual("p.project_namespace_id" in query.call_args.args[0], origin == "ce")
            invalid = [{}, {"namespaces": 5}, {"namespace_details": 5},
                       counts | {"namespace_details": 0}, counts | {"namespaces": True}]
            if origin == "rust":
                invalid.append(counts | {"namespace_details": 4})
            for change in invalid:
                query.side_effect = [json.dumps(row), json.dumps(settings | change)]
                with self.subTest(origin=origin, change=change), self.assertRaises(RuntimeError):
                    exchange.read_witness(query, origin)
        for latest in (410, 411):
            row = native | {"migration_count": latest - 400, "migration_latest": str(latest)}
            query.side_effect = [json.dumps(row), json.dumps(settings)]
            self.assertEqual(exchange.read_witness(query, "rust"), row | settings)
            self.assertNotIn("public.namespace_details", query.call_args.args[0])

    def test_rails_and_legacy_sqlx_histories_cannot_change_sides(self):
        for origin, count, latest, wrong in (("ce", 2071, "20261112221109", "403"), ("rust", 347, "399", "403"),
                                            ("rust", 348, "400", "403")):
            item = receipt(origin)
            db = item["postgres"]
            db.update(project_storage_id_type=None, latest=latest, migrations=count)
            probe.verify(item, origin)
            for change in (dict(project_storage_id_type="uuid"), dict(latest=wrong), dict(latest="0")):
                with self.subTest(origin=origin, change=change), self.assertRaises(ValueError):
                    probe.verify(item | {"postgres": db | change}, origin)

    def test_ambiguous_copy_is_rejected_even_when_both_sides_match(self):
        self.ce.cid = "disposable"
        row = dict(project_id_type="bigint", project_storage_id_type=None, projects=2,
                   sqlx_table_before=False, rails_table_before=True, migration_count=2071,
                   migration_latest="20261112221109", migration_successful=True)
        with patch.object(exchange, "docker"), patch.object(exchange, "check_storage", return_value={}):
            settings = dict(namespace_settings=2, compliance_management_frameworks=1, pg_trgm=True,
                            namespace_details=4, namespaces=6, project_namespaces=2)
            private = dict(settings, project_links_sha256="a"*64, features_sha256="c"*64, issue_links_sha256="e"*64)
            pair = [json.dumps(row), json.dumps(private)]
            self.ce.pg.side_effect = pair * 2
            self.assertEqual(exchange.copy_ce(self.ce, "repos"), row | settings)
            for change in (dict(namespace_settings=1), dict(compliance_management_frameworks=0),
                           dict(pg_trgm=False), {"namespace_details": 3}, {"namespaces": 5},
                           dict(project_links_sha256="b"*64), dict(features_sha256="d"*64), dict(issue_links_sha256="f"*64)):
                self.ce.pg.side_effect = [*pair, json.dumps(row), json.dumps(private | change)]
                with self.subTest(change=change), self.assertRaises(RuntimeError):
                    exchange.copy_ce(self.ce, "repos")
            self.ce.pg.side_effect = [*pair, json.dumps(row), subprocess.CalledProcessError(1, "psql")]
            with self.assertRaises(subprocess.CalledProcessError):
                exchange.copy_ce(self.ce, "repos")
            self.ce.pg.side_effect = None
            for change in (dict(sqlx_table_before=True), dict(rails_table_before=False),
                           dict(migration_successful=1), dict(project_storage_id_type="uuid")):
                self.ce.pg.return_value = json.dumps(row | change)
                with self.subTest(change=change), self.assertRaises(RuntimeError):
                    exchange.copy_ce(self.ce, "repos")

    def test_encoding_and_controlled_native_locale(self):
        for origin in ("ce", "rust"):
            item = receipt(origin)
            item["postgres"]["encoding"] = "SQL_ASCII"
            with self.assertRaises(ValueError):
                probe.verify(item, origin)
        for key in ("ctype", "collate"):
            item = receipt("rust")
            item["postgres"][key] = "en_US.UTF-8"
            with self.assertRaises(ValueError):
                probe.verify(item, "rust")
        ce = receipt("ce")
        ce["postgres"].update(collate="en_US.UTF-8", ctype="en_US.UTF-8")
        probe.verify(ce, "ce")

    def test_short_wrong_or_oversized_ssh_identification(self):
        for payload in (b"", b"SSH-2.0-", b"HTTP/1.1 200 OK\r\n", b"SSH-2.0-" + b"a"*300 + b"\n"):
            self.channel.recv.side_effect = [payload, b""]
            with self.subTest(size=len(payload)), self.assertRaises(ValueError):
                probe.omnibus(self.ce)

    def test_malformed_or_wrong_origin_metadata_is_rejected(self):
        for key, bad in (("database", "other"), ("projects", 1), ("migrations", True),
                         ("migrations", 0), ("latest", ""), ("successful", False),
                         ("encoding", None), ("timezone", []), ("extensions", {"a": False}),
                         ("server_version_num", 17.0)):
            item = receipt("rust")
            item["postgres"][key] = bad
            with self.subTest(key=key), self.assertRaises(ValueError):
                probe.verify(item, "rust")
        for value in (receipt("ce"), receipt("rust") | {"ssh": 1}, receipt("rust") | {"services": {"puma": True}}):
            with self.assertRaises(ValueError):
                probe.verify(value, "rust")


if __name__ == "__main__":
    unittest.main()
