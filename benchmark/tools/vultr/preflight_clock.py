"""Exercise the exchange clock in a private directory before round A."""
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import uuid

CLOCK = Path(__file__).resolve().parents[1] / "e8/exchange_clock.py"
BOOT = Path("/proc/sys/kernel/random/boot_id")


def invoke(directory, attempt, *, start=False):
    cmd = [sys.executable, "-IB", CLOCK, "--ns"]
    if start:
        # Interrupt only the wrapper, after the clock has flushed and closed its journal.
        cmd = ["/bin/sh", "-c", '"$@" && kill -TERM "$$"', "clock", *cmd, "start"]
    return subprocess.run(cmd, check=False, capture_output=True, stdin=subprocess.DEVNULL, timeout=10,
                          env={"E8_A": str(directory / "input.json"), "E8_PAIR_ID": attempt})


def reject(directory, attempt, checkpoint, data):
    with tempfile.TemporaryDirectory(dir=directory) as work:
        copy = Path(work)
        (copy / "input.json").write_bytes(checkpoint)
        journal = copy / "clock.jsonl"
        journal.touch(mode=0o600)
        journal.write_bytes(data)
        result = invoke(copy, attempt)
        if (result.returncode != 1 or result.stdout
                or result.stderr != b"Exchange clock failed: inconsistent clock journal or changed boot\n"
                or journal.read_bytes() != data):
            raise ValueError("clock did not reject the changed journal")


def sample(directory, attempt, prefix):
    start = not prefix
    before = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    result = invoke(directory, attempt, start=start)
    after = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    if result.returncode != (-signal.SIGTERM if start else 0):
        raise ValueError("unexpected clock process status")
    journal = directory / "clock.jsonl"
    content = journal.read_bytes()
    row = json.loads(content[len(prefix):])
    boot = str(uuid.UUID(BOOT.read_text().strip()))
    resolution = round(time.clock_getres(time.CLOCK_BOOTTIME) * 1_000_000_000)
    if (journal.stat().st_mode & 0o077 or not content.startswith(prefix) or not content.endswith(b"\n")
            or content.count(b"\n") != prefix.count(b"\n") + 1
            or row["event"] != ("start" if start else "sample") or row["attempt"] != attempt
            or row["clock"] != "CLOCK_BOOTTIME" or row["boot_id"] != boot
            or type(row["resolution_ns"]) is not int or row["resolution_ns"] != resolution
            or not 0 < resolution <= 1_000_000 or type(row["ns"]) is not int or not before <= row["ns"] <= after
            or result.stdout != f"{row['ns']}\n".encode()):
        raise ValueError("unexpected clock reading")
    return row, content


def verify(directory: Path) -> dict:
    try:
        if (directory.is_symlink() or directory.resolve().is_relative_to(CLOCK.parents[3])
                or directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077
                or any(directory.iterdir())):
            raise ValueError("expected an empty private clock directory outside the checkout")
        attempt = uuid.uuid4().hex
        start, prefix = sample(directory, attempt, b"")
        checkpoint = json.dumps({"exchange": {"checkpoint": {
            "attempt": attempt, "fence_start_ns": str(start["ns"]), "fence_start_ms": start["ns"] // 1_000_000,
        }}}).encode()
        source = directory / "input.json"
        source.write_bytes(checkpoint)
        time.sleep(0.010)
        end, content = sample(directory, attempt, prefix)
        if end["ns"] - start["ns"] < 10_000_000:
            raise ValueError("clock lost the interruption interval")
        reject(directory, attempt, checkpoint, content[len(prefix):])
        changed = str(uuid.uuid4())
        reject(directory, attempt, checkpoint, content.replace(start["boot_id"].encode(), changed.encode()))
        source.unlink()
        return {"start_ns": str(start["ns"]), "end_ns": str(end["ns"]), "resolution_ns": start["resolution_ns"],
                "boot_sha256": hashlib.sha256(start["boot_id"].encode()).hexdigest(),
                "restarted": True, "missing_rejected": True, "changed_rejected": True}
    except (AttributeError, OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        raise ValueError("exchange clock preflight failed") from None
