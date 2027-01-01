"""Keep a private T02 diagnostic and reopen it against the collector's independent pins."""
from collections import Counter
import hashlib
import os
from pathlib import Path
import platform
import secrets
import sys
import time
from typing import NamedTuple

import preflight
import preflight_runtime as runtime

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests/compat/benchmark"))
import ingest
import inventory
import ledger
import oracle
import rest_branches as branches
import rest_client
import rest_requests as plan

ORIGINS = {"reference": "http://127.0.0.1:3457", "candidate": "http://127.0.0.1:18450"}
GIT_URLS = {"reference": "http://127.0.0.1:8080/swap-lab/sample.git",
            "candidate": "http://127.0.0.1:18450/swap-lab/sample.git"}
SCRIPTS = ("forge-empty.sh", "registry-service.sh", "observe.rb", "rest_plan.json",
           "rest_fixture.rb", "rest_observer.rb", "rest_seed.rb", "project_accounts.rb")


class Pins(NamedTuple):
    receipt: str
    run_sha256: str
    metadata_sha256: str


def digest(value):
    return ledger.digest(ledger.encode(value))


def binary_hash(path):
    preflight.require(path.is_file() and not path.is_symlink())
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def provenance(lab, initial, seeds, run_id, started_ns, *, profile=None, git_tools=None):
    if profile is None:
        profile = plan.profile()
    preflight.fields(initial, preflight.SIDES)
    preflight.fields(seeds, preflight.SIDES)
    for side in preflight.SIDES:
        preflight.fields(seeds[side], ("project", "commit"))
        preflight.positive(seeds[side]["project"])
        preflight.digest(seeds[side]["commit"], 40)
        facts = initial[side]
        preflight.fields(facts, ("uid", "netns", "cpu_max", "memory_bytes", "stores", "key_sha256"))
        for key in ("uid", "netns", "cpu_max", "memory_bytes"):
            preflight.positive(facts[key])
        preflight.fields(facts["stores"], preflight.STORES)
        for device in facts["stores"].values():
            preflight.positive(device)
        preflight.digest(facts["key_sha256"])
    commit = seeds["ce"]["commit"]
    preflight.require(commit == seeds["forge"]["commit"])
    inputs = lab / "inputs"
    reviewed = lab / "reviewed"
    preflight.require(not inputs.is_symlink() and not reviewed.is_symlink())
    binary = binary_hash(lab / "forge-server")
    preflight.require(os.environ["APPROVED_BINARY_SHA256"] == binary == binary_hash(inputs / "forge-server"))
    preflight.require(runtime.IMAGE.endswith("@sha256:" + ledger.IMAGE_SHA256))
    raw = ledger.read_file(reviewed, "scope.lock.json")
    scope = ledger.decode(raw)
    preflight.require(raw == inventory.dumps(scope))
    server = inventory.checkout_revision((ledger.ROOT / "server").resolve())
    driver = inventory.checkout_revision(ledger.ROOT.parent)
    preflight.require(scope["driver_sha"] == driver and scope["inputs"]["e8-plan.tsv"] == inventory.PLAN)
    machine = dict(system=platform.system(), arch=platform.machine(), kernel=platform.release(), initial=initial)
    config = dict(image=runtime.IMAGE, origins=ORIGINS, args={s: digest(runtime.arguments(s)) for s in seeds},
                  inputs={name: binary_hash(inputs / name) for name in SCRIPTS})
    if git_tools is not None:
        config["git"] = git_tools
        config["git_urls"] = GIT_URLS
    if any(case["driver"] == "browser" for case in profile):
        import browser_runtime

        config["browser"] = browser_runtime.config(lab)
    run = dict(version=1, run_id=run_id, runtime="docker", clock="monotonic_ns", fixture_seed=commit,
               source_dirty=False, ce_sha=ledger.CE, gitcrab_sha=server, driver_sha=driver,
               plan_sha256=scope["plan_sha256"], scope_sha256=digest(scope), profile_sha256=digest(profile),
               binary_sha256=binary, image_sha256=ledger.IMAGE_SHA256, machine_sha256=digest(machine),
               config_sha256=digest(config), fixture_sha256=digest(seeds))
    ledger.validate_run(run, scope, profile)
    return dict(machine=machine, config=config, seeds=seeds, run=run, started_ns=started_ns)


