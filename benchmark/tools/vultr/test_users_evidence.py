"""Reopen synthetic Users API diagnostics with the real QA translator and ledger."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import rest_evidence
import test_iid_pair
import users_evidence as evidence
import inventory
import ledger
import rspec
import rspec_users


class UsersEvidence(unittest.TestCase):
    def setUp(self):
        self.lab = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.out = self.lab / "users-evidence"
        inputs = self.lab / "inputs"
        inputs.mkdir()
        for name in rest_evidence.SCRIPTS:
            (inputs / name).write_bytes(name.encode())
        for directory in (self.lab, inputs):
            (directory / "forge-server").write_bytes(b"approved")
        self.enterContext(patch.dict(os.environ, APPROVED_BINARY_SHA256=ledger.digest(b"approved")))
        self.enterContext(patch.object(inventory, "checkout_revision",
                                       side_effect=lambda path: ("2" if path == inventory.ROOT.parent else "1") * 40))
        self.enterContext(patch.object(rspec, "pinned", return_value=set(rspec_users.MAPPING)))
        rows = [inventory.contract("qa", key, "qa/" + rspec_users.SOURCE[2:] + "#L1", "W01")
                for key in rspec_users.MAPPING]
        inventory.freeze(self.lab / "reviewed", rows, "1" * 40, {"e8-plan.tsv": inventory.PLAN}, driver_sha="2" * 40)
        self.initial = {side: test_iid_pair.facts(side) for side in ("ce", "forge")}
        self.seeds = {side: dict(project=index, commit="3" * 40) for index, side in enumerate(self.initial, 1)}
        self.calls = []
        self.changes = {}

    def read(self, side, operation):
        self.calls.append((side, operation))
        owner = {"username": side + "-private-owner"}
        if operation == "names":
            return dict(owner=owner["username"], absent="private-absent")
        body = {"identity": owner, "list": None, "known": [owner], "absent": []}[operation]
        return dict(status=200, body=body, transport=True, fixture_ok=True, effects=[]) | self.changes.get(
            (side, operation), {})

    def capture(self):
        return evidence.capture(self.lab, self.initial, self.seeds, self.read)

    def test_six_observations_reopen_without_lab_or_private_names(self):
        pins = self.capture()
        expected = [(s, op) for s in ledger.SIDES for op in ("names", "identity", "list", "known", "absent")]
        self.assertEqual(self.calls, expected)
        self.assertEqual(evidence.verify(self.lab, pins),
                         dict(pins._asdict(), statuses={"match": 3}, observed=6, behavioral_passes=0))
        run, scope, profile, rows = ledger.verify(self.out / "bundle", pins.receipt)
        self.assertFalse(scope["approved"])
        self.assertEqual(profile, [rspec_users.case(key) for key in rspec_users.MAPPING])
        self.assertEqual(rest_evidence.digest(run), pins.run_sha256)
        self.assertEqual(len(rows), 6)
        for path in self.out.rglob("*"):
            self.assertEqual(path.stat().st_mode & 0o077, 0)
            if path.is_file():
                self.assertNotIn(b"private-", path.read_bytes())
        with self.assertRaises((ValueError, FileExistsError)):
            self.capture()
        self.assertEqual(self.calls, expected)

    def test_bad_control_and_candidate_difference(self):
        self.changes = {("reference", "known"): {"body": []}, ("candidate", "known"): {"body": []},
                        ("candidate", "absent"): {"body": None}}
        result = evidence.verify(self.lab, self.capture())
        self.assertEqual(result["statuses"], {"match": 1, "difference": 1, "invalid_oracle": 1})

    def test_bad_owner_and_untrusted_transport_cannot_pass(self):
        for change in ({"body": {"username": "other"}}, {"transport": False}, {"fixture_ok": False},
                       {"effects": ["unexpected"]}, {"status": True}, {"headers": {}}):
            self.changes["candidate", "identity"] = change
            with self.subTest(change=change), self.assertRaises(ValueError):
                evidence.verify(self.lab, self.capture())
            self.assertNotIn(("candidate", "list"), self.calls)
            self.out.rename(self.lab / str(len(self.calls)))

    def test_wrong_qa_query_never_reaches_transport(self):
        def unexpected(run, scope, profile, side, get, owner, absent):
            get("/api/v4/user", {"username": owner})
        with patch.object(rspec_users, "produce", unexpected), self.assertRaises(ValueError):
            self.capture()
        self.assertEqual(self.calls, [("reference", "names")])

    def test_no_read_before_inventory_and_binary_checks(self):
        for path in (self.lab / "reviewed/inventory.jsonl", self.lab / "inputs/forge-server"):
            raw = path.read_bytes()
            path.write_bytes(raw + b"\n")
            with self.subTest(path=path.name), self.assertRaises(ValueError):
                self.capture()
            path.write_bytes(raw)
        self.assertEqual(self.calls, [])

    def test_changed_files_and_untrusted_receipts(self):
        pins = self.capture()
        for key in pins._fields:
            with self.subTest(key=key), self.assertRaises(ValueError):
                evidence.verify(self.lab, pins._replace(**{key: "0" * 64}))
        for path in (self.out / "metadata.json", self.out / "receipt.json", self.lab / "inputs/rest_fixture.rb",
                     self.lab / "reviewed/inventory.jsonl", self.lab / "reviewed/scope.lock.json", self.out / "bundle/profile.json",
                     self.out / "bundle/events.csv", next((self.out / "bundle/artifacts").iterdir())):
            raw = path.read_bytes()
            path.write_bytes(raw + b" ")
            with self.subTest(path=path.name), self.assertRaises(ValueError):
                evidence.verify(self.lab, pins)
            path.write_bytes(raw)

    def reseal(self, *, change_profile=False):
        pins = self.capture()
        bundle = self.out / "bundle"
        run, scope, profile, rows = ledger.verify(bundle, pins.receipt)
        bundle.rename(self.lab / "original")
        if change_profile:
            profile[0]["client"] = "other"
            run["profile_sha256"] = rest_evidence.digest(profile)
        else:
            rows += [(dict(event, attempt=2), data) for event, data in rows]
        receipt = ledger.seal(bundle, run, scope, profile, rows)
        metadata = ledger.decode(ledger.read_file(self.out, "metadata.json"))
        metadata["run"] = run
        (self.out / "metadata.json").write_bytes(ledger.encode(metadata))
        pins = rest_evidence.Pins(receipt, rest_evidence.digest(run), rest_evidence.digest(metadata))
        (self.out / "receipt.json").write_bytes(ledger.encode(pins._asdict()))
        return pins

    def test_validly_sealed_extra_attempt_is_not_a_single_run(self):
        pins = self.reseal()
        with self.assertRaises(ValueError):
            evidence.verify(self.lab, pins)

    def test_validly_sealed_other_client_is_not_the_users_profile(self):
        pins = self.reseal(change_profile=True)
        with self.assertRaises(ValueError):
            evidence.verify(self.lab, pins)
