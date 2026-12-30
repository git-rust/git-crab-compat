"""Exercise provision, isolation and teardown on the disposable benchmark host."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import platform
import re
import signal
import stat
import sys
import tempfile

LAB = Path("/var/tmp/gc-run")
STORES = {"db", "git", "registry", "keys", "objects", "queue", "cache"}
SIDES = ("ce", "forge")
STAGES = {
    "clock", "prepare", "interrupt", "provision-ce", "provision-forge", "observe-ce", "observe-forge",
    "isolation", "cleanup-forge", "cleanup-ce", "validate",
}
RUNTIME_CODES = {
    "docker_pull", "docker_image", "docker_create", "docker_start", "docker_inspect",
    "docker_ps", "docker_exec", "docker_rm", "image_id", "binary_digest", "invalid_lab",
    "container_stopped", "container_owner", "container_cleanup", "readiness_timeout",
    "observation_failed", "observation_json", "observe_network", "observe_limits",
    "observe_processes", "observe_storage", "observe_mail", "observe_key",
    "observe_callback", "observe_inputs",
}
MOUNTS = {
    "ce": {frozenset({"keys"}), frozenset(STORES - {"keys"})},
    "forge": {frozenset(STORES)},
}


def require(ok):
    if not ok:
        raise ValueError("invalid preflight")


def fields(row, names):
    require(type(row) is dict and row.keys() == set(names))


def digest(value, size=64):
    require(type(value) is str and re.fullmatch(r"[a-f0-9]{%d}" % size, value))


def positive(value):
    require(type(value) is int and 0 < value < 2**64)


def check_clock(row):
    flags = ("restarted", "missing_rejected", "changed_rejected")
    fields(row, ("start_ns", "end_ns", "resolution_ns", "boot_sha256", *flags))
    require(all(row[key] is True for key in flags))
    digest(row["boot_sha256"])
    positive(row["resolution_ns"])
    require(row["resolution_ns"] <= 1_000_000)
    for name in ("start_ns", "end_ns"):
        require(type(row[name]) is str and re.fullmatch("[1-9][0-9]{0,18}", row[name])
                and int(row[name]) < 2**63)
    require(int(row["end_ns"]) - int(row["start_ns"]) >= 10_000_000)


def check_storage(ce, forge):
    if ce.keys() & forge.keys():
        raise ValueError("shared storage ID")
    if set(ce.values()) & set(forge.values()):
        raise ValueError("shared storage device")


def check_pair(pair):
    fields(pair, SIDES)
    storage = {}
    for side, row in pair.items():
        fields(row, ("cid", "uid", "netns", "cpu_max", "memory_bytes", "stores", "key_sha256"))
        for key in ("uid", "netns", "cpu_max", "memory_bytes"):
            positive(row[key])
        if side == "forge":
            require(row["uid"] == 65534)
        require(row["cpu_max"] == 300000 and row["memory_bytes"] == 12884901888)
        digest(row["cid"])
        digest(row["key_sha256"])
        fields(row["stores"], STORES)
        for device in row["stores"].values():
            positive(device)
        require(mounts(row["stores"]) == MOUNTS[side])
        storage[side] = {f"{row['cid']}.{name}": device for name, device in row["stores"].items()}
    require(pair["ce"]["netns"] != pair["forge"]["netns"])
    require(pair["ce"]["key_sha256"] != pair["forge"]["key_sha256"])
    check_storage(storage["ce"], storage["forge"])
    return storage


def controls(storage):
    ce, forge = storage["ce"], storage["forge"]
    ce_id, forge_id = next(iter(ce)), next(iter(forge))
    changed = forge.copy()
    changed[ce_id] = changed.pop(forge_id)
    for case, reason in ((changed, "shared storage ID"),
                         (forge | {forge_id: ce[ce_id]}, "shared storage device")):
        try:
            check_storage(ce, case)
        except ValueError as error:
            require(str(error) == reason)
        else:
            raise ValueError("accepted shared storage")


def mounts(stores):
    # The kernel can recycle device numbers after teardown. Compare the grouping instead.
    return {frozenset(key for key, dev in stores.items() if dev == device)
            for device in set(stores.values())}


def validate(payload):
    flags = ("shared_id_rejected", "shared_volume_rejected")
    fields(payload, ("clock", "interrupted", "trials", "cleanup", *flags))
    require(all(payload[key] is True for key in flags))
    check_clock(payload["clock"])
    digest(payload["interrupted"])
    trials = payload["trials"]
    require(type(trials) is list and len(trials) == 2)
    order = [payload["interrupted"]]
    keys = set()
    for pair in trials:
        check_pair(pair)
        for side in reversed(SIDES):
            row = pair[side]
            order.append(row["cid"])
            keys.add(row["key_sha256"])
            require(row["uid"] == trials[0][side]["uid"])
    require(len(set(order)) == 5 and len(keys) == 4 and payload["cleanup"] == order)
    require(set(order).isdisjoint(keys | {payload["clock"]["boot_sha256"]}))


def check_host():
    env = os.environ
    require(platform.system() == "Linux" and platform.machine() == "x86_64")
    require(env["MODE"] == "preflight" and env["LAB"] == str(LAB))
    info = LAB.lstat()
    require(info.st_uid == os.geteuid() != 0 and stat.S_ISDIR(info.st_mode)
            and stat.S_IMODE(info.st_mode) == 0o700 and LAB.resolve() == LAB)
    digest(env["GITHUB_SHA"], 40)
    digest(env["SERVER_SHA"], 40)
    require(env["SERVER_SHA"] == env["CANDIDATE_SHA"])
    digest(env["APPROVED_BINARY_SHA256"])
    require(not os.path.lexists(LAB / "preflight.json"))


class ProvisionInterrupted(Exception):
    """Injected only after the runtime owns the first container."""


def exercise(stage):
    import preflight_clock
    import preflight_runtime as runtime

    stage("clock")
    directory = LAB / "preflight-clock"
    directory.mkdir(mode=0o700)
    clock = preflight_clock.verify(directory)
    check_clock(clock)
    stage("prepare")
    inputs = runtime.prepare(LAB)
    stage("interrupt")
    cleanup = []
    try:
        with runtime.container("ce", inputs) as interrupted:
            digest(interrupted)
            raise ProvisionInterrupted
    except ProvisionInterrupted:
        cleanup.append(interrupted)
    else:
        raise ValueError("interruption suppressed")

    trials = []
    for _ in range(2):
        stage("provision-ce")
        with runtime.container("ce", inputs) as ce:
            stage("provision-forge")
            with runtime.container("forge", inputs) as forge:
                pair = {}
                for side, cid in (("ce", ce), ("forge", forge)):
                    stage(f"observe-{side}")
                    facts = runtime.observe(side, cid)
                    require("cid" not in facts)
                    pair[side] = dict(facts, cid=cid)
                stage("isolation")
                controls(check_pair(pair))
                trials.append(pair)
                stage("cleanup-forge")
            cleanup.append(forge)
            stage("cleanup-ce")
        cleanup.append(ce)
    stage("validate")
    payload = dict(clock=clock, interrupted=interrupted, trials=trials, cleanup=cleanup,
                   shared_id_rejected=True, shared_volume_rejected=True)
    validate(payload)
    return payload


def cancel(signum, frame):
    for number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(number, signal.SIG_IGN)
    raise InterruptedError


def main(args):
    try:
        require(not args)
        check_host()
        with ExitStack() as stack:
            for number in (signal.SIGINT, signal.SIGTERM):
                stack.callback(signal.signal, number, signal.signal(number, cancel))
            status = stack.enter_context((LAB / "preflight-stage").open("x", encoding="ascii"))

            current = None

            def stage(name, reason=None):
                nonlocal current
                require(name in STAGES)
                if reason is not None and (type(reason) is not str or reason not in RUNTIME_CODES):
                    return
                current = name
                status.seek(0)
                status.truncate()
                status.write(name + (f":{reason}" if reason else "") + "\n")
                status.flush()

            try:
                payload = exercise(stage)
            except RuntimeError as error:
                if current and len(error.args) == 1:
                    stage(current, error.args[0])
                raise
            with tempfile.NamedTemporaryFile(dir=LAB) as output:
                output.write(json.dumps(payload, sort_keys=True).encode() + b"\n")
                output.flush()
                os.link(output.name, LAB / "preflight.json")
    except (Exception, KeyboardInterrupt, SystemExit):
        print("Preflight failed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
