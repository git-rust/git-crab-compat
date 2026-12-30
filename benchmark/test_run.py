"""Exercise the launcher from outside a prepared companion checkout."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class Run(unittest.TestCase):
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.root = Path(private.name).resolve()
        self.server = self.root / "GitCrab checkout"
        self.bench = self.server / "tools/ce/benchmark"
        self.bench.mkdir(parents=True)
        self.run = self.bench / "run"
        shutil.copy(Path(__file__).with_name("run"), self.run)
        for directory in ("src", "frontend", "migrations", "scripts", "tests/fixtures", "tests/visual",
                          "tests/compat", "tools/ce/qa", "tools/ce/migration", "tools/ce/api", "tools/ce/gitaly"):
            (self.server / directory).mkdir(parents=True)
        for name in (
            "Cargo.toml", "tests/smoke.py", "tests/v4.py", "tests/import_repo.py", "tests/issues.py",
            "tests/issue_metadata.py", "tests/milestones.py", "tests/review_api.py", "tests/review_metadata.py",
            "tests/compat/route_inventory.py", "tests/compat/rest_contract_catalog.py", "tests/compat/public_tracking.py",
            "tests/compat/graphql_catalog.cjs", "tests/compat/forge_introspection.graphql",
            "tests/compat/graphql_introspection.graphql",
        ):
            (self.server / name).touch()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "E8_LAB": "preserved"}
        self.executable(self.bin / "git", """
            if [ "$1" = -C ]; then
                cd "$2" || exit 1
                shift 2
            fi
            case "$*" in
                "rev-parse --show-toplevel") pwd -P ;;
                "rev-parse HEAD")
                    if test -d tools/ce/benchmark; then printf '%040d\n' 1; else printf '%040d\n' 2; fi ;;
                *) exit 3 ;;
            esac
        """)

    def executable(self, path, body):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o700)

    def invoke(self, *args, code=0):
        result = subprocess.run([self.run, *args], cwd=self.root, env=self.env,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, code, result.stderr)
        return result.stdout

    def test_prepare_twice_in_server_submodule(self):
        for _ in range(2):
            output = self.invoke("prepare", self.server)
            self.assertIn(f"{1:040d}", output)
            self.assertIn(f"{2:040d}", output)
        self.assertEqual((self.bench / "server").resolve(), self.server)
        for link in ("src", "frontend", "migrations", "scripts", "tests/fixtures",
                     "tests/compat/graphql_catalog.cjs", "tests/compat/route_inventory.py",
                     "tests/compat/forge_introspection.graphql", "tests/smoke.py", "tests/visual", "tools/ce/qa", "tools/ce/migration"):
            self.assertEqual((self.bench / link).resolve(strict=True), self.server / link)
        self.assertFalse((self.bench / "tools/ce").is_symlink())

    def test_prepare_links_relocated_frontend_for_graphql_examples(self):
        frontend = self.server / "tools/frontend"
        (self.server / "frontend").rename(frontend)
        query = Path("vendor/gitlab/projects/commits/graphql/queries/commit_details.query.graphql")
        (frontend / query).parent.mkdir(parents=True)
        (frontend / query).write_text("query { __typename }")
        for _ in range(2):
            self.invoke("prepare", self.server)
            self.assertEqual((self.bench / "frontend").readlink(), frontend)
            self.assertEqual((self.bench / "frontend" / query).read_text(), "query { __typename }")

    def test_separate_companion_prefers_tools_over_leftover_frontend(self):
        companion = self.root / "Separate companion"
        self.bench.parent.rename(companion)
        self.bench = companion / "benchmark"
        self.run = self.bench / "run"
        (self.server / "tools/frontend").mkdir()
        self.invoke("prepare", self.server)
        self.assertEqual((self.bench / "frontend").readlink(), self.server / "tools/frontend")
        self.assertEqual((self.bench / "tools/ce/qa").readlink(), companion / "qa")

    def test_missing_frontend_directory_leaves_checkout_unprepared(self):
        (self.server / "frontend").rmdir()
        (self.server / "frontend").touch()
        self.invoke("prepare", self.server, code=2)
        self.assertFalse((self.bench / "server").is_symlink())

    def test_reject_relative_missing_and_conflicting_targets_before_linking(self):
        self.invoke("prepare", self.server.name, code=2)
        self.invoke("prepare", self.root / "absent", code=2)
        (self.bench / "scripts").write_text("keep")
        self.invoke("prepare", self.server, code=2)
        self.assertEqual((self.bench / "scripts").read_text(), "keep")
        self.assertFalse((self.bench / "server").is_symlink())

    def test_reject_symlink_parent_and_dangling_link(self):
        outside = self.root / "outside"
        outside.mkdir()
        (self.bench / "tests").symlink_to(outside)
        self.invoke("prepare", self.server, code=2)
        self.assertEqual(list(outside.iterdir()), [])
        (self.bench / "tests").unlink()
        (self.bench / "src").symlink_to(outside / "missing")
        self.invoke("prepare", self.server, code=2)
        self.assertEqual((self.bench / "src").readlink(), outside / "missing")

    def test_forward_commands_from_benchmark_with_overrides(self):
        self.invoke("prepare", self.server)
        self.env.update(CARGO_TARGET_DIR="build area", E7_EXE="chosen")
        recorder = """
            pwd -P
            printf '%s\\n' "$E8_LAB" "$E7_EXE" "$E8_FORGE_SHA" "$E8_DRIVER_SHA" "$E8_CI_EXE" "$@"
            exit 17
        """
        for cmd in ("bash", "cargo"):
            self.executable(self.bin / cmd, recorder)
        self.executable(self.bench / "build area/debug/examples/e8", recorder)
        for name in ("report.py", "tools/e8/capacity.py"):
            script = self.bench / name
            script.parent.mkdir(parents=True, exist_ok=True)
            script.write_text("import sys\nprint(sys.dont_write_bytecode, *sys.argv)\n")
        for command, args in (
            ("schema", ["tools/e8/paired.sh", "--check-candidate"]),
            ("compare", ["tools/e8/paired.sh", "--from-checkpoint"]),
            ("workload", ["tools/e7/run.sh"]),
            ("replay", ["tools/e8/replay.sh", "read", "a file"]),
            ("inventory", ["--inventory"]),
            ("build", ["build", "--locked", "--examples"]),
        ):
            extra = args[1:] if command in ("compare", "replay") else []
            output = self.invoke(command, *extra, code=17)
            self.assertEqual(output.splitlines(), [
                str(self.bench), "preserved", "chosen", f"{1:040d}", f"{2:040d}",
                str(self.bench / "build area/debug/examples/e8_ci"), *args,
            ])
        for command, name in (("report", "report.py"), ("performance", "tools/e8/capacity.py")):
            self.assertEqual(self.invoke(command, "--details").strip(), f"True {name} --details")

    def test_absolute_target_and_explicit_revisions(self):
        self.invoke("prepare", self.server)
        target = self.root / "shared outputs"
        self.env.update(CARGO_TARGET_DIR=str(target), E8_FORGE_SHA="a" * 40, E8_DRIVER_SHA="b" * 40)
        self.executable(target / "debug/examples/e8", 'echo "$E8_FORGE_SHA $E8_DRIVER_SHA $1"')
        self.assertEqual(self.invoke("inventory").split(), ["a" * 40, "b" * 40, "--inventory"])

    def test_report_before_prepare_keeps_caller_directory(self):
        (self.bench / "report.py").write_text(
            "import os, sys\nprint(os.environ['BENCHMARK_CALLER_DIR'], *sys.argv[1:])\n"
        )
        self.assertEqual(self.invoke("report", "--input", "own report").strip(),
                         f"{self.root} --input own report")

    def test_usage_and_no_cloud_dispatch(self):
        self.assertIn("prepare", self.invoke("--help"))
        self.invoke("unknown", code=2)
        self.assertIn("No resources created", self.invoke("vultr"))
        self.invoke("vultr", "apply", code=2)
        self.invoke("inventory", code=2)


if __name__ == "__main__":
    unittest.main()