def check_response(row, method, target):
    ledger.fields(row, (*oracle.REQUIRED, "request", "method"))
    preflight.require(row["method"] == method and row["request"] == target)
    preflight.require(row["transport"] is True and row["fixture_ok"] is True and row["effects"] == [])
    preflight.require(type(row["status"]) is int and 100 <= row["status"] <= 599)
    preflight.require(type(row["headers"]) is dict and
                      all(k.lower() in rest_client.CONTRACT_HEADERS for k in row["headers"]))


def capture(lab, initial, seeds, request):
    import rest

    metadata = provenance(lab, initial, seeds, secrets.token_hex(16), time.monotonic_ns())
    run = metadata["run"]
    out = lab / "evidence"
    out.mkdir(mode=0o700)

    def read(side, role, target, method):
        row = request(side, role, target, method)
        check_response(row, method, target)
        return row

    mask = os.umask(0o077)
    try:
        (out / "metadata.json").write_bytes(ledger.encode(metadata))
        receipt = rest.capture(lab / "reviewed", run, read, out / "bundle")
        pins = Pins(receipt, digest(run), digest(metadata))
        (out / "receipt.json").write_bytes(ledger.encode(pins._asdict()))
        return pins
    finally:
        os.umask(mask)


def paired_rows(rows):
    pairs = {(case["case_id"], step["id"]): {} for case in plan.profile() for step in case["steps"]}
    preflight.require(len(rows) == 624 and len(pairs) == 52)
    for event, body in rows:
        preflight.require(event["attempt"] == 1)
        if event["leg"] != "A":
            preflight.require(event["state"] == "blocked" and body == {"stage": "transfer-unavailable"})
            continue
        preflight.require(event["state"] == "observed")
        key = event["case_id"], event["step"]
        route, role = plan.CASES[key[0]]
        check_response(body, route.split()[0], plan.targets(role, route)[key[1]])
        pairs[key][event["side"]] = branches.project((event, body), ORIGINS)[1]
    for pair in pairs.values():
        preflight.fields(pair, ledger.SIDES)
    preflight.require(("rest.branches.offset.reporter", "first") in pairs)
    return pairs


def comparison_value(row, path):
    if not path:
        return ledger.encode(row)
    try:
        return ledger.encode(oracle.locate(row, path)[2])
    except oracle.Failure:
        return None


def link_difference(links, expected):
    if links is None:
        return None
    for rel in ("first", "last", "next", "prev"):
        if links.get(rel) == expected.get(rel):
            continue
        actual, wanted = links.get(rel, {}), expected.get(rel, {})
        return dict(rel=rel, extra=len(actual.keys() - wanted.keys()), missing=len(wanted.keys() - actual.keys()),
                    changed=sum(actual[k] != wanted[k] for k in actual.keys() & wanted.keys()),
                    id_matches=actual["id"] == plan.PROJECT.lstrip("/") if "id" in actual else None,
                    sha_matches=actual["sha"] == "main" if "sha" in actual else None)


