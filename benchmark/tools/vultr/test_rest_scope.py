"""Offline checks for the two F01 exports retained by the REST diagnostic."""
from collections import Counter
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import rest_scope
import inventory
import ledger
import rest_requests as plan


class Snapshot(unittest.TestCase):
    def setUp(self):
        self.lab = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.register = self.lab / "register"
        self.register.mkdir(mode=0o700)
        self.review = self.register / "review.jsonl"
        self.review.write_bytes(b"".join(ledger.encode(plan.review(route)) for route in plan.ROUTES))
        self.inputs = {"e8-plan.tsv": inventory.PLAN}
        self.enterContext(patch.object(inventory, "EXPECTED", {"rest": (12, 0, "T02")}))
        self.enterContext(patch.object(inventory, "checkout_revision",
                                       side_effect=lambda path: ("2" if path == inventory.ROOT.parent else "1") * 40))
        self.baseline = self.lab / "baseline"
        self.reviewed = self.lab / "reviewed"
        self.before = [inventory.contract("rest", key, "lib/api/api.rb#L4", "W03", hint="repository")
                       for key in (*plan.ROUTES, "GET /other", "GET /last")]
        self.before.insert(1, inventory.contract("ce_method", "Repo#refs", "lib/repo.rb#L1", "W03", suite="T02"))
        self.after = [row | plan.review(row["id"]) | {"routing_hint": "reviewed"}
                      if row["id"] in plan.ROUTES else row for row in self.before]
        self.base = inventory.freeze(self.baseline, self.before, "1" * 40, self.inputs, driver_sha="2" * 40)
        self.enterContext(patch.object(rest_scope, "BASELINE_PLAN", self.base["plan_sha256"]))
        self.lock = inventory.freeze(self.reviewed, self.after, "1" * 40,
                                     self.inputs | {"reviews.jsonl": ledger.digest(self.review.read_bytes())},
                                     driver_sha="2" * 40)

    def test_receipt_binds_raw_files_without_promoting_the_scope(self):
        expected = dict(required=12, missing_before=12, missing_after=2, bindings=10)
        for directory in (self.baseline, self.reviewed):
            for name, file in (("plan", "inventory.jsonl"), ("lock", "scope.lock.json")):
                expected[f"{directory.name}_{name}_sha256"] = ledger.digest((directory / file).read_bytes())
        self.assertEqual(rest_scope.snapshot(self.lab), expected)

    def test_recomputed_reviewed_plan_cannot_change_other_fields_or_rows(self):
        changed, *tail = self.after
        for rows in ([self.before[0], *tail], [changed | {"roles": []}, *tail],
                     [changed | {"routing_hint": "repository"}, *tail],
                     [changed | {"ce_source": "elsewhere"}, *tail],
                     [*self.after[:-1], self.after[-1] | {"id": "GET /substitute"}],
                     [*self.after[:-2], self.after[-1], self.after[-2]],
                     [*self.after[:-1], self.after[-2]], self.after[:-1], []):
            with self.subTest(rows=len(rows)), self.assertRaises(ValueError):
                data = b"".join(map(inventory.dumps, rows))
                (self.reviewed / "inventory.jsonl").write_bytes(data)
                counts = Counter(row["kind"] for row in rows)
                lock = self.lock | {"plan_sha256": ledger.digest(data), "counts": counts}
                (self.reviewed / "scope.lock.json").write_bytes(inventory.dumps(lock))
                rest_scope.snapshot(self.lab)

    def test_recomputed_review_pin_does_not_authorize_another_register(self):
        self.review.write_bytes(self.review.read_bytes().replace(b"reporter", b"guest"))
        self.lock["inputs"]["reviews.jsonl"] = ledger.digest(self.review.read_bytes())
        (self.reviewed / "scope.lock.json").write_bytes(inventory.dumps(self.lock))
        with self.assertRaises(ValueError):
            rest_scope.snapshot(self.lab)

    def assert_rejected_after_removal(self, key):
        for directory, rows, lock in ((self.baseline, self.before, self.base), (self.reviewed, self.after, self.lock)):
            directory.rename(self.lab / ("full-" + directory.name))
            inventory.freeze(directory, [row for row in rows if inventory.key(row) != key],
                             lock["gitcrab_sha"], lock["inputs"], driver_sha=lock["driver_sha"])
        with self.assertRaises(ValueError):
            rest_scope.snapshot(self.lab)

    def test_removing_the_same_unselected_row_from_both_exports_still_fails(self):
        self.assert_rejected_after_removal(("rest", "GET /last"))

    def test_removing_a_ce_only_row_and_recomputing_both_locks_still_fails(self):
        self.assert_rejected_after_removal(("ce_method", "Repo#refs"))

    def test_matching_locks_cannot_claim_assignments_absent_from_both_exports(self):
        for directory, lock in ((self.baseline, self.base), (self.reviewed, self.lock)):
            lock["assigned_e8"] = {"rest": 1}
            (directory / "scope.lock.json").write_bytes(inventory.dumps(lock))
        with self.assertRaises(ValueError):
            rest_scope.snapshot(self.lab)

    def test_canonical_lock_identity_and_unrelated_counts(self):
        for directory, lock in ((self.baseline, self.base), (self.reviewed, self.lock)):
            original = inventory.dumps(lock)
            target = directory / "scope.lock.json"
            for change in (dict(driver_sha="a"*40), dict(gitcrab_sha="b"*40), dict(ce_sha="c"*40),
                           dict(behavioral_passes=False), dict(approved=True), dict(assigned_e8={"rest": 1}),
                           dict(inputs=lock["inputs"] | {"e8-plan.tsv": "d"*64}),
                           dict(dispositions={"required": 11}), dict(blockers={"missing_case": 12})):
                with self.subTest(directory=directory.name, change=change), self.assertRaises(ValueError):
                    target.write_bytes(inventory.dumps(lock | change))
                    rest_scope.snapshot(self.lab)
            for raw in (original + b"\n", b'{"approved":false,' + original[1:]):
                with self.assertRaises(ValueError):
                    target.write_bytes(raw)
                    rest_scope.snapshot(self.lab)
            target.write_bytes(original)

    def test_private_real_directories_only(self):
        for directory in (self.baseline, self.reviewed, self.register):
            directory.chmod(0o755)
            with self.assertRaises(ValueError):
                rest_scope.snapshot(self.lab)
            directory.chmod(0o700)
            original = directory.rename(self.lab / "original")
            directory.symlink_to(original)
            with self.assertRaises(ValueError):
                rest_scope.snapshot(self.lab)
            directory.unlink()
            original.rename(directory)


if __name__ == "__main__":
    unittest.main()
