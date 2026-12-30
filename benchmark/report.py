"""Project a GitLab CE Compatibility and Performance Benchmark evaluator report."""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "tools/vultr"))
from tools.vultr import report as public

capacity = public.capacity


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


def performance(data, budget):
    if not data or capacity.round_skipped(budget):
        return {"status": "missing"}
    status = public.budget_status(budget) if type(budget.get("passed")) is bool else "missing"

    def measured(row, fields):
        nonlocal status
        values = {key: row.get(key) for key in fields}
        if None in values.values():
            status = "missing"
        return values

    result = {"resources": {}}
    for side in capacity.SIDES:
        result[side] = {}
        load = (data.get("load") or {}).get(side) or {}
        for op in public.OPERATIONS:
            values = public.metrics(op, load.get(op) or {})
            row = measured(values, public.COUNTS + public.TIMES)
            if op == "ci.pipeline":
                row["queue_ms"] = measured(values.get("queue_ms", {}), public.PERCENTILES)
            result[side][op] = row
        for window in capacity.WINDOWS:
            pair = (data.get("resources") or {}).get(window) or {}
            raw = (pair.get(side) or {}).get("total") or {}
            totals = public.numbers(raw, capacity.COUNTERS)
            result["resources"].setdefault(window, {})[side] = measured(totals, capacity.COUNTERS)
    return {"status": status, **result}


def project(source):
    env = source["environment"]
    ce = env["ce"]
    if ce["version"] != "19.6.2" or ce["revision"] != capacity.CE:
        raise ValueError("unexpected reference")
    exchange = source["exchange"]
    modes = source["transfer_modes"]
    rounds = source["rounds"]
    if type(source["passed"]) is not bool or type(source["direct_passed"]) is not bool:
        raise ValueError("missing evaluator verdict")
    startup, conversion = {}, {}
    for direction in capacity.DIRECTIONS:
        path = exchange.get(direction, {})
        direct = path.get("direct", {}).get("passed")
        converted = path.get("converted", {}).get("passed")
        mode = modes[direction]
        if mode not in ("direct", "converted", "blocked"):
            raise ValueError("unknown transfer mode")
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
        "server_sha": capacity.digest(env["forge"]["revision"], 40),
        "benchmark_sha": capacity.digest(env["driver_revision"], 40) if "driver_revision" in env else None,
        "ce_version": ce["version"],
        "ce_sha": ce["revision"],
        "evaluator_passed": source["passed"],
        "transfer_modes": {d: modes[d] for d in capacity.DIRECTIONS},
        "schema_diagnostic": schema_diagnostic(*(exchange.get(d, {}).get("direct") for d in capacity.DIRECTIONS)),
        "direct_startup": startup,
        "conversion": conversion,
        "replay": replay,
        "performance": {k: performance(rounds.get(k), source["budgets"].get(k) or {}) for k in "AB"},
        "full_replacement": "not_assessed" if source["direct_passed"] and all(
            modes[d] == "direct" and startup[d] == "passed" for d in capacity.DIRECTIONS) else "NO-GO",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="Evaluator report.json")
    args = parser.parse_args()
    try:
        path = Path(os.environ.get("BENCHMARK_CALLER_DIR", ".")) / args.input
        source = json.loads(path.read_bytes(), object_pairs_hook=capacity.unique)
        print(json.dumps(project(source), indent=2, allow_nan=False))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        print("Missing or invalid benchmark report.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
