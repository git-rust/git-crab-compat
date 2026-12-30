"""Publish only named observations, never a lab document, exception or log."""
import hashlib
import json
import os
from pathlib import Path
import sys

from lab import PLAN, REGION

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "e8"))
import capacity

OPERATIONS = capacity.counts("load")
COUNTS = ("n", "errors", "timeouts")
PERCENTILES = ("p50_ms", "p95_ms", "p99_ms")
TIMES = (*PERCENTILES, "ops_per_second", "active_ms")


def numbers(row, keys, *, fractional=False):
    allowed = (int, float) if fractional else (int,)
    return {key: row[key] for key in keys if type(row.get(key)) in allowed and 0 <= row[key] < 2**53}


def metrics(op, row):
    result = numbers(row, COUNTS) | numbers(row, TIMES, fractional=True)
    if op == "ci.pipeline" and isinstance(row.get("queue_ms"), dict):
        result["queue_ms"] = numbers(row["queue_ms"], PERCENTILES, fractional=True)
    return result


def budget_status(budget):
    if capacity.round_skipped(budget):
        return "skipped"
    return "passed" if budget.get("passed") is True and budget.get("misses") == [] else "failed"


def schema_diagnostic(forward, reverse):
    # The paired driver expects these two specific schema failures before conversion.
    if not forward or not reverse:
        return "missing"
    if (all(row.get("restore") == "passed" and row.get("passed") is False
            and row.get("compatible") is False and row.get("projects") == 4 for row in (forward, reverse))
            and forward.get("startup") == "blocked before SQLx migration"
            and forward.get("projects_id") == "bigint" and forward.get("sqlx_migrations_absent") is True
            and forward.get("error") == "incompatible schema: projects.id is bigint, GitCrab requires UUID"
            and reverse.get("sqlstate") == "42P07"):
        return "passed"
    return "failed"


def performance(data, status):
    if not data or status == "skipped":
        return {"status": "missing"}

    def measured(row, fields):
        nonlocal status
        values = {key: row.get(key) for key in fields}
        if None in values.values():
            status = "missing"
        return values

    result = {"resources": {}}
    for side in capacity.SIDES:
        result[side] = {}
        for op in OPERATIONS:
            values = data[side].get(op, {})
            row = measured(values, COUNTS + TIMES)
            if op == "ci.pipeline":
                row["queue_ms"] = measured(values.get("queue_ms", {}), PERCENTILES)
            result[side][op] = row
        for window in capacity.WINDOWS:
            totals = data.get("resources", {}).get(window, {}).get(side, {})
            result["resources"].setdefault(window, {})[side] = measured(totals, capacity.COUNTERS)
    return {"status": status, **result}


def outcomes(source, public):
    exchange = source.get("exchange") or {}
    modes = public.get("transfer_modes", {})
    rounds = source.get("rounds", {})
    startup, conversion = {}, {}
    for direction in capacity.DIRECTIONS:
        path = exchange.get(direction) or {}
        direct = (path.get("direct") or {}).get("passed")
        converted = (path.get("converted") or {}).get("passed")
        mode = modes.get(direction)
        startup[direction] = "passed" if direct is True else "failed" if direct is False else "missing"
        if mode == "converted" and converted is True and direct is False:
            conversion[direction] = "passed"
        elif converted is True:
            conversion[direction] = "blocked"
        elif converted is False and direct is False and exchange.get("round_b") == "completed":
            conversion[direction] = "failed"
        else:
            conversion[direction] = "missing"
    replay = exchange.get("round_b")
    if replay == "blocked before writes":
        replay = "blocked"
    elif replay != "interrupted" and (replay != "completed" or not rounds.get("B")):
        replay = "missing"
    return {
        "schema_diagnostic": schema_diagnostic(*((exchange.get(d) or {}).get("direct") for d in capacity.DIRECTIONS)),
        "direct_startup": startup,
        "conversion": conversion,
        "replay": replay,
        "performance": {k: performance(public.get(k), public.get("budgets", {}).get(k, "missing")) for k in "AB"},
        "full_replacement": "not_assessed" if source.get("direct_passed") is True and all(
            modes.get(d) == "direct" and startup[d] == "passed" for d in capacity.DIRECTIONS) else "NO-GO",
    }


