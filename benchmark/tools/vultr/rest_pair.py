"""Capture reviewed REST probes on a disposable, loopback-only pair."""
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
    "fail-seed", "fail-observer", "fail-read", "fail-finish",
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


def outcome(summary):
    statuses = ledger.decode(summary)["statuses"]
    if not statuses.keys() <= {"match", "difference"} or sum(statuses.values()) != len(rest_requests.CASES):
        return 2
    return 0 if statuses == {"match": len(rest_requests.CASES)} else 1


def main(args):
    stage = "arguments"
    try:
        import rest_evidence

        preflight.require(len(args) == 1)
        lab = Path(args[0])
        with ExitStack() as stack:
            for number in (signal.SIGINT, signal.SIGTERM):
                stack.callback(signal.signal, number, signal.signal(number, preflight.cancel))
            stage = "prepare"
            inputs, plan = prepare(lab)
            stage = "clock"
            clock = lab / "clock"
            clock.mkdir(mode=0o700)
            preflight.check_clock(preflight_clock.verify(clock))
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
                    for side in ids:
                        stage = "finish-" + side
                        preflight.require(fixture(side, "finish") == "ready")
                    stage = "cleanup-forge"
                stage = "cleanup-ce"
            stage = "verify"
            summary = rest_evidence.verify(lab, expected)
            status = outcome(summary)
        print(summary)
    except (Exception, KeyboardInterrupt, SystemExit) as error:
        if type(error) is RuntimeError and error.args in [(code,) for code in FAILURES]:
            stage += " " + error.args[0]
        print(stage, file=sys.stderr)
        return 2
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
