"""Capture reviewed REST, Git and browser probes on a disposable, loopback-only pair."""
from contextlib import ExitStack
from pathlib import Path
import signal
import sys

from iid_pair import check_isolation
import preflight
import preflight_clock
import preflight_runtime as runtime

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "tests/compat/benchmark"))
import ledger
import rest_requests

FAILURES = (
    "fail-seed", "fail-observer", "fail-read", "fail-user", "fail-git", "fail-finish",
    "seed-accounts", "seed-actors", "seed-empty", "seed-group", "seed-project", "seed-grant",
    "seed-flags", "seed-git", "seed-push", "seed-refs", "seed-ci",
    "observer-project", "observer-owner", "observer-reporter", "observer-outsider", "observer-tags",
    "observer-pipelines", "observer-children", "observer-mrs", "observer-comments", "observer-refs",
)
SIDES = {"reference": "ce", "candidate": "forge"}
STATE = ('{{.Id}} {{.State.Running}} {{.State.StartedAt}} '
         '{{index .Config.Labels "gitcrab.preflight"}} {{.HostConfig.NetworkMode}}')


def prepare(lab):
    reviewed = lab / "reviewed"
    preflight.require(reviewed.is_dir() and not reviewed.is_symlink())
    inputs = runtime.prepare(lab)
    plan = {(role, route.split()[0], target)
            for role in rest_requests.ROLES for route in rest_requests.ROUTES
            for target in rest_requests.targets(role, route).values()}
    for name in ("project_accounts.rb", "rest_seed.rb", "rest_observer.rb", "rest_fixture.rb", "rest_plan.json"):
        if name == "rest_plan.json":
            data = ledger.encode(sorted(plan))
        else:
            source = HERE / name
            preflight.require(source.is_file() and not source.is_symlink())
            data = source.read_bytes()
        target = inputs / name
        with target.open("xb") as output:
            output.write(data)
        target.chmod(0o644)
    return inputs, plan


def identity(cid):
    preflight.digest(cid)
    actual, running, started, label, network = runtime.docker("inspect", "-f", STATE, cid).split()
    preflight.require(actual == cid and running == "true" and network == "none")
    preflight.digest(label, 32)
    preflight.require(runtime.owned("gitcrab.preflight=" + label) == cid)
    return cid, started, label


def outcome(statuses, total):
    preflight.require(statuses.keys() <= {"match", "difference", "invalid_oracle", "lab_error"})
    for count in statuses.values():
        preflight.positive(count)
    preflight.require(sum(statuses.values()) == total)
    if statuses.keys() & {"invalid_oracle", "lab_error"}:
        return 2
    return int("difference" in statuses)


def diagnostic_outcome(result, pins, *, cases, observed, **validators):
    hashes = pins._asdict()
    preflight.fields(hashes, ("receipt", "run_sha256", "metadata_sha256"))
    preflight.fields(result, (*hashes, "statuses", "observed", "behavioral_passes", *validators))
    for key, value in hashes.items():
        preflight.digest(value)
        preflight.require(result[key] == value)
    preflight.require(type(result["observed"]) is int and result["observed"] == observed)
    preflight.require(type(result["behavioral_passes"]) is int and result["behavioral_passes"] == 0)
    for key, validate in validators.items():
        validate(result[key])
    return outcome(result["statuses"], cases)