def observations(source):
    result = {}
    for key in ("passed", "direct_passed"):
        if type(source.get(key)) is bool:
            result[key] = source[key]
    recovery = (source.get("recovery") or {}).get("interval") or {}
    result["interval"] = numbers(recovery, ("fence_to_reads_ms", "fence_to_writes_ms"))
    if "budgets" in source:
        budgets = source["budgets"] or {}
        result["budgets"] = {name: budget_status(budgets[name]) if type(budgets[name].get("passed")) is bool
                             else "missing" for name in "AB" if budgets.get(name) is not None}
    if "transfer_modes" in source:
        modes = source["transfer_modes"]
        result["transfer_modes"] = {key: modes[key] for key in capacity.DIRECTIONS
                                    if modes.get(key) in ("direct", "converted", "blocked")}
    for name in ("A", "B"):
        data = source.get("rounds", {}).get(name)
        if not data:
            continue
        result[name] = {}
        for side in capacity.SIDES:
            rows = (data.get("load") or {}).get(side) or {}
            result[name][side] = {op: metrics(op, rows[op] or {}) for op in OPERATIONS if op in rows}
        if "resources" in data:
            windows = result[name]["resources"] = {}
            for window in capacity.WINDOWS:
                pair = (data["resources"] or {}).get(window) or {}
                windows[window] = {side: numbers(pair[side]["total"] or {}, capacity.COUNTERS)
                                   for side in capacity.SIDES if pair.get(side) and "total" in pair[side]}
    return result


def check_pair(source, public):
    """Zero exit alone cannot establish that the transferred report is complete."""
    try:
        if (public["passed"] is not True or source["failures"] != [] or source["error"] != ""
                or public["budgets"] != {"A": "passed", "B": "passed"}):
            raise ValueError("Unsuccessful paired report")
        modes = [public["transfer_modes"][name] for name in capacity.DIRECTIONS]
        if "blocked" in modes or public["direct_passed"] != all(mode == "direct" for mode in modes):
            raise ValueError("Incomplete paired transfer")
        capacity.check_checkpoint(source)
        capacity.check_host_clock(source["rounds"])
        interval = public["interval"]
        if not 0 < interval["fence_to_reads_ms"] < interval["fence_to_writes_ms"]:
            raise ValueError("Inconsistent recovery clocks")
        misses = set()
        for label in "AB":
            data = source["rounds"][label]
            capacity.operations(data, label, misses)
            for side in capacity.SIDES:
                for op in OPERATIONS:
                    row = public[label][side][op]
                    if not set(TIMES) <= row.keys() or row["active_ms"] <= 0:
                        raise ValueError("Missing operation timing")
                queue = public[label][side]["ci.pipeline"]["queue_ms"]
                if not queue["p50_ms"] <= queue["p95_ms"] <= queue["p99_ms"]:
                    raise ValueError("Inconsistent CI queue timing")
                for window in capacity.WINDOWS:
                    totals = capacity.service_totals(data["resources"][window][side], side)
                    if totals != public[label]["resources"][window][side]:
                        raise ValueError("Incomplete process totals")
            for window in capacity.WINDOWS:
                pair = public[label]["resources"][window]
                if any(pair["forge"][key] > pair["ce"][key] for key in ("cpu_ms", "mean_pss_bytes", "peak_pss_bytes")):
                    raise ValueError("Process budget missed")
        if misses:
            raise ValueError("Operation budget missed")
    except (AttributeError, KeyError, TypeError, OverflowError) as error:
        raise ValueError("Incomplete paired report") from error


