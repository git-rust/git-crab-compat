import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


SSH = r"""#!/bin/bash
printf '%s\n' "$@" >> ssh-args
echo mock-private-output >&2
case ${!#} in
    true|*cloud-init*) ;;
    *systemd-run*)
        if [[ -n $EARLY_EXIT ]]; then exit "$EARLY_EXIT"; fi
        if [[ $MODE == preflight ]]; then
            printf 'cgroup\npreflight\ncompleted\n' > progress
            exit 0
        fi
        printf 'cgroup\nclients\n' > progress
        if [[ $MODE == performance ]]; then exit 130; fi
        printf 'smoke\ncompleted\n' >> progress ;;
    */gc-run/stages*)
        [[ ${!#} == *"head -c 1024 /var/tmp/gc-run/stages"* ]] || exit 99
        if [[ $FAILED_READ == True ]]; then printf 'cgroup\n'; exit 255; fi
        head -c 1024 progress ;;
    */gc-run/preflight.json*)
        [[ ${!#} == *"head -c 65536 /var/tmp/gc-run/preflight.json"* ]] || exit 99
        printf '{"private":"mock-private-evidence"}\n'
        [[ $FAILED_REPORT != True ]] ;;
    */gc-run/preflight-stage*) printf '%s\n' "$FAILED_STAGE" ;;
    */gc-run/paired*|*report.json*) echo attempted > collect; exit 1 ;;
    *'runuser -u bench -- tar'*) tar -tf - > delivered ;;
    *bash*|*tar*) cat >/dev/null ;;
    *) exit 99 ;;
esac
"""


