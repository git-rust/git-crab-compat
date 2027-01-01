"""Synthetic REST, Git and browser pair. Docker and browser operations are local doubles."""
from collections import Counter
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import browser_evidence
import git_evidence
import preflight_runtime
from rest_evidence import Pins
import rest_pair
import ledger

IDS = {"ce": "a" * 64, "forge": "b" * 64}
LABELS = {"ce": "c" * 32, "forge": "d" * 32}
SCRIPTS = ("project_accounts.rb", "rest_seed.rb", "rest_observer.rb", "rest_fixture.rb")
SUMMARY = '{"behavioral_passes":0,"statuses":{"match":30},"slice_match":true}'
SCOPE = dict(baseline_lock_sha256="b"*64, reviewed_lock_sha256="c"*64,
             baseline_plan_sha256="d"*64, reviewed_plan_sha256="e"*64,
             required=4026, missing_before=4026, missing_after=4016, bindings=10)


class Pair(unittest.TestCase):
    def new_lab(self):
        self.lab = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (self.lab / "reviewed").mkdir()
        self.inputs = self.lab / "inputs"
        self.inputs.mkdir()
        self.runtime.prepare.return_value = self.inputs
        self.events = []

    def setUp(self):
        self.runtime = self.enterContext(patch.object(rest_pair, "runtime"))
        self.new_lab()
        for name in SCRIPTS:
            (self.lab / name).write_bytes(b"fixture")
        self.enterContext(patch.object(rest_pair, "HERE", self.lab))
        self.stdout = self.enterContext(redirect_stdout(StringIO()))
        self.stderr = self.enterContext(redirect_stderr(StringIO()))
        self.runtime.RUBY = "/opt/gitlab/embedded/bin/ruby"
        self.runtime.container.side_effect = self.container
        self.runtime.observe.side_effect = self.facts
        self.runtime.docker.side_effect = self.docker
        self.owners = {"gitcrab.preflight=" + LABELS[side]: cid for side, cid in IDS.items()}
        self.runtime.owned.side_effect = self.owners.get
        self.states = {cid: f"{cid} true 2026-01-01T00:00:00Z {LABELS[side]} none" for side, cid in IDS.items()}
        self.clock = self.enterContext(patch.object(rest_pair.preflight_clock, "verify"))
        self.clock.return_value = dict(start_ns="1000000000", end_ns="1010000000", resolution_ns=1,
                                       boot_sha256="e"*64, restarted=True, missing_rejected=True, changed_rejected=True)
        self.evidence = Mock()
        self.users = Mock()
        self.git = Mock(wraps=git_evidence)
        self.browser = Mock(wraps=browser_evidence)
        self.browser_runtime = Mock()
        self.scope = Mock()
        self.scope.snapshot.side_effect = self.snapshot
        self.enterContext(patch.dict(sys.modules, rest_evidence=self.evidence, users_evidence=self.users,
                                     git_evidence=self.git, browser_evidence=self.browser,
                                     browser_runtime=self.browser_runtime, rest_scope=self.scope))
        self.evidence.capture.side_effect = self.capture
        self.evidence.verify.side_effect = self.verify
        self.users.capture.side_effect = self.capture_users
        self.users.verify.side_effect = self.verify_users
        self.pins = Pins("1"*64, "2"*64, "3"*64)
        self.users_result = dict(self.pins._asdict(), statuses=Counter(match=3), observed=6, behavioral_passes=0)
        self.names = dict(owner="private-owner", absent="private-absent")
        self.user_response = dict(status=200, body=["private"], transport=True, fixture_ok=True, effects=[])
        self.git.capture.side_effect = self.capture_git
        self.git.verify.side_effect = self.verify_git
        self.git_pins = Pins("4"*64, "5"*64, "6"*64)
        self.tool = dict(version="2.45.1", sha256="7"*64)
        self.git_result = dict(self.git_pins._asdict(), statuses=Counter(match=1), observed=4,
                               behavioral_passes=0, tool=self.tool)
        self.browser_runtime.prepare.side_effect = lambda lab: self.events.append("prepare-browser")
        self.browser_runtime.read.side_effect = self.read_browser
        self.browser.capture.side_effect = self.capture_browser
        self.browser.verify.side_effect = self.verify_browser
        self.browser_pins = Pins("8"*64, "9"*64, "a"*64)
        checks = dict(status=200, route=True, login=True, form=True, username=True, submit=True,
                      blocked=0, first_block="none")
        self.browser_result = dict(self.browser_pins._asdict(), statuses={"match": 1}, observed=2,
                                   checks={"reference": checks.copy(), "candidate": checks.copy()},
                                   behavioral_passes=0, tool=dict(playwright="1.66.1", chromium="159.0.0.0"))
        self.expected = Pins("f"*64, "0"*64, "7"*64)
        self.summary = SUMMARY
        self.seeds = {side: {"project": i, "commit": "f"*40} for i, side in enumerate(IDS, 1)}
        self.response = dict(status=404, headers={}, body={"message": "private"}, transport=True,
                             fixture_ok=True, effects=[])
        self.finish = "ready"
        self.cleanup_failure = self.change = self.error = None
        self.fail_at = ("ce", "read")

    def snapshot(self, lab):
        self.assertEqual(lab, self.lab)
        self.events.append("scope")
        return SCOPE.copy()

    @contextmanager
    def container(self, side, inputs):
        self.assertEqual(inputs, self.inputs)
        self.events.append("start-" + side)
        try:
            yield IDS[side]
        finally:
            self.events.append("cleanup-" + side)
            if self.cleanup_failure == side:
                raise RuntimeError("private")

    def facts(self, side, cid):
        self.assertEqual(cid, IDS[side])
        ce = side == "ce"
        stores = dict.fromkeys(rest_pair.preflight.STORES, 11 if ce else 12)
        if ce:
            stores["keys"] = 13
        return dict(uid=999 if ce else 65534, netns=21 if ce else 22, cpu_max=300000,
                    memory_bytes=12884901888, stores=stores, key_sha256=LABELS[side]*2)

    def docker(self, *args, **kwargs):
        if args[0] == "inspect":
            self.assertIn(".State.StartedAt", args[-2])
            self.assertIn(".State.Running", args[-2])
            self.assertIn("gitcrab.preflight", args[-2])
            self.assertIn(".HostConfig.NetworkMode", args[-2])
            return self.states[args[-1]]
        side, action = args[4:6]
        self.assertEqual(args[:4], ("exec", IDS[side], self.runtime.RUBY, "/inputs/rest_fixture.rb"))
        self.assertIn("fail-" + action, kwargs["failure_codes"])
        self.events.append(action + "-" + side)
        if self.error and self.fail_at == (side, action):
            failure = subprocess.CompletedProcess(args, 1, b"", (self.error + "\n").encode())
            with patch.object(subprocess, "run", return_value=failure):
                return preflight_runtime.docker(*args, **kwargs)
        if action == "seed":
            return json.dumps(self.seeds[side])
        if action == "read":
            self.assertIn("fail-observer", kwargs["failure_codes"])
            self.assertEqual(args[6:], self.current)
            return json.dumps(self.response)
        if action == "user":
            self.assertEqual((side, *args[6:]), self.current)
            return json.dumps(self.names if args[6] == "names" else self.user_response)
        if action == "git":
            self.assertEqual((side, *args[6:]), self.current)
            return json.dumps(self.tool if args[6] == "tool" else self.git_response)
        self.assertEqual(action, "finish")
        return self.finish

    def capture(self, lab, initial, seeds, request):
        self.assertEqual(lab, self.lab)
        self.assertEqual(initial, {side: self.facts(side, cid) for side, cid in IDS.items()})
        self.assertEqual(seeds, self.seeds)
        self.events.append("capture")
        if self.change:
            self.change()
        for side in ("reference", "candidate"):
            for role, method, target in self.plan:
                self.current = (role, method, target)
                self.assertEqual(request(side, role, target, method),
                                 dict(self.response, method=method, request=target))
        return self.expected

    def capture_users(self, lab, initial, seeds, read):
        self.assertEqual(lab, self.lab)
        self.assertEqual(initial, {side: self.facts(side, cid) for side, cid in IDS.items()})
        self.assertEqual(seeds, self.seeds)
        self.events.append("capture-users")
        for side, container in (("reference", "ce"), ("candidate", "forge")):
            for operation in ("names", "identity", "list", "known", "absent"):
                self.current = (container, operation)
                self.assertEqual(read(side, operation), self.names if operation == "names" else self.user_response)
        return self.pins

    def capture_git(self, lab, initial, seeds, read):
        self.assertEqual((lab, initial, seeds), self.users.capture.call_args.args[:3])
        self.events.append("capture-git")
        sides = (("reference", "ce"), ("candidate", "forge"))
        for side, container in sides:
            self.current = (container, "tool")
            self.assertEqual(read(side, "tool"), self.tool)
        for side, container in sides:
            for operation in ("refs", "clone"):
                self.current = (container, operation)
                oid = seeds[container]["commit"]
                self.git_response = dict(tool=self.tool, exit=0, branch="main", head=oid, main=oid, zulu=oid,
                                         ref_count=2, tree="9"*40 if operation == "clone" else None)
                self.assertEqual(read(side, operation), self.git_response)
        return self.git_pins

    def read_browser(self, lab, side, cid, netns):
        self.assertEqual((lab, cid, netns), (self.lab, IDS[side], self.facts(side, cid)["netns"]))
        self.events.append("browser-" + side)
        return {"private": side}

    def capture_browser(self, lab, initial, seeds, read):
        self.assertEqual((lab, initial, seeds), self.git.capture.call_args.args[:3])
        self.events.append("capture-browser")
        self.assertEqual(read("reference"), {"private": "ce"})
        self.assertEqual(read("candidate"), {"private": "forge"})
        return self.browser_pins

    @property
    def plan(self):
        return json.loads((self.inputs / "rest_plan.json").read_text())

    def verify(self, lab, expected):
        self.assertEqual(lab, self.lab)
        self.assertIs(expected, self.expected)
        self.assertEqual(self.events[-2:], ["cleanup-forge", "cleanup-ce"])
        self.events.append("verify")
        return self.summary

    def verify_users(self, lab, pins):
        self.assertEqual(lab, self.lab)
        self.assertIs(pins, self.pins)
        self.assertEqual(self.events[-3:], ["cleanup-forge", "cleanup-ce", "verify"])
        self.events.append("verify-users")
        return self.users_result

    def verify_git(self, lab, pins):
        self.assertEqual(lab, self.lab)
        self.assertIs(pins, self.git_pins)
        self.assertEqual(self.events[-4:], ["cleanup-forge", "cleanup-ce", "verify", "verify-users"])
        self.events.append("verify-git")
        return self.git_result

    def verify_browser(self, lab, pins):
        self.assertEqual(lab, self.lab)
        self.assertIs(pins, self.browser_pins)
        self.assertEqual(self.events[-5:], ["cleanup-forge", "cleanup-ce", "verify", "verify-users", "verify-git"])
        self.events.append("verify-browser")
        return self.browser_result

    def assert_receipts(self):
        first, second, third, fourth, fifth = self.stdout.getvalue().splitlines()
        self.assertEqual(first, self.summary)
        self.assertEqual(json.loads(second), {"users": self.users_result})
        self.assertEqual(json.loads(third), {"git": self.git_result})
        self.assertEqual(json.loads(fourth), {"browser": self.browser_result})
        receipts = {"rest": self.expected.receipt, "users": self.pins.receipt,
                    "git": self.git_pins.receipt, "browser": self.browser_pins.receipt}
        receipt = ledger.digest(ledger.encode({"scope": SCOPE, "receipts": receipts}))
        self.assertEqual(json.loads(fifth), {"scope": dict(SCOPE, receipt=receipt)})
        self.assertNotIn("private", self.stdout.getvalue())

    def rejected(self):
        if self.events:
            self.new_lab()
        self.assertEqual(rest_pair.main([str(self.lab)]), 2)
        self.assertEqual(self.stdout.getvalue(), "")
        self.assertNotIn("private", self.stderr.getvalue())
        self.assertEqual(self.events[-2:], ["cleanup-forge", "cleanup-ce"])
        self.evidence.verify.assert_not_called()
        self.users.verify.assert_not_called()
        self.git.verify.assert_not_called()
        self.browser.verify.assert_not_called()

    def test_exact_plan_and_both_cleanups_before_summary(self):
        self.assertEqual(rest_pair.main([str(self.lab)]), 0, self.stderr.getvalue())
        self.assert_receipts()
        self.assertEqual(self.stderr.getvalue(), "")
        self.assertEqual({p.name for p in self.inputs.iterdir()}, {*SCRIPTS, "rest_plan.json"})
        for p in self.inputs.iterdir():
            self.assertEqual(p.stat().st_mode & 0o777, 0o644)
        plan = rest_pair.rest_requests
        expected = {(role, route.split()[0], target) for role in plan.ROLES for route in plan.ROUTES
                    for target in plan.targets(role, route).values()}
        self.assertEqual([tuple(row) for row in self.plan], sorted(expected))
        self.assertEqual(self.events, ["scope", "prepare-browser", "start-ce", "start-forge", "seed-ce", "seed-forge", "capture",
                                       *(["read-ce"] * len(expected)), *(["read-forge"] * len(expected)),
                                       "capture-users", *(["user-ce"] * 5), *(["user-forge"] * 5),
                                       "capture-git", "git-ce", "git-forge", "git-ce", "git-ce", "git-forge", "git-forge",
                                       "capture-browser", "browser-ce", "browser-forge",
                                       "finish-ce", "finish-forge", "cleanup-forge", "cleanup-ce",
                                       "verify", "verify-users", "verify-git", "verify-browser", "scope"])
        self.git.check_tool.assert_called_once_with(self.tool)
        self.browser_runtime.prepare.assert_called_once_with(self.lab)
        self.browser.check_tool.assert_called_once_with(self.browser_result["tool"])
        self.browser.check_checks.assert_called_once_with(self.browser_result["checks"])

    def test_invalid_scope_prevents_provisioning(self):
        self.scope.snapshot.side_effect = ValueError("private")
        self.assertEqual(rest_pair.main([str(self.lab)]), 2)
        self.assertEqual(self.stdout.getvalue(), "")
        self.assertEqual(self.stderr.getvalue(), "scope\n")
        self.runtime.prepare.assert_not_called()
        self.clock.assert_not_called()
        self.browser_runtime.prepare.assert_not_called()
        self.runtime.container.assert_not_called()

    def test_rehashed_scope_after_capture_prevents_all_output(self):
        changed_plan = ledger.digest(b"changed")
        changed_lock = ledger.digest(ledger.encode({"plan_sha256": changed_plan}))
        self.scope.snapshot.side_effect = [SCOPE, dict(SCOPE, reviewed_lock_sha256=changed_lock,
                                                       reviewed_plan_sha256=changed_plan)]
        self.assertEqual(rest_pair.main([str(self.lab)]), 2)
        self.assertEqual(self.events[-1], "verify-browser")
        self.assertEqual(self.stdout.getvalue(), "")
        self.assertEqual(self.stderr.getvalue(), "verify-scope\n")

    def test_isolation_failure_prevents_writes(self):
        with patch.object(rest_pair.preflight, "controls", side_effect=ValueError("private")):
            self.rejected()
        self.assertNotIn("seed-ce", self.events)

    def test_difference_keeps_verified_summary_but_fails(self):
        self.summary = '{"behavioral_passes":0,"statuses":{"match":29,"difference":1},"slice_match":false}'
        self.assertEqual(rest_pair.main([str(self.lab)]), 1)
        self.assert_receipts()
        self.assertEqual(self.stderr.getvalue(), "")

    def test_invalid_clock_prevents_provisioning(self):
        self.clock.return_value["restarted"] = False
        self.assertEqual(rest_pair.main([str(self.lab)]), 2)
        self.runtime.container.assert_not_called()
        self.assertEqual(self.stdout.getvalue(), "")

    def test_changed_commit_prevents_capture(self):
        self.seeds["forge"]["commit"] = "0"*40
        self.rejected()
        self.evidence.capture.assert_not_called()

    def test_untyped_project_prevents_capture(self):
        self.seeds["ce"]["project"] = True
        self.rejected()
        self.evidence.capture.assert_not_called()

    def test_allowlisted_response_preserves_negative_observer_facts(self):
        self.response.update(transport=False, fixture_ok=False, effects=["unexpected"])
        self.summary = '{"behavioral_passes":0,"statuses":{"lab_error":30},"slice_match":false}'
        self.assertEqual(rest_pair.main([str(self.lab)]), 2)
        self.assert_receipts()

    def test_incomplete_or_unverified_data_has_no_summary(self):
        self.evidence.verify.side_effect = ValueError("private")
        self.assertEqual(rest_pair.main([str(self.lab)]), 2)
        self.assertEqual(self.stdout.getvalue(), "")
        self.assertEqual(self.stderr.getvalue(), "verify\n")

    def test_invalid_oracle_takes_priority_over_difference(self):
        self.summary = '{"statuses":{"match":28,"difference":1,"invalid_oracle":1},"slice_match":false}'
        self.assertEqual(rest_pair.main([str(self.lab)]), 2)
        self.assert_receipts()

    def test_users_difference_fails_even_when_t02_matches(self):
        self.users_result["statuses"] = Counter(match=2, difference=1)
        self.assertEqual(rest_pair.main([str(self.lab)]), 1)
        self.assert_receipts()

    def test_users_bad_reference_overrides_t02_difference(self):
        self.summary = '{"behavioral_passes":0,"statuses":{"difference":30},"slice_match":false}'
        self.users_result["statuses"] = Counter(match=2, invalid_oracle=1)
        self.assertEqual(rest_pair.main([str(self.lab)]), 2)
        self.assert_receipts()

    def test_users_unplanned_side_role_or_operation_never_reaches_fixture(self):
        for args in (("ce", "names"), ("private", "list"), ("reference", "owner"), ("candidate", "/private")):
            with self.subTest(args=args):
                self.users.capture.side_effect = lambda *a: a[-1](*args)
                self.rejected()
                self.assertNotIn("user-ce", self.events)
                self.assertNotIn("user-forge", self.events)

    def test_users_recheck_container_ownership(self):
        def lose_owner(lab, initial, seeds, read):
            self.owners.clear()
            return self.capture_users(lab, initial, seeds, read)

        self.users.capture.side_effect = lose_owner
        self.rejected()
        self.assertNotIn("user-ce", self.events)

    def test_users_reject_extra_fields_from_fixture(self):
        for row in (self.names, self.user_response):
            with patch.dict(row, role="private"):
                self.rejected()
                self.assertIn("user-ce", self.events)

    def test_users_only_public_failure_code_reaches_stderr(self):
        self.fail_at = ("forge", "user")
        for self.error, expected in (("fail-user", "user-forge fail-user"), ("fail-user private", "user-forge")):
            self.rejected()
            self.assertEqual(self.stderr.getvalue().splitlines()[-1], expected)

    def test_users_verification_failure_never_prints_partial_receipts(self):
        self.users.verify.side_effect = ValueError("private")
        self.assertEqual(rest_pair.main([str(self.lab)]), 2)
        self.assertEqual(self.stdout.getvalue(), "")
        self.assertEqual(self.stderr.getvalue(), "verify-users\n")

    def test_users_malformed_pins_counts_or_extra_data_are_not_public(self):
        for change in (dict(receipt="0"*64), dict(run_sha256="0"*64), dict(metadata_sha256="0"*64),
                       dict(extra="private"), dict(observed=6.0), dict(observed=5), dict(behavioral_passes=False),
                       dict(behavioral_passes=1), dict(statuses={"match": 2}), dict(statuses={"match": 3.0}),
                       dict(statuses={"match": 2, "difference": True}), dict(statuses={"match": 4, "difference": -1}),
                       dict(statuses={"private": 3})):
            with self.subTest(change=change), patch.dict(self.users_result, change):
                self.new_lab()
                self.assertEqual(rest_pair.main([str(self.lab)]), 2)
                self.assertEqual(self.stdout.getvalue(), "")
                self.assertEqual(self.stderr.getvalue().splitlines()[-1], "verify-users")

    def test_users_digest_must_be_valid_even_if_pins_agree(self):
        self.pins = self.pins._replace(receipt="A"*64)
        self.users_result.update(self.pins._asdict())
        self.assertEqual(rest_pair.main([str(self.lab)]), 2)
        self.assertEqual(self.stdout.getvalue(), "")

    def test_git_difference_keeps_all_receipts(self):
        self.git_result["statuses"] = Counter(difference=1)
        self.assertEqual(rest_pair.main([str(self.lab)]), 1)
        self.assert_receipts()

    def test_git_invalid_oracle_overrides_users_difference(self):
        self.users_result["statuses"] = Counter(difference=3)
        self.git_result["statuses"] = Counter(invalid_oracle=1)
        self.assertEqual(rest_pair.main([str(self.lab)]), 2)
        self.assert_receipts()

    def test_git_rejects_unplanned_side_role_and_operation(self):
        for args in (("ce", "tool"), ("private", "refs"), ("reference", "reporter"), ("candidate", "push")):
            with self.subTest(args=args):
                self.git.capture.side_effect = lambda *a: a[-1](*args)
                self.rejected()
                self.assertNotIn("git-ce", self.events)
                self.assertNotIn("git-forge", self.events)

    def test_git_rechecks_ownership_before_each_operation(self):
        def lose_owner(lab, initial, seeds, read):
            self.current = ("ce", "tool")
            read("reference", "tool")
            self.owners.clear()
            return read("reference", "refs")

        self.git.capture.side_effect = lose_owner
        self.rejected()
        self.assertEqual(self.events.count("git-ce"), 1)

    def test_git_reports_only_known_failure_code(self):
        self.fail_at = ("ce", "git")
        for self.error, expected in (("fail-git", "git-ce fail-git"), ("fail-git private", "git-ce")):
            self.rejected()
            self.assertEqual(self.stderr.getvalue().splitlines()[-1], expected)

    def test_git_rejects_invalid_tool_before_any_publication(self):
        for change in (dict(version="2.45.1\nprivate"), dict(version="2.45.1." + "a"*58),
                       dict(sha256="A"*64), dict(extra="private")):
            with self.subTest(change=change):
                self.new_lab()
                self.git_result["tool"] = dict(self.tool, **change)
                self.assertEqual(rest_pair.main([str(self.lab)]), 2)
                self.git.check_tool.assert_called_with(self.git_result["tool"])
                self.assertEqual(self.stdout.getvalue(), "")
                self.assertEqual(self.stderr.getvalue().splitlines()[-1], "verify-git")

    def assert_bad_client_receipts(self, result, stage):
        for change in (dict(receipt=self.pins.receipt), dict(extra="private"), dict(observed=6),
                       dict(observed=float(result["observed"])), dict(behavioral_passes=False),
                       dict(statuses={"match": True}), dict(statuses={"match": 2})):
            with self.subTest(change=change), patch.dict(result, change):
                self.new_lab()
                self.assertEqual(rest_pair.main([str(self.lab)]), 2)
                self.assertEqual(self.stdout.getvalue(), "")
                self.assertEqual(self.stderr.getvalue().splitlines()[-1], stage)

    def test_git_rejects_malformed_receipt_without_partial_output(self):
        self.assert_bad_client_receipts(self.git_result, "verify-git")

    def test_browser_prepare_failure_prevents_starting_either_server(self):
        self.browser_runtime.prepare.side_effect = ValueError("private")
        self.assertEqual(rest_pair.main([str(self.lab)]), 2)
        self.runtime.container.assert_not_called()
        self.assertEqual(self.stderr.getvalue(), "prepare-browser\n")
        self.assertEqual(self.stdout.getvalue(), "")

    def test_browser_only_accepts_plan_sides(self):
        for side in ("private", "ce", "forge"):
            with self.subTest(side=side):
                self.browser.capture.side_effect = lambda *a: a[-1](side)
                self.rejected()
                self.browser_runtime.read.assert_not_called()
                self.assertEqual(self.stderr.getvalue().splitlines()[-1], "capture-browser")

    def test_browser_checks_ownership_immediately_before_read(self):
        def lose_owner(lab, initial, seeds, read):
            self.owners.clear()
            return read("candidate")

        self.browser.capture.side_effect = lose_owner
        self.rejected()
        self.browser_runtime.read.assert_not_called()
        self.assertEqual(self.stderr.getvalue(), "browser-forge\n")

    def test_browser_rejects_server_restart_during_read_before_next_probe(self):
        def restart(lab, side, cid, netns):
            self.states[cid] = self.states[cid].replace("2026", "2027")
            return self.read_browser(lab, side, cid, netns)

        self.browser_runtime.read.side_effect = restart
        self.rejected()
        self.assertNotIn("browser-forge", self.events)
        self.assertEqual(self.stderr.getvalue(), "browser-ce\n")

    def test_browser_interruption_runs_both_cleanups(self):
        self.browser_runtime.read.side_effect = KeyboardInterrupt("private")
        self.rejected()
        self.assertEqual(self.stderr.getvalue(), "browser-ce\n")

    def test_browser_difference_fails_even_if_other_clients_match(self):
        self.browser_result["statuses"] = {"difference": 1}
        self.browser_result["checks"]["candidate"]["login"] = False
        self.assertEqual(rest_pair.main([str(self.lab)]), 1)
        self.assert_receipts()

    def test_browser_bad_oracle_overrides_git_difference(self):
        self.git_result["statuses"] = {"difference": 1}
        self.browser_result["statuses"] = {"invalid_oracle": 1}
        self.browser_result["checks"]["reference"]["status"] = 503
        self.assertEqual(rest_pair.main([str(self.lab)]), 2)
        self.assert_receipts()

    def test_browser_blocked_asset_reports_category_after_cleanup_and_fails_closed(self):
        self.browser_result["checks"]["reference"].update(blocked=1, first_block="asset_other")
        self.browser_result["statuses"] = {"lab_error": 1}
        self.assertEqual(rest_pair.main([str(self.lab)]), 2)
        self.assertEqual(self.stderr.getvalue(), "")
        self.assert_receipts()

    def test_browser_checks_reject_missing_sides_extra_fields_and_wrong_types(self):
        pair = self.browser_result["checks"]
        row = pair["candidate"]
        for change in ({"reference": row}, dict(pair, extra="private"), dict(pair, reference=dict(row, status=True)),
                       dict(pair, candidate=dict(row, blocked=False)), dict(pair, reference=dict(row, submit=1)),
                       dict(pair, candidate=dict(row, blocked=1)),
                       dict(pair, reference=dict(row, first_block="asset_other")),
                       dict(pair, reference=dict(row, blocked=1, first_block="private")),
                       dict(pair, candidate=dict(row, extra="private"))):
            with self.subTest(change=change), patch.dict(self.browser_result, checks=change):
                self.new_lab()
                self.assertEqual(rest_pair.main([str(self.lab)]), 2)
                self.browser.check_checks.assert_called_with(change)
                self.assertEqual(self.stdout.getvalue(), "")
                self.assertEqual(self.stderr.getvalue().splitlines()[-1], "verify-browser")

    def test_only_browser_receipt_accepts_checks(self):
        for result, stage in ((self.users_result, "verify-users"), (self.git_result, "verify-git")):
            with self.subTest(stage=stage), patch.dict(result, checks=self.browser_result["checks"]):
                self.new_lab()
                self.assertEqual(rest_pair.main([str(self.lab)]), 2)
                self.assertEqual(self.stdout.getvalue(), "")
                self.assertEqual(self.stderr.getvalue().splitlines()[-1], stage)

    def test_browser_receipt_requires_checks(self):
        del self.browser_result["checks"]
        self.assertEqual(rest_pair.main([str(self.lab)]), 2)
        self.assertEqual(self.stdout.getvalue(), "")
        self.assertEqual(self.stderr.getvalue(), "verify-browser\n")

    def test_browser_rejects_unverified_tool_without_partial_output(self):
        for change in (dict(playwright="1.66.0"), dict(chromium="159.0.0.0\nprivate"), dict(extra="private")):
            with self.subTest(change=change), patch.dict(self.browser_result["tool"], change):
                self.new_lab()
                self.assertEqual(rest_pair.main([str(self.lab)]), 2)
                self.browser.check_tool.assert_called_with(self.browser_result["tool"])
                self.assertEqual(self.stdout.getvalue(), "")
                self.assertEqual(self.stderr.getvalue().splitlines()[-1], "verify-browser")

    def test_browser_verification_failure_never_prints_partial_receipts(self):
        self.browser.verify.side_effect = ValueError("private")
        self.assertEqual(rest_pair.main([str(self.lab)]), 2)
        self.assertEqual(self.stdout.getvalue(), "")
        self.assertEqual(self.stderr.getvalue(), "verify-browser\n")

    def test_browser_rejects_malformed_receipt_without_partial_output(self):
        self.assert_bad_client_receipts(self.browser_result, "verify-browser")

    def test_rejects_replaced_stopped_or_relabelled_container_before_read(self):
        cid = IDS["ce"]
        original = self.states[cid]
        for old, new in ((cid, IDS["forge"]), ("true", "false"), ("2026", "2027"),
                         (LABELS["ce"], LABELS["forge"]), ("none", "bridge")):
            with self.subTest(field=old):
                self.states[cid] = original
                self.change = lambda: self.states.update({cid: original.replace(old, new)})
                self.rejected()
                self.assertIn("capture", self.events)
                self.assertNotIn("read-ce", self.events)

    def test_ownership_loss_stops_before_read(self):
        self.change = self.owners.clear
        self.rejected()
        self.assertNotIn("read-ce", self.events)

    def test_unplanned_target_never_reaches_fixture(self):
        self.evidence.capture.side_effect = lambda *a: a[-1]("reference", "anonymous", "/private", "GET")
        self.rejected()
        self.assertNotIn("read-ce", self.events)

    def test_observer_cannot_replace_method_or_request(self):
        self.response["method"] = "POST"
        self.rejected()
        self.assertNotIn("read-forge", self.events)

    def test_only_known_failure_code_is_public(self):
        self.error = "fail-observer"
        self.rejected()
        self.assertEqual(self.stderr.getvalue(), "read-ce fail-observer\n")

    def test_seed_and_observer_failure_codes_include_the_failing_side(self):
        for action, side, prefix, steps in (
            ("seed", "ce", "seed", "accounts actors empty group project grant flags git push refs ci"),
            ("read", "forge", "observer", "project owner reporter outsider tags pipelines children mrs comments refs"),
            ("seed", "forge", "observer", "owner"),
            ("finish", "ce", "observer", "refs"),
        ):
            for step in steps.split():
                code = f"{prefix}-{step}"
                with self.subTest(side=side, action=action, code=code):
                    self.fail_at = (side, action)
                    self.error = code
                    self.rejected()
                    self.assertEqual(self.stderr.getvalue().splitlines()[-1], f"{action}-{side} {code}")

    def test_raw_failure_detail_stays_private(self):
        for detail in ("fail-observer private", "observer-owner\nprivate", "seed-private"):
            with self.subTest(detail=detail):
                self.error = detail
                self.rejected()
                self.assertEqual(self.stderr.getvalue().splitlines()[-1], "read-ce")

    def test_bad_finish_prevents_verification(self):
        self.finish = "ready private"
        self.rejected()

    def test_cleanup_failure_prevents_verification(self):
        for side in IDS:
            with self.subTest(side=side):
                self.cleanup_failure = side
                self.rejected()
                self.assertIn("finish-forge", self.events)

    def test_interruption_restores_handlers(self):
        previous = signal.getsignal(signal.SIGTERM)
        self.change = lambda: signal.raise_signal(signal.SIGTERM)
        self.rejected()
        self.assertEqual(signal.getsignal(signal.SIGTERM), previous)