def observer_windows(source, record):
    rounds = record["rounds"]
    forge = source["environment"]["forge"]
    expected = {"run_id": source["run_id"], "revision": forge["revision"], "binary_sha256": forge["sha256"]}
    if (record["candidate"] != expected or record["profile_sha256"] != capacity.PROFILE_SHA
            or record["windows_sha256"] != capacity.windows_digest(capacity.digest(record["input_sha256"]), rounds)):
        raise ValueError("Unmatched capacity record")
    result = []
    misses = set()
    for label in "AB":
        for name in capacity.WINDOWS:
            item = rounds[label][name]
            if item.get("round") != label or item.get("window") != name:
                raise ValueError("Unmatched observation")
            data = capacity.resources(source["rounds"][label]["resources"][name], item, label, name,
                                      source["environment"]["limits"], misses)
            result.append({"round": label, "window": name, "samples": data["samples"],
                           "elapsed_ms": data["elapsed_ms"], "cgroup": data["cgroup"],
                           "database": {side: data[side]["database"] for side in capacity.SIDES}})
        capacity.check_database_limits(rounds[label])
    return {"windows": result, "misses": sorted(misses)}


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def preflight_observations(raw, build):
    import preflight

    if not build or capacity.digest(build.get("server_revision"), 40) != build.get("server_checkout_revision"):
        raise ValueError("Unexpected preflight server")
    capacity.digest(build.get("server_sha256"))
    if not raw or len(raw) > 65536:
        raise ValueError("Missing or oversized preflight report")
    payload = json.loads(raw, object_pairs_hook=capacity.unique)
    preflight.validate(payload)
    roles = {payload["interrupted"]: "interrupted"}
    trials = []
    for index, pair in enumerate(payload["trials"], 1):
        trial = {"inventory_sha256": fingerprint(pair)}
        for side in capacity.SIDES:
            facts = pair[side]
            roles[facts["cid"]] = f"{side}{index}"
            trial[side] = {
                "uid": facts["uid"], "cpu_max": facts["cpu_max"], "memory_bytes": facts["memory_bytes"],
                "key_sha256": facts["key_sha256"], "stores_sha256": fingerprint(facts["stores"]),
                "netns_sha256": fingerprint(facts["netns"]),
            }
        trials.append(trial)
    clock = ("start_ns", "end_ns", "resolution_ns", "boot_sha256", "restarted", "missing_rejected", "changed_rejected")
    return {"clock": {key: payload["clock"][key] for key in clock}, "trials": trials,
            "cleanup": [roles[cid] for cid in payload["cleanup"]],
            "shared_id_rejected": payload["shared_id_rejected"],
            "shared_volume_rejected": payload["shared_volume_rejected"]}


def summarize(mode, stages, failed, raw, *, build=None, windows=None):
    if mode not in ("smoke", "performance", "compatibility", "full", "preflight"):
        raise ValueError("Unexpected workload")
    sequence = ["cgroup", "preflight"] if mode == "preflight" else ["cgroup", "clients", "smoke"]
    if mode in ("compatibility", "full"):
        sequence += ["build", "import", "reviews", "history", "rollback"]
    if mode in ("performance", "full"):
        sequence.append("paired")
    sequence.append("completed")
    if stages != sequence[:len(stages)] or (not failed and stages != sequence):
        raise ValueError("Missing or unexpected workload stages")
    report = {"mode": mode, "last_stage": stages[-1] if stages else "unavailable", "workload_passed": not failed}
    checks = report["checks"] = dict.fromkeys(sequence[:-1], "skipped" if stages else "missing")
    for stage in stages:
        if stage in checks:
            checks[stage] = "failed" if failed and stage == stages[-1] else "passed"
    if mode == "preflight":
        report.update(behavioral_passes=0, round_a="not_started")
        if not failed:
            report["preflight"] = preflight_observations(raw, build)
        elif "preflight" in stages:
            checks["preflight"] = "failed"
    if "paired" in stages:
        source = json.loads(raw, object_pairs_hook=capacity.unique) if raw else {}
        if source and build:
            env = source["environment"]
            if (env["ce"]["revision"] != build["ce_revision"] or env["ce"]["version"] != build["ce_version"]
                    or env["ce"]["image"] != capacity.IMAGE):
                raise ValueError("Unexpected GitLab CE reference")
            if (env["driver_revision"] != build["revision"] or env["forge"]["revision"] != build["server_revision"]
                    or env["forge"]["sha256"] != build["server_sha256"]):
                raise ValueError("Unexpected server or benchmark build")
        report["e8"] = observations(source)
        if source:
            view = outcomes(source, report["e8"])
            view["performance"] = {name: row["status"] for name, row in view["performance"].items()}
            report["outcomes"] = view
        if windows:
            report["observer"] = observer_windows(source, json.loads(windows, object_pairs_hook=capacity.unique))
        if not failed:
            check_pair(source, report["e8"])
            if build and (not windows or report["observer"]["misses"]):
                raise ValueError("Missing or failed capacity observations")
    return report


