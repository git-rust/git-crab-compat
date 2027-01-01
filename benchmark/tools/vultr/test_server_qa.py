"""Exercise the server script selection without a database, build or cloud host."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
PREPARE = "prepare-ce-qa.sh"
SMOKE = ["test-ce-import.py", "test-ce-ci-history.py", "test-rollback-evidence.py"]
PAIRED = ["ce_import.py", "ce_external_review.py", "ce_ci_history.py", "test-ce-rollback.py"]


class ServerQA(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.checkout = self.root / "server checkout"
        self.checkout.mkdir()
        (self.root / "server").symlink_to(self.checkout)
        (self.root / "bash").symlink_to("/bin/bash")
        (self.root / "python3").symlink_to(sys.executable)

    def layout(self, folder):
        path = self.checkout / folder
        path.mkdir()
        (path / PREPARE).write_text("""
set -eu
[[ $GITHUB_SHA == "$SERVER_SHA" && $GITHUB_WORKSPACE == "$PWD" ]]
[[ $RUNNER_TEMP == "$LAB/clients" && $QA_BROWSER == chrome ]]
echo "$0 $*"
""")
        for script in SMOKE + PAIRED:
            (path / script).write_text("""
import os
import sys
assert sys.dont_write_bytecode
assert os.getenv("GITHUB_SHA") == os.environ["SERVER_SHA"]
assert os.getenv("GITHUB_WORKSPACE") == os.getcwd()
assert os.getenv("CARGO_TARGET_DIR") == os.getcwd() + "/target"
print(" ".join(sys.argv))
""")
        return path

    def invoke(self, mode="full"):
        return subprocess.run(["/bin/bash", "-euc", """
stage() { :; }
initdb() { :; }
cargo() { :; }
source "$1"
if [[ $MODE == full ]]; then bench_prepare_qa "$LAB/clients"; fi
bench_server_qa
""", "fixture", HERE / "server-qa.sh"], cwd=self.root, timeout=10,
                              env=dict(MODE=mode, SERVER_SHA="a" * 40, LAB=str(self.root), PATH=str(self.root)),
                              capture_output=True, text=True)

    def test_existing_and_relocated_checkout_use_one_directory(self):
        for folder in ("deploy", "qa"):
            with self.subTest(folder=folder):
                self.layout(folder)
                result = self.invoke()
                self.assertEqual(result.returncode, 0, result.stderr)
                scripts = [PREPARE + " native", *SMOKE, *PAIRED[:-1],
                           "test-ce-rollback.py baseline", "test-ce-rollback.py expanded"]
                self.assertEqual(result.stdout.splitlines(), [f"{folder}/{script}" for script in scripts])

    def test_incomplete_qa_does_not_fall_back_to_deploy(self):
        self.layout("deploy")
        path = self.layout("qa")
        (path / "ce_import.py").unlink()
        result = self.invoke()
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("deploy/", result.stdout)
        self.assertIn("qa/ce_import.py", result.stderr)

    def test_release_compatibility_uses_only_relocated_checks(self):
        path = self.layout("qa")
        (path / PREPARE).unlink()
        result = self.invoke("compatibility")
        self.assertEqual(result.returncode, 0, result.stderr)
        scripts = [*SMOKE, *PAIRED[:-1], "test-ce-rollback.py baseline", "test-ce-rollback.py expanded"]
        self.assertEqual(result.stdout.splitlines(), [f"qa/{script}" for script in scripts])

    def test_smoke_needs_only_smoke_scripts(self):
        path = self.layout("qa")
        for name in [PREPARE, *PAIRED]:
            (path / name).unlink()
        result = self.invoke("smoke")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [f"qa/{script}" for script in SMOKE])
