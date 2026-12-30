"""Run the project-local IID control on a disposable Linux pair."""
from contextlib import ExitStack
from copy import deepcopy
import json
from pathlib import Path
import signal
import sys

import preflight
import preflight_clock
import preflight_runtime as runtime
import project_iids

FAILURES = {
    "seed": ("fail-accounts", "fail-groups", "fail-projects", "fail-before", "fail-revoked"),
    "reload": ("fail-reload",),
}


def fixture(side, cid, action):
    return runtime.docker("exec", cid, runtime.RUBY, "/inputs/project_fixture.rb", side, action,
                          timeout=600, failure_codes=FAILURES[action])


def unique(items):
    values = dict(items)
    preflight.require(len(values) == len(items))
    return values


def check_isolation(ids, observed):
    pair = {}
    for side, cid in ids.items():
        facts = observed[side]
        preflight.require("cid" not in facts)
        pair[side] = dict(facts, cid=cid)
    preflight.controls(preflight.check_pair(pair))


def reject_swap(pair):
    altered = deepcopy(pair)
    rows = altered["forge"]["reloaded"]
    a, b = rows["alpha"], rows["beta"]
    a["project_id"], b["project_id"] = b["project_id"], a["project_id"]
    try:
        project_iids.validate(altered)
    except ValueError as error:
        preflight.require(error.args == ("forge.reloaded.alpha.project_id",))
        return
    raise ValueError("accepted swapped project IDs")


def main(args):
    stage = "arguments"
    try:
        preflight.require(len(args) == 1)
        lab = Path(args[0])
        with ExitStack() as stack:
            for number in (signal.SIGINT, signal.SIGTERM):
                stack.callback(signal.signal, number, signal.signal(number, preflight.cancel))
            stage = "prepare"
            inputs = runtime.prepare(lab)
            for name in ("project_accounts.rb", "project_fixture.rb"):
                source = Path(__file__).with_name(name)
                preflight.require(source.is_file() and not source.is_symlink())
                target = inputs / name
                with target.open("xb") as output:
                    output.write(source.read_bytes())
                target.chmod(0o644)

            stage = "clock"
            clock = lab / "clock"
            clock.mkdir(mode=0o700)
            preflight.check_clock(preflight_clock.verify(clock))

            stage = "start-ce"
            with runtime.container("ce", inputs) as ce:
                stage = "start-forge"
                with runtime.container("forge", inputs, restartable=True) as forge:
                    ids = {"ce": ce, "forge": forge}
                    stage = "observe-ce"
                    initial = {"ce": runtime.observe("ce", ce)}
                    stage = "observe-forge"
                    initial["forge"] = runtime.observe("forge", forge, restartable=True)
                    stage = "isolation"
                    check_isolation(ids, initial)
                    for side, cid in ids.items():
                        stage = "seed-" + side
                        preflight.require(fixture(side, cid, "seed") == "ready")
                    restarted = {}
                    for side, cid in ids.items():
                        stage = "restart-" + side
                        restarted[side] = runtime.restart(side, cid)
                    stage = "identity"
                    check_isolation(ids, restarted)
                    preflight.require(initial == restarted)

                    pair = {}
                    for side, cid in ids.items():
                        stage = "reload-" + side
                        pair[side] = json.loads(fixture(side, cid, "reload"), object_pairs_hook=unique)
                    stage = "validate"
                    project_iids.validate(pair)
                    stage = "swap"
                    reject_swap(pair)
                    stage = "cleanup-forge"
                stage = "cleanup-ce"
        print(json.dumps({"behavioral_passes": 0, "pair": pair}, sort_keys=True))
    except (Exception, KeyboardInterrupt, SystemExit) as error:
        for code in FAILURES.get(stage.partition("-")[0], ()):
            if type(error) is RuntimeError and error.args == (code,):
                stage += " " + code
        print(stage, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