def main():
    directory = Path(os.environ["RUNNER_TEMP"])
    base = directory / "vultr"
    stages = (base / "stages").read_text().splitlines()
    raw = base / "results"
    windows = base / "windows"
    caller = os.environ["GITHUB_SHA"]
    if os.environ.get("GITHUB_REPOSITORY") == "git-rust/git-crab":
        if os.environ["SERVER_SHA"] != caller or os.environ["CANDIDATE_SHA"] != caller:
            raise ValueError("Release revision mismatch")
        driver = os.environ.get("DRIVER_SHA", "")
    else:
        driver = caller
    build = {"revision": capacity.digest(driver, 40),
             "server_checkout_revision": capacity.digest(os.environ["SERVER_SHA"], 40),
             "server_revision": capacity.digest(os.environ["CANDIDATE_SHA"], 40),
             "ce_revision": capacity.CE, "ce_version": "19.6.2"}
    if sys.argv[2] != "none":
        build["server_sha256"] = capacity.digest(sys.argv[2])
    mode, failed = os.environ["MODE"], int(sys.argv[1]) != 0
    try:
        report = summarize(mode, stages, failed, raw.read_bytes() if raw.exists() else None,
                           build=build, windows=windows.read_bytes() if windows.exists() else None)
    except (ValueError, RecursionError):
        if mode != "preflight" or failed:
            raise
        report = summarize(mode, stages, True, None)
    report.update(build, provider="vultr", plan=PLAN, region=REGION)
    (directory / "benchmark.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")
    summary = f"Workload passed = {report['workload_passed']}. Last stage = {report['last_stage']}."
    if report["mode"] == "preflight":
        summary += f"\n\nPreflight {report['checks']['preflight']}. Round A did not start. Behavioral passes = 0."
        if "preflight" in report:
            summary += "\n\nVerified two isolation trials, five container removals and clock recovery."
    if "outcomes" in report:
        view = report["outcomes"]
        summary += f"\n\nSchema diagnostic: {view['schema_diagnostic']}"
        for label, rows in (("Direct startup", view["direct_startup"]), ("Conversion", view["conversion"])):
            summary += f"\n\n{label} — CE to GitCrab: {rows['ce_to_forge']}, GitCrab to CE: {rows['forge_to_ce']}"
        summary += f"\n\nReplay: {view['replay']}"
        summary += f"\n\nPerformance A: {view['performance']['A']}, B: {view['performance']['B']}"
        summary += f"\n\nFull replacement: {view['full_replacement']}"
    print(summary)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
        print(f"### Vultr {report['mode']} on `{PLAN}` in `{REGION}`\n\n{summary}", file=out)
        print(f"\nBenchmark revision `{report['revision']}`", file=out)
        print(f"\nGitLab FOSS CE {report['ce_version']} (reference pin)", file=out)
        if report["server_checkout_revision"] != report["server_revision"]:
            print(f"\nCompatibility checkout `{report['server_checkout_revision']}`", file=out)
        print(f"\nServer revision `{report['server_revision']}`", file=out)
        print("\nCheck the cleanup step to confirm the Vultr instance was removed.", file=out)
    if not failed and not report["workload_passed"]:
        raise ValueError("Invalid preflight evidence")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError, OSError):
        sys.exit("Invalid or unavailable lab report")
