"""Pair translated CE Users API reads on a disposable, unapproved diagnostic scope."""
from collections import Counter
import os
import secrets
import time

import preflight
import rest_evidence

import ingest
import ledger
import oracle
import rspec
import rspec_users


def profile():
    return [rspec_users.case(key) for key in rspec_users.MAPPING]


def collect_side(run, scope, workload, side, read):
    names = read(side, "names")
    preflight.fields(names, ("owner", "absent"))
    owner, absent = names["owner"], names["absent"]
    expected = [
        ("identity", "/api/v4/user", {}),
        ("list", "/api/v4/users", {}),
        ("known", "/api/v4/users", {"username": owner}),
        ("absent", "/api/v4/users", {"username": absent}),
    ]

    def get(path, query):
        preflight.require(expected)
        operation, target, params = expected.pop(0)
        preflight.require(path == target and query == params)
        row = read(side, operation)
        preflight.fields(row, ("status", "body", "transport", "fixture_ok", "effects"))
        preflight.require(row["transport"] is True and row["fixture_ok"] is True and row["effects"] == [])
        body = row["body"]
        if operation == "identity":
            preflight.fields(body, ("username",))
        elif operation == "list":
            preflight.require(body is None)
        elif body is not None:
            preflight.require(type(body) is list)
            for user in body:
                preflight.fields(user, ("username",))
                preflight.require(isinstance(user["username"], str))
        return row["status"], body

    shard = rspec_users.produce(run, scope, workload, side, get, owner, absent)
    preflight.require(not expected)
    return shard


def capture(lab, initial, seeds, read):
    workload = profile()
    metadata = rest_evidence.provenance(lab, initial, seeds, secrets.token_hex(16),
                                        time.monotonic_ns(), profile=workload)
    run = metadata["run"]
    reviewed = lab / "reviewed"
    preflight.require(not (reviewed / "inventory.jsonl").is_symlink())
    scope, qa = rspec.read_plan(reviewed)
    preflight.require(not scope["approved"] and rspec_users.MAPPING.keys() <= qa.keys())
    ledger.validate_run(run, scope, workload)
    out = lab / "users-evidence"
    out.mkdir(mode=0o700)
    mask = os.umask(0o077)
    try:
        (out / "metadata.json").write_bytes(ledger.encode(metadata))
        shards = [collect_side(run, scope, workload, side, read) for side in ledger.SIDES]
        rows = list(ingest.collect(run, workload, shards))
        preflight.require(all(event["state"] == "observed" for event, _ in rows))
        receipt = ledger.seal(out / "bundle", run, scope, workload, rows)
        pins = rest_evidence.Pins(receipt, rest_evidence.digest(run), rest_evidence.digest(metadata))
        (out / "receipt.json").write_bytes(ledger.encode(pins._asdict()))
        return pins
    finally:
        os.umask(mask)


def verify(lab, pins):
    _, scope, _, rows = rest_evidence.open_bundle(lab, lab / "users-evidence", pins, profile())
    preflight.require(not scope["approved"] and len(rows) == 6)
    preflight.require(all(event["state"] == "observed" and event["attempt"] == 1 for event, _ in rows))
    statuses = Counter(oracle.compare_events(rows, rspec_users.policy(key), leg="A", attempt=1)["status"]
                       for key in rspec_users.MAPPING)
    preflight.require(statuses.keys() <= {"match", "difference", "invalid_oracle", "lab_error"})
    return dict(pins._asdict(), statuses=statuses, observed=len(rows), behavioral_passes=0)
