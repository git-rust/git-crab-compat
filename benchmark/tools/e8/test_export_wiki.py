"""Compare both manual wiki commands without starting Git or an HTTP service."""
from contextlib import redirect_stdout
import csv
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
TESTS = HERE.parents[1] / "server/tests"
ORIGINAL = TESTS / "compat/export_wiki.py"
COMPANION = HERE / "export_wiki.py"
BASE = "https://wiki.invalid"


class WikiExport(unittest.TestCase):
    def test_server_registration_and_cli(self):
        with (TESTS / "scenarios.tsv").open() as source:
            rows = [row for row in csv.DictReader(source, delimiter="\t") if row["name"] == "compat.export_wiki"]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["tier"], rows[0]["source"], rows[0]["arguments"]),
                         ("manual", "tests/compat/export_wiki.py", "--base <base> --output <output>"))

        def help_text(script):
            return subprocess.check_output([sys.executable, "-B", script, "--help"], env={}, timeout=10)

        self.assertEqual(help_text(ORIGINAL), help_text(COMPANION))

    def capture(self, script, *, pending=False):
        project = dict(id=42, wiki_enabled=True, wiki_access_level="private", visibility="private",
                       http_url_to_repo=BASE + "/demo.git")
        calls = []
        revisions = iter(["a" * 40, "b" * 40, "c" * 40])
        polls = 0

        def api(base, token, path, method, body):
            nonlocal polls
            self.assertEqual((base, token), (BASE, "synthetic"))
            calls.append((method, path, body))
            if path == "/projects":
                return 201, {"id": 42}
            if path == "/projects/42":
                return 200, project
            if path.startswith("/projects/42/wikis"):
                return (201 if method == "POST" else 200), body
            self.assertEqual(path, "/projects/42/export")
            if method == "POST":
                return 202, None
            polls += 1
            return 200, {"export_status": "started" if pending or polls == 1 else "finished"}

        def git(env, *args, credentials):
            self.assertEqual(args, ("ls-remote", BASE + "/demo.wiki.git", "refs/heads/main"))
            return subprocess.CompletedProcess(args, 0, stdout=(next(revisions) + "\trefs/heads/main\n").encode())

        def download(req, timeout):
            self.assertEqual((req.full_url, timeout), (BASE + "/api/v4/projects/42/export/download", 30))
            self.assertEqual(req.get_header("Private-token"), "synthetic")
            return io.BytesIO(b"\x1f\x8b\x00fixture\xff")

        with tempfile.TemporaryDirectory() as work, patch.object(sys, "path", [str(ORIGINAL.parent), *sys.path]):
            import run

            out = Path(work) / "export"
            log = io.StringIO()
            with (patch.dict(os.environ, {"QA_USERNAME": "fixture", "QA_TOKEN": "synthetic"}, clear=True),
                  patch.object(sys, "argv", [str(script), "--base", BASE + "/", "--output", str(out)]),
                  patch.object(run, "api", api), patch.object(run.smoke, "git", git),
                  patch("urllib.request.urlopen", download), patch("secrets.token_hex", return_value="12345678"),
                  patch("time.sleep") as sleep, redirect_stdout(log)):
                if pending:
                    with self.assertRaisesRegex(TimeoutError, "CE export"):
                        runpy.run_path(str(script), run_name="__main__")
                    self.assertEqual(polls, 150)
                    self.assertFalse((out / "source.tar.gz").exists())
                else:
                    runpy.run_path(str(script), run_name="__main__")
                    sleep.assert_called_once_with(0.5)
            return calls, log.getvalue(), {path.name: path.read_bytes() for path in out.iterdir()}

    def test_fixture_matches_server_byte_for_byte(self):
        reference = self.capture(ORIGINAL)
        calls, log, files = reference
        self.assertEqual(calls[4][:2], ("PUT", "/projects/42/wikis/Docs%2FFirst-guide"))
        self.assertEqual(log, "Downloaded export 42 3 wiki commits\n")
        self.assertEqual(set(files), {"project-api.json", "versions.json", "source.tar.gz"})
        self.assertEqual([row["sha"] for row in json.loads(files["versions.json"])], [c * 40 for c in "abc"])
        self.assertEqual(self.capture(COMPANION), reference)

    def test_unfinished_export_keeps_deadline_and_partial_evidence(self):
        self.assertEqual(self.capture(ORIGINAL, pending=True), self.capture(COMPANION, pending=True))
