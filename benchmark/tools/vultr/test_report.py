import json
import os
from pathlib import Path
import tempfile
import unittest
from copy import deepcopy
from unittest.mock import patch

import report


PAIRED = ["cgroup", "clients", "smoke", "paired", "completed"]
PREFLIGHT = ["cgroup", "preflight", "completed"]


def preflight_payload():
    clock = dict(start_ns="1000000000", end_ns="1010000000", resolution_ns=1,
                 boot_sha256="a"*64, restarted=True, missing_rejected=True, changed_rejected=True)
    trials = []
    cleanup = ["1"*64]
    for offset in (2, 4):
        trial = {}
        for i, side in enumerate(("ce", "forge")):
            stores = dict.fromkeys(("db", "git", "registry", "keys", "objects", "queue", "cache"), 81801 + i)
            if side == "ce":
                stores["keys"] = 81803
            trial[side] = dict(uid=998 if side == "ce" else 65534, netns=4026532901 + i,
                               cpu_max=300000, memory_bytes=12884901888, stores=stores,
                               key_sha256=str(offset + i + 4)*64, cid=str(offset + i)*64)
        trials.append(trial)
        cleanup.extend([trial["forge"]["cid"], trial["ce"]["cid"]])
    return dict(clock=clock, interrupted=cleanup[0], trials=trials, cleanup=cleanup,
                shared_id_rejected=True, shared_volume_rejected=True)


def paired():
    from test_capacity import fixture
    data, _ = fixture()
    data.update(passed=True, direct_passed=False, failures=[])
    for direction in report.capacity.DIRECTIONS:
        path = data["exchange"][direction]
        path["direct"].update(passed=False, restore="passed", projects=4, compatible=False)
        path["converted"] = {"passed": True, "complete": True, "single_checkpoint": True}
    data["exchange"]["ce_to_forge"]["direct"].update(
        startup="blocked before SQLx migration", projects_id="bigint", sqlx_migrations_absent=True,
        error="incompatible schema: projects.id is bigint, GitCrab requires UUID")
    data["exchange"]["forge_to_ce"]["direct"].update(sqlstate="42P07", error="private")
    return data


