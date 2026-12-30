"""Offline checks for the public view of an evaluator report."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "tools/e8"))
from test_capacity import fixture


def converted():
    report, _ = fixture()
    report.update(passed=True, direct_passed=False, failures=[])
    exchange = report["exchange"]
    for direction in report["transfer_modes"]:
        path = exchange[direction]
        path["direct"].update(passed=False, restore="passed", projects=4, compatible=False)
        path["converted"] = {"passed": True, "complete": True, "single_checkpoint": True}
    exchange["ce_to_forge"]["direct"].update(
        startup="blocked before SQLx migration", projects_id="bigint", sqlx_migrations_absent=True,
        error="incompatible schema: projects.id is bigint, GitCrab requires UUID")
    exchange["forge_to_ce"]["direct"].update(startup="blocked before Rails boot", sqlstate="42P07")
    return report


class Report(unittest.TestCase):
    def render(self, data, code=0):
        with tempfile.TemporaryDirectory() as work:
            source = Path(work) / "private capture.json"
            source.write_text(json.dumps(data))
            result = subprocess.run([sys.executable, "-B", ROOT / "run", "report", "--input", source.name],
                                    cwd=work, check=False, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertNotIn("private", result.stderr + result.stdout)
        if code:
            self.assertIn("invalid benchmark report", result.stderr)
            self.assertEqual(result.stdout, "")
            return
        return json.loads(result.stdout)

    def test_expected_schema_failures_do_not_approve_direct_replacement(self):
        data = converted()
        data["rounds"]["A"]["load"]["ce"]["ci.pipeline"]["token"] = "private"
        out = self.render(data)
        self.assertEqual(out["server_sha"], "b" * 40)
        self.assertEqual(out["benchmark_sha"], "a" * 40)
        self.assertEqual(out["ce_version"], "19.6.2")
        self.assertEqual(out["schema_diagnostic"], "passed")
        for direction in data["transfer_modes"]:
            self.assertEqual(out["direct_startup"][direction], "failed")
            self.assertEqual(out["conversion"][direction], "passed")
        self.assertEqual(out["replay"], "completed")
        self.assertIs(out["evaluator_passed"], True)
        self.assertEqual(out["transfer_modes"], data["transfer_modes"])
        self.assertEqual(out["full_replacement"], "NO-GO")
        for label in "AB":
            view = out["performance"][label]
            self.assertEqual(view["status"], "passed")
            for side in ("ce", "forge"):
                self.assertEqual(view[side]["ci.pipeline"]["queue_ms"]["p95_ms"], 2)
                self.assertEqual(view["resources"]["load"][side]["cpu_ms"],
                                 data["rounds"][label]["resources"]["load"][side]["total"]["cpu_ms"])

    def test_missing_metric_and_skipped_replay(self):
        data = converted()
        data["rounds"]["B"] = None
        data["exchange"]["round_b"] = "blocked before writes"
        data["budgets"]["B"] = {"skipped": True, "passed": False}
        data["transfer_modes"] = dict.fromkeys(data["transfer_modes"], "blocked")
        for direction in data["transfer_modes"]:
            data["exchange"][direction]["converted"] = {"passed": False, "reason": "private"}
        data.update(passed=False, failures=["private"])
        del data["rounds"]["A"]["load"]["forge"]["ci.pipeline"]["p95_ms"]
        out = self.render(data)
        self.assertEqual(out["schema_diagnostic"], "passed")
        self.assertEqual(out["replay"], "blocked")
        self.assertEqual(out["performance"]["B"], {"status": "missing"})
        self.assertEqual(out["performance"]["A"]["status"], "missing")
        self.assertIsNone(out["performance"]["A"]["forge"]["ci.pipeline"]["p95_ms"])
        self.assertEqual(out["performance"]["A"]["ce"]["ci.pipeline"]["p95_ms"], 8)

    def test_null_resource_window_preserves_available_measurements(self):
        data = converted()
        data["rounds"]["B"]["resources"]["idle"] = None
        view = self.render(data)["performance"]["B"]
        self.assertEqual(view["status"], "missing")
        self.assertIsNone(view["resources"]["idle"]["ce"]["cpu_ms"])
        self.assertEqual(view["forge"]["ci.pipeline"]["ops_per_second"], 125)

    def test_unexpected_error_is_not_a_successful_diagnostic(self):
        data = converted()
        data["exchange"]["forge_to_ce"]["direct"]["sqlstate"] = "private"
        self.assertEqual(self.render(data)["schema_diagnostic"], "failed")

    def test_mixed_exchange_preserves_each_direction_and_failed_budget(self):
        data = converted()
        data["exchange"]["ce_to_forge"]["direct"] = {"passed": True, "restore": "passed"}
        data["exchange"]["ce_to_forge"]["converted"] = {"passed": False}
        data["transfer_modes"]["ce_to_forge"] = "direct"
        data["budgets"]["B"] = {"passed": False, "misses": ["private"]}
        data.update(passed=False, failures=["private"])
        out = self.render(data)
        self.assertEqual(out["direct_startup"], {"ce_to_forge": "passed", "forge_to_ce": "failed"})
        self.assertEqual(out["conversion"], {"ce_to_forge": "missing", "forge_to_ce": "passed"})
        self.assertEqual(out["performance"]["B"]["status"], "failed")
        self.assertIs(out["evaluator_passed"], False)
        self.assertEqual(out["full_replacement"], "NO-GO")

    def test_invalid_identity_is_not_published(self):
        data = converted()
        data["environment"]["driver_revision"] = "private"
        self.render(data, code=2)
