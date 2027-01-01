"""Check the manual inventory and the default replacement report without measuring anything."""
import argparse
import csv
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
SERVER = (ROOT / "scripts").resolve().parent
PROGRAMS = {
    "ci_performance", "compat.ce_web_performance", "compat.source_load", "git_load",
    "mr_performance", "package_performance", "performance", "pipeline_performance", "wiki_performance",
}


def registrations(rows):
    selected = {}
    for row in rows:
        name = row["name"]
        if name not in PROGRAMS:
            continue
        if (name in selected or row["source"] != "tests/" + name.replace(".", "/") + ".py"
                or (row["tier"], row["expected"], row["lifecycle"]) != ("manual", "1", "external")):
            raise ValueError(f"invalid manual registration: {name}")
        selected[name] = row
    if missing := PROGRAMS - selected.keys():
        raise ValueError(f"missing manual registrations: {sorted(missing)}")
    return selected


def default_arguments(paired, directory):
    # Stop immediately after the server's real parser, before its CE and binary preflight.
    class Parsed(Exception):
        pass

    parse = argparse.ArgumentParser.parse_args

    def capture(parser):
        raise Parsed(parse(parser, [
            "--ce-base", "http://127.0.0.1:1", "--ce-actors", ".", "--ce-qa-group", "fixture",
            "--upstream", ".", "--output", directory, "--declarations", ".", "--round", "A",
            "--run-id", "offline",
        ]))

    with patch.object(argparse.ArgumentParser, "parse_args", capture):
        try:
            paired.main()
        except Parsed as parsed:
            return parsed.args[0]
    raise AssertionError("the report did not parse its CLI")


class ManualTiming(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with (SERVER / "tests/scenarios.tsv").open(encoding="utf-8") as source:
            cls.rows = list(csv.DictReader(source, delimiter="\t"))

    def test_missing_registration(self):
        actual = registrations(self.rows)
        self.assertEqual(set(actual), PROGRAMS)
        for name in PROGRAMS:
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "missing manual registrations"):
                registrations(row for row in self.rows if row["name"] != name)

    def test_documented_commands_and_help(self):
        rows = registrations(self.rows)
        guide = (ROOT / "manual_timing.md").read_text(encoding="utf-8")
        table = [line.split("|")[1:-1] for line in guide.splitlines() if line.startswith("| `")]
        self.assertCountEqual([cells[0].strip(" `") for cells in table], PROGRAMS)
        for cells in table:
            name, required, optional, imports = (cell.strip(" `") for cell in cells)
            with self.subTest(name=name), tempfile.TemporaryDirectory() as work:
                self.assertEqual(rows[name]["arguments"], required)
                path = SERVER / rows[name]["source"]
                help_text = subprocess.run([sys.executable, "-B", path, "--help"], cwd=work, env={},
                                           capture_output=True, text=True, check=True, timeout=10).stdout
                flags = r"--[a-z-]+"
                self.assertEqual(set(re.findall(flags, help_text)) - {"--help"},
                                 set(re.findall(flags, required + " " + optional)))
                self.assertEqual(set(re.findall(r"^(?:from|import) (performance|smoke|run|ce_web_gateway)\b",
                                                path.read_text(), re.M)), set(imports.split()))

    def test_one_json_example_per_program(self):
        guide = (ROOT / "manual_timing.md").read_text(encoding="utf-8")
        examples = re.findall(r"^### (\S+)\n[^#]+?^`(\{.+\})`$", guide, re.M)
        self.assertCountEqual([name for name, _ in examples], PROGRAMS)
        for name, example in examples:
            with self.subTest(name=name):
                self.assertTrue(json.loads(example))

    def test_replacement_report_without_performance(self):
        with patch.dict(sys.modules), patch.object(sys, "path", [str(SERVER / "tests/compat"), *sys.path]):
            import replacement_report as paired

        def schema_fixture(command, log, env, secrets):
            self.assertEqual(command[1], paired.HERE / "run.py")
            target = command[command.index("--label") + 1]
            data = dict(target=target, gitlab_ce=paired.PIN, run_id="offline", round="A",
                        checks=[dict(schema=k, http=200, errors=[]) for k in paired.qa_report.REST_SCHEMAS])
            if target == "forge":
                data.update(forge="b" * 40, binary_sha256="c" * 64, source_dirty=False)
            log.parent.mkdir(parents=True)
            (log.parent / "report.json").write_text(json.dumps(data))
            return 0

        with tempfile.TemporaryDirectory() as directory, patch.object(paired, "execute", schema_fixture):
            args = default_arguments(paired, directory)
            self.assertFalse(args.performance)
            candidate = dict(browser="chrome", run_id="offline", ce_revision=paired.PIN,
                             revision="b" * 40, binary_sha256="c" * 64)
            report = dict(results=[], candidate=candidate, round="A", qa_plan={"suites": {}})
            for target in ("ce", "forge"):
                with redirect_stdout(StringIO()):
                    paired.target_checks(args, target, {}, report, [])
                schema, timing = report["results"][-2:]
                self.assertEqual((schema["mode"], schema["status"]), ("schemas", "passed"))
                self.assertEqual((timing["target"], timing["mode"], timing["criterion"]),
                                 (target, "performance", "E07.02.02-01"))
                self.assertEqual(timing["status"], "skipped")
                self.assertIsNone(timing["evidence"])
                self.assertIn("--performance", timing["reason"])
                self.assertFalse((args.output / target / "performance.json").exists())
