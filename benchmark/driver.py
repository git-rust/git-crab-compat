"""Run registered benchmark checks with the prepared GitCrab test runner."""

import argparse
import csv
from functools import cache
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parent
MATRIX = ROOT / "tests/scenarios.tsv"
SUITES = ("tests/compat/benchmark/", "tests/compat/db_swap/")
POSTGRES = {
    "compat.benchmark.test_schema_pg": "GITCRAB_SCHEMA_TEST",
    "compat.benchmark.test_snapshot_pg": "GITCRAB_SNAPSHOT_TEST",
    "compat.benchmark.test_rollback_pg": "GITCRAB_ROLLBACK_TEST",
}


@cache
def load_runner():
    path = ROOT / "scripts/compat.py"
    if not path.is_file():
        raise SystemExit("Run ./run prepare /absolute/gitcrab first.")
    spec = importlib.util.spec_from_file_location("gitcrab_compat", path)
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    original_env = runner.environment
    original_dependencies = runner.dependencies

    def scenario_environment(row, work):
        env = original_env(row, work)
        if row["name"] in POSTGRES and row["tier"] == "manual":
            env[POSTGRES[row["name"]]] = "1"
        return env

    def dependencies(row):
        missing = original_dependencies(row)
        if row["name"] in POSTGRES:
            missing += [name for name in runner.LOCAL_TOOLS if not shutil.which(name)]
        return sorted(set(missing))

    runner.environment = scenario_environment
    runner.dependencies = dependencies
    return runner


def prepared_runner():
    runner = load_runner()
    runner.ROOT = ROOT
    runner.MATRIX = MATRIX
    return runner


def inventory():
    return prepared_runner().inventory()


def command(row):
    return prepared_runner().command(row)


def environment(row, work):
    return prepared_runner().environment(row, work)


def execute(row, timeout, output):
    return prepared_runner().execute(row, timeout, output)


def benchmark_tests(rows):
    return {(r["source"], r["name"], r["tier"]) for r in rows
            if r["source"].startswith("tests/compat/benchmark/test_")}


def check_base(rows, base):
    if not re.fullmatch(r"[0-9a-f]{40}", base):
        print("Expected a full base SHA")
        return False
    prefix = subprocess.check_output(["git", "rev-parse", "--show-prefix"], cwd=ROOT, text=True).strip()
    result = subprocess.run(["git", "cat-file", "blob", f"{base}:{prefix}tests/scenarios.tsv"],
                            cwd=ROOT, capture_output=True, text=True, check=False)
    if result.returncode or not result.stdout.strip():
        print("Cannot read the base scenario inventory")
        return False
    previous = benchmark_tests(csv.DictReader(result.stdout.splitlines(), delimiter="\t"))
    if not previous:
        print("Empty base benchmark inventory")
        return False
    removed = previous - benchmark_tests(rows)
    for source, name, tier in sorted(removed):
        print("lost benchmark registration", source, name, tier)
    return not removed


def check(rows, base):
    tracked = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *SUITES],
        cwd=ROOT, text=True,
    )
    paths = {path for path in tracked.split("\0") if path.endswith(".py")}
    known = {row["source"] for row in rows}
    missing = paths - known
    stale = known - paths | {path for path in known if not (ROOT / path).is_file()}
    for group, files in (("unclassified", missing), ("missing source", stale)):
        for path in sorted(files):
            print(group, json.dumps(path))
    if missing or stale or (base is not None and not check_base(rows, base)):
        return 1
    print(f"PASS {len(paths)} Python files classified, {len(rows)} entries")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    verify = commands.add_parser("check", help="compare benchmark files with the registry")
    verify.add_argument("--base", help="also check registrations against a full base commit SHA")
    listing = commands.add_parser("list", help="show registered scenarios")
    listing.add_argument("--tier", choices=("pr", "manual", "helper", "existing", "packaged", "isolated"))
    run = commands.add_parser("run", help="run registered tests")
    selection = run.add_mutually_exclusive_group(required=True)
    selection.add_argument("name", nargs="?")
    selection.add_argument("--tier", choices=("pr",))
    selection.add_argument("--benchmark-postgres", action="store_true", help="run disposable PostgreSQL controls")
    run.add_argument("--timeout", type=int, default=180, help="seconds per scenario")
    run.add_argument("--output", type=Path, help="new summary directory outside the checkout")
    args = parser.parse_args()

    catalog = inventory()
    if args.action == "check":
        return check(catalog.values(), args.base)
    if args.action == "list":
        prepared_runner().display(row for row in catalog.values() if not args.tier or row["tier"] == args.tier)
        return 0
    rows = [row for row in catalog.values() if row["tier"] == "pr"]
    if args.benchmark_postgres:
        rows = []
        for name in POSTGRES:
            row = catalog.get(name)
            if (not row or row["source"] != "tests/" + name.replace(".", "/") + ".py"
                    or row["tier"] != "manual" or row["lifecycle"] != "fixture"
                    or row["needs"] != "git,postgres,python" or row["arguments"] != "-" or row["via"] != "-"):
                parser.error(f"Missing or unsafe PostgreSQL control {name}")
            rows.append(row)
    if args.name:
        row = catalog.get(args.name)
        if not row or row["tier"] != "pr":
            parser.error("Choose a registered offline test. PostgreSQL controls require --benchmark-postgres.")
        rows = [row]
    if args.timeout <= 0 or not rows:
        parser.error("Require a positive timeout and at least one scenario")
    if args.output:
        destination = args.output.resolve()
        checkouts = (ROOT.parent, (ROOT / "server").resolve())
        if args.output.exists() or any(destination.is_relative_to(path) for path in checkouts):
            parser.error("Choose a new summary directory outside both checkouts")
        args.output.mkdir(mode=0o700, parents=True)
    status = 0
    report = []
    for row in rows:
        result = execute(row, args.timeout, args.output)
        report.append(result)
        print(json.dumps(result, sort_keys=True), flush=True)
        status = status or result["exit"]
    if args.output:
        (args.output / "summary.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return status


if __name__ == "__main__":
    sys.exit(main())
