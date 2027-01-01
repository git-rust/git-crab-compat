"""Offline T02 collection with the real ledger and synthetic paired HTTP responses."""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

import rest_evidence as evidence
import test_iid_pair

import inventory
import ledger
import rest_requests as plan

# The static route index imports server helpers not used by rest.capture.
with patch.dict(sys.modules, {name: ModuleType(name) for name in ("rest_contract_catalog", "route_inventory")}):
    import rest
    import test_rest


class Evidence(unittest.TestCase):
    def setUp(self):
        self.lab = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.out = self.lab / "evidence"
        self.inputs = self.lab / "inputs"
        self.inputs.mkdir()
        (self.lab / "forge-server").write_bytes(b"approved")
        (self.inputs / "forge-server").write_bytes(b"approved")
        for name in ("forge-empty.sh", "registry-service.sh", "observe.rb", "rest_plan.json",
                     "rest_seed.rb", "rest_observer.rb", "project_accounts.rb", "rest_fixture.rb"):
            (self.inputs / name).write_bytes(name.encode())
        self.enterContext(patch.dict(os.environ, APPROVED_BINARY_SHA256=ledger.digest(b"approved")))
        self.enterContext(patch.dict(sys.modules, rest=rest))
        self.enterContext(patch.object(test_rest, "ORIGINS", {"reference": "http://127.0.0.1:3457",
                                                            "candidate": "http://127.0.0.1:18450"}))
        self.enterContext(patch.object(inventory, "checkout_revision",
                                       side_effect=lambda path: ("2" if path == inventory.ROOT.parent else "1") * 40))
        rows = []
        for route in plan.ROUTES:
            row = inventory.contract("rest", route, "lib/api/api.rb#L4", "W03")
            row.update(plan.review(route), matrix_id=inventory.normalize(route), route_catalog=rest.CAPTURE)
            rows.append(row)
        inventory.freeze(self.lab / "reviewed", rows, "1" * 40,
                         {rest.CAPTURE: rest.CAPTURE_SHA, "e8-plan.tsv": inventory.PLAN}, driver_sha="2" * 40)
        self.enterContext(patch.object(inventory, "catalogs", return_value=({"rest": plan.ROUTES}, [])))
        self.initial = {side: test_iid_pair.facts(side) for side in ("ce", "forge")}
        self.seeds = {"ce": dict(project=41, commit=test_rest.OID), "forge": dict(project=42, commit=test_rest.OID)}
        self.request = Mock(side_effect=test_rest.fetch)

    def capture(self):
        return evidence.capture(self.lab, self.initial, self.seeds, self.request)

    def test_external_receipt_and_private_round_trip(self):
        with patch.object(rest, "capture", wraps=rest.capture) as capture:
            pins = self.capture()
            capture.assert_called_once()
        self.assertEqual(len(set(c.args for c in self.request.call_args_list)), 104)
        self.assertEqual(self.request.call_count, 104)
        summary = json.loads(evidence.verify(self.lab, pins))
        self.assertEqual((summary["observed"], summary["blocked"], summary["behavioral_passes"]), (104, 520, 0))
        self.assertEqual(summary["statuses"], {"match": 30})
        self.assertIs(summary["slice_match"], True)
        self.assertEqual(summary["receipt"], pins.receipt)
        self.assertEqual(self.out.stat().st_mode & 0o777, 0o700)
        for path in self.out.rglob("*"):
            self.assertEqual(path.stat().st_mode & 0o077, 0)
        run, _, profile, rows = ledger.verify(self.out / "bundle", pins.receipt)
        self.assertEqual(profile, plan.profile())
        self.assertEqual(len(rows), 624)
        self.assertEqual(ledger.digest(ledger.encode(run)), pins.run_sha256)
        self.assertEqual(self.request.call_count, 104)
        with self.assertRaises((ValueError, FileExistsError)):
            self.capture()
        self.assertEqual(self.request.call_count, 104)

    def test_difference_and_invalid_reference_are_separate_and_private(self):
        def changed(side, role, target, method):
            row = test_rest.fetch(side, role, target, method)
            if role == "reporter" and ((side == "candidate" and target == plan.targets(role, plan.ROUTE)["first"])
                                       or (side == "reference" and target == plan.PATH + "/main" and method == "GET")):
                row.update(status=503, body={"detail": "private text"})
            return row
        self.request.side_effect = changed
        pins = self.capture()
        raw = evidence.verify(self.lab, pins)
        for word in ("private", "reporter", "branches", "sample", "rest-v4", "127.0.0.1"):
            self.assertNotIn(word, raw)
        summary = json.loads(raw)
        self.assertEqual(summary["statuses"], {"match": 28, "difference": 1, "invalid_oracle": 1})
        self.assertIs(summary["slice_match"], False)
        self.assertEqual(summary["diagnostics"][0], dict(index=1, reference=200, candidate=503,
                                                         status="difference", field="status", reason="status", field_equal=False))
        self.assertEqual(evidence.verify(self.lab, pins), raw)

    def test_equal_control_deviation_is_not_a_match(self):
        def changed(side, role, target, method):
            row = test_rest.fetch(side, role, target, method)
            if role == "reporter" and target == plan.targets(role, plan.ROUTE)["first"]:
                row["body"][0]["can_push"] = True
            return row
        self.request.side_effect = changed
        report = json.loads(evidence.verify(self.lab, self.capture()))
        self.assertEqual(report["diagnostics"], [dict(index=1, reference=200, candidate=200,
                         status="invalid_oracle", field="body.0.can_push", reason="value", field_equal=True)])

    def test_invalid_facts_and_effects_are_not_evidence(self):
        for changes in (dict(transport=False), dict(fixture_ok=False), dict(effects=[{}])):
            row = test_rest.fetch("reference", "reporter", plan.targets("reporter", plan.ROUTE)["first"])
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                evidence.check_response(row | changes, row["method"], row["request"])

    def test_reference_link_diagnostic_only_exports_fixed_fields(self):
        workload = plan.profile()[0]
        key = workload["case_id"], "first"
        case = dict(case_id=key[0], first_step=key[1], status="invalid_oracle",
                    diff=[dict(path="/headers/link/*/*", reason="extra")])
        rows = {}
        for side, origin in evidence.ORIGINS.items():
            query = "page=1&per_page=1&sort=name_asc&id=swap-lab%2Fsample&sha=main&private_name=private_value"
            links = evidence.branches.links(f'<{origin}{plan.PATH}?{query}>; rel="first"', origin)
            name = "Link" if side == "reference" else "link"
            rows[side] = dict(status=200, headers={name: links})

        expected = {"first": dict(page="1", per_page="1", sort="name_asc")}
        step = dict(id="first", fields={"/headers/link": dict(op="expect", value=expected)})

        def diagnostic():
            with patch.object(evidence.branches, "policy", return_value={"steps": [step]}):
                return evidence.diagnostic(case, {key: rows}, {key[0]: workload}, test_rest.OID)

        result = diagnostic()
        self.assertIs(result["field_equal"], True)
        self.assertEqual(result["reference_link"], dict(rel="first", extra=3, missing=0, changed=0,
                                                        id_matches=True, sha_matches=True))
        for private in ("private_name", "private_value", "swap-lab", "main", "127.0.0.1"):
            self.assertNotIn(private, json.dumps(result))
        rows["candidate"]["headers"]["link"]["first"]["sha"] = "other"
        result = diagnostic()
        self.assertIs(result["field_equal"], False)
        self.assertFalse(result["candidate_link"]["sha_matches"])
        rows["candidate"]["headers"]["link"] = {"first": {"page": "1", "sort": "other"}}
        self.assertEqual(diagnostic()["candidate_link"], dict(rel="first", extra=0, missing=1, changed=1,
                                                             id_matches=None, sha_matches=None))
        rows["candidate"]["headers"]["link"] = None
        self.assertIsNone(diagnostic()["field_equal"])
        rows["reference"]["headers"]["Link"] = None
        self.assertIsNone(diagnostic()["field_equal"])

    def test_result_must_cover_all_unique_cases(self):
        pins = self.capture()
        with patch.object(evidence.branches, "evaluate", return_value={"cases": []}), self.assertRaises(ValueError):
            evidence.verify(self.lab, pins)

    def test_reject_changed_binary_and_different_commit_before_requests(self):
        with patch.dict(os.environ, APPROVED_BINARY_SHA256="0" * 64), self.assertRaises(ValueError):
            self.capture()
        self.seeds["forge"]["commit"] = "b" * 40
        with self.assertRaises(ValueError):
            self.capture()
        self.request.assert_not_called()

    def test_untrusted_receipts_inputs_and_bundle(self):
        pins = self.capture()
        for field in pins._fields:
            with self.subTest(field=field), self.assertRaises(ValueError):
                evidence.verify(self.lab, pins._replace(**{field: "0" * 64}))
        for path in (self.out / "metadata.json", self.out / "receipt.json", self.inputs / "rest_fixture.rb",
                     self.lab / "reviewed/inventory.jsonl", self.out / "bundle/events.csv"):
            original = path.read_bytes()
            path.write_bytes(original + b" ")
            with self.subTest(path=path.name), self.assertRaises(ValueError):
                evidence.verify(self.lab, pins)
            path.write_bytes(original)
        self.assertEqual(json.loads(evidence.verify(self.lab, pins))["observed"], 104)

    def test_failed_transport_never_counts_as_complete(self):
        self.request.side_effect = OSError("private")
        with self.assertRaises(ValueError):
            evidence.verify(self.lab, self.capture())

    def test_never_record_credential_headers(self):
        def leaked(*args):
            row = test_rest.fetch(*args)
            row["headers"]["Set-Cookie"] = "private"
            return row
        self.request.side_effect = leaked
        with self.assertRaises(ValueError):
            self.capture()
        self.assertFalse((self.out / "bundle/receipt.json").exists())


if __name__ == "__main__":
    unittest.main()
