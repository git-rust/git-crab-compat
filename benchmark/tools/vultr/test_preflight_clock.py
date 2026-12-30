"""Offline checks for the disposable preflight clock."""
import hashlib
import json
from pathlib import Path
import signal
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import preflight_clock as clock


class ClockPreflight(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    @unittest.skipUnless(hasattr(time, "CLOCK_BOOTTIME") and Path("/proc/sys/kernel/random/boot_id").is_file(),
                         "requires Linux CLOCK_BOOTTIME and boot_id")
    def test_interrupted_wrapper_resumes_the_original_journal(self):
        receipt = clock.verify(self.root)
        journal = self.root / "clock.jsonl"
        self.assertEqual(list(self.root.iterdir()), [journal])
        self.assertEqual(journal.stat().st_mode & 0o077, 0)
        start, end = map(json.loads, journal.read_bytes().splitlines())
        self.assertEqual([start["event"], end["event"]], ["start", "sample"])
        self.assertEqual(start["attempt"], end["attempt"])
        self.assertGreaterEqual(end["ns"] - start["ns"], 10_000_000)
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        self.assertEqual(receipt, {
            "start_ns": str(start["ns"]), "end_ns": str(end["ns"]),
            "resolution_ns": round(time.clock_getres(time.CLOCK_BOOTTIME) * 1_000_000_000),
            "boot_sha256": hashlib.sha256(boot.encode()).hexdigest(),
            "restarted": True, "missing_rejected": True, "changed_rejected": True,
        })

    def test_workspace_must_be_private_and_unused(self):
        with patch.object(subprocess, "run") as run:
            self.root.chmod(0o755)
            with self.assertRaises(ValueError):
                clock.verify(self.root)
            self.root.chmod(0o700)
            journal = self.root / "clock.jsonl"
            journal.write_bytes(b"existing")
            with self.assertRaises(ValueError):
                clock.verify(self.root)
            self.assertEqual(journal.read_bytes(), b"existing")
            run.assert_not_called()

    def test_unrelated_failure_cannot_confirm_a_negative_control(self):
        for status, output, error in ((0, b"42\n", b""), (-signal.SIGTERM, b"", b""), (1, b"", b"private")):
            with self.subTest(status=status), patch.object(
                    subprocess, "run", return_value=subprocess.CompletedProcess([], status, output, error)):
                with self.assertRaises(ValueError) as caught:
                    clock.reject(self.root, "a" * 32, b"{}", b"invalid\n")
                self.assertNotIn("private", str(caught.exception))

    def test_timeout_never_returns_a_receipt(self):
        with (patch.object(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC, create=True),
              patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("private", 10)) as run,
              self.assertRaises(ValueError) as caught):
            clock.verify(self.root)
        run.assert_called_once()
        self.assertNotIn("private", str(caught.exception))
