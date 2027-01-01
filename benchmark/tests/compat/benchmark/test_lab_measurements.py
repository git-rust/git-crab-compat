"""Project stopped synthetic F03 captures into a private measurement ledger, offline."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import unittest
from unittest.mock import patch

import inventory
import lab_driver as driver
import lab_measurements as tool
import ledger
import swap_samples
import test_lab_driver as fixture
import test_lab_isolation as isolation
import test_scope_table


class Measurements(isolation.Prepared):
    def setUp(self):
        super().setUp()
        self.destination = self.root / "private-ledger"
        self.scope = self.root / "scope"
        validator = self.sources_data["validator"]
        with patch.object(inventory, "checkout_revision", side_effect=[fixture.REV, validator]):
            self.lock = inventory.freeze(self.scope, test_scope_table.entries(), fixture.REV,
                                         {"e8-plan.tsv": inventory.PLAN}, driver_sha=validator)
        self.enterContext(patch.object(inventory, "checkout_revision", return_value=validator))
        self.args[self.args.index("--binary") + 1] = str(self.root / "forge-server")
        self.args.extend(["--build-receipt", "9"*64])
        self.enterContext(patch.object(driver.lab_build, "verify", return_value=fixture.CID))
        self.launch = self.pin()
        self.args.extend(["--expect-launch", self.launch])

    def capture(self, *, legacy=False, missing=False, failed=False, replay=False, wrong_witness=False):
        def collect(*args):
            result = self.child(*args)
            self.path = self.out / "db_swap/results.json"
            self.data = ledger.decode(self.path.read_bytes())
            if legacy:
                return result
            runs = self.data["runs"]
            self.data["runs"] = {k: dict(target=k, phase=v["phase"], started=False, cases={}, metrics={})
                                 for k, v in runs.items()}
            swap_samples.begin(self.data, 100)
            rust = runs["rust"]
            if replay:
                for target, delay in (("B", 2), ("C", 3)):
                    runs[target]["performance"] = fixture.test_samples.Series().trial(
                        n=100, target=target, costs={-4: delay})
                if wrong_witness:
                    runs["C"]["witness"] = runs["B"]["witness"]
            if missing:
                skipped = runs["B"] if replay else rust
                del skipped["performance"], skipped["metrics"], skipped["latency_ms"]
                skipped["cases"]["perf.success"] = dict(kind="skip", ok=False, reason="private-canary")
            elif failed:
                rust["performance"] = fixture.test_samples.Series().trial(n=100, target="rust", faults={0: (200, [])})
                rust["cases"]["perf.success"]["ok"] = False
            for target in ("ce", "rust", "B", "C") if replay else ("ce", "rust"):
                self.data["runs"][target] = runs[target]
                swap_samples.bind(self.data, target)
            self.data["runs"] = runs
            self.path.write_bytes(ledger.encode(self.data))
            return driver.Supervision(int(not driver.compare.report(self.data, self.path.parent)["passed"]))

        with patch.object(driver, "supervise", side_effect=collect):
            code, status = self.cli()
        self.assertEqual(code, int(missing or failed or wrong_witness))
        self.assertEqual(status["container"], "stopped")
        self.pins = dict(expect_launch=self.launch, candidate=fixture.REV, binary_sha256=fixture.CID,
                         build_receipt="9"*64, samples=100, scope=self.scope,
                         scope_sha256=driver.digest(self.scope / "scope.lock.json"), out=self.destination)
        self.sha = isolation.receipt(self.out)
        self.docker.reset_mock()

    def invoke(self, expected, *, receipt=None, **changes):
        argv = ["issue"] if receipt is None else ["verify", "--receipt", receipt]
        argv.extend(["--capture", str(self.out), self.sha])
        for key, value in (self.pins | changes).items():
            argv.extend(["--" + key.replace("_", "-"), str(value)])
        with redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()) as errors:
            code = tool.main(argv)
        self.assertEqual(code, expected)
        self.assertEqual(errors.getvalue(), "")
        self.docker.assert_not_called()
        self.popen.assert_not_called()
        for value in ("private-canary", "person@", str(self.root), self.lab.label, "requests"):
            self.assertNotIn(value, output.getvalue())
        result = ledger.decode(output.getvalue().encode())
        if expected == 2:
            self.assertEqual(result, dict(kind="lab_measurements", error="inconclusive_evidence"))
        return result

    def round_trip(self, code, *, leg=None, source_exit=None):
        destination = self.root / leg if leg else self.destination
        options = dict(leg=leg, out=destination) if leg else {}
        result = self.invoke(code, **options)
        receipt = result["receipt"]
        expected = dict(ledger.summary(destination, receipt), kind="lab_measurements",
                        behavioral_passes=0, capacity_verified=False, release=False,
                        source_exit=source_exit if source_exit is not None else code, capture_sha256=self.sha)
        if leg:
            expected["leg"] = leg
        self.assertEqual(ledger.encode(result), ledger.encode(expected))
        self.assertEqual(ledger.encode(self.invoke(code, receipt=receipt, **options)), ledger.encode(expected))
        self.assertEqual(isolation.receipt(self.out), self.sha)
        return ledger.verify(destination, receipt)

    def test_issue_and_verify_bind_the_current_capture_scope_and_build(self):
        self.capture()
        run, scope, profile, records = self.round_trip(0)
        self.assertEqual(scope, self.lock)
        self.assertIs(scope["approved"], False)
        self.assertEqual(profile, swap_samples.profile(100))
        self.assertEqual(run["run_id"], self.lab.label)
        self.assertEqual(run["gitcrab_sha"], fixture.REV)
        self.assertEqual(run["binary_sha256"], fixture.CID)
        self.assertEqual(run["driver_sha"], self.sources_data["validator"])
        facts = ledger.decode((self.out / "preflight.json").read_bytes())["facts"]
        for name in driver.CAPACITY:
            del facts[name]
        self.assertEqual(run["machine_sha256"], ledger.digest(ledger.encode(facts)))
        config = dict(launch_sha256=self.launch, capture_sha256=self.sha, scope_sha256=self.pins["scope_sha256"])
        self.assertEqual(run["config_sha256"], ledger.digest(ledger.encode(config)))
        self.assertEqual(run["fixture_seed"], ledger.digest(ledger.encode(self.data["expected"]["seed"])))
        cases = {target: self.data["runs"][target]["cases"] for target in ("ce", "rust")}
        self.assertEqual(run["fixture_sha256"], ledger.digest(ledger.encode(cases)))
        self.assertEqual(len(records), 208)
        self.assertEqual({event["state"] for event, _ in records}, {"observed"})
        self.assertEqual(sum(body["warmup"] for _, body in records), 8)
        self.assertEqual(records, swap_samples.records(self.data, 100))

    def test_missing_trial_does_not_borrow_its_peer(self):
        self.capture(missing=True)
        records = self.round_trip(1)[3]
        missing = [event["step"] for event, body in records if event["side"] == "candidate"
                   and event["state"] == "missing" and body == {"reason": "no_performance"}]
        self.assertEqual(len(missing), 104)
        self.assertCountEqual(missing, [e["step"] for e, _ in records if e["state"] == "observed"])

    def test_explicit_leg_a_preserves_the_original_receipt_and_output(self):
        self.capture()
        implicit = self.invoke(0)
        explicit = self.invoke(0, leg="A", out=self.root / "explicit-A")
        self.assertEqual(ledger.encode(explicit), ledger.encode(implicit))
        self.assertEqual(self.invoke(0, leg="A", receipt=implicit["receipt"]), implicit)

    def test_each_replay_binds_only_its_receiver_and_requires_an_independent_reference(self):
        self.capture(replay=True)
        self.round_trip(0)
        runs = self.data["runs"]
        for leg, origin in (("B", "ce"), ("C", "rust")):
            with self.subTest(leg=leg):
                run, _, profile, records = self.round_trip(1, leg=leg, source_exit=0)
                self.assertEqual(profile[0]["legs"], [leg])
                config = dict(leg=leg, launch_sha256=self.launch, capture_sha256=self.sha,
                              scope_sha256=self.pins["scope_sha256"])
                self.assertEqual(run["config_sha256"], ledger.digest(ledger.encode(config)))
                self.assertEqual(run["fixture_seed"], ledger.digest(ledger.encode(self.data["expected"]["replay"])))
                inputs = {origin: runs[origin]["cases"], leg: runs[leg]["cases"], "witness": runs[leg]["witness"]}
                self.assertEqual(run["fixture_sha256"], ledger.digest(ledger.encode(inputs)))
                self.assertEqual(len(records), 208)
                self.assertEqual({e["leg"] for e, _ in records}, {leg})
                missing = [e["step"] for e, body in records if e["side"] == "reference" and e["state"] == "missing"
                           and body == {"reason": "no_independent_replay_reference"}]
                candidate = {e["step"]: body for e, body in records if e["side"] == "candidate"
                             and e["state"] == "observed" and body["completed"] is True}
                self.assertEqual(len(missing), 104)
                self.assertCountEqual(missing, candidate)
                for row in runs[leg]["performance"]["raw"]["requests"]:
                    step = f'{row["stage"]}.{row["attempt"]}.{row["operation"]}'
                    self.assertEqual(candidate[step]["start_ns"], row["start_ns"])
                    self.assertEqual(candidate[step]["duration_ns"], row["end_ns"] - row["start_ns"])
        receipt = driver.digest(self.root / "B/receipt.json")
        self.invoke(2, leg="C", out=self.root / "B", receipt=receipt)
        self.invoke(2, leg="C", out=self.root / "C", receipt=receipt)
        runs["B"]["performance"] = fixture.test_samples.Series().trial(n=100, target="B")
        self.path.write_bytes(ledger.encode(self.data))
        self.sha = isolation.receipt(self.out)
        self.invoke(2, leg="B", out=self.root / "altered")
        self.assertFalse((self.root / "altered").exists())

    def test_unmeasured_receiver_does_not_hide_a_negative_source(self):
        self.capture(replay=True, missing=True)
        records = self.round_trip(1, leg="B", source_exit=1)[3]
        self.assertEqual(len(records), 208)
        self.assertEqual({event["state"] for event, _ in records}, {"missing"})
        reasons = {"candidate": "no_performance", "reference": "no_independent_replay_reference"}
        for event, body in records:
            self.assertEqual(body, {"reason": reasons[event["side"]]})
        other = self.round_trip(1, leg="C", source_exit=1)[3]
        self.assertEqual(sum(event["state"] == "observed" for event, _ in other), 104)

    def test_receiver_needs_a_valid_copy_witness(self):
        self.capture(replay=True, wrong_witness=True)
        self.invoke(2, leg="C")
        self.assertFalse(self.destination.exists())

    def test_failed_semantic_check_remains_observed_but_incomplete(self):
        self.capture(failed=True)
        records = self.round_trip(1)[3]
        self.assertEqual(len(records), 208)
        self.assertEqual([(e["side"], e["step"], e["state"]) for e, data in records if not data["completed"]],
                         [("candidate", "timed.1.user", "observed")])

    def test_legacy_report_without_attempt_binding_is_rejected(self):
        self.capture(legacy=True)
        self.invoke(2)
        self.assertFalse(self.destination.exists())

    def test_pins_current_driver_and_inventory_are_required(self):
        self.capture()
        for key in ("candidate", "binary_sha256", "build_receipt", "expect_launch", "scope_sha256", "samples"):
            with self.subTest(key=key):
                self.invoke(2, **{key: 4 if key == "samples" else "0"*len(self.pins[key])})
        with patch.object(inventory, "checkout_revision", return_value="1"*40):
            self.invoke(2)
        (self.scope / "inventory.jsonl").write_bytes(b"private-canary")
        self.invoke(2)
        self.assertFalse(self.destination.exists())

    def test_shutdown_requires_exact_exit_type_and_a_matching_journal(self):
        self.capture(failed=True)
        path = self.out / "status.json"
        original = path.read_bytes()
        status = ledger.decode(original)
        self.assertEqual(status["exit"], 1)
        for value in (True, 1.0):
            with self.subTest(value=value):
                path.write_bytes(ledger.encode(dict(status, exit=value)))
                self.sha = isolation.receipt(self.out)
                self.invoke(2)
        path.write_bytes(original)
        journal = self.out / "journal.jsonl"
        journal.write_bytes(b"".join(journal.read_bytes().splitlines(keepends=True)[:-1]))
        self.sha = isolation.receipt(self.out)
        self.invoke(2)
        self.assertFalse(self.destination.exists())

    def test_replacing_identical_capture_bytes_during_issue_prevents_publication(self):
        self.capture()
        replacement = self.root / "replacement"
        replacement.write_bytes(self.path.read_bytes())
        verify = ledger.verify

        def replaced(*args):
            result = verify(*args)
            if replacement.exists():
                replacement.replace(self.path)
            return result

        with patch.object(ledger, "verify", side_effect=replaced):
            self.invoke(2)
        self.assertFalse(replacement.exists())
        self.assertEqual(isolation.receipt(self.out), self.sha)
        self.assertFalse(self.destination.exists())

    def test_repinning_a_foreign_attempt_or_phase_cannot_restore_evidence(self):
        self.capture()
        self.sha = "0"*64
        self.invoke(2)
        for field in ("origin_label", "run_id", "phase", "performance"):
            data = deepcopy(self.data)
            if field == "origin_label":
                data["origin_label"] = "7"*24
            elif field == "run_id":
                data["f02"]["run_id"] = "7"*24
            elif field == "phase":
                data["runs"]["rust"]["phase"] = "replay"
            else:
                data["runs"]["rust"]["performance"] = data["runs"]["B"]["performance"]
            self.path.write_bytes(ledger.encode(data))
            self.sha = isolation.receipt(self.out)
            with self.subTest(field=field):
                self.invoke(2)
                self.assertFalse(self.destination.exists())

    def test_verify_rejects_another_receipt_or_resealed_measurement(self):
        self.capture()
        run, scope, profile, records = self.round_trip(0)
        issued = driver.digest(self.destination / "receipt.json")
        self.invoke(2, receipt="0"*64)
        self.invoke(2)
        records[0][1]["duration_ns"] += 1
        foreign = self.root / "other-ledger"
        receipt = ledger.seal(foreign, run, scope, profile, records)
        self.invoke(2, receipt=receipt, out=foreign)
        self.out = self.root / "next"
        self.lab = driver.lab.Lab()
        self.capture()
        self.assertNotEqual(run["run_id"], self.lab.label)
        self.invoke(2, receipt=issued)


if __name__ == "__main__":
    unittest.main()
