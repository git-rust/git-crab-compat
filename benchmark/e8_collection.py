"""Compare unittest discovery in two trusted, prepared benchmark directories.

Run python3 -B e8_collection.py SERVER/tools/ce/benchmark COMPANION/benchmark.
Only collection runs, including for the separately reported manual PostgreSQL tests.
"""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import unittest


def names(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from names(item)
        else:
            yield item.id()


def discover(folder, pattern="test*.py"):
    loader = unittest.TestLoader()
    suite = loader.discover(str(folder), pattern=pattern)
    if loader.errors:
        raise ValueError(f"Discovery errors in {folder}/{pattern}")
    return sorted(names(suite))


def collect():
    # Use the target checkout's driver and imports, including under tools/ce.
    sys.path.insert(0, str(Path.cwd()))
    import driver

    def head(path):
        return subprocess.check_output(["git", "-C", path, "rev-parse", "HEAD"], text=True).strip()

    e8 = discover("tools/e8")
    catalog = driver.inventory()
    postgres = {}
    for name in driver.POSTGRES:
        row = catalog[name]
        source = Path(row["source"])
        if row["tier"] != "manual" or source != Path("tests", *name.split(".")).with_suffix(".py"):
            raise ValueError(f"Unexpected PostgreSQL registration for {name}")
        postgres[name] = discover(source.parent, source.name)
        if len(postgres[name]) != row["expected"]:
            raise ValueError(f"PostgreSQL count mismatch for {name}")
    return dict(benchmark_sha=head("."), server_sha=head("server"),
                e8=e8, postgres=postgres)


def compare(left, right):
    import driver

    def matching(label, a, b):
        if not a or not b or len(set(a)) != len(a) or len(set(b)) != len(b):
            raise ValueError(f"Empty or duplicate {label} tests")
        if set(a) != set(b):
            raise ValueError(f"Different {label} tests: {sorted(set(a) ^ set(b))}")

    if any(left[key] != right[key] for key in ("benchmark_sha", "server_sha")):
        raise ValueError("Different benchmark or server revisions")
    matching("E8", left["e8"], right["e8"])
    if left["postgres"].keys() != right["postgres"].keys() or left["postgres"].keys() != driver.POSTGRES.keys():
        raise ValueError("Missing or extra PostgreSQL family")
    for name in driver.POSTGRES:
        matching("PostgreSQL " + name, left["postgres"][name], right["postgres"][name])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("benchmarks", type=Path, nargs=2)
    args = parser.parse_args()
    # A separate interpreter per layout prevents imports from the other checkout.
    command = [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--collect"]
    try:
        left, right = (json.loads(subprocess.check_output(command, cwd=root)) for root in args.benchmarks)
        compare(left, right)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.error(str(error))
    print(json.dumps(left, indent=2, sort_keys=True))


if __name__ == "__main__":
    if sys.argv[1:] == ["--collect"]:
        print(json.dumps(collect()))
    else:
        main()
