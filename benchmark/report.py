"""Project a GitLab CE Compatibility and Performance Benchmark evaluator report."""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "tools/vultr"))
from tools.vultr import report as public

capacity = public.capacity


def project(source):
    env = source["environment"]
    ce = env["ce"]
    if ce["version"] != "19.6.2" or ce["revision"] != capacity.CE:
        raise ValueError("unexpected reference")
    modes = source["transfer_modes"]
    if any(modes[d] not in ("direct", "converted", "blocked") for d in capacity.DIRECTIONS):
        raise ValueError("unknown transfer mode")
    if type(source["passed"]) is not bool or type(source["direct_passed"]) is not bool:
        raise ValueError("missing evaluator verdict")
    return {
        "server_sha": capacity.digest(env["forge"]["revision"], 40),
        "benchmark_sha": capacity.digest(env["driver_revision"], 40) if "driver_revision" in env else None,
        "ce_version": ce["version"],
        "ce_sha": ce["revision"],
        "evaluator_passed": source["passed"],
        "transfer_modes": {d: modes[d] for d in capacity.DIRECTIONS},
        **public.outcomes(source, public.observations(source)),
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
