"""Offline checks for the single-use GitLab adapter lab."""
import hashlib
import json
import signal
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from gitaly import adapter_lab as lab

CID = "a" * 64
FIXTURE = {"first": "@hashed/ab/cd/abcd" + "1" * 60 + ".git",
           "second": "@hashed/ef/01/ef01" + "2" * 60 + ".git",
           "owner": "synthetic12", "peer": "peer34", "project": "synthetic12/adapter-lab", "id": 7}
EXPECTED = lab.lab_checks.EXPECTED.copy()


class AdapterLab(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.target = self.root / "debug"
        self.target.mkdir()
        self.hashes = {}
        for name in ("forge-gitaly", "libforge_ce_work_items.so"):
            binary = self.target / name
            data = b"\x7fELF\x02\x01\x01" + bytes(9) + b"\x03\x00\x3e\x00" + bytes(44) + name.encode()
            binary.write_bytes(data)
            binary.chmod(0o755)
            self.hashes[name] = hashlib.sha256(data).hexdigest()
        self.source = self.root / "lab_fixture.rb"
        self.source.write_bytes(b"synthetic")
        self.enterContext(patch.object(lab, "HERE", self.root))
        self.enterContext(patch.object(lab.platform, "system", return_value="Linux"))
        self.machine = self.enterContext(patch.object(lab.platform, "machine", return_value="x86_64"))
        self.enterContext(patch.object(lab.runtime, "docker", self.docker))
        self.ready = self.enterContext(patch.object(lab.runtime, "wait_ready"))
        self.exercise = self.enterContext(patch.object(lab.lab_checks, "exercise", return_value=EXPECTED.copy()))
        self.image_id = lab.runtime.IMAGE_ID
        self.fixture = json.dumps(FIXTURE)
        self.network = "none"
        self.state = "start1"
        self.owner = ""
        self.calls = []
        self.failure = None
        self.fixture_failure = None

    def docker(self, *args, **kwargs):
        self.calls.append(args)
        if args[0] == "create":
            self.owner = CID
            self.label = args[args.index("--label") + 1]
            self.inputs = Path(args[args.index("--mount") + 1].split("src=")[1].split(",")[0])
            self.files = {p.name: (p.read_bytes(), p.stat().st_mode & 0o777) for p in self.inputs.iterdir()}
        if args[0] == self.failure:
            raise RuntimeError("private")
        if args[0] == "exec" and self.fixture_failure:
            if self.fixture_failure in kwargs.get("failure_codes", ()):
                raise RuntimeError(self.fixture_failure)
            raise RuntimeError("docker_exec")
        if args[0] == "ps":
            self.assertIn(args[-1], ("label=" + self.label, "id=" + CID))
            return self.owner
        if args[0] == "inspect":
            self.assertEqual(args[-1], CID)
            return f"{CID} true {self.state} {self.label.split('=')[1]} {self.network}"
        if args[0] == "rm":
            self.assertEqual(args, ("rm", "-fv", CID))
            self.assertEqual(self.stdout.getvalue(), "")
            self.owner = ""
            return CID
        return {"pull": "", "image": self.image_id, "create": CID, "start": CID, "exec": self.fixture}[args[0]]

    def invoke(self, *args):
        self.stdout, stderr = StringIO(), StringIO()
        with redirect_stdout(self.stdout), redirect_stderr(stderr):
            code = lab.main(list(args))
        return code, self.stdout.getvalue(), stderr.getvalue()

    def failure_at(self, stage):
        code, out, err = self.invoke(str(self.target))
        self.assertNotEqual(code, 0)
        self.assertEqual(out, "")
        self.assertEqual(err, stage + "\n")

    def test_only_owned_isolated_ce_and_safe_output_after_cleanup(self):
        code, out, err = self.invoke(str(self.target))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out), {"checks": EXPECTED, "sha256": self.hashes, "image": lab.runtime.IMAGE})
        self.assertEqual(self.calls[:2], [("pull", "--platform", "linux/amd64", lab.runtime.IMAGE),
                                          ("image", "inspect", "--format", "{{.Id}}", lab.runtime.IMAGE)])
        create = self.calls[2]
        self.assertEqual(create[create.index("--network") + 1], "none")
        self.assertIn(f"type=bind,src={self.inputs},dst=/inputs,readonly", create)
        self.assertEqual(self.files, {"lab_fixture.rb": (b"synthetic", 0o644)})
        self.assertFalse(self.inputs.exists())
        self.ready.assert_called_once_with(CID, "http://127.0.0.1:8080/-/readiness", "200", 1200, marker=True)
        self.assertIn(("exec", "-e", "GITCRAB_DISPOSABLE_LAB=1", CID, "/opt/gitlab/bin/gitlab-rails",
                       "runner", "-e", "production", "/inputs/lab_fixture.rb"), self.calls)
        self.exercise.assert_called_once_with(CID, FIXTURE, self.target)
        self.assertEqual(self.calls[-1][-1], "id=" + CID)
        self.assertEqual(self.owner, "")

    def test_rejects_bad_host_relative_target_and_missing_or_wrong_adapters(self):
        for args in ((), ("debug",), (str(self.target), "other")):
            self.assertNotEqual(self.invoke(*args)[0], 0)
        self.machine.return_value = "arm64"
        self.failure_at("arguments")
        self.machine.return_value = "x86_64"
        binary = self.target / "forge-gitaly"
        binary.chmod(0o644)
        self.failure_at("adapters")
        binary.chmod(0o755)
        library = self.target / "libforge_ce_work_items.so"
        library.write_bytes(b"not an adapter")
        self.failure_at("adapters")
        library.unlink()
        self.failure_at("adapters")
        self.assertEqual(self.calls, [])

    def test_rejects_unknown_image_before_create(self):
        self.image_id = "sha256:" + "0" * 64
        self.failure_at("image")
        self.assertEqual([call[0] for call in self.calls], ["pull", "image"])

    def test_rejects_malformed_or_ambiguous_fixture(self):
        for patch_row in ({"first": "../private.git"}, {"first": FIXTURE["second"]},
                          {"second": FIXTURE["second"] + "\n"}, {"owner": "mixedCase"},
                          {"peer": "peer/extra"}, {"peer": FIXTURE["owner"]}, {"project": "other/adapter-lab"},
                          {"id": True}, {"id": 0}, {"id": "1"}, {"extra": "private"}):
            with self.subTest(patch_row=patch_row):
                self.fixture = json.dumps(FIXTURE | patch_row)
                self.failure_at("fixture")
                self.assertEqual(self.owner, "")
        self.fixture = '{"id":7,' + json.dumps(FIXTURE)[1:]
        self.failure_at("fixture")
        self.exercise.assert_not_called()

    def test_rejects_network_and_restarts(self):
        self.network = "bridge"
        self.failure_at("identity")
        self.network = "none"
        self.ready.side_effect = lambda *a, **k: setattr(self, "state", "start2")
        self.failure_at("identity")
        self.exercise.assert_not_called()
        self.assertFalse(self.owner)

    def test_only_known_fixture_failures_expose_a_stage(self):
        for stage in ("isolation", "edition", "accounts", "projects", "commits", "history", "storage"):
            self.fixture_failure = "Adapter fixture failed at " + stage
            self.failure_at("fixture " + stage)
            self.assertFalse(self.owner)
        self.fixture_failure = "Adapter fixture failed at private"
        self.failure_at("fixture")
        self.exercise.assert_not_called()

    def test_only_declared_failure_codes_escape_and_signals_restore(self):
        previous = signal.getsignal(signal.SIGTERM)
        for error, stage in ((RuntimeError("private"), "exercise"), (RuntimeError("gitaly-read"), "exercise gitaly-read"),
                             (KeyboardInterrupt(), "exercise"), (InterruptedError(), "exercise")):
            self.exercise.side_effect = error
            self.failure_at(stage)
            self.assertEqual(self.owner, "")
            self.assertEqual(signal.getsignal(signal.SIGTERM), previous)

    def test_changed_binary_and_unexpected_results_are_not_published(self):
        self.exercise.return_value = EXPECTED | {"raw": "private"}
        self.failure_at("verify")
        self.exercise.return_value = EXPECTED | {"work_item_rollback": 1}
        self.failure_at("verify")

        def mutate(cid, fixture, target):
            with (target / "forge-gitaly").open("ab") as binary:
                binary.write(b"changed")
            return EXPECTED

        self.exercise.side_effect = mutate
        self.failure_at("verify")
        self.assertFalse(self.owner)

    def test_cleanup_on_create_timeout_and_no_success_on_failed_removal(self):
        self.failure = "create"
        self.failure_at("start")
        self.assertFalse(self.owner)
        self.failure = "rm"
        self.failure_at("cleanup")
