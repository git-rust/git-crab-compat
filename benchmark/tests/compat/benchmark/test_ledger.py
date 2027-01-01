"""Offline controls for the private benchmark evidence bundle."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ledger


def fixture():
    scope = dict(format_version=1, ce_version="19.6.2", ce_sha=ledger.CE,
                 gitcrab_sha="1"*40, plan_sha256="2"*64, approved=False, blockers={"missing_case": 1}, behavioral_passes=0)
    profile = [dict(case_id="move.project", role="owner", data_state="populated", config="private",
                    domain="W02", driver="contract", client="rest-v4", legs=["A", "B"],
                    steps=[dict(id="move", kind="write"), dict(id="reload", kind="readback")])]
    run = dict.fromkeys(ledger.RUN_HASHES, "b"*64)
    run.update(version=1, image_sha256=ledger.IMAGE_SHA256, run_id="run-1", ce_sha=ledger.CE, gitcrab_sha=scope["gitcrab_sha"],
               source_dirty=False, driver_sha="3"*40, plan_sha256=scope["plan_sha256"],
               scope_sha256=ledger.digest(ledger.encode(scope)),
               profile_sha256=ledger.digest(ledger.encode(profile)), runtime="python3",
               fixture_seed="seed-42", clock="monotonic_ns")
    rows = []
    for case, leg, step in ledger.plan_steps(profile):
        for side in ledger.SIDES:
            blocked = leg == "B" and side == "candidate"
            event = dict(run_id=run["run_id"], case_id=case, leg=leg, attempt=1, step=step,
                         side=side, state="blocked" if blocked else "observed")
            rows.append((event, {"status": 200} if not blocked else {"stage": "boot"}))
    return run, scope, profile, rows


class Ledger(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "bundle"

    def test_round_trip(self):
        original = fixture()
        receipt = ledger.seal(self.root, *original)
        self.assertEqual(ledger.verify(self.root, receipt), original)
        result = ledger.summary(self.root, receipt)
        self.assertEqual(result["observations"]["blocked"], 2)
        self.assertEqual(result["observations"]["observed"], 6)
        self.assertFalse(result["scope_approved"])
        self.assertNotIn("passed", result)

    def test_missing_requires_a_reason_at_seal_and_verify(self):
        args = fixture()
        rows = args[-1]
        event = dict(rows[0][0], state="missing")
        rows[0] = event, {"reason": "unavailable"}
        ledger.seal(self.root, *args)

        def legacy_receipt(observation):
            old = ledger.decode((self.root / "events.json").read_bytes())[0]["artifact_sha256"]
            artifact = self.root / "artifacts" / old
            raw = ledger.encode(dict(ledger.decode(artifact.read_bytes()), observation=observation))
            new = ledger.digest(raw)
            artifact.rename(artifact.with_name(new)).write_bytes(raw)
            receipt = self.root / "receipt.json"
            hashes = ledger.decode(receipt.read_bytes())
            for name in ("events.json", "events.csv"):
                path = self.root / name
                data = path.read_bytes().replace(old.encode(), new.encode())
                path.write_bytes(data)
                hashes[name] = ledger.digest(data)
            receipt.write_bytes(ledger.encode(hashes))
            return ledger.digest(receipt.read_bytes())

        for index, fields in enumerate(({}, {"reason": ""}, {"reason": " \t "}, {"reason": 42})):
            rows[0] = event, {"stage": "capture", **fields}
            with self.subTest(seal=index), self.assertRaises(ValueError):
                ledger.seal(self.root.with_name(str(index)), *args)
            receipt = legacy_receipt(rows[0][1])
            with self.subTest(verify=index), self.assertRaises(ValueError):
                ledger.verify(self.root, receipt)

        rows[0] = event, {"stage": "capture", "reason": "client unavailable"}
        self.assertEqual(ledger.verify(self.root, legacy_receipt(rows[0][1])), args)

    def test_e8_driver_constraints_at_seal_and_verify(self):
        direct_error = "migration diagnostics cannot stand in for replay"
        for driver, leg, kind, error in (
            ("e8_direct", "A", "transfer", direct_error),
            ("e8_direct", "B", "read", direct_error),
            ("e8_converted", "B", "transfer", "conversion is a separate leg"),
        ):
            run, scope, profile, rows = fixture()
            event = dict(rows[0][0], leg=leg)
            profile[0].update(driver=driver, legs=[leg], steps=[dict(id=event["step"], kind=kind)])
            run["profile_sha256"] = ledger.digest(ledger.encode(profile))
            body = rows[0][1]
            if kind == "transfer":
                body = dict(origin="ce", stage="copy", checkpoint_sha256="a"*64,
                            copy_sha256="b"*64, confirmed=True)
            observations = [(dict(event, side=side), body) for side in ledger.SIDES]
            name = f"{driver}-{leg}-{kind}"
            with self.subTest(seal=name), self.assertRaisesRegex(ValueError, error):
                ledger.seal(self.root.with_name(name), run, scope, profile, observations)

            legacy = self.root.with_name("legacy-" + name)
            with patch.object(ledger, "validate_events", return_value=None):
                receipt = ledger.seal(legacy, run, scope, profile, observations)
            with self.subTest(verify=name), self.assertRaisesRegex(ValueError, error):
                ledger.verify(legacy, receipt)

    def test_scope_driver_must_match_run(self):
        run, scope, profile, events = fixture()
        for index, driver in enumerate(("a"*40, "invalid", None)):
            with self.subTest(driver=driver):
                dest = self.root.with_name(str(index))
                scope["driver_sha"] = driver
                run["scope_sha256"] = ledger.digest(ledger.encode(scope))
                with self.assertRaises(ValueError):
                    ledger.seal(dest, run, scope, profile, events)
                self.assertFalse(dest.exists())
        scope["driver_sha"] = run["driver_sha"]
        run["scope_sha256"] = ledger.digest(ledger.encode(scope))
        receipt = ledger.seal(self.root, run, scope, profile, events)
        self.assertEqual(ledger.verify(self.root, receipt), (run, scope, profile, events))

    def test_nested_content_stays_private(self):
        args = fixture()
        args[-1][0][1].update(headers={"Private-Token": "canary"}, body=[{"query": "canary"}])
        receipt = ledger.seal(self.root, *args)
        self.assertNotIn("canary", json.dumps(ledger.summary(self.root, receipt)))
        self.assertNotIn("canary", (self.root / "events.csv").read_text())

    def test_wrong_versions_and_input_types(self):
        for key, bad in (("source_dirty", 0), ("source_dirty", True), ("version", True),
                         ("image_sha256", "bad"), ("image_sha256", "b"*64), ("run_id", "../outside"),
                         ("profile_sha256", "c"*64), ("scope_sha256", "c"*64),
                         ("ce_sha", "c"*40), ("gitcrab_sha", "c"*40)):
            with self.subTest(key=key):
                run, scope, profile, events = fixture()
                run[key] = bad
                with self.assertRaises(ValueError):
                    ledger.seal(self.root, run, scope, profile, events)
                self.assertFalse(self.root.exists())

    def test_interrupted_or_partial_runs_never_publish_receipts(self):
        for index, mutate in enumerate((
            lambda x: x.pop(), lambda x: x.append(x[0]),
            lambda x: x[0][0].update(run_id="other"), lambda x: x[0][0].update(state="pass"),
            lambda x: x[0][0].update(case_id="unknown"), lambda x: x[0][0].update(attempt=True),
            lambda x: x[0][0].update(attempt=2), lambda x: x[0][0].update(unexpected="secret"),
        )):
            with self.subTest(index=index):
                dest = self.root.with_name(str(index))
                args = fixture()
                mutate(args[-1])
                with self.assertRaises(ValueError):
                    ledger.seal(dest, *args)
                self.assertFalse((dest / "receipt.json").exists())

    def test_tampering_and_path_substitution(self):
        receipt = ledger.seal(self.root, *fixture())
        obj = next((self.root / "artifacts").iterdir())
        backup = self.root.parent / "other"
        obj.rename(backup)
        obj.symlink_to(backup)
        with self.assertRaises(ValueError):
            ledger.verify(self.root, receipt)
        obj.unlink()
        obj.write_text("{}")
        with self.assertRaises(ValueError):
            ledger.verify(self.root, receipt)

    def test_duplicate_keys_and_invalid_numbers(self):
        for raw in ('{"x":true,"x":false}', '{"s":NaN}', '[1e400]'):
            with self.assertRaises(ValueError):
                ledger.decode(raw)

    def test_receipt_is_external_and_directory_is_single_use(self):
        receipt = ledger.seal(self.root, *fixture())
        with self.assertRaises(FileExistsError):
            ledger.seal(self.root, *fixture())
        with self.assertRaises(ValueError):
            ledger.verify(self.root, "0"*64)
        (self.root / "events.csv").write_bytes(b"edited")
        with self.assertRaises(ValueError):
            ledger.verify(self.root, receipt)

    def test_preserve_complete_retries(self):
        args = fixture()
        rows = args[-1]
        rows.extend([(dict(event, attempt=2, state="flaky"), obs)
                     for event, obs in rows if event["leg"] == "A"])
        receipt = ledger.seal(self.root, *args)
        self.assertEqual(ledger.summary(self.root, receipt)["observations"]["flaky"], 4)


if __name__ == "__main__":
    unittest.main()
