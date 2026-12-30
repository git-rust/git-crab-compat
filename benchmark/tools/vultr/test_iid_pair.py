"""Offline checks for a pair of disposable project fixtures."""
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import signal
import unittest
from unittest.mock import call, patch

import iid_pair
import test_project_iids


LAB = Path("/synthetic-lab")
IDS = {"ce": "a" * 64, "forge": "b" * 64}


def facts(side):
    ce = side == "ce"
    stores = dict.fromkeys(iid_pair.preflight.STORES, 11 if ce else 12)
    if ce:
        stores["keys"] = 13
    return dict(uid=999 if ce else 65534, netns=21 if ce else 22, cpu_max=300000,
                memory_bytes=12884901888, stores=stores, key_sha256=("c" if ce else "d") * 64)


class Pair(unittest.TestCase):
    def setUp(self):
        self.stdout = self.enterContext(redirect_stdout(StringIO()))
        self.stderr = self.enterContext(redirect_stderr(StringIO()))
        self.runtime = self.enterContext(patch.object(iid_pair, "runtime"))
        self.runtime.prepare.return_value = LAB / "inputs"
        self.runtime.RUBY = "/opt/gitlab/embedded/bin/ruby"
        self.runtime.container.side_effect = self.container
        self.runtime.observe.side_effect = self.observe
        self.runtime.restart.side_effect = self.restart
        self.runtime.docker.side_effect = self.docker
        clock = self.enterContext(patch.object(iid_pair.preflight_clock, "verify"))
        clock.return_value = dict(start_ns="1000000000", end_ns="1010000000", resolution_ns=1,
                                  boot_sha256="e" * 64, restarted=True, missing_rejected=True, changed_rejected=True)
        self.enterContext(patch.object(Path, "mkdir"))
        self.enterContext(patch.object(Path, "is_symlink", return_value=False))
        self.enterContext(patch.object(Path, "is_file", return_value=True))
        self.enterContext(patch.object(Path, "read_bytes", return_value=b"source"))
        self.open = self.enterContext(patch.object(Path, "open", autospec=True))
        self.chmod = self.enterContext(patch.object(Path, "chmod", autospec=True))
        self.events = []
        self.rows = test_project_iids.pair()
        self.seed = "ready"
        self.after = {side: facts(side) for side in IDS}

    @contextmanager
    def container(self, side, inputs, **options):
        self.assertEqual(inputs, LAB / "inputs")
        self.assertEqual(options, {} if side == "ce" else {"restartable": True})
        self.events.append("start-" + side)
        try:
            yield IDS[side]
        finally:
            self.events.append("cleanup-" + side)

    def observe(self, side, cid, **options):
        self.assertEqual(cid, IDS[side])
        self.assertEqual(options, {} if side == "ce" else {"restartable": True})
        self.events.append("observe-" + side)
        return facts(side)

    def restart(self, side, cid):
        self.assertEqual(cid, IDS[side])
        self.events.append("restart-" + side)
        return self.after[side]

    def docker(self, *args, timeout, failure_codes=()):
        side, action = args[-2:]
        self.assertEqual(args, ("exec", IDS[side], self.runtime.RUBY, "/inputs/project_fixture.rb", side, action))
        self.assertEqual(timeout, 600)
        self.assertIn("fail-" + ("accounts" if action == "seed" else "reload"), failure_codes)
        self.events.append(action + "-" + side)
        return self.seed if action == "seed" else json.dumps(self.rows[side])

    def fail_at(self, stage):
        self.assertEqual(iid_pair.main([str(LAB)]), 1)
        self.assertEqual(self.stdout.getvalue(), "")
        self.assertEqual(self.stderr.getvalue(), stage + "\n")
        self.assertEqual(self.events[-2:], ["cleanup-forge", "cleanup-ce"])

    def test_isolated_pair_and_redacted_output_after_cleanup(self):
        with patch.object(iid_pair.preflight, "controls", wraps=iid_pair.preflight.controls) as controls:
            self.assertEqual(iid_pair.main([str(LAB)]), 0)
        self.assertEqual(controls.call_count, 2)
        self.assertEqual(self.events, ["start-ce", "start-forge", "observe-ce", "observe-forge",
                                      "seed-ce", "seed-forge", "restart-ce", "restart-forge",
                                      "reload-ce", "reload-forge", "cleanup-forge", "cleanup-ce"])
        scripts = [LAB / "inputs" / s for s in ("project_accounts.rb", "project_fixture.rb")]
        self.assertEqual(self.open.call_args_list, [call(p, "xb") for p in scripts])
        self.assertEqual(self.chmod.call_args_list, [call(p, 0o644) for p in scripts])
        self.assertEqual(json.loads(self.stdout.getvalue()), {"behavioral_passes": 0, "pair": self.rows})
        self.assertEqual(self.stderr.getvalue(), "")

    def test_failed_controls_prevent_seeding(self):
        with patch.object(iid_pair.preflight, "controls", side_effect=ValueError("private")):
            self.fail_at("isolation")
        self.runtime.docker.assert_not_called()

    def test_seed_requires_exact_acknowledgement(self):
        self.seed = "ready private"
        self.fail_at("seed-ce")
        self.runtime.restart.assert_not_called()

    def test_seed_stage_code_is_reported(self):
        self.runtime.docker.side_effect = RuntimeError("fail-accounts")
        self.fail_at("seed-ce fail-accounts")

    def test_private_stage_details_are_suppressed(self):
        self.runtime.docker.side_effect = RuntimeError("fail-accounts private")
        self.fail_at("seed-ce")

    def test_changed_device_prevents_readback(self):
        self.after["forge"]["stores"] = dict.fromkeys(iid_pair.preflight.STORES, 55)
        self.fail_at("identity")
        self.assertNotIn("reload-ce", self.events)

    def test_changed_namespace_prevents_readback(self):
        self.after["ce"]["netns"] += 10
        self.fail_at("identity")
        self.assertNotIn("reload-ce", self.events)

    def test_invalid_reload_remains_private(self):
        self.rows["ce"]["before"]["alpha"]["private"] = "private"
        self.fail_at("validate")

    def test_swap_must_be_rejected(self):
        with patch.object(iid_pair.project_iids, "validate", return_value=None):
            self.fail_at("swap")

    def test_interruption_unwinds_containers(self):
        previous = signal.getsignal(signal.SIGTERM)
        self.runtime.docker.side_effect = lambda *a, **kw: signal.raise_signal(signal.SIGTERM)
        self.fail_at("seed-ce")
        self.assertEqual(signal.getsignal(signal.SIGTERM), previous)


if __name__ == "__main__":
    unittest.main()
