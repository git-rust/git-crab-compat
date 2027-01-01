"""Reopen paired Git HTTP observations without a running lab."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import git_evidence as evidence
import rest_evidence
import test_iid_pair
import inventory
import ledger


TOOL = dict(version="2.51.0.gl1", sha256="d" * 64)
COMMIT = "8435a507ac234293fcf1488a4c75543444bb79c6"
TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


class GitEvidence(unittest.TestCase):
    def setUp(self):
        self.lab = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.out = self.lab / "git-evidence"
        inputs = self.lab / "inputs"
        inputs.mkdir()
        for name in rest_evidence.SCRIPTS:
            (inputs / name).write_bytes(name.encode())
        for directory in (self.lab, inputs):
            (directory / "forge-server").write_bytes(b"approved")
        self.enterContext(patch.dict(os.environ, APPROVED_BINARY_SHA256=ledger.digest(b"approved")))
        self.enterContext(patch.object(inventory, "checkout_revision",
                                       side_effect=lambda path: ("2" if path == inventory.ROOT.parent else "1") * 40))
        rows = [inventory.contract("rest", "GET /projects", "lib/api/api.rb#L4", "W03")]
        inventory.freeze(self.lab / "reviewed", rows, "1" * 40, {"e8-plan.tsv": inventory.PLAN}, driver_sha="2" * 40)
        self.initial = {side: test_iid_pair.facts(side) for side in ("ce", "forge")}
        self.seeds = {side: dict(project=index, commit=COMMIT) for index, side in enumerate(self.initial, 1)}
        self.changes = {}
        self.calls = []

    def read(self, side, operation):
        self.calls.append((side, operation))
        change = self.changes.get((side, operation), {})
        if operation == "tool":
            return TOOL | change
        meta = ledger.decode(ledger.read_file(self.out, "metadata.json"))
        self.assertEqual(meta["config"]["git"], dict.fromkeys(ledger.SIDES, TOOL))
        self.assertEqual(rest_evidence.digest(meta["config"]), meta["run"]["config_sha256"])
        return dict(tool=TOOL, exit=0, branch="main", origin_head="main" if operation == "clone" else None,
                    head=COMMIT, main=COMMIT, zulu=COMMIT,
                    ref_count=2, tree=TREE if operation == "clone" else None) | change

    def capture(self):
        return evidence.capture(self.lab, self.initial, self.seeds, self.read)

    def test_two_pinned_clients_four_reads_one_scenario(self):
        pins = self.capture()
        self.assertEqual(evidence.verify(self.lab, pins),
                         dict(pins._asdict(), statuses={"match": 1}, observed=4, behavioral_passes=0, tool=TOOL))
        self.assertEqual(self.calls[:2], [(s, "tool") for s in ledger.SIDES])
        self.assertCountEqual(self.calls[2:], [(s, op) for s in ledger.SIDES for op in ("refs", "clone")])
        run, scope, profile, rows = ledger.verify(self.out / "bundle", pins.receipt)
        self.assertFalse(scope["approved"])
        self.assertEqual(run["fixture_seed"], COMMIT)
        case, = profile
        self.assertEqual((case["driver"], case["role"], case["client"]), ("git", "reporter", "git.http"))
        self.assertEqual(case["steps"], [{"id": op, "kind": "read"} for op in ("refs", "clone")])
        self.assertEqual(len(rows), 4)
        for event, body in rows:
            self.assertEqual((event["leg"], event["attempt"], event["state"]), ("A", 1, "observed"))
            self.assertEqual(set(body), {"tool", "exit", "branch", "origin_head", "head", "main", "zulu",
                                         "ref_count", "tree"})
        self.assertTrue(all(path.stat().st_mode & 0o077 == 0 for path in self.out.rglob("*")))

    def test_wrong_seed_blocks_capture(self):
        for seed in self.seeds.values():
            seed["commit"] = "0" * 40
        with self.assertRaises(ValueError):
            self.capture()
        self.assertFalse(any(op != "tool" for _, op in self.calls))

    def test_git_urls_pinned_and_recomputed_independently_of_public_origins(self):
        pins = self.capture()
        metadata = ledger.decode(ledger.read_file(self.out, "metadata.json"))
        config = metadata["config"]
        self.assertEqual(config.get("git_urls"), {"reference": "http://127.0.0.1:8080/swap-lab/sample.git",
                                                  "candidate": "http://127.0.0.1:18450/swap-lab/sample.git"})
        self.assertEqual(config["origins"]["reference"], "http://127.0.0.1:3457")
        self.assertEqual(rest_evidence.digest(config), metadata["run"]["config_sha256"])
        with patch.dict(rest_evidence.GIT_URLS, reference=config["origins"]["reference"]), self.assertRaises(ValueError):
            evidence.verify(self.lab, pins)

    def test_clone_must_report_origin_head(self):
        def absent(side, operation):
            row = self.read(side, operation)
            if operation == "clone":
                row.pop("origin_head", None)
            return row
        with self.assertRaises(ValueError):
            evidence.capture(self.lab, self.initial, self.seeds, absent)

    def test_used_directory_blocks_even_tool_probes(self):
        self.out.mkdir()
        with self.assertRaises((ValueError, FileExistsError)):
            self.capture()
        self.assertEqual(self.calls, [])

    def test_tools_must_match_before_reads(self):
        self.changes["candidate", "tool"] = {"sha256": "e" * 64}
        with self.assertRaises(ValueError):
            self.capture()
        self.assertEqual(self.calls, [(s, "tool") for s in ledger.SIDES])

    def test_untrusted_tools(self):
        for change in (dict(version="2.50"), dict(version="2.50.0 untrusted"), dict(sha256="0" * 63),
                       dict(version="2.50.0." + "a" * 64), dict(path="/private")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                evidence.check_tool(TOOL | change)

    def test_successful_git_with_different_objects(self):
        for field, value in (("branch", "other"), ("origin_head", "other"), ("head", None), ("main", "1" * 40),
                             ("zulu", None), ("ref_count", 3), ("tree", "9" * 40)):
            with self.subTest(field=field):
                self.changes["candidate", "clone"] = {field: value}
                self.assertEqual(evidence.verify(self.lab, self.capture())["statuses"], {"difference": 1})
                self.out.rename(self.lab / field)

    def test_same_wrong_ce_and_candidate_refs_invalidate_control(self):
        self.changes = {(side, "refs"): {"main": None} for side in ledger.SIDES}
        self.assertEqual(evidence.verify(self.lab, self.capture())["statuses"], {"invalid_oracle": 1})

    def test_missing_ce_origin_head_invalidates_control(self):
        self.changes["reference", "clone"] = {"origin_head": None}
        self.assertEqual(evidence.verify(self.lab, self.capture())["statuses"], {"invalid_oracle": 1})

    def test_nonzero_git_exit_is_inconclusive(self):
        self.changes["candidate", "clone"] = dict(exit=128, branch=None, origin_head=None, head=None, main=None,
                                                    zulu=None, ref_count=0, tree=None)
        self.assertEqual(evidence.verify(self.lab, self.capture())["statuses"], {"lab_error": 1})

    def test_clone_failure_cannot_claim_origin_head(self):
        self.changes["candidate", "clone"] = dict(exit=128, branch=None, head=None, main=None,
                                                    zulu=None, ref_count=0, tree=None)
        with self.assertRaises(ValueError):
            self.capture()

    def test_malformed_data_never_enters_a_receipt(self):
        for key, value in (("tool", TOOL | {"version": "2.50.0"}), ("exit", False), ("branch", "secret"),
                           ("origin_head", "main"), ("main", "abcdef"), ("ref_count", True),
                           ("tree", TREE), ("stderr", "private")):
            self.changes["candidate", "refs"] = {key: value}
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.capture()
            self.assertFalse((self.out / "receipt.json").exists())
            self.out.rename(self.lab / key)

    def test_pins_and_inputs_rechecked_after_cleanup(self):
        pins = self.capture()
        for name in pins._fields:
            with self.subTest(name=name), self.assertRaises(ValueError):
                evidence.verify(self.lab, pins._replace(**{name: "0" * 64}))
        for path in (self.lab / "inputs/rest_seed.rb", self.out / "metadata.json", self.out / "bundle/events.csv",
                     self.out / "bundle/profile.json", next((self.out / "bundle/artifacts").iterdir())):
            raw = path.read_bytes()
            path.write_bytes(raw + b" ")
            with self.subTest(path=path.name), self.assertRaises(ValueError):
                evidence.verify(self.lab, pins)
            path.write_bytes(raw)

    def test_resealed_observations_cannot_change_client(self):
        pins = self.capture()
        bundle = self.out / "bundle"
        run, scope, profile, rows = ledger.verify(bundle, pins.receipt)
        bundle.rename(self.lab / "original")
        for _, row in rows:
            row["tool"]["sha256"] = "0" * 64
        receipt = ledger.seal(bundle, run, scope, profile, rows)
        pins = pins._replace(receipt=receipt)
        (self.out / "receipt.json").write_bytes(ledger.encode(pins._asdict()))
        with self.assertRaises(ValueError):
            evidence.verify(self.lab, pins)
