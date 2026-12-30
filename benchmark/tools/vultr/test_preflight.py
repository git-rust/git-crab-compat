"""Offline preflight orchestration with disposable, observed container identities."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import preflight


class Preflight(unittest.TestCase):
    def setUp(self):
        self.lab = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.result = self.lab / "preflight.json"
        self.stage = self.lab / "preflight-stage"
        self.enterContext(patch.object(preflight, "LAB", self.lab))
        self.enterContext(patch.dict(os.environ, dict(
            LAB=str(self.lab), MODE="preflight", GITHUB_SHA="d" * 40, SERVER_SHA="a" * 40,
            CANDIDATE_SHA="a" * 40, APPROVED_BINARY_SHA256="f" * 64,
        ), clear=True))
        self.enterContext(patch("platform.system", return_value="Linux"))
        self.machine = self.enterContext(patch("platform.machine", return_value="x86_64"))
        self.uid = self.enterContext(patch("os.geteuid", return_value=self.lab.stat().st_uid))
        self.clock = Mock()
        self.clock.verify.side_effect = self.verify
        self.runtime = Mock()
        self.runtime.prepare.return_value = self.lab / "inputs"
        self.runtime.container.side_effect = self.container
        self.runtime.observe.side_effect = self.observe
        self.enterContext(patch.dict(sys.modules, preflight_clock=self.clock, preflight_runtime=self.runtime))
        self.created, self.removed, self.active = [], [], set()
        self.stdout = self.enterContext(redirect_stdout(io.StringIO()))
        self.stderr = self.enterContext(redirect_stderr(io.StringIO()))

    def verify(self, directory):
        self.assertEqual(directory.parent, self.lab)
        self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual(list(directory.iterdir()), [])
        return dict(start_ns="1000000000", end_ns="1010000000", resolution_ns=1,
                    boot_sha256="b" * 64, restarted=True, missing_rejected=True, changed_rejected=True)

    @contextmanager
    def container(self, side, inputs):
        self.assertEqual(inputs, self.runtime.prepare.return_value)
        self.assertEqual(side, "forge" if self.active else "ce")
        cid = str(len(self.created) + 1) * 64
        self.created.append(cid)
        self.active.add(cid)
        try:
            yield cid
        finally:
            self.active.remove(cid)
            self.removed.append(cid)

    def observe(self, side, cid):
        self.assertIn(cid, self.active)
        self.assertEqual(len(self.active), 2)
        ce = side == "ce"
        stores = dict.fromkeys(("db", "git", "registry", "keys", "objects", "queue", "cache"), 10 if ce else 11)
        if ce:
            stores["keys"] = 12
        return dict(uid=998 if ce else 65534, netns=21 if ce else 22, cpu_max=300000,
                    memory_bytes=12884901888, stores=stores, key_sha256=f"{int(cid[0]) + 5:x}" * 64)

    def run_ok(self):
        self.assertEqual(preflight.main([]), 0)
        return json.loads(self.result.read_bytes())

    def test_interruption_then_two_clean_pairs(self):
        payload = self.run_ok()
        self.assertEqual(self.stdout.getvalue() + self.stderr.getvalue(), "")
        self.clock.verify.assert_called_once()
        self.runtime.prepare.assert_called_once_with(self.lab)
        self.assertEqual(self.runtime.observe.call_count, 4)
        self.assertEqual(self.removed, [x * 64 for x in "13254"])
        self.assertEqual(payload["cleanup"], self.removed)
        self.assertEqual(payload["interrupted"], self.created[0])
        self.assertEqual(len(payload["trials"]), 2)
        self.assertIs(payload["shared_id_rejected"], True)
        self.assertIs(payload["shared_volume_rejected"], True)
        self.assertIsNone(preflight.validate(payload))
        self.assertEqual(self.result.stat().st_mode & 0o777, 0o600)
        self.assertNotEqual(preflight.main([]), 0)
        self.assertEqual(self.runtime.prepare.call_count, 1)
        self.assertEqual(json.loads(self.result.read_bytes()), payload)

    def test_invalid_launch_does_not_prepare(self):
        for key, bad in (("MODE", "full"), ("LAB", str(self.lab.parent)), ("GITHUB_SHA", "main"),
                         ("SERVER_SHA", "b" * 40), ("CANDIDATE_SHA", "b" * 40),
                         ("APPROVED_BINARY_SHA256", "none")):
            with self.subTest(key=key), patch.dict(os.environ, {key: bad}):
                self.assertNotEqual(preflight.main([]), 0)
        self.assertNotEqual(preflight.main(["extra"]), 0)
        self.machine.return_value = "arm64"
        self.assertNotEqual(preflight.main([]), 0)
        self.machine.return_value = "x86_64"
        self.lab.chmod(0o755)
        self.assertNotEqual(preflight.main([]), 0)
        self.lab.chmod(0o700)
        self.uid.return_value = 0
        self.assertNotEqual(preflight.main([]), 0)
        self.clock.verify.assert_not_called()
        self.runtime.prepare.assert_not_called()
        self.assertFalse(self.result.exists())

    def test_signal_unwinds_both_containers(self):
        previous = signal.getsignal(signal.SIGTERM)
        self.runtime.observe.side_effect = lambda *_: signal.raise_signal(signal.SIGTERM)
        self.assertNotEqual(preflight.main([]), 0)
        self.assertEqual(signal.getsignal(signal.SIGTERM), previous)
        self.assertEqual(self.removed, [x * 64 for x in "132"])
        self.assertFalse(self.result.exists())

    def test_prepare_failure_records_exact_runtime_code(self):
        self.runtime.prepare.side_effect = RuntimeError("docker_pull")
        self.assertEqual(preflight.main([]), 1)
        self.assertEqual(self.stage.read_text(), "prepare:docker_pull\n")
        self.runtime.container.assert_not_called()
        self.assertFalse(self.result.exists())

    def test_observe_failure_records_code_after_cleanup(self):
        self.runtime.observe.side_effect = RuntimeError("observe_storage")
        self.assertEqual(preflight.main([]), 1)
        self.assertEqual(self.stage.read_text(), "observe-ce:observe_storage\n")
        self.assertEqual(self.removed, [x * 64 for x in "132"])
        self.assertFalse(self.result.exists())

    def test_prepare_failure_rejects_allowed_prefix_with_private_text(self):
        self.runtime.prepare.side_effect = RuntimeError("docker_pull: private log\ndocker_image")
        self.assertEqual(preflight.main([]), 1)
        self.assertEqual(self.stage.read_text(), "prepare\n")
        self.assertEqual(self.stderr.getvalue() + self.stdout.getvalue(), "Preflight failed\n")

    def test_only_runtime_errors_can_report_codes(self):
        self.runtime.prepare.side_effect = ValueError("docker_image")
        self.assertEqual(preflight.main([]), 1)
        self.assertEqual(self.stage.read_text(), "prepare\n")

    def test_failure_retains_only_safe_stage(self):
        self.runtime.observe.side_effect = [self.observe_result(), RuntimeError("private log")]
        self.assertNotEqual(preflight.main([]), 0)
        self.assertEqual(self.stage.read_text(), "observe-forge\n")
        self.assertNotIn("private log", self.stderr.getvalue() + self.stdout.getvalue())
        self.assertFalse(self.active)
        self.assertFalse(self.result.exists())

    def observe_result(self):
        return dict(uid=998, netns=21, cpu_max=300000, memory_bytes=12884901888,
                    stores=dict.fromkeys(preflight.STORES, 10), key_sha256="a" * 64)

    def test_cleanup_failure_stops_after_interrupted_container(self):
        @contextmanager
        def failed_cleanup(side, inputs):
            try:
                with self.container(side, inputs) as cid:
                    yield cid
            finally:
                raise RuntimeError("private cleanup error")

        self.runtime.container.side_effect = failed_cleanup
        self.assertNotEqual(preflight.main([]), 0)
        self.assertEqual(len(self.created), 1)
        self.runtime.observe.assert_not_called()
        self.assertFalse(self.result.exists())

    def test_controls_cannot_claim_success_when_checker_accepts_alias(self):
        with patch.object(preflight, "check_storage"):
            self.assertNotEqual(preflight.main([]), 0)
        self.assertFalse(self.result.exists())

    def test_same_uid_and_renumbered_devices_preserve_the_isolation_profile(self):
        payload = self.run_ok()
        for trial in payload["trials"]:
            trial["ce"]["uid"] = 65534
        for row in payload["trials"][1].values():
            row["stores"] = {key: device + 50 for key, device in row["stores"].items()}
        self.assertIsNone(preflight.validate(payload))

    def test_repeated_invalid_mount_layout_is_rejected(self):
        payload = self.run_ok()
        for side, store, device in (("ce", "keys", 10), ("ce", "git", 13), ("forge", "keys", 13)):
            changed = deepcopy(payload)
            for trial in changed["trials"]:
                trial[side]["stores"][store] = device
            with self.subTest(side=side, store=store), self.assertRaises(ValueError):
                preflight.validate(changed)

    def test_strict_report_validation(self):
        payload = self.run_ok()
        ce = ("trials", 1, "ce")
        forge = ("trials", 1, "forge")
        for path, value in (
            (("unexpected",), "private"), (("clock", "boot_id"), "private"),
            (("clock", "resolution_ns"), True), (("clock", "end_ns"), "01010000000"),
            (("clock", "end_ns"), "1000000001"), (("clock", "end_ns"), str(2**63)),
            (("clock", "restarted"), 1),
            (("cleanup",), self.created), (("interrupted",), self.created[1]),
            (("shared_volume_rejected",), 1), (("shared_id_rejected",), False),
            (("trials",), []), (ce + ("uid",), 999), (forge + ("uid",), 0),
            (ce + ("cpu_max",), 300000.0), (ce + ("memory_bytes",), 1),
            (ce + ("cid",), "bad"), (ce + ("key_sha256",), payload["trials"][0]["ce"]["key_sha256"]),
            (ce + ("netns",), 22), (ce + ("stores", "queue"), 11),
            (ce + ("stores", "keys"), 10), (ce + ("key_sha256",), self.created[0]),
            (("clock", "boot_sha256"), self.created[1]),
            (forge + ("stores", "extra"), 12), (forge + ("stores", "git"), False),
            (forge + ("extra",), "private"),
        ):
            changed = deepcopy(payload)
            target = changed
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            with self.subTest(path=path, value=value), self.assertRaises(ValueError):
                preflight.validate(changed)


if __name__ == "__main__":
    unittest.main()
