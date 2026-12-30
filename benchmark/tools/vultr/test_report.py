import json
import os
from pathlib import Path
import tempfile
import unittest
from copy import deepcopy
from unittest.mock import patch

import report


PAIRED = ["cgroup", "clients", "smoke", "paired", "completed"]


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
            with patch.dict(os.environ, MODE="performance", SERVER_SHA="d" * 40, GITHUB_SHA="a" * 40, CANDIDATE_SHA="b" * 40,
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
