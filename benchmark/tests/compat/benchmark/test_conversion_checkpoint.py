"""D05 offline predicate controls. The manual command exercises the private database."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import conversion
import conversion_checkpoint as checkpoint
import snapshot

PINNED_COUNTS = ((400, 348), (403, 3), (404, 4), (405, 5), (406, 6), (407, 7), (408, 8), (409, 9), (410, 10), (411, 11), (412, 12), (413, 13), (414, 14), (415, 15))


def response(code, stdout=b"", stderr=b""):
    return SimpleNamespace(returncode=code, stdout=stdout, stderr=stderr)


class CheckpointControls(unittest.TestCase):
    def test_only_read_only_functions_selected(self):
        forward = checkpoint.script("forward.sh")
        self.assertIn("SELECT count(*) FROM issues", forward)
        self.assertIn('check_profile "11,12,13,14"', forward)
        for forbidden in ("forward_base", "initdb", "FORGE_BIN", "E8_SOURCE", "rotate-token"):
            self.assertNotIn(forbidden, forward)
        reverse = checkpoint.script("reverse/schema.sh")
        self.assertIn('check_schema "$@"', reverse)
        self.assertIn("e.slug='Guide'", reverse)
        with patch.dict(conversion.GATES, {"forward.sh": "1"*64}):
            with self.assertRaises(snapshot.CheckpointError):
                checkpoint.script("forward.sh")

    def test_supported_prefix_must_emit_the_exact_count(self):
        for version, count in ((320, 291), (399, 347), *PINNED_COUNTS):
            exact = f"{count}\n".encode()
            self.assertEqual(checkpoint.classify(response(0, exact), version, count), "accepted")
            for result in (response(0), response(0, f"{count - 1}\n".encode()), response(0, exact, b"error")):
                with self.assertRaises(snapshot.CheckpointError):
                    checkpoint.classify(result, version, count)

    def test_refusal_is_specific_to_the_selected_version(self):
        err = (b"Unsupported SQLx migration 321\nReverse conversion requires a complete SQLx "
               b"history ending at 284-311 or 315-320, or a pinned tree at 387, 395, 399, 400, 403, 404, 405, 406, 407, 408, 409, 410, 411, 412, 413, 414 or 415.\n")
        self.assertEqual(checkpoint.classify(response(1, stderr=err), 321, 292), "unsupported")
        self.assertEqual(checkpoint.classify(response(1, stderr=err.replace(b"321", b"401")), 401, 349), "unsupported")
        with self.assertRaises(snapshot.CheckpointError):
            checkpoint.classify(response(1, stderr=err), 320, 291)
        with self.assertRaises(snapshot.CheckpointError):
            checkpoint.classify(response(1, stderr=err.replace(b", 414 or 415", b" or 414")), 321, 292)
        branch = response(1, stderr=b"Cannot replay namespaces.default_branch_name on CE\n")
        for version, count in PINNED_COUNTS:
            self.assertEqual(checkpoint.classify(branch, version, count), "nonreplayable")
        with self.assertRaises(snapshot.CheckpointError):
            checkpoint.classify(branch, 399, 347)

    def test_sql_failure_never_counts_as_a_control_refusal(self):
        for version, count, error in ((399, 347, b"Unexpected namespaces.default_branch_name before SQLx 400\n"),
                                      (400, 348, b"Invalid SQLx 400 namespaces.default_branch_name column\n"),
                                      (405, 5, b"Invalid SQLx 405 project references\n"),
                                      (406, 6, b"Invalid SQLx 406 project references\n"),
                                      (407, 7, b"Invalid SQLx 407 project references\n"),
                                      (408, 8, b"Invalid SQLx 408 project references\n"),
                                      (409, 9, b"Invalid SQLx 409 feature_gates shape\n"),
                                      (410, 10, b"Invalid SQLx 410 namespaces.default_branch_name column\n"),
                                      (411, 11, b"Invalid SQLx 411 namespaces.default_branch_name column\n"),
                                      (412, 12, b"Invalid SQLx 412 namespace details\n"),
                                      (412, 12, b"Missing SQLx 412 namespace details\n"),
                                      (413, 13, b"Invalid SQLx 413 project namespaces\n"),
                                      (413, 13, b"Inconsistent SQLx 413 project namespace\n"),
                                      (413, 13, b"Unexpected features before SQLx 414\n"),
                                      (414, 14, b"Invalid SQLx 414 features shape\n"),
                                      (414, 14, b"Unexpected issue namespaces before SQLx 415\n"),
                                      (415, 15, b"Invalid SQLx 415 issue namespaces\n"),
                                      (415, 15, b"Inconsistent SQLx 415 issue namespace\n")):
            with self.assertRaises(snapshot.CheckpointError):
                checkpoint.classify(response(1, stderr=error), version, count)
        for result in (response(1, stderr=b"ERROR: relation does not exist\n"),
                       response(1, stderr=b"ERROR: missing column\nCannot replay migration state on CE\n"),
                       response(127), response(1)):
            with self.assertRaises(snapshot.CheckpointError):
                checkpoint.classify(result, 320, 291)
        with (patch.object(checkpoint, "checkpoint", return_value={}),
              patch.object(snapshot, "sql", return_value=b"20261112221109\n"),
              patch.object(checkpoint, "invoke", return_value=response(1, stderr=b"ERROR: missing table"))):
            with self.assertRaises(snapshot.CheckpointError):
                checkpoint.forward({}, "baseline")

    def test_writable_session_rejected_before_script(self):
        with patch.object(snapshot, "sql", return_value=b"off\n"):
            with self.assertRaises(snapshot.CheckpointError):
                checkpoint.invoke({}, "forward.sh")

    def test_projection_is_separate_from_applied_history(self):
        expected = {number: {"sha384": f"{number:096x}"} for number in (310, 311, 315, 320)}
        sql = checkpoint.projection(expected, 311, "a"*40, "baseline")
        self.assertIn("CREATE VIEW _sqlx_migrations", sql)
        self.assertNotIn("ci_pipelines", sql)
        self.assertNotIn("wiki_edits", sql)
        for control in ("baseline", "gap", "checksum", "wiki", "name", "migration_runs"):
            sql = checkpoint.projection(expected, 320, "a"*40, control)
            self.assertNotRegex(sql, "UPDATE |DELETE |ALTER |INSERT INTO _sqlx")
            for value, expected_control in (("0"*96, "checksum"), ("'Drift'", "wiki")):
                if control == expected_control:
                    self.assertIn(value, sql)
                else:
                    self.assertNotIn(value, sql)
            if control == "gap":
                self.assertNotIn("(310,true", sql)
            else:
                self.assertIn("(310,true", sql)
        self.assertEqual(expected[310]["sha384"], f"{310:096x}")

    def test_forward_marker_and_release_links_are_independent(self):
        baseline = checkpoint.forward_sql("baseline")
        self.assertIn(conversion.MARKER, baseline)
        self.assertNotIn(conversion.MARKER, checkpoint.forward_sql("marker"))
        changed = checkpoint.forward_sql("release_links")
        self.assertIn(conversion.MARKER, changed)
        self.assertNotEqual(baseline, changed)
        with self.assertRaises(snapshot.CheckpointError):
            checkpoint.forward_sql("unrecognized")

    def test_first_unsupported_object_is_read_from_source(self):
        with tempfile.TemporaryDirectory() as path:
            folder = Path(path)
            expected = {321: {"source": "migrations/0321_project_daily_fetches.sql"}}
            source = folder / "0321_project_daily_fetches.sql"
            source.write_bytes(b"CREATE TABLE project_daily_fetches (\n")
            self.assertEqual(checkpoint.first_unsupported(expected, folder)["created_tables"],
                             ["project_daily_fetches"])
            source.write_bytes(b"CREATE TABLE unrelated (\n")
            with self.assertRaises(snapshot.CheckpointError):
                checkpoint.first_unsupported(expected, folder)

    def test_missing_or_changed_control_prevents_acceptance(self):
        forward = [dict(control=name, marker_matches=name != "marker",
                        profile_matches=name != "release_links")
                   for name in ("baseline", "marker", "release_links")]
        reverse = [dict(version=v, control="baseline", gate=gate, history={"valid": True})
                   for v, gate in ((311, "accepted"), (315, "accepted"), (320, "accepted"),
                                   (321, "unsupported"), (383, "unsupported"))]
        reverse.extend(dict(version=320, control=name, gate=gate, history={"valid": gate != "history"})
                       for name, gate in (("checksum", "history"), ("gap", "history"), ("wiki", "wiki"),
                                          ("name", "nonreplayable"), ("migration_runs", "migration_runs")))
        self.assertTrue(checkpoint.controls(forward, reverse, 383))
        self.assertFalse(checkpoint.controls(forward, reverse[:-1], 383))
        self.assertFalse(checkpoint.controls(forward[1:], reverse, 383))
        self.assertFalse(checkpoint.controls(forward, reverse, 388))
        for pinned in conversion.PINNED:
            reverse[4]["version"] = pinned
            self.assertFalse(checkpoint.controls(forward, reverse, pinned))
        reverse[4]["version"] = 383
        reverse[-1]["gate"] = "accepted"
        self.assertFalse(checkpoint.controls(forward, reverse, 383))

    def test_fresh_baseline_requires_complete_checkpoint_before_lab(self):
        for expected in conversion.schema.PROJECT_PROFILES.values():
            with (self.subTest(end=max(expected)), patch.object(checkpoint, "sources", return_value=expected),
                  patch.object(conversion, "gate", return_value=True),
                  patch.object(snapshot, "cluster") as cluster):
                with self.assertRaisesRegex(snapshot.CheckpointError, "complete checkpoint"):
                    checkpoint.run("a"*40)
                cluster.assert_not_called()


if __name__ == "__main__":
    unittest.main()