class Remote(unittest.TestCase):
    def exercise(self, mode, status, *, missing=None, early_exit="", failed_read=False,
                 failed_report=False, failed_stage="", expected_stage=None, second_manifest_entry=False,
                 wrong_candidate=False, revisions=None):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            tools = Path(__file__).resolve().parents[1]
            if mode == "preflight":
                local = root / "tools/vultr"
                local.mkdir(parents=True)
                for name in ("remote.sh", "host.sh", "install.sh", "preflight.py"):
                    (local / name).symlink_to(tools / "vultr" / name)
                (local / "report.py").write_text(
                    "import json, os, sys\nfrom pathlib import Path\n"
                    "Path('benchmark.json').write_text(json.dumps({'status': int(sys.argv[1]), 'digest': sys.argv[2]}))\n"
                    "Path(os.environ['GITHUB_STEP_SUMMARY']).touch()\n"
                )
            else:
                (root / "tools").symlink_to(tools)
            # Use a closed PATH so a missing stub can never fall back to a real SSH client.
            for name in ("bash", "python3", "grep", "cat", "cut", "sha256sum", "tar", "head"):
                (root / name).symlink_to(shutil.which(name))
            for name, script in [("ssh", SSH), ("git", '#!/bin/bash\necho "$CHECKOUT_SHA"\n')]:
                (root / name).write_text(script)
                (root / name).chmod(0o700)
            base = root / "vultr"
            base.mkdir()
            host = "192.0.2.1 ssh-ed25519 mock\n"
            for name, data in {"ip": "192.0.2.1\n", "known_hosts": host, "client": "mock-key"}.items():
                if name != missing:
                    (base / name).write_text(data)
            if mode in ("performance", "preflight"):
                release = root / "target/release"
                (release / "examples").mkdir(parents=True)
                for name in ("forge-server", "examples/e7", "examples/e8", "examples/e8_ci"):
                    (release / name).write_bytes(b"fixture")
                (release / "forge-server").chmod(0o700)
                digest = hashlib.sha256(b"fixture").hexdigest()
                manifest = f"{digest}  target/release/forge-server\n"
                if second_manifest_entry:
                    manifest += f"{digest}  target/release/examples/e7\n"
                (root / "candidate.sha256").write_text(manifest)
            summary = root / "summary"
            env = dict(PATH=work, EARLY_EXIT=str(early_exit), FAILED_READ=str(failed_read),
                       FAILED_REPORT=str(failed_report), FAILED_STAGE=failed_stage, RUNNER_TEMP=work,
                       MODE=mode, GITHUB_STEP_SUMMARY=str(summary),
                       GITHUB_REF="refs/heads/main", GITHUB_EVENT_NAME="workflow_dispatch",
                       CHECKOUT_SHA="a" * 40, GITHUB_SHA="a" * 40, SERVER_SHA="d" * 40,
                       CANDIDATE_SHA=("d" if mode in ("smoke", "preflight") and not wrong_candidate else "b") * 40)
            env.update(revisions or {})
            run = subprocess.run(["bash", "tools/vultr/remote.sh"], cwd=root, env=env,
                                 capture_output=True, text=True, timeout=10)
            self.assertEqual(run.returncode, status, run.stderr)
            if missing or second_manifest_entry or wrong_candidate or (revisions and status):
                self.assertFalse((root / "ssh-args").exists())
                self.assertFalse((root / "benchmark.json").exists())
                return None
            if early_exit != "" or failed_read:
                self.assertEqual((base / "stages").read_bytes(), b"")
            args = (root / "ssh-args").read_text().splitlines()
            for value in (str(base / "client"), "StrictHostKeyChecking=yes", "GlobalKnownHostsFile=/dev/null",
                          f"UserKnownHostsFile={base}/known_hosts", "HostKeyAlgorithms=ssh-ed25519", "root@192.0.2.1"):
                self.assertIn(value, args)
            self.assertEqual((base / "known_hosts").read_text(), host)
            self.assertTrue(any("/bin/bash tools/vultr/run.sh" in arg for arg in args))
            self.assertIn(f"cat > /root/host.sh && bash /root/host.sh {env['CHECKOUT_SHA']} "
                          f"{env['SERVER_SHA']} {env['CANDIDATE_SHA']}", args)
            systemd = next(arg for arg in args if "systemd-run" in arg)
            self.assertIn("--working-directory=/opt/git-crab-compat/benchmark", systemd)
            self.assertIn("--setenv=GITHUB_SHA=" + env["CHECKOUT_SHA"], systemd)
            self.assertIn("--setenv=SERVER_SHA=" + env["SERVER_SHA"], systemd)
            self.assertNotIn("VULTR_API_KEY", systemd)
            self.assertFalse((root / "collect").exists())
            report = (root / "benchmark.json").read_text()
            self.assertIn("mock-private-output", (base / "ssh.log").read_text())
            self.assertNotIn("mock-private-output", run.stdout + run.stderr + report + summary.read_text())
            if mode == "preflight":
                self.assertEqual((root / "delivered").read_text().splitlines(), ["forge-server"])
                self.assertEqual(json.loads(report), {"status": status, "digest": digest})
                raw = (base / "results").read_text()
                self.assertEqual(raw, "" if failed_report else '{"private":"mock-private-evidence"}\n')
                public = run.stdout + run.stderr + report + summary.read_text()
                self.assertNotIn("mock-private-evidence", public)
                diagnostics = [line for line in run.stderr.splitlines() if line.startswith("Preflight stopped at ")]
                expected = [f"Preflight stopped at {expected_stage}."] if expected_stage else []
                self.assertEqual(diagnostics, expected)
                if failed_stage and expected_stage is None:
                    self.assertNotIn(failed_stage, public)
            return json.loads(report)

    def test_missing_provisioning_files_stop_before_ssh(self):
        for name in ("ip", "known_hosts", "client"):
            with self.subTest(name):
                self.exercise("smoke", 1, missing=name)

    def test_smoke(self):
        report = self.exercise("smoke", 0)
        self.assertEqual(report["revision"], "a" * 40)
        self.assertEqual(report["server_revision"], "d" * 40)
        self.assertEqual(report["ce_version"], "19.6.2")
        self.assertTrue(report["workload_passed"])
        self.assertEqual(report["last_stage"], "completed")

    def test_release_uses_benchmark_checkout_for_host_vm_and_report(self):
        release = dict(GITHUB_REPOSITORY="git-rust/git-crab", GITHUB_SHA="d" * 40, DRIVER_SHA="a" * 40)
        report = self.exercise("smoke", 0, revisions=release)
        self.assertEqual(report["revision"], "a" * 40)
        self.assertEqual(report["server_checkout_revision"], "d" * 40)
        self.assertEqual(report["server_revision"], "d" * 40)

    def test_release_rejects_unbound_revisions_before_ssh(self):
        release = dict(GITHUB_REPOSITORY="git-rust/git-crab", GITHUB_SHA="d" * 40)
        self.exercise("smoke", 1, revisions=release | {"CHECKOUT_SHA": "d" * 40})
        for change in (dict(DRIVER_SHA=""), dict(DRIVER_SHA="a" * 39, CHECKOUT_SHA="a" * 39),
                       dict(DRIVER_SHA="b" * 40), dict(GITHUB_SHA="x", SERVER_SHA="x", CANDIDATE_SHA="x"),
                       dict(GITHUB_SHA="a" * 40), dict(SERVER_SHA="c" * 40), dict(CANDIDATE_SHA="b" * 40)):
            with self.subTest(change=change):
                self.exercise("smoke", 1, revisions=release | {"DRIVER_SHA": "a" * 40} | change)

    def test_no_stage_file_cannot_pass_or_hide_workload_exit(self):
        for early_exit, status in ((42, 42), (0, 1)):
            with self.subTest(early_exit=early_exit):
                report = self.exercise("smoke", status, early_exit=early_exit)
                self.assertFalse(report["workload_passed"])
                self.assertEqual(report["last_stage"], "unavailable")
                self.assertEqual(report["checks"], dict.fromkeys(("cgroup", "clients", "smoke"), "missing"))

    def test_partial_stage_read_cannot_identify_failed_stage(self):
        report = self.exercise("performance", 130, failed_read=True)
        self.assertFalse(report["workload_passed"])
        self.assertEqual(report["last_stage"], "unavailable")
        self.assertEqual(set(report["checks"].values()), {"missing"})

    def test_interrupted_clients_skip_result_collection(self):
        report = self.exercise("performance", 130)
        self.assertFalse(report["workload_passed"])
        self.assertEqual(report["last_stage"], "clients")
        self.assertEqual(report["checks"]["clients"], "failed")
        self.assertEqual(report["checks"]["paired"], "skipped")
        self.assertNotIn("e8", report)

    def test_preflight_sends_only_the_verified_server_and_collects_private_evidence(self):
        self.exercise("preflight", 0)

    def test_preflight_rejects_candidate_mismatch_and_extra_manifest_entry_before_ssh(self):
        self.exercise("preflight", 1, wrong_candidate=True)
        self.exercise("preflight", 1, second_manifest_entry=True)

    def test_preflight_missing_or_partial_evidence_fails_with_only_allowlisted_stage(self):
        self.exercise("preflight", 1, failed_report=True, failed_stage="provision-forge",
                      expected_stage="provision-forge")
        self.exercise("preflight", 42, failed_report=True, failed_stage="unsafe-stage", early_exit=42)

    def test_preflight_accepts_only_exact_stage_and_reason(self):
        for value, expected in (
            ("prepare:docker_pull", "prepare:docker_pull"),
            ("observe-ce:observe_storage", "observe-ce:observe_storage"),
            ("prepare:private text", None),
            ("prepare:docker_pull_extra", None),
            ("prepare-extra:docker_pull", None),
            ("prepare:docker_pull\n", None),
        ):
            with self.subTest(value=value):
                self.exercise("preflight", 42, failed_report=True, failed_stage=value,
                              expected_stage=expected, early_exit=42)


if __name__ == "__main__":
    unittest.main()
