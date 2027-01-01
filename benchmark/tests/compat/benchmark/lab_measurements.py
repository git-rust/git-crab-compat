"""Issue or verify private F02 measurements from a completed, pinned F03 capture."""
import argparse
import os
from pathlib import Path
import tempfile

import ingest
import inventory
import lab_driver as driver
import lab_isolation
import ledger
import samples
import swap_samples


def digest(value):
    return ledger.digest(ledger.encode(value))


def paths(args):
    capture = Path(args.capture[0]).absolute()
    scope, out = args.scope, args.out
    for path in (capture, scope, out):
        ledger.require(path.resolve() == path and not path.is_relative_to(ledger.ROOT.parent)
                       and not path.is_relative_to((ledger.ROOT / "server").resolve()), "unsafe path")
    for source in (capture, scope):
        ledger.require(not out.is_relative_to(source) and not source.is_relative_to(out), "overlapping paths")
    parent = out.parent.stat()
    ledger.require(parent.st_uid == os.getuid() and not parent.st_mode & 0o022, "unsafe parent")
    if args.mode == "issue":
        ledger.require(not out.exists() and not out.is_symlink(), "fresh output required")
    else:
        info = out.stat()
        ledger.require(info.st_uid == os.getuid() and not info.st_mode & 0o077, "private output required")


def inputs(args, profile):
    identities = {}
    raw = lab_isolation.capture(args.capture, False, identities)
    for path in (args.scope, args.scope / "scope.lock.json", args.scope / "inventory.jsonl"):
        info = path.lstat()
        key = info.st_dev, info.st_ino
        ledger.require(info.st_uid == os.getuid() and key not in identities
                       and (not info.st_mode & 0o077 if path == args.scope else info.st_nlink == 1),
                       "unowned or shared scope")
        identities[key] = (path, info.st_ctime_ns)
    lock = ledger.read_file(args.scope, "scope.lock.json")
    ledger.require(ledger.digest(lock) == args.scope_sha256, "changed scope lock")
    scope = ledger.check_inventory(args.scope, profile)
    ledger.require(lock == inventory.dumps(scope) and scope["approved"] is False
                   and scope["inputs"]["e8-plan.tsv"] == inventory.PLAN
                   and scope["driver_sha"] == inventory.checkout_revision(ledger.ROOT.parent), "wrong scope")
    return raw, scope, identities


def project(args, raw, scope, profile):
    facts = lab_isolation.preflight(args, raw)
    ledger.require(facts["validator"] == scope["driver_sha"], "different driver")
    cid = driver.lab.creator_id(raw["journal.jsonl.cid"])
    owner, stop, interrupted = driver.ownership(raw["journal.jsonl"], cid)
    ledger.require(stop == "stopped" and not interrupted, "incomplete lifecycle")
    status, _, _ = lab_isolation.completed(args, raw, owner, facts, set(), set())
    ledger.require(ledger.encode(ledger.decode(raw["status.json"])) == ledger.encode(status), "wrong status")
    data = ledger.decode(raw["db_swap/results.json"])
    leg = args.leg
    records = swap_samples.records(data, args.samples, leg)
    config = dict(launch_sha256=args.expect_launch, capture_sha256=args.capture[1], scope_sha256=args.scope_sha256)
    if leg == "A":
        plan = data["expected"]["seed"]
        fixture = {side: data["runs"][side]["cases"] for side in ("ce", "rust")}
    else:
        config["leg"] = leg
        plan = data["expected"]["replay"]
        origin = "ce" if leg == "B" else "rust"
        replay = data["runs"][leg]
        witness = replay.get("witness")
        if "performance" in replay:
            ledger.require(driver.compare.copy_error(leg, witness) is None, "unconfirmed replay copy")
        fixture = {origin: data["runs"][origin]["cases"], leg: replay.get("cases", {}), "witness": witness}
    run = dict(version=1, run_id=data["origin_label"], driver_sha=facts["validator"],
               ce_sha=data["ce"], gitcrab_sha=data["gitcrab"], source_dirty=data["source_dirty"],
               binary_sha256=data["binary_sha256"], image_sha256=data["image"].partition("@sha256:")[2],
               runtime="python-" + facts["clients"]["python"],
               clock=samples.metadata("ce" if leg == "A" else leg, args.samples)["clock"],
               machine_sha256=digest(facts), config_sha256=digest(config), plan_sha256=scope["plan_sha256"],
               scope_sha256=digest(scope), profile_sha256=digest(profile),
               fixture_seed=digest(plan), fixture_sha256=digest(fixture))
    ledger.validate_run(run, scope, profile)
    shard = ingest.shard(run, "db_swap", records)
    return run, list(ingest.collect(run, profile, [shard])), status["exit"]


def process(args):
    ledger.hexadecimal(args.candidate, 40)
    ledger.hexadecimal(args.binary_sha256)
    paths(args)
    profile = swap_samples.profile(args.samples, args.leg)
    raw, scope, identities = inputs(args, profile)
    run, rows, source_exit = project(args, raw, scope, profile)

    def checked(directory, receipt):
        actual = ledger.verify(directory, receipt)
        ledger.require(ledger.encode(actual) == ledger.encode((run, scope, profile, rows)), "unrelated measurements")
        summary = ledger.summary(directory, receipt)
        if args.leg != "A":
            summary["leg"] = args.leg
        ledger.require(inputs(args, profile)[2] == identities, "replaced evidence")
        return dict(summary, kind="lab_measurements", capture_sha256=args.capture[1], source_exit=source_exit,
                    behavioral_passes=0, capacity_verified=False, release=False)

    if args.mode == "issue":
        with tempfile.TemporaryDirectory(dir=args.out.parent) as temp:
            stage = Path(temp) / "ledger"
            summary = checked(stage, ledger.seal(stage, run, scope, profile, rows))
            paths(args)
            stage.rename(args.out)
    else:
        summary = checked(args.out, args.receipt)
    complete = bool(rows) and all(event["state"] == "observed" and body["completed"] for event, body in rows)
    return summary, source_exit or int(not complete)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("mode", choices=("issue", "verify"))
    cli.add_argument("--leg", choices=("A", "B", "C"), default="A",
                     help="seed pair (A, default) or one replay without an independent reference (B or C)")
    cli.add_argument("--capture", nargs=2, metavar=("DIR", "SHA256"), required=True)
    for name in ("expect-launch", "candidate", "binary-sha256", "build-receipt", "scope-sha256"):
        cli.add_argument("--" + name, required=True)
    cli.add_argument("--samples", type=int, required=True)
    cli.add_argument("--scope", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--receipt")
    args = cli.parse_args(argv)
    if (args.mode == "verify") != (args.receipt is not None):
        cli.error("--receipt is required only with verify")
    previous = os.umask(0o077)
    try:
        args.scope, args.out = args.scope.absolute(), args.out.absolute()
        summary, code = process(args)
    except (*driver.ERRORS, RuntimeError, ArithmeticError):
        print('{"kind":"lab_measurements","error":"inconclusive_evidence"}')
        return 2
    finally:
        os.umask(previous)
    print(ledger.encode(summary).decode().rstrip())
    return code


if __name__ == "__main__":
    raise SystemExit(main())
