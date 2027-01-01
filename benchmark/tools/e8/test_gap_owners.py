"""Offline checks for the E8 follow-up report."""

import unittest

import gap_owners


class GapOwners(unittest.TestCase):
    def test_prepared_inventory(self):
        rows = gap_owners.report()
        self.assertEqual(len(rows), 21)
        moved = [row for row in rows.values() if row["owner"].startswith("git-rust/git-crab-compat#")]
        self.assertEqual(len(moved), 19)
        self.assertEqual(len({row["key"] for row in moved}), 12)
        self.assertEqual(rows["full paired page inventory"]["owner"], "git-rust/git-crab#20")
        self.assertEqual(rows["native QA and schemas"]["owner"], "git-rust/git-crab#43")
        for gap, number in (("transfer of populated projects", 36), ("Pages", 45), ("import/export", 53),
                            ("wiki", 40), ("releases", 45)):
            with self.subTest(gap=gap):
                self.assertEqual(rows[gap]["owner"], f"git-rust/git-crab-compat#{number}")

    def test_equal_issue_numbers_in_different_repositories(self):
        rows = gap_owners.reconcile(["wiki", "native QA and schemas"], {
            "wiki": {"key": "project_content", "issue": None},
            "native QA and schemas": {"key": "native_qa", "issue": 40},
        })
        self.assertEqual(rows["wiki"]["owner"], "git-rust/git-crab-compat#40")
        self.assertEqual(rows["native QA and schemas"]["owner"], "git-rust/git-crab#40")

    def test_unknown_key_or_gap_stays_unresolved(self):
        rows = gap_owners.reconcile(["wiki", "other", "unlisted"], {
            "wiki": {"key": "new_key", "issue": None},
            "other": {"key": "project_content", "issue": None},
        })
        self.assertIsNone(rows["wiki"]["owner"])
        self.assertIsNone(rows["other"]["owner"])
        self.assertEqual(rows["unlisted"], {"key": None, "owner": None})

    def test_duplicate_gap_is_not_collapsed(self):
        with self.assertRaisesRegex(ValueError, "duplicate"):
            gap_owners.reconcile(["wiki", "wiki"], {})


if __name__ == "__main__":
    unittest.main()
