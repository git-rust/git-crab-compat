"""Verify private browser observations with synthetic containers and an offline runtime."""
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import browser_evidence as evidence
import rest_evidence
import test_iid_pair
import inventory
import ledger


TOOL = dict(playwright="1.66.1", chromium="142.0.7444.42")
PASSED = dict(status=200, route=True, login=True, form=True, username=True, submit=True, blocked=0, first_block="none")
CONFIG = dict(image="pinned", core_sha256="a" * 64, probe_sha256="b" * 64,
              endpoints={"ce": "http://127.0.0.1:8080/users/sign_in", "forge": "http://127.0.0.1:18450/users/sign_in"},
              viewport={"width": 1280, "height": 720}, locale="en-US")


class BrowserEvidence(unittest.TestCase):
    def setUp(self):
        self.lab = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.out = self.lab / "browser-evidence"
        inputs = self.lab / "inputs"
        inputs.mkdir()
        for name in rest_evidence.SCRIPTS:
            (inputs / name).write_bytes(name.encode())
        for directory in (self.lab, inputs):
            (directory / "forge-server").write_bytes(b"approved")
        self.enterContext(patch.dict(os.environ, APPROVED_BINARY_SHA256=ledger.digest(b"approved")))
        self.enterContext(patch.object(inventory, "checkout_revision",
                                       side_effect=lambda path: ("2" if path == inventory.ROOT.parent else "1") * 40))
        rows = [inventory.contract("web_state", "sign-in/form", "app/views/sign_in.html#L1", "W01")]
        inventory.freeze(self.lab / "reviewed", rows, "1" * 40, {"e8-plan.tsv": inventory.PLAN}, driver_sha="2" * 40)
        self.initial = {side: test_iid_pair.facts(side) for side in ("ce", "forge")}
        self.seeds = {side: dict(project=index, commit="3" * 40) for index, side in enumerate(self.initial, 1)}
        self.config = Mock(return_value=CONFIG)
        self.enterContext(patch.dict(sys.modules, browser_runtime=SimpleNamespace(config=self.config)))
        self.changes = {}
        self.calls = []

    def test_browser_profile_pins_runtime(self):
        metadata = rest_evidence.provenance(self.lab, self.initial, self.seeds, "test", 42, profile=evidence.profile())
        self.assertEqual(metadata["config"].get("browser"), CONFIG)
        self.assertEqual(metadata["run"]["config_sha256"], rest_evidence.digest(metadata["config"]))

    def read(self, side):
        self.calls.append(side)
        metadata = ledger.decode(ledger.read_file(self.out, "metadata.json"))
        self.assertEqual(metadata["config"]["browser"], CONFIG)
        return dict(netns={"reference": 21, "candidate": 22}[side], loopback=True, tool=TOOL,
                    **PASSED) | self.changes.get(side, {})

    def capture(self):
        return evidence.capture(self.lab, self.initial, self.seeds, self.read)

    def test_one_anonymous_read_per_side_reopened_after_cleanup(self):
        pins = self.capture()
        self.config.assert_called_once_with(self.lab)
        self.assertEqual(evidence.verify(self.lab, pins),
                         dict(pins._asdict(), statuses={"match": 1}, observed=2, behavioral_passes=0,
                              tool=TOOL, checks={"reference": PASSED, "candidate": PASSED}))
        self.assertEqual(self.config.call_count, 2)
        self.assertEqual(self.calls, list(ledger.SIDES))
        run, scope, profile, rows = ledger.verify(self.out / "bundle", pins.receipt)
        self.assertEqual(rest_evidence.digest(run), pins.run_sha256)
        self.assertFalse(scope["approved"])
        case, = profile
        self.assertEqual((case["driver"], case["role"], case["legs"]), ("browser", "anonymous", ["A"]))
        self.assertEqual(case["steps"], [{"id": "sign_in", "kind": "read"}])
        self.assertEqual([(event["side"], event["attempt"], event["state"]) for event, _ in rows],
                         [(s, 1, "observed") for s in ledger.SIDES])
        self.assertTrue(all(path.stat().st_mode & 0o077 == 0 for path in self.out.rglob("*")))
        with self.assertRaises((ValueError, FileExistsError)):
            self.capture()
        self.assertEqual(self.calls, list(ledger.SIDES))

    def test_each_failed_candidate_assertion_is_visible(self):
        for field in ("status", "route", "login", "form", "username", "submit"):
            self.changes["candidate"] = {field: 302 if field == "status" else False}
            with self.subTest(field=field):
                report = evidence.verify(self.lab, self.capture())
                self.assertEqual(report["statuses"], {"difference": 1})
                self.assertEqual(report.get("checks"),
                                 {"reference": PASSED, "candidate": PASSED | self.changes["candidate"]})
            self.out.rename(self.lab / field)

    def test_wrong_ce_response_is_not_a_match(self):
        self.changes = {s: {"login": False} for s in ledger.SIDES}
        self.assertEqual(evidence.verify(self.lab, self.capture())["statuses"], {"invalid_oracle": 1})

    def test_equal_namespaces_invalidate_pair(self):
        self.initial["forge"]["netns"] = self.initial["ce"]["netns"]
        self.changes["candidate"] = {"netns": self.initial["ce"]["netns"]}
        with self.assertRaises(ValueError):
            self.capture()

    def test_blocked_request_prevents_product_verdict(self):
        self.changes = {"reference": {"form": False}, "candidate": {"blocked": 1, "first_block": "redirect_asset"}}
        report = evidence.verify(self.lab, self.capture())
        self.assertEqual(report["statuses"], {"lab_error": 1})
        self.assertEqual(report.get("checks"), {side: PASSED | changes for side, changes in self.changes.items()})

    def test_blocked_reference_with_passing_controls_is_a_lab_error(self):
        for code in ("asset_svg", "usage_events"):
            self.changes["reference"] = dict(blocked=1, first_block=code)
            with self.subTest(code=code):
                report = evidence.verify(self.lab, self.capture())
                self.assertEqual(report["statuses"], {"lab_error": 1})
                self.assertEqual(report["checks"], {"reference": PASSED | self.changes["reference"], "candidate": PASSED})
            self.out.rename(self.lab / code)

    def test_public_checks_require_a_consistent_first_block_code(self):
        missing = PASSED.copy()
        del missing["first_block"]
        for invalid in (missing, PASSED | {"blocked": 1}, PASSED | {"first_block": "favicon"},
                        PASSED | {"blocked": 2, "first_block": "/private/path"},
                        PASSED | {"blocked": 1, "first_block": ["manifest"]}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                evidence.check_checks(dict.fromkeys(ledger.SIDES, invalid))

    def test_public_checks_reject_extra_missing_or_mistyped_fields(self):
        pair = dict.fromkeys(ledger.SIDES, PASSED)
        evidence.check_checks(pair)
        for invalid in ({"reference": PASSED}, pair | {"extra": PASSED}, pair | {"candidate": {}},
                        pair | {"candidate": PASSED | {"netns": 22}}, pair | {"reference": PASSED | {"url": "private"}},
                        pair | {"reference": PASSED | {"route": 1}}, pair | {"candidate": PASSED | {"status": 600}},
                        pair | {"candidate": PASSED | {"blocked": False}}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                evidence.check_checks(invalid)

    def test_invalid_facts_never_enter_a_receipt(self):
        for i, change in enumerate((
                dict(netns=21), dict(netns=22.0), dict(loopback=1), dict(loopback=False), dict(login=1),
                dict(status=True), dict(status=600), dict(blocked=False), dict(blocked=-1), dict(html="private"),
                dict(blocked=1), dict(first_block="other"), dict(blocked=1, first_block="/private/path"),
                dict(tool=TOOL | {"chromium": "111.0.0.0"}), dict(tool=TOOL | {"playwright": "1.65.0"}),
                dict(tool=TOOL | {"chromium": "raw"}), dict(tool=TOOL | {"build": "unknown"}))):
            self.changes["candidate"] = change
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.capture()
            self.assertFalse((self.out / "receipt.json").exists())
            self.assertFalse((self.out / "bundle").exists())
            self.out.rename(self.lab / str(i))

    def test_wrong_receipt_and_runtime_drift(self):
        pins = self.capture()
        for key in pins._fields:
            with self.subTest(key=key), self.assertRaises(ValueError):
                evidence.verify(self.lab, pins._replace(**{key: "0" * 64}))
        self.config.return_value = CONFIG | {"probe_sha256": "0" * 64}
        with self.assertRaises(ValueError):
            evidence.verify(self.lab, pins)

    def reseal(self, change):
        pins = self.capture()
        bundle = self.out / "bundle"
        run, scope, profile, rows = ledger.verify(bundle, pins.receipt)
        bundle.rename(self.lab / "original")
        change(rows)
        receipt = ledger.seal(bundle, run, scope, profile, rows)
        pins = pins._replace(receipt=receipt)
        (self.out / "receipt.json").write_bytes(ledger.encode(pins._asdict()))
        return pins

    def test_resealed_wrong_namespace(self):
        pins = self.reseal(lambda rows: rows[0][1].update(netns=22))
        with self.assertRaises(ValueError):
            evidence.verify(self.lab, pins)

    def test_resealed_unexpected_field(self):
        pins = self.reseal(lambda rows: rows[1][1].update(extra=True))
        with self.assertRaises(ValueError):
            evidence.verify(self.lab, pins)

    def test_resealed_raw_block_reason(self):
        pins = self.reseal(lambda rows: rows[0][1].update(blocked=1, first_block="/private/path"))
        with self.assertRaises(ValueError):
            evidence.verify(self.lab, pins)

    def test_resealed_extra_attempt(self):
        pins = self.reseal(lambda rows: rows.extend([(dict(e, attempt=2), data) for e, data in rows]))
        with self.assertRaises(ValueError):
            evidence.verify(self.lab, pins)
