"""Bind the two DB Swap seed trials to a private F02 measurement profile."""
import ledger
import samples

SIDES = {"ce": "reference", "rust": "candidate"}


def profile(count):
    meta = samples.metadata("ce", count)
    steps = [dict(id=f"{stage}.{cycle}.{op}", kind="measurement")
             for stage, cycles in (("warmup", 1), ("timed", count // samples.CYCLE))
             for cycle in range(1, cycles + 1) for op in samples.GETS]
    return [dict(case_id=meta["profile"], role=meta["role"], client=meta["client"], driver="db_swap",
                 domain="db_swap", config="serial-get", data_state="private-sample", legs=["A"], steps=steps)]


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
                profile_sha256=ledger.digest(ledger.encode(profile(count))))


def _seed(data, target):
    run = data["runs"].get(target)
    ledger.require(target in SIDES and isinstance(run, dict) and run.get("target") == target
                   and run.get("phase") == "seed", "expected a DB Swap seed trial")
    return run


def begin(data, count):
    ledger.require("f02" not in data and all("performance" not in _seed(data, key) for key in SIDES),
                   "DB Swap measurements already started")
    data["f02"] = dict(_pins(data, count), bindings={})


def _bindings(data, pins):
    stored = data.get("f02")
    ledger.fields(stored, (*pins, "bindings"))
    bindings = stored["bindings"]
    ledger.require(isinstance(bindings, dict) and bindings.keys() <= SIDES.keys()
                   and samples.same(stored, dict(pins, bindings=bindings)), "changed DB Swap plan")
    return bindings


def _digest(run, target, pins):
    samples.verify_run(run, target=target, count=pins["count"])
    return ledger.digest(ledger.encode(dict(pins, target=target, performance=run.get("performance"))))


def bind(data, target):
    pins = _pins(data, data.get("f02", {}).get("count"))
    bindings = _bindings(data, pins)
    ledger.require(target not in bindings, "duplicate DB Swap measurement")
    bindings[target] = _digest(_seed(data, target), target, pins)


def records(data, count):
    pins = _pins(data, count)
    bindings = _bindings(data, pins)
    ledger.fields(bindings, SIDES)
    case, = profile(count)
    result = []
    for target, side in SIDES.items():
        run = _seed(data, target)
        ledger.require(bindings[target] == _digest(run, target, pins), "changed DB Swap measurement")
        rows = run["performance"]["raw"]["requests"] if "performance" in run else None
        # The trial is attempt 1. Cycle numbers belong to step IDs, including the warm-up.
        for index, step in enumerate(case["steps"]):
            event = dict(run_id=pins["run_id"], case_id=case["case_id"], leg="A", side=side,
                         attempt=1, step=step["id"], state="missing" if rows is None else "observed")
            if rows is None:
                body = {"reason": "no_performance"}
            else:
                row = rows[index]
                body = dict(operation=row["operation"], start_ns=row["start_ns"],
                            duration_ns=row["end_ns"] - row["start_ns"],
                            warmup=row["stage"] == "warmup", completed=row["semantic_ok"])
            result.append((event, body))
    return result
