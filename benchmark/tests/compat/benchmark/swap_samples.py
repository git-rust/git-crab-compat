"""Bind DB Swap seed and replay trials to separate private F02 measurement profiles."""
import ledger
import samples

SEED = ("ce", "rust")
REPLAY = ("B", "C")


def profile(count, leg="A"):
    ledger.require(leg in ("A", *REPLAY), "unexpected DB Swap leg")
    meta = samples.metadata("ce" if leg == "A" else leg, count)
    steps = [dict(id=f"{stage}.{cycle}.{op}", kind="measurement")
             for stage, cycles in (("warmup", 1), ("timed", count // samples.CYCLE))
             for cycle in range(1, cycles + 1) for op in samples.GETS]
    return [dict(case_id=meta["profile"], role=meta["role"], client=meta["client"], driver="db_swap",
                 domain="db_swap", config="serial-get", data_state="private-sample", legs=[leg], steps=steps)]


def _pins(data, count):
    ledger.hexadecimal(data.get("origin_label"), 24)
    ledger.hexadecimal(data.get("gitcrab"), 40)
    ledger.hexadecimal(data.get("binary_sha256"))
    ledger.require(data.get("source_dirty") is False and data.get("ce") == ledger.CE
                   and data.get("version") == "19.6.2"
                   and data.get("image") == "gitlab/gitlab-ce@sha256:" + ledger.IMAGE_SHA256,
                   "unexpected DB Swap build")
    return dict(run_id=data["origin_label"], ce_sha=data["ce"], gitcrab_sha=data["gitcrab"],
                binary_sha256=data["binary_sha256"], count=count,
                profile_sha256=ledger.digest(ledger.encode(profile(count))),
                replay_profiles={leg: ledger.digest(ledger.encode(profile(count, leg))) for leg in REPLAY})


def _trial(data, target):
    run = data["runs"].get(target)
    ledger.require(target in samples.PHASE and isinstance(run, dict) and run.get("target") == target
                   and run.get("phase") == samples.PHASE[target], "unexpected DB Swap trial")
    return run


def begin(data, count):
    ledger.require("f02" not in data and set(SEED) <= data["runs"].keys()
                   and all("performance" not in _trial(data, key) for key in data["runs"]),
                   "DB Swap measurements already started")
    data["f02"] = dict(_pins(data, count), bindings={})


def _bindings(data, pins):
    stored = data.get("f02")
    ledger.fields(stored, (*pins, "bindings"))
    bindings = stored["bindings"]
    ledger.require(isinstance(bindings, dict) and bindings.keys() <= samples.PHASE.keys()
                   and samples.same(stored, dict(pins, bindings=bindings)), "changed DB Swap plan")
    return bindings


def _digest(run, target, pins):
    samples.verify_run(run, target=target, count=pins["count"])
    record = dict(pins, target=target, leg="A" if target in SEED else target, performance=run.get("performance"))
    if target in REPLAY and "witness" in run:
        record["witness"] = run["witness"]
    return ledger.digest(ledger.encode(record))


def bind(data, target):
    pins = _pins(data, data.get("f02", {}).get("count"))
    bindings = _bindings(data, pins)
    ledger.require(target not in bindings, "duplicate DB Swap measurement")
    bindings[target] = _digest(_trial(data, target), target, pins)


def records(data, count, leg="A"):
    pins = _pins(data, count)
    bindings = _bindings(data, pins)
    case, = profile(count, leg)
    result = []
    # Each replay has a receiver but no independent CE control for that copy.
    targets = SEED if leg == "A" else (None, leg)
    for target, side in zip(targets, ledger.SIDES, strict=True):
        rows = None
        if target is not None:
            run = _trial(data, target)
            ledger.require(bindings.get(target) == _digest(run, target, pins), "changed DB Swap measurement")
            if "performance" in run:
                rows = run["performance"]["raw"]["requests"]
        # The trial is attempt 1. Cycle numbers belong to step IDs, including the warm-up.
        for index, step in enumerate(case["steps"]):
            event = dict(run_id=pins["run_id"], case_id=case["case_id"], leg=leg, side=side,
                         attempt=1, step=step["id"], state="missing" if rows is None else "observed")
            if rows is None:
                body = {"reason": "no_independent_replay_reference" if target is None else "no_performance"}
            else:
                row = rows[index]
                body = dict(operation=row["operation"], start_ns=row["start_ns"],
                            duration_ns=row["end_ns"] - row["start_ns"],
                            warmup=row["stage"] == "warmup", completed=row["semantic_ok"])
            result.append((event, body))
    return result
