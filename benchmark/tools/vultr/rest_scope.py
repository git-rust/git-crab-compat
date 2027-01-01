"""Bind a blocked F01 baseline to exactly the ten T02 diagnostic reviews."""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import stat
import sys

from preflight import require

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests/compat/benchmark"))
import inventory
import ledger
import rest_requests as plan

BASELINE_PLAN = "17f7df02533882d7f5a112e52cf8ff6e2c43be2143ed80706dc4c53f410d0db7"


def private(directory):
    info = directory.lstat()
    require(stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700 and info.st_uid == os.getuid())


def checked(directory):
    private(directory)
    scope = ledger.check_inventory(directory, plan.profile())
    raw = ledger.read_file(directory, "scope.lock.json")
    require(raw == inventory.dumps(scope) and scope["approved"] is False
            and type(scope["behavioral_passes"]) is int and scope["behavioral_passes"] == 0
            and type(scope["format_version"]) is int and scope["format_version"] == inventory.VERSION
            and scope["ce_version"] == inventory.ce.VERSION and scope["ce_sha"] == ledger.CE
            and inventory.valid_revision(scope["driver_sha"]) and inventory.valid_revision(scope["gitcrab_sha"])
            and scope["inputs"]["e8-plan.tsv"] == inventory.PLAN)
    return scope, ledger.digest(raw)


def compare(lab, baseline, reviewed, reviews):
    # Recheck both digests over the same bytes used for the ordered comparison.
    before, after = hashlib.sha256(), hashlib.sha256()
    dispositions, blockers, assigned = Counter(), Counter(), Counter()
    with ((lab / "baseline/inventory.jsonl").open("rb") as left,
          (lab / "reviewed/inventory.jsonl").open("rb") as right):
        for old, new in zip(left, right, strict=True):
            before.update(old)
            after.update(new)
            row = json.loads(old, object_pairs_hook=ledger.unique)
            dispositions[row["disposition"]] += 1
            blockers.update(inventory.blockers(row))
            if "e8_assignment" in row:
                assigned[row["kind"]] += 1
            if old == new:
                continue
            route = row["id"]
            require(row["kind"] == "rest" and route in reviews and row["disposition"] == "required"
                    and row["exclusion"] is None and row["required_legs"] == list(ledger.LEGS)
                    and row["scenario_ids"] == [] and row["clients"] == [] and row["roles"] == []
                    and row["data_states"] == [] and row["fixture"] is None)
            expected = row | reviews.pop(route) | {"routing_hint": "reviewed"}
            require(new == inventory.dumps(expected))
    require(not reviews and before.hexdigest() == baseline["plan_sha256"]
            and after.hexdigest() == reviewed["plan_sha256"]
            and inventory.dumps(dispositions) == inventory.dumps(baseline["dispositions"])
            and inventory.dumps(assigned) == inventory.dumps(baseline["assigned_e8"])
            and inventory.dumps(blockers) == inventory.dumps(baseline["blockers"]))


def snapshot(lab: Path) -> dict:
    private(lab)
    private(lab / "register")
    reviews = {route: plan.review(route) for route in plan.ROUTES}
    data = ledger.read_file(lab / "register", "review.jsonl")
    bindings = len(reviews)
    require(bindings == 10 and data == b"".join(map(ledger.encode, reviews.values())))
    baseline, first = checked(lab / "baseline")
    require(baseline["plan_sha256"] == BASELINE_PLAN)
    reviewed, second = checked(lab / "reviewed")
    compare(lab, baseline, reviewed, reviews)
    require("reviews.jsonl" not in baseline["inputs"])
    required = baseline["dispositions"]["required"]
    for kind, (count, assigned, _) in inventory.EXPECTED.items():
        require(baseline["counts"].get(kind) == count and baseline["assigned_e8"].get(kind, 0) == (assigned or 0))
    require(required == sum(n for k, (n, _, _) in inventory.EXPECTED.items() if k != "page_entry") > bindings)
    failures = baseline["blockers"].copy()
    for key in ("missing_case", "incomplete_fixture"):
        require(failures[key] == required)
        failures[key] -= bindings
    expected = dict(baseline, plan_sha256=reviewed["plan_sha256"], blockers=failures,
                    inputs=baseline["inputs"] | {"reviews.jsonl": ledger.digest(data)})
    require(inventory.dumps(reviewed) == inventory.dumps(expected))
    return dict(baseline_lock_sha256=first, reviewed_lock_sha256=second,
                baseline_plan_sha256=baseline["plan_sha256"], reviewed_plan_sha256=reviewed["plan_sha256"],
                required=required, missing_before=baseline["blockers"]["missing_case"],
                missing_after=reviewed["blockers"]["missing_case"], bindings=bindings)
