"""Offline controls for a comparison of two prepared benchmark layouts."""

from copy import deepcopy
import unittest

import driver
import e8_collection as collection


class Collection(unittest.TestCase):
    def setUp(self):
        self.left = dict(benchmark_sha="a"*40, server_sha="b"*40, e8=["a.C.one", "a.C.two"],
                         postgres={name: [name + ".C.one"] for name in driver.POSTGRES})
        self.right = deepcopy(self.left)

    def test_order_does_not_change_the_collection(self):
        self.right["e8"].reverse()
        collection.compare(self.left, self.right)

    def test_missing_or_substituted_name(self):
        for names in (["a.C.one"], ["a.C.one", "a.C.other"]):
            with self.subTest(names=names), self.assertRaisesRegex(ValueError, "E8"):
                collection.compare(self.left, dict(self.right, e8=names))

    def test_identical_empty_and_duplicate_collections_fail(self):
        for names in ([], ["a.C.one", "a.C.one"]):
            changed = dict(self.left, e8=names)
            with self.subTest(names=names), self.assertRaisesRegex(ValueError, "E8"):
                collection.compare(changed, changed)

    def test_manual_families_are_checked_separately(self):
        for family in driver.POSTGRES:
            with self.subTest(family=family):
                changed = deepcopy(self.right)
                changed["postgres"][family] = ["other.C.one"]
                with self.assertRaisesRegex(ValueError, "PostgreSQL"):
                    collection.compare(self.left, changed)
                changed["postgres"][family] = []
                with self.assertRaisesRegex(ValueError, "PostgreSQL"):
                    collection.compare(changed, changed)
                del changed["postgres"][family]
                with self.assertRaisesRegex(ValueError, "PostgreSQL"):
                    collection.compare(self.left, changed)

    def test_pair_must_match(self):
        for key in ("server_sha", "benchmark_sha"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "revision"):
                collection.compare(self.left, self.right | {key: "c"*40})
