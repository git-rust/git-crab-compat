"""Reconcile Reporter Git HTTP reads against the empty two-branch fixture."""
import re
import secrets
import time

import preflight
import rest_evidence

import ingest
import ledger


COMMIT = "8435a507ac234293fcf1488a4c75543444bb79c6"
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
STEPS = ("refs", "clone")
CASE = "git.http.reporter"
OIDS = ("head", "main", "zulu", "tree")


def profile():
    return [dict(case_id=CASE, role="reporter", data_state="two_branches_empty_tree",
                 config="loopback", domain="W03", driver="git", client="git.http", legs=["A"],
                 steps=[dict(id=step, kind="read") for step in STEPS])]


def check_tool(row):
    preflight.fields(row, ("version", "sha256"))
    version = row["version"]
    preflight.require(type(version) is str and len(version) <= 64
                      and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[.-][0-9A-Za-z]+)*", version))
    preflight.digest(row["sha256"])


def paired_tool(tools):
    preflight.fields(tools, ledger.SIDES)
    for tool in tools.values():
        check_tool(tool)
    preflight.require(tools["reference"] == tools["candidate"])
    return tools["reference"]


def check_read(row, step, tool):
    preflight.fields(row, ("tool", "exit", "branch", "origin_head", "ref_count", *OIDS))
    preflight.require(row["tool"] == tool and row["branch"] in ("main", "other", None))
    preflight.require(row["origin_head"] in ("main", "other", None))
    preflight.require(type(row["exit"]) is int and 0 <= row["exit"] <= 255)
    preflight.require(type(row["ref_count"]) is int and row["ref_count"] >= 0)
    for key in OIDS:
        if row[key] is not None:
            preflight.digest(row[key], 40)
    if step == "refs" or row["exit"]:
        preflight.require(row["origin_head"] is None and row["tree"] is None)
    if row["exit"]:
        preflight.require(row["ref_count"] == 0 and row["branch"] is None and all(row[k] is None for k in OIDS))


def collect_side(run, side, read, tool):
    records = []
    for step in STEPS:
        row = read(side, step)
        check_read(row, step, tool)
        event = dict(run_id=run["run_id"], case_id=CASE, leg="A", attempt=1,
                     step=step, side=side, state="observed")
        records.append((event, row))
    return ingest.shard(run, "git", records)


def capture(lab, initial, seeds, read):
    out = lab / "git-evidence"
    reviewed = lab / "reviewed"
    preflight.require(not out.exists() and not out.is_symlink() and not reviewed.is_symlink())
    workload = profile()
    scope = ledger.check_inventory(reviewed, workload)
    tools = {side: read(side, "tool") for side in ledger.SIDES}
    tool = paired_tool(tools)
    metadata = rest_evidence.provenance(lab, initial, seeds, secrets.token_hex(16),
                                        time.monotonic_ns(), profile=workload, git_tools=tools)
    run = metadata["run"]
    preflight.require(run["fixture_seed"] == COMMIT)
    shards = (collect_side(run, side, read, tool) for side in ledger.SIDES)
    return rest_evidence.write_bundle(out, metadata, scope, workload, shards)


def verify(lab, pins):
    metadata, scope, _, rows = rest_evidence.open_bundle(lab, lab / "git-evidence", pins, profile(), git=True)
    preflight.require(not scope["approved"] and len(rows) == 4 and metadata["run"]["fixture_seed"] == COMMIT)
    tool = paired_tool(metadata["config"].get("git"))
    failures = set()
    for event, row in rows:
        preflight.require(event["state"] == "observed" and event["attempt"] == 1)
        step = event["step"]
        check_read(row, step, tool)
        if row["exit"]:
            failures.add("lab_error")
        elif (row["branch"] != "main" or row["ref_count"] != 2
              or (step == "clone" and row["origin_head"] != "main")
              or row["tree"] != (EMPTY_TREE if step == "clone" else None)
              or any(row[key] != COMMIT for key in ("head", "main", "zulu"))):
            failures.add("invalid_oracle" if event["side"] == "reference" else "difference")
    status = next((s for s in ("lab_error", "invalid_oracle", "difference") if s in failures), "match")
    return dict(pins._asdict(), statuses={status: 1}, observed=len(rows), behavioral_passes=0, tool=tool)