class Preflight(unittest.TestCase):
    def setUp(self):
        self.payload = preflight_payload()
        self.build = dict(server_checkout_revision="a"*40, server_revision="a"*40, server_sha256="b"*64)

    def publish(self, raw, *, invalid=False, revisions=None):
        work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        base = work / "vultr"
        base.mkdir()
        (base / "stages").write_text("\n".join(PREFLIGHT))
        (base / "results").write_text(raw)
        summary = work / "summary"
        env = dict(MODE="preflight", SERVER_SHA="a"*40, GITHUB_SHA="c"*40,
                   CANDIDATE_SHA="a"*40, RUNNER_TEMP=str(work), GITHUB_STEP_SUMMARY=str(summary))
        with (patch.dict(os.environ, env | (revisions or {}), clear=True),
              patch("sys.argv", ["report.py", "0", "b"*64]), patch("sys.stdout") as stdout):
            if invalid:
                with self.assertRaises(ValueError):
                    report.main()
            else:
                report.main()
        public = (work / "benchmark.json").read_text()
        return json.loads(public), public + summary.read_text() + str(stdout.write.call_args_list)

    def test_release_report_binds_driver_and_server_to_distinct_sources(self):
        release = dict(GITHUB_REPOSITORY="git-rust/git-crab", GITHUB_SHA="a"*40)
        raw = json.dumps(self.payload)
        result, public = self.publish(raw, revisions=release | {"DRIVER_SHA": "c"*40})
        self.assertEqual(result["revision"], "c"*40)
        self.assertIn(f"Benchmark revision `{'c'*40}`", public)
        for change in ({}, dict(DRIVER_SHA=""), dict(DRIVER_SHA="c"*40, GITHUB_SHA="b"*40)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.publish(raw, revisions=release | change)

    def test_invalid_evidence_fails_with_a_safe_summary(self):
        result, public = self.publish('{"private":"not a report"}', invalid=True)
        self.assertFalse(result["workload_passed"])
        self.assertIn("Preflight failed", public)
        self.assertNotIn("private", public)

    def test_public_report_contains_only_checked_facts(self):
        result, public = self.publish(json.dumps(self.payload))
        self.assertTrue(result["workload_passed"])
        self.assertEqual(result["checks"], {"cgroup": "passed", "preflight": "passed"})
        self.assertEqual(result["server_sha256"], "b"*64)
        self.assertEqual(result["round_a"], "not_started")
        self.assertEqual(result["behavioral_passes"], 0)
        self.assertNotIn("e8", result)
        self.assertIn("Round A", public)
        proof = result["preflight"]
        self.assertEqual(proof["cleanup"], ["interrupted", "forge1", "ce1", "forge2", "ce2"])
        self.assertEqual(proof["clock"], self.payload["clock"])
        self.assertTrue(proof["shared_id_rejected"])
        self.assertTrue(proof["shared_volume_rejected"])
        for pair, trial in zip(proof["trials"], self.payload["trials"], strict=True):
            self.assertRegex(pair["inventory_sha256"], "^[a-f0-9]{64}$")
            for side in ("ce", "forge"):
                for key in ("uid", "memory_bytes", "cpu_max", "key_sha256"):
                    self.assertEqual(pair[side][key], trial[side][key])
                for key in ("stores_sha256", "netns_sha256"):
                    self.assertRegex(pair[side][key], "^[a-f0-9]{64}$")
        for private in [*self.payload["cleanup"], "4026532901", "81801", "81802", "81803"]:
            self.assertNotIn(private, public)

    def test_preflight_requires_complete_stages_and_pinned_build(self):
        raw = json.dumps(self.payload)
        for stages in (PREFLIGHT[:-1], ["preflight", "completed"], PAIRED, [*PREFLIGHT, "private"]):
            with self.subTest(stages=stages), self.assertRaises(ValueError):
                report.summarize("preflight", stages, False, raw, build=self.build)
        for build in (None, {}, self.build | {"server_revision": "e"*40},
                      self.build | {"server_sha256": "bad"}, dict.fromkeys(self.build, None)):
            with self.subTest(build=build), self.assertRaises(ValueError):
                report.summarize("preflight", PREFLIGHT, False, raw, build=build)

    def test_failed_preflight_cannot_claim_success_or_expose_raw_data(self):
        for stages in ([], PREFLIGHT[:-1], PREFLIGHT):
            result = report.summarize("preflight", stages, True, b'{"error":"private"}', build=self.build)
            self.assertFalse(result["workload_passed"])
            self.assertEqual(result["checks"]["preflight"], "failed" if stages else "missing")
            self.assertNotIn("private", json.dumps(result))
            self.assertNotIn("preflight", result)

    def test_preflight_rejects_missing_ambiguous_or_untrusted_evidence(self):
        raw = json.dumps(self.payload)
        duplicate = raw.replace('"uid":', '"uid": 998, "uid":', 1)
        for i, data in enumerate((None, b"", b"{", b"[]", b"null", duplicate, raw + " "*65536)):
            with self.subTest(case=i), self.assertRaises(ValueError):
                report.summarize("preflight", PREFLIGHT, False, data, build=self.build)
        for path, value in [(("trials", 1, "ce", "log"), "private"), (("clock", "restarted"), 1),
                            (("clock", "end_ns"), "1"), (("trials", 0, "forge", "uid"), True),
                            (("trials", 1, "forge", "stores", "db"), 81801),
                            (("trials", 1, "ce", "netns"), 4026532902), (("clock", "boot_sha256"), "1"*64),
                            (("trials", 0, "ce", "key_sha256"), "3"*64),
                            (("trials", 0, "ce", "memory_bytes"), 1),
                            (("trials", 0, "forge", "cid"), "1"*64), (("cleanup", 1), "2"*64),
                            (("shared_volume_rejected",), False), (("shared_id_rejected",), 1)]:
            row = data = deepcopy(self.payload)
            for key in path[:-1]:
                row = row[key]
            row[path[-1]] = value
            with self.subTest(path=path), self.assertRaises(ValueError):
                report.summarize("preflight", PREFLIGHT, False, json.dumps(data), build=self.build)


class Report(unittest.TestCase):
    def test_only_public_metrics(self):
        item = {"n": 20, "p95_ms": 4.5, "token": "private", "errors": True, "p50_ms": "private",
                "p99_ms": -2, "ops_per_second": float("inf")}
        load = {"ci.pipeline": item, "private": {"n": 1}}
        raw = {"rounds": {"A": {"load": {"ce": load, "forge": {}}, "state": "private"}, "B": None},
               "failures": ["private"], "passed": False, "recovery": {"interval": {"fence_to_writes_ms": 530}}}
        result = report.observations(raw)
        self.assertEqual(result, {"A": {"ce": {"ci.pipeline": {"n": 20, "p95_ms": 4.5}}, "forge": {}},
                                  "passed": False, "interval": {"fence_to_writes_ms": 530}})

    def test_failed_or_incomplete_pair_cannot_pass(self):
        steps = ["cgroup", "clients", "smoke", "paired"]
        result = report.summarize("performance", steps, True, b'{"passed":false}')
        self.assertFalse(result["workload_passed"])
        for stages, raw in [(steps, None), (steps + ["completed"], None),
                            (PAIRED, json.dumps({"passed": True, "rounds": {
                                "A": None, "B": {"load": {"ce": {}, "forge": {}}}}})),
                            (steps + ["completed"], json.dumps({"passed": True, "rounds": {"B": None}}))]:
            with self.assertRaises(ValueError):
                report.summarize("performance", stages, False, raw)

    def test_complete_pair_keeps_only_public_counters(self):
        source = paired()
        source["rounds"]["A"]["load"]["ce"]["ci.pipeline"]["queue_ms"]["token"] = "private"
        source["rounds"]["B"]["resources"]["load"]["forge"]["total"]["path"] = "private"
        out = report.summarize("performance", PAIRED, False, json.dumps(source))
        self.assertTrue(out["workload_passed"])
        self.assertNotIn("private", json.dumps(out))
        self.assertEqual(out["checks"]["paired"], "passed")
        for label in "AB":
            self.assertEqual(out["e8"]["budgets"][label], "passed")
            for side in ("ce", "forge"):
                result = out["e8"][label]
                self.assertEqual(sum(row["n"] for row in result[side].values()), 740)
                self.assertEqual(result[side]["ci.pipeline"]["queue_ms"], {"p50_ms": 2, "p95_ms": 2, "p99_ms": 2})
                for window in ("idle", "load"):
                    raw = source["rounds"][label]["resources"][window][side]
                    self.assertEqual(result["resources"][window][side],
                                     {k: raw["total"][k] for k in report.capacity.COUNTERS})

    def test_zero_exit_requires_an_intact_pair(self):
        original = paired()
        for path, value in [
                ("rounds/A", None), ("rounds/B/load/forge", {}), ("rounds/A/warm/ce", {}),
                ("rounds/B/load/ce/ci.pipeline/n", 19), ("rounds/A/load/forge/git.ssh.push/errors", False),
                ("rounds/A/load/ce/ci.pipeline/queue_ms/p95_ms", "private"),
                ("rounds/B/resources/idle/forge/total/cpu_ms", -1),
                ("rounds/A/resources/load/ce/total/mean_pss_bytes", 2**53),
                ("budgets/B/skipped", True), ("budgets/A/misses", ["private"]),
                ("transfer_modes/forge_to_ce", "blocked"), ("direct_passed", True),
                ("exchange/resume/attempt", None), ("failures", ["private"])]:
            row = source = deepcopy(original)
            keys = path.split("/")
            for key in keys[:-1]:
                row = row[key]
            row[keys[-1]] = value
            with self.subTest(path), self.assertRaises(ValueError):
                report.summarize("performance", PAIRED, False, json.dumps(source))

    def test_partial_pair_keeps_the_failure_without_private_fields(self):
        source = paired()
        source.update(passed=False, failures=["private"])
        source["budgets"]["B"] = {"passed": False, "skipped": True}
        source["rounds"]["B"] = None
        source["rounds"]["A"]["resources"]["load"]["ce"]["total"].update(
            disk_write_bytes="private", tcp_rx_bytes=False, cpu_ms=1.5)
        out = report.summarize("performance", PAIRED[:-1], True, json.dumps(source))
        self.assertEqual(out["checks"]["paired"], "failed")
        self.assertEqual(out["e8"]["budgets"]["B"], "skipped")
        self.assertNotIn("private", json.dumps(out))
        self.assertNotIn("B", out["e8"])
        self.assertEqual(out["outcomes"]["performance"], {"A": "missing", "B": "missing"})
        self.assertEqual(out["outcomes"]["replay"], "missing")
        totals = out["e8"]["A"]["resources"]["load"]["ce"]
        self.assertTrue({"disk_write_bytes", "tcp_rx_bytes", "cpu_ms"}.isdisjoint(totals))

    def test_driver_and_server_are_separately_bound(self):
        source = paired()
        with tempfile.TemporaryDirectory() as work:
            base = Path(work) / "vultr"
            base.mkdir()
            (base / "stages").write_text("\n".join(PAIRED))
            (base / "results").write_text(json.dumps(source))
            from test_capacity import fixture
            _, record = fixture()
            for label, windows in record["rounds"].items():
                for name, window in windows.items():
                    window.update(round=label, window=name, database_includes_observer=True)
            record["windows_sha256"] = report.capacity.windows_digest(record["input_sha256"], record["rounds"])
            (base / "windows").write_text(json.dumps(record))
            summary = Path(work) / "summary"
            with patch.dict(os.environ, clear=True, MODE="performance", SERVER_SHA="d" * 40, GITHUB_SHA="a" * 40, CANDIDATE_SHA="b" * 40,
                            RUNNER_TEMP=work, GITHUB_STEP_SUMMARY=str(summary)), \
                    patch("sys.argv", ["report.py", "0", "c" * 64]), patch("sys.stdout"):
                report.main()
                result = json.loads((Path(work) / "benchmark.json").read_text())
                self.assertEqual(result["provider"], "vultr")
                checks = result["outcomes"]
                self.assertEqual(checks["schema_diagnostic"], "passed")
                self.assertEqual(checks["direct_startup"], dict.fromkeys(report.capacity.DIRECTIONS, "failed"))
                self.assertEqual(checks["conversion"], dict.fromkeys(report.capacity.DIRECTIONS, "passed"))
                self.assertEqual(checks["replay"], "completed")
                self.assertEqual(checks["performance"], {"A": "passed", "B": "passed"})
                self.assertEqual(checks["full_replacement"], "NO-GO")
                self.assertNotIn("private", json.dumps(result) + summary.read_text())
                for item in ("Schema diagnostic: passed", "CE to GitCrab: failed", "GitCrab to CE: failed",
                             "Conversion", "CE to GitCrab: passed", "GitCrab to CE: passed", "Replay: completed",
                             "Performance A: passed, B: passed", "Full replacement: NO-GO"):
                    self.assertIn(item, summary.read_text())
                self.assertEqual(result["plan"], report.PLAN)
                self.assertEqual(result["region"], report.REGION)
                self.assertEqual(len(result["observer"]["windows"]), 4)
                self.assertEqual(result["observer"]["windows"][0]["database"]["ce"]["peak_active"], 3)
                self.assertNotIn("host", result["observer"])
                self.assertEqual(result["revision"], "a" * 40)
                self.assertEqual(result["server_checkout_revision"], "d" * 40)
                self.assertEqual(result["ce_version"], "19.6.2")
                self.assertEqual(result["server_revision"], "b" * 40)
                self.assertEqual(result["server_sha256"], "c" * 64)
                for item in ("Vultr", report.PLAN, report.REGION, "b" * 40):
                    self.assertIn(item, summary.read_text())
                for field, drift in (("revision", "d" * 40), ("version", "19.6.1"), ("image", "other")):
                    with self.subTest(field=field), patch.dict(source["environment"]["ce"], {field: drift}):
                        (base / "results").write_text(json.dumps(source))
                        with self.assertRaises(ValueError):
                            report.main()
                (base / "results").write_text(json.dumps(source))
                for key in ("GITHUB_SHA", "CANDIDATE_SHA"):
                    with patch.dict(os.environ, {key: "d" * 40}), self.assertRaises(ValueError):
                        report.main()
                with patch("sys.argv", ["report.py", "0", "f" * 64]), self.assertRaises(ValueError):
                    report.main()
                record["rounds"]["A"]["idle"]["cgroup"]["oom"] = 1
                (base / "windows").write_text(json.dumps(record))
                with self.assertRaises(ValueError):
                    report.main()

    def test_missing_stages_only_allowed_for_failed_workload(self):
        result = report.summarize("performance", [], True, b'{"passed":true}')
        self.assertFalse(result["workload_passed"])
        self.assertEqual(result["last_stage"], "unavailable")
        self.assertEqual(result["checks"], dict.fromkeys(PAIRED[:-1], "missing"))
        self.assertNotIn("e8", result)
        with self.assertRaises(ValueError):
            report.summarize("performance", [], False, None)

    def test_reject_stage_injection_or_skipped_work(self):
        for stages in [["::warning::test"], ["cgroup", "completed"]]:
            with self.assertRaises(ValueError):
                report.summarize("smoke", stages, True, None)
        short = ["cgroup", "clients", "smoke", "completed"]
        self.assertTrue(report.summarize("smoke", short, False, None)["workload_passed"])
        with self.assertRaises(ValueError):
            report.summarize("full", short, False, None)
