"""E8 driver controls without a database, CE instance or converter invocation."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import conversion
import ledger
import snapshot

# Historical candidates have gaps even when all their migrations are present.
ABSENT = {95, 103, 147, 149, 150, 152, 155, 156, 157, 160, 162, 166, 167,
          168, 171, 172, 173, 175, 177, 180, 181, 182, 227, 278, 282, 283, 312, 313, 314,
          329, 333, 334, 335, 336, 337, 342, 343, 344, 345, 346, 347, 348, 349, 352,
          353, 354, 358, 359, 375, 379, 380, 393}


def records(end=320):
    expected = {v: {"sha384": f"{v:096x}"} for v in range(1, end + 1) if v not in ABSENT}
    return expected, [[v, True, item["sha384"]] for v, item in expected.items()]


class Conversion(unittest.TestCase):
    def test_candidate_gitlink_must_name_this_companion(self):
        git = conversion.schema.git
        root = conversion.schema.ROOT
        candidate = "a"*40
        head = git(root.parent, "rev-parse", "HEAD").strip()
        link = b"160000 commit " + head + b"\ttools/ce\n"

        def read(repo, *args):
            if repo == root / "server":
                self.assertEqual(args, ("ls-tree", candidate, "--", "tools/ce"))
                return record
            return git(repo, *args)

        with patch.object(conversion.schema, "git", read):
            record = link
            self.assertEqual(conversion.verify_drivers(candidate), head.decode())
            for gate in ("namespace-settings.sql", "application-settings.sql"):
                with self.subTest(gate=gate):
                    self.assertIn(gate, conversion.GATES)
                    with (patch.dict(conversion.GATES, {gate: "0"*64}),
                          self.assertRaisesRegex(snapshot.CheckpointError, "unreviewed E8 gate")):
                        conversion.verify_drivers(candidate)
            for record in (b"", link.replace(head, b"0"*40), link.replace(b"160000 commit", b"040000 tree")):
                with self.subTest(record=record), self.assertRaisesRegex(snapshot.CheckpointError, "gitlink"):
                    conversion.verify_drivers(candidate)

    def test_unreviewed_companion_blob_or_file_is_rejected(self):
        with patch.object(conversion.schema, "git", return_value=b"different blob"):
            with self.assertRaises(snapshot.CheckpointError):
                conversion.gate("version", 320)
        with patch.object(Path, "read_bytes", return_value=b"different file"):
            with self.assertRaises(snapshot.CheckpointError):
                conversion.gate("version", 320)

    def test_pinned_endpoints_and_paired_importer(self):
        for end in (387, 395, 399, 400, 403, 404, 405, 406, 407, 408, 409, 410, 411, 412, 413, 414, 415):
            self.assertIn(end, conversion.PINNED)
            self.assertTrue(conversion.gate("version", end))
        for end in (386, 388, 394, 396, 397, 398, 401, 402, 416):
            self.assertNotIn(end, conversion.PINNED)
            self.assertFalse(conversion.gate("version", end))
        help_text = b"    --preflight\n    --preserve-source-ids\n"
        for text, expected in ((help_text, True), (b"--preflight\n", False),
                               (b"--preserve-source-ids\n", False)):
            with patch.object(conversion.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=text)):
                self.assertIs(conversion.importer("fixture"), expected)

    def test_driver_boundaries(self):
        expected, _ = records(383)
        table = {row["version"]: row for row in conversion.boundaries(expected)}
        self.assertEqual(list(table), [311, 312, 313, 314, 315, 320, 321, 383])
        for version in (311, 315, 320):
            self.assertIs(table[version]["prefix"], True)
        for version in (312, 313, 314, 321, 383):
            self.assertIs(table[version]["source_present"], version >= 321)
            self.assertIs(table[version]["version_allowed"], False)
            self.assertIsNone(table[version]["prefix"])

    def test_fresh_baseline_is_one_independent_history(self):
        expected = conversion.BASELINE_SOURCES
        rows = [[n, True, entry["sha384"]] for n, entry in sorted(expected.items())]
        checksums = "".join(f"{n} {sha}\n" for n, _, sha in rows).encode()
        self.assertEqual(snapshot.digest(checksums),
                         "b401787677da964f9ba24fa33981a0edfab038b8acfc237c6a5e9d1830af25a0")
        self.assertEqual(conversion.boundaries(expected), [
            dict(version=n, source_present=True, version_allowed=n == 403,
                 prefix=True if n == 403 else None) for n in (401, 402, 403)])
        self.assertTrue(conversion.history(expected, rows)["valid"])

        def reject_pair(sources):
            applied = [[v, True, entry["sha384"]] for v, entry in sorted(sources.items())]
            self.assertFalse(conversion.history(sources, applied)["valid"])
            with self.assertRaisesRegex(snapshot.CheckpointError, "unreviewed SQLx baseline"):
                conversion.boundaries(sources)

        reject_pair(expected | {
            401: dict(expected[401], sha384="acaf196cfe409a3327b29df8f16b34e253ce0f4c5a734d0b"
                                            "3226ab12c54e94046f6afe27fe085d0fb79407cc016b3f44"),
            402: dict(expected[402], sha384="bf44b8c375662379159f293ac9d30d87128979f453e0f647"
                                            "68573f5912d1b256c8d82145f3aff31e1da2b24b066c6237"),
        })
        reject_pair(records(400)[0] | expected)
        reject_pair(expected | {404: {"sha384": "e"*96}})
        for n in (401, 402, 403):
            with self.subTest(version=n):
                self.assertFalse(conversion.history(expected, [r for r in rows if r[0] != n])["valid"])
                reject_pair({v: item for v, item in expected.items() if v != n})
                reject_pair(expected | {n: dict(expected[n], sha384="0"*96)})
                reject_pair(expected | {n: dict(expected[n], source=f"migrations/{n:04d}_bad.sql")})
        self.assertFalse(conversion.history(expected, [*rows, [404, True, "f"*96]])["valid"])
        self.assertFalse(conversion.history(expected, [*rows[:-1], [403, False, rows[-1][-1]]])["valid"])

        settings = expected | {404: dict(source="migrations/0404_application_settings.sql",
                                        sha384="e79fd9294ebc3f991c3c372e1c4a5e5d62ff173f973a50d2"
                                               "2c4fd7b8ee981d2c49dc2298f01665bfd76a9fd446e4150a")}
        references = settings | {405: dict(source="migrations/0405_project_references.sql",
                                          sha384="3b7e8481513ecd27402b375e6470ec901ea2b3255f66b524"
                                                 "cc78c8f96320567ae3b68ab668bf815a87a80cccf9064c53")}
        links = references | {406: dict(source="migrations/0406_project_group_links.sql",
                                        sha384="99f607c4602e3b1a646c1d145ebafd7a8caa379158b6a75e"
                                               "5dddf6cf478c36c1e8a6390fd6f4c36e54bb18788383b1b1")}
        integrations = links | {407: dict(source="migrations/0407_integration_project_id.sql",
                                          sha384="82607ed2021f1aa27aed3d7088a6389ccfe4dcb38866e994"
                                                 "e07892062d5d47862878fbc185ad8d804a04af3fa21047a0")}
        issues = integrations | {408: dict(source="migrations/0408_issue_projects.sql",
                                           sha384="1d1d29d08e51e8531205b27465ccc8ca03e4097529cf9786"
                                                  "ee7f1589a20180521e780564185c2f250c3b56b5de35fd5e")}
        gates = issues | {409: dict(source="migrations/0409_feature_gates.sql",
                                     sha384="84e5433b5fb76216bfe8459c9702e34942efcbca87c15b99"
                                            "369b4521ffc7aea1c632ca4c41b2c764b2bcee0910a49a18")}
        namespaces = gates | {410: dict(source="migrations/0410_namespace_settings.sql",
                                          sha384="81cea0bc986c91c6c57fb70fc43e824e20550add020e4278"
                                                 "4312e61a64bd56eef258374a0bd276223dfaac935445f73a")}
        archive = namespaces | {411: dict(source="migrations/0411_group_archived.sql",
                                          sha384="a801f986db0db70d3c38cc75780a9fc9309dfc9f1f52ef6d"
                                                 "34499130a8eb46b24ea8c1b43bf63b6fff54776daee77aaa")}
        details = archive | {412: dict(source="migrations/0412_namespace_details.sql",
                                       sha384="9f9593f2e98cb4d273f94c250c1bbff37025339af8b6af13"
                                              "18269aff9339efb3440c214018e4ffc6e0cc91386a87fcc6")}
        project_namespaces = details | {413: dict(source="migrations/0413_project_namespaces.sql",
                                                  sha384="492cc0b409fe77000d8a6520796bbc894e9c38a6390aef60"
                                                         "c81a80a1375d95d29ce8fe6b1380a976d3b7c3be0d98ed7d")}
        features = project_namespaces | {414: dict(source="migrations/0414_features.sql",
                                                   sha384="d6ec4f3ac6868299f1e3995378cc531834b0a6c607862812"
                                                          "c570df7d382214ef3219be0eeeb4f806a544e281d0d1289f")}
        issue_namespaces = features | {415: dict(source="migrations/0415_issue_namespaces.sql",
                                                sha384="a39bb65713580c9316edd61a76fb538eb2f5ce842ebc8dec"
                                                       "00c4c805115a8c8818fc4bb2d6593a9e195c4c0f981648bf")}
        extensions = (settings, references, links, integrations, issues, gates, namespaces, archive, details,
                      project_namespaces, features, issue_namespaces)
        for manifest in extensions:
            end = max(manifest)
            with self.subTest(end=end):
                applied = [[v, True, item["sha384"]] for v, item in sorted(manifest.items())]
                for other in (expected, *extensions):
                    self.assertIs(conversion.history(other, applied)["valid"], max(other) == end)
                self.assertFalse(conversion.history(manifest, rows)["valid"])
                self.assertEqual(conversion.boundaries(manifest), [
                    dict(version=n, source_present=True, version_allowed=n >= 403,
                         prefix=True if n >= 403 else None) for n in range(401, end+1)])
                self.assertFalse(conversion.history(manifest, [*applied[:-1], [end, False, applied[-1][-1]]])["valid"])
                reject_pair(manifest | {end: dict(manifest[end], sha384="0"*96)})
                reject_pair(manifest | {end: dict(manifest[end], source=f"migrations/{end:04d}_other.sql")})
                reject_pair(manifest | {end+1: manifest[end]})
                reject_pair({v: item for v, item in manifest.items() if v != end-1})
                self.assertFalse(conversion.history(manifest, [r for r in applied if r[0] != end-1])["valid"])

    def test_intact_history_does_not_make_a_later_schema_supported(self):
        for end in (284, 311, 315, 320, 321):
            self.assertTrue(conversion.history(*records(end))["valid"])
            self.assertIs(conversion.gate("version", end), end <= 320)
        self.assertFalse(conversion.gate("version", 283))

    def test_both_copies_missing_real_migration(self):
        for version in (42, 311, 315, 319):
            expected, rows = records()
            del expected[version]
            result = conversion.history(expected, [row for row in rows if row[0] != version])
            self.assertEqual(result["errors"], [])
            self.assertFalse(result["supported_prefix"])
            self.assertFalse(result["valid"])

    def test_wrong_bytes_failed_missing_and_unexpected(self):
        expected, rows = records(321)
        rows[0][2] = "f"*96
        rows[1][1] = False
        rows.pop(2)
        rows.append([322, True, "a"*96])
        result = conversion.history(expected, rows)
        self.assertFalse(result["valid"])
        self.assertEqual([(e["version"], e["problem"]) for e in result["errors"]],
                         [(1, "checksum"), (2, "failed"), (3, "missing"), (322, "unknown")])

    def test_malformed_records(self):
        expected, rows = records()
        for bad in ([True, True, "1"*96], [1, 1, "1"*96], [1, True, "bad"], [2, True, "0"*96]):
            with self.assertRaises(snapshot.CheckpointError):
                conversion.history(expected, [bad, *rows[1:]])
        with self.assertRaises(snapshot.CheckpointError):
            conversion.history(expected, rows[::-1])

    def test_mixed_d02_rejected_and_cached_summary_ignored(self):
        expected, rows = records()
        rows[-1][2] = "b"*96
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            meta = dict(candidate="1"*40, binary_sha256="b"*64, ce="a"*40)
            (folder/"comparison.json").write_bytes(ledger.encode(dict(
                metadata=dict(meta, driver_clean=True, driver="f"*40))))
            (folder/"migrations.json").write_bytes(ledger.encode(dict(
                rails_source={}, sqlx_expected=expected, sqlx_applied=rows, sqlx_errors=[])))
            result = conversion.d02_input(folder, meta, {}, expected)
            self.assertEqual(result["history"]["errors"][0]["problem"], "checksum")
            for key in meta:
                with self.assertRaises(snapshot.CheckpointError):
                    conversion.d02_input(folder, dict(meta, **{key: "mismatch"}), {}, expected)
            with self.assertRaises(snapshot.CheckpointError):
                conversion.d02_input(folder, meta, {"different": {}}, expected)

    def test_content_filters_and_missing_fixture(self):
        def query(sql):
            if sql.startswith("SELECT count"):
                return b"0"
            return b"t" if any(marker in sql for marker in (
                "resource_group_id IS NOT NULL", "migration_runs", "FROM public.application_settings",
                "FROM public.feature_gates", "public.namespace_settings", "public.compliance_management_frameworks",
                "public.namespace_details", "FROM public.namespaces WHERE default_branch_name IS NOT NULL")) else b"f"

        old = conversion.contents(query, 301)
        self.assertEqual(old["nonreplayable"], [])
        got = conversion.contents(query, 321)
        self.assertEqual(got["beyond_supported"], {"project_daily_fetches": 0})
        self.assertEqual(got["fixture_mismatches"], ["accounts", "projects", "wiki_commits", "wiki_edits"])
        self.assertEqual([(r["table"], r["column"]) for r in got["nonreplayable"]],
                         [("migration_runs", None), ("ci_jobs", "resource_group_id")])
        self.assertEqual(got["wiki_identity"], "not_checked")
        self.assertEqual(conversion.contents(query, 399)["nonreplayable"], got["nonreplayable"])
        self.assertEqual(conversion.contents(query, 400)["nonreplayable"], [
            *got["nonreplayable"], dict(version=400, table="namespaces", column="default_branch_name")])
        self.assertEqual(conversion.contents(query, 403), conversion.contents(query, 400))
        self.assertEqual(conversion.contents(query, 404)["nonreplayable"], [
            *conversion.contents(query, 403)["nonreplayable"], dict(version=404, table="application_settings", column=None)])
        self.assertEqual(conversion.contents(query, 409)["nonreplayable"], [
            *conversion.contents(query, 408)["nonreplayable"], dict(version=409, table="feature_gates", column=None)])
        self.assertEqual(conversion.contents(query, 410)["nonreplayable"], [
            *conversion.contents(query, 409)["nonreplayable"],
            dict(version=410, table="compliance_management_frameworks", column=None),
            dict(version=410, table="namespace_settings", column=None)])
        self.assertEqual(conversion.contents(query, 411), conversion.contents(query, 410))
        self.assertEqual(conversion.contents(query, 412)["nonreplayable"], [
            *conversion.contents(query, 411)["nonreplayable"], dict(version=412, table="namespace_details", column=None)])

        def blocked(end, marker, **mode):
            def probe(sql):
                if sql.startswith("SELECT count"):
                    return b"0"
                return b"t" if marker in sql else b"f"

            return conversion.contents(probe, end, **mode)["nonreplayable"]

        self.assertEqual(blocked(412, conversion.schema.PROJECT_NAMESPACES_VALID), [])
        for end in (413, 414, 415):
            self.assertEqual(blocked(end, conversion.schema.PROJECT_NAMESPACES_VALID), [
                dict(version=413, table="projects", column="project_namespace_id")])
        features_table = "to_regclass('public.features')"
        for end in (403, 413):
            self.assertEqual(blocked(end, features_table), [])
            self.assertEqual(blocked(end, features_table, fresh_native=True), [
                dict(version=414, table="features", column=None)])
        for end in (400, 414):
            self.assertEqual(blocked(end, features_table, fresh_native=True), [])
        self.assertEqual(blocked(413, "FROM public.features"), [])
        for end in (414, 415):
            self.assertEqual(blocked(end, "FROM public.features"), [
                dict(version=414, table="features", column=None)])
        issue_mismatch = [dict(version=415, table="issues", column="namespace_id")]
        self.assertEqual(blocked(414, conversion.schema.ISSUE_NAMESPACES_VALID), [])
        self.assertEqual(blocked(415, conversion.schema.ISSUE_NAMESPACES_VALID), issue_mismatch)
        issue_column = "attname='namespace_id'"
        self.assertEqual(blocked(414, issue_column), [])
        self.assertEqual(blocked(414, issue_column, fresh_native=True), issue_mismatch)
        self.assertEqual(blocked(415, issue_column, fresh_native=True), [])
        for end in (410, 411, 412, 413, 414, 415):
            clean = conversion.contents(lambda sql: b"0" if sql.startswith("SELECT count") else b"f", end)
            self.assertEqual(clean["nonreplayable"], [])
            self.assertEqual(clean["complete_shape"], "not_checked")
        for end in (406, 407, 408, 409, 410, 411, 412, 413, 414, 415):
            self.assertIn(dict(version=398, table="project_group_links", column=None),
                          conversion.contents(lambda sql: b"t" if "project_group_links" in sql else query(sql),
                                              end)["nonreplayable"])

    def test_failed_checks_are_not_driver_refusals(self):
        with patch.dict(conversion.GATES, {"reverse/schema.sh": "0"*64}):
            with self.assertRaises(snapshot.CheckpointError):
                conversion.gate("version", 320)
        with self.assertRaises(snapshot.CheckpointError):
            conversion.verify_binary(Path(__file__), "0"*64)

    def test_supported_source_still_requires_checkpoint(self):
        with tempfile.TemporaryDirectory() as folder:
            args = SimpleNamespace(binary=Path(__file__), candidate="a"*40, native=False,
                     binary_sha256=snapshot.digest(Path(__file__).read_bytes()), d02=folder, ce_source=folder)
            server = conversion.schema.ROOT / "server"
            head = conversion.schema.git(server, "rev-parse", "HEAD").decode().strip()
            current = conversion.schema.native_sources(head)
            for expected in (records()[0], current, *conversion.schema.PROJECT_PROFILES.values()):
                with (self.subTest(end=max(expected)),
                      patch.object(conversion.schema, "sources", return_value=(b"", {conversion.MARKER: {}}, expected)),
                      patch.object(conversion.schema, "git", return_value=b"a"*40),
                      patch.object(conversion, "verify_drivers", return_value="b"*40),
                      patch.object(conversion, "gate", return_value=True),
                      patch.object(conversion, "d02_input", return_value={"history": {"valid": True}}),
                      patch.object(conversion, "importer", return_value=True)):
                    result = conversion.preflight(args)
                    self.assertEqual(result["paired_prerequisites"], "needs_checkpoint")
                    self.assertEqual(set(result["execution"].values()), {"not_run"})
                    self.assertEqual(len(result["execution"]), 6)
                    self.assertEqual(result["forward"]["installed_marker"], "unknown")
                    self.assertIsNone(result["reverse"]["first_beyond_supported"])


if __name__ == "__main__":
    unittest.main()