def main(args):
    stage = "arguments"
    try:
        import browser_evidence
        import browser_runtime
        import git_evidence
        import rest_evidence
        import rest_scope
        import users_evidence

        preflight.require(len(args) == 1)
        lab = Path(args[0])
        with ExitStack() as stack:
            for number in (signal.SIGINT, signal.SIGTERM):
                stack.callback(signal.signal, number, signal.signal(number, preflight.cancel))
            stage = "scope"
            initial_scope = rest_scope.snapshot(lab)
            scope_bytes = ledger.encode(initial_scope)
            stage = "prepare"
            inputs, plan = prepare(lab)
            stage = "clock"
            clock = lab / "clock"
            clock.mkdir(mode=0o700)
            preflight.check_clock(preflight_clock.verify(clock))
            stage = "prepare-browser"
            browser_runtime.prepare(lab)
            stage = "start-ce"
            with runtime.container("ce", inputs) as ce:
                stage = "start-forge"
                with runtime.container("forge", inputs) as forge:
                    ids = {"ce": ce, "forge": forge}
                    stage = "isolation"
                    bound = {side: identity(cid) for side, cid in ids.items()}
                    initial = {side: runtime.observe(side, cid) for side, cid in ids.items()}
                    check_isolation(ids, initial)

                    def fixture(side, action, *argv):
                        preflight.require(identity(ids[side]) == bound[side])
                        return runtime.docker("exec", ids[side], runtime.RUBY, "/inputs/rest_fixture.rb",
                                              side, action, *argv, timeout=600 if action == "seed" else 90,
                                              failure_codes=FAILURES)

                    def request(side, role, target, method):
                        nonlocal stage
                        stage = "read-" + SIDES[side]
                        preflight.require((role, method, target) in plan)
                        row = ledger.decode(fixture(SIDES[side], "read", role, method, target))
                        preflight.fields(row, ("status", "headers", "body", "transport", "fixture_ok", "effects"))
                        stage = "capture"
                        return dict(row, method=method, request=target)

                    def read_user(side, operation):
                        nonlocal stage
                        preflight.require(side in SIDES and operation in ("names", "identity", "list", "known", "absent"))
                        stage = "user-" + SIDES[side]
                        row = ledger.decode(fixture(SIDES[side], "user", operation))
                        fields = ("owner", "absent") if operation == "names" else (
                            "status", "body", "transport", "fixture_ok", "effects")
                        preflight.fields(row, fields)
                        stage = "capture-users"
                        return row

                    def read_git(side, operation):
                        nonlocal stage
                        preflight.require(side in SIDES and operation in ("tool", "refs", "clone"))
                        stage = "git-" + SIDES[side]
                        row = ledger.decode(fixture(SIDES[side], "git", operation))
                        stage = "capture-git"
                        return row

                    def read_browser(side):
                        nonlocal stage
                        preflight.require(side in SIDES)
                        server = SIDES[side]
                        stage = "browser-" + server
                        cid = ids[server]
                        preflight.require(identity(cid) == bound[server])
                        row = browser_runtime.read(lab, server, cid, initial[server]["netns"])
                        preflight.require(identity(cid) == bound[server])
                        stage = "capture-browser"
                        return row

                    seeds = {}
                    for side in ids:
                        stage = "seed-" + side
                        seed = ledger.decode(fixture(side, "seed"))
                        preflight.fields(seed, ("project", "commit"))
                        preflight.positive(seed["project"])
                        preflight.digest(seed["commit"], 40)
                        seeds[side] = seed
                    preflight.require(seeds["ce"]["commit"] == seeds["forge"]["commit"])
                    stage = "capture"
                    expected = rest_evidence.capture(lab, initial, seeds, request)
                    stage = "capture-users"
                    user_pins = users_evidence.capture(lab, initial, seeds, read_user)
                    stage = "capture-git"
                    git_pins = git_evidence.capture(lab, initial, seeds, read_git)
                    stage = "capture-browser"
                    browser_pins = browser_evidence.capture(lab, initial, seeds, read_browser)
                    for side in ids:
                        stage = "finish-" + side
                        preflight.require(fixture(side, "finish") == "ready")
                    stage = "cleanup-forge"
                stage = "cleanup-ce"
            stage = "verify"
            summary = rest_evidence.verify(lab, expected)
            status = outcome(ledger.decode(summary)["statuses"], len(rest_requests.CASES))
            stage = "verify-users"
            users = users_evidence.verify(lab, user_pins)
            status = max(status, diagnostic_outcome(users, user_pins, cases=3, observed=6))
            users_summary = ledger.encode({"users": users}).decode().strip()
            stage = "verify-git"
            git = git_evidence.verify(lab, git_pins)
            status = max(status, diagnostic_outcome(git, git_pins, cases=1, observed=4,
                                                    tool=git_evidence.check_tool))
            git_summary = ledger.encode({"git": git}).decode().strip()
            stage = "verify-browser"
            browser = browser_evidence.verify(lab, browser_pins)
            status = max(status, diagnostic_outcome(browser, browser_pins, cases=1, observed=2,
                                                    tool=browser_evidence.check_tool,
                                                    checks=browser_evidence.check_checks))
            browser_summary = ledger.encode({"browser": browser}).decode().strip()
            stage = "verify-scope"
            preflight.require(ledger.encode(rest_scope.snapshot(lab)) == scope_bytes)
            receipts = {"rest": expected.receipt, "users": user_pins.receipt,
                        "git": git_pins.receipt, "browser": browser_pins.receipt}
            receipt = ledger.digest(ledger.encode({"scope": initial_scope, "receipts": receipts}))
            scope_summary = ledger.encode({"scope": dict(initial_scope, receipt=receipt)}).decode().strip()
        print(summary)
        print(users_summary)
        print(git_summary)
        print(browser_summary)
        print(scope_summary)
    except (Exception, KeyboardInterrupt, SystemExit) as error:
        if type(error) is RuntimeError and error.args in [(code,) for code in FAILURES]:
            stage += " " + error.args[0]
        print(stage, file=sys.stderr)
        return 2
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