def diagnostic(case, pairs, workload, commit):
    key = case["case_id"], case["first_step"]
    pair = pairs[key]
    diff, = case["diff"]
    preflight.require(diff["reason"] in {"status", "value", "type", "extra", "missing", "length",
                                        "identity", "url", "headers", "observation", "coverage", "origin",
                                        "effect_count", "fixture", "transport", "duplicate_alias"})
    # Only expose fields declared by this step, never arbitrary keys from a reply.
    policy = branches.policy(workload[key[0]], commit)
    step = next(s for s in policy["steps"] if s["id"] == key[1])
    allowed = set(step["fields"]) | {"/" + name for name in oracle.REQUIRED}
    path = diff["path"]
    while path and path not in allowed:
        path = path.rpartition("/")[0]
    ref, candidate = pair["reference"], pair["candidate"]
    result = dict(index=list(pairs).index(key) + 1, reference=ref["status"], candidate=candidate["status"],
                  status=case["status"], field=path[1:].replace("/", ".") or "observation", reason=diff["reason"])
    if path == "/headers/link":
        expected = step["fields"][path]["value"]
        left, right = (next((v for k, v in row["headers"].items() if k.lower() == "link"), None)
                       for row in (ref, candidate))
        result.update(reference_link=link_difference(left, expected), candidate_link=link_difference(right, expected),
                      field_equal=left == right if left is not None and right is not None else None)
    else:
        result["field_equal"] = comparison_value(ref, path) == comparison_value(candidate, path)
    return result


def write_bundle(out, metadata, scope, profile, shards):
    """Persist the run pins before consuming either side's lazy observation stream."""
    run = metadata["run"]
    ledger.validate_run(run, scope, profile)
    preflight.require(not scope["approved"])
    out.mkdir(mode=0o700)
    mask = os.umask(0o077)
    try:
        (out / "metadata.json").write_bytes(ledger.encode(metadata))
        rows = list(ingest.collect(run, profile, shards))
        preflight.require(all(event["state"] == "observed" for event, _ in rows))
        receipt = ledger.seal(out / "bundle", run, scope, profile, rows)
        pins = Pins(receipt, digest(run), digest(metadata))
        (out / "receipt.json").write_bytes(ledger.encode(pins._asdict()))
        return pins
    finally:
        os.umask(mask)


def open_bundle(lab, out, expected, workload, *, git=False):
    preflight.require(not out.is_symlink() and ledger.read_file(out, "receipt.json") == ledger.encode(expected._asdict()))
    raw = ledger.read_file(out, "metadata.json")
    preflight.require(ledger.digest(raw) == expected.metadata_sha256)
    saved = ledger.decode(raw)
    current = provenance(lab, saved["machine"]["initial"], saved["seeds"], saved["run"]["run_id"],
                         saved["started_ns"], profile=workload, git_tools=saved["config"].get("git") if git else None)
    preflight.require(ledger.encode(current) == raw)
    bundle = out / "bundle"
    run, scope, profile, rows = ledger.verify(bundle, expected.receipt)
    preflight.require(digest(run) == expected.run_sha256 == digest(current["run"]))
    preflight.require(ledger.check_inventory(lab / "reviewed", profile) == scope and profile == workload)
    return current, scope, profile, rows


def verify(lab, expected):
    out = lab / "evidence"
    metadata, scope, profile, rows = open_bundle(lab, out, expected, plan.profile())
    run = metadata["run"]
    pairs = paired_rows(rows)
    result = branches.evaluate(out / "bundle", expected.receipt, scope, ORIGINS, run["fixture_seed"])
    cases = result["cases"]
    preflight.require(len(cases) == 30 and {c["case_id"] for c in cases} == plan.CASES.keys())
    statuses = Counter(c["status"] for c in cases)
    preflight.require(statuses.keys() <= {"match", "difference", "invalid_oracle", "lab_error"})
    preflight.require(all(c["leg"] == "A" and c["attempt"] == 1 for c in cases))
    preflight.require(result["slice_match"] is (statuses["match"] == 30))
    workload = {case["case_id"]: case for case in profile}
    diagnostics = [diagnostic(c, pairs, workload, run["fixture_seed"]) for c in cases if c["status"] != "match"]
    return ledger.encode(dict(expected._asdict(), statuses=statuses, diagnostics=diagnostics,
                              observed=2 * len(pairs), blocked=len(rows) - 2 * len(pairs),
                              slice_match=result["slice_match"], behavioral_passes=0)).decode().strip()
