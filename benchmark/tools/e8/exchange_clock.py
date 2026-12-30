"""Record one exchange timestamp in round A's private journal."""
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
import uuid


MS = 1_000_000
MAX_NS = 9_223_372_036_854_775_807
BOOT = Path("/proc/sys/kernel/random/boot_id")


def round_a(start, *, nanoseconds):
    attempt = os.environ.get("E8_PAIR_ID")
    if "E8_A" not in os.environ:
        # Standalone E7 exchange stops after the direct probes.
        if attempt is not None or os.environ.get("E8_PAIRED") == "1" or os.environ.get("E8_REPLAY") == "1":
            raise ValueError("paired exchange requires E8_A")
        directory = Path(os.environ["E7_RUN"]) / "results"
        if (directory / "input.json").exists():
            raise ValueError("standalone exchange already finished")
        return directory, None, None, None

    source = Path(os.environ["E8_A"])
    fence_ms = None
    fence_ns = None
    if source.exists():
        if start:
            raise ValueError("round A already exists")
        checkpoint = json.loads(source.read_bytes())["exchange"]["checkpoint"]
        if attempt is not None and attempt != checkpoint["attempt"]:
            raise ValueError("exchange attempt differs from round A")
        attempt = checkpoint["attempt"]
        fence_ms = checkpoint["fence_start_ms"]
        if type(fence_ms) is not int or fence_ms <= 0:
            raise ValueError("invalid round A fence start")
        if "fence_start_ns" in checkpoint:
            value = checkpoint["fence_start_ns"]
            if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", value):
                raise ValueError("invalid round A fence start ns")
            fence_ns = int(value)
            if fence_ns > MAX_NS:
                raise ValueError("invalid round A fence start ns")
            if fence_ns // MS != fence_ms:
                raise ValueError("round A fence start disagrees in ms and ns")
        elif nanoseconds:
            raise ValueError("missing round A fence start ns")
    elif os.environ.get("E8_REPLAY") == "1":
        raise ValueError("missing round A checkpoint")
    if not isinstance(attempt, str) or not re.fullmatch("[0-9a-f]{32}", attempt):
        raise ValueError("missing or invalid exchange attempt")
    return source.parent, attempt, fence_ms, fence_ns


def record(start, *, nanoseconds=False):
    directory, attempt, fence_ms, fence_ns = round_a(start, nanoseconds=nanoseconds)
    clock = time.CLOCK_BOOTTIME
    resolution = round(time.clock_getres(clock) * 1_000_000_000)
    if not 0 < resolution <= MS:
        raise ValueError("CLOCK_BOOTTIME resolution exceeds 1 ms")
    boot = str(uuid.UUID(BOOT.read_text().strip()))
    identity = dict(attempt=attempt, boot_id=boot, clock="CLOCK_BOOTTIME", resolution_ns=resolution)
    flags = os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW
    if start:
        flags |= os.O_CREAT | os.O_EXCL
    fd = os.open(directory / "clock.jsonl", flags, 0o600)
    with os.fdopen(fd, "a+b") as journal:
        fcntl.flock(fd, fcntl.LOCK_EX)
        mode = os.fstat(fd).st_mode
        if not stat.S_ISREG(mode) or mode & 0o077:
            raise ValueError("expected private clock journal")
        journal.seek(0)
        previous = 0
        for line in journal:
            row = json.loads(line)
            ns = row["ns"]
            event = "sample" if previous else "start"
            if (
                not line.endswith(b"\n")
                or type(row["resolution_ns"]) is not int
                or row != dict(identity, event=event, ns=ns)
            ):
                raise ValueError("inconsistent clock journal or changed boot")
            if type(ns) is not int or ns <= previous:
                raise ValueError("out-of-order exchange readings")
            if not previous and (
                (fence_ms is not None and ns // MS != fence_ms) or (fence_ns is not None and ns != fence_ns)
            ):
                raise ValueError("clock start differs from round A")
            previous = ns
        if not start and not previous:
            raise ValueError("missing exchange clock start")
        now = time.clock_gettime_ns(clock)
        if now <= previous:
            raise ValueError("CLOCK_BOOTTIME did not advance")
        row = dict(identity, event="start" if start else "sample", ns=now)
        journal.write(json.dumps(row).encode() + b"\n")
        journal.flush()
        os.fsync(fd)
    return now if nanoseconds else now // MS


if __name__ == "__main__":
    args = sys.argv[1:]
    nanoseconds = args[:1] == ["--ns"]
    if nanoseconds:
        args = args[1:]
    if args not in ([], ["start"]):
        sys.exit("usage: exchange_clock.py [--ns] [start]")
    try:
        print(record(bool(args), nanoseconds=nanoseconds))
    except (AttributeError, KeyError, OSError, TypeError, ValueError) as error:
        sys.exit(f"Exchange clock failed: {error}")
