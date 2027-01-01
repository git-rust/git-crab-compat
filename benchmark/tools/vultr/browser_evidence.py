"""Verify one anonymous Chromium sign-in page read per isolated origin."""
import re
import secrets
import time

import preflight
import rest_evidence

import ingest
import ledger


CASE = "browser.sign_in.anonymous"
CHECKS = ("route", "login", "form", "username", "submit")
PUBLIC_FIELDS = ("status", *CHECKS, "blocked", "first_block")
BLOCK_CODES = {
    "none", "navigation", "origin", "method", "credentials", "asset_svg", "asset_icon", "asset_other",
    "manifest", "favicon", "usage_events", "other", "redirect_document", "redirect_asset", "redirect_other",
}
ORIGINS = {"reference": "ce", "candidate": "forge"}


def profile():
    return [dict(case_id=CASE, role="anonymous", data_state="sign_in_form", config="loopback",
                 domain="W01", driver="browser", client="chromium.desktop.en-US", legs=["A"],
                 steps=[dict(id="sign_in", kind="read")])]


def check_tool(tool):
    preflight.fields(tool, ("playwright", "chromium"))
    preflight.require(tool["playwright"] == "1.66.1" and type(tool["chromium"]) is str
                      and re.fullmatch(r"[0-9]+(?:\.[0-9]+){3}", tool["chromium"]))


def check_checks(checks):
    preflight.fields(checks, ledger.SIDES)
    for row in checks.values():
        preflight.fields(row, PUBLIC_FIELDS)
        preflight.require(type(row["status"]) is int and 100 <= row["status"] <= 599)
        preflight.require(type(row["blocked"]) is int and row["blocked"] >= 0)
        first = row["first_block"]
        preflight.require(type(first) is str and first in BLOCK_CODES and (first == "none") == (row["blocked"] == 0))
        preflight.require(all(type(row[name]) is bool for name in CHECKS))


def check_pair(pair, initial):
    preflight.fields(pair, ledger.SIDES)
    preflight.require(initial["ce"]["netns"] != initial["forge"]["netns"])
    for side, row in pair.items():
        preflight.fields(row, ("netns", "loopback", "tool", *PUBLIC_FIELDS))
        preflight.positive(row["netns"])
        preflight.require(row["netns"] == initial[ORIGINS[side]]["netns"] and row["loopback"] is True)
        check_tool(row["tool"])
    preflight.require(pair["reference"]["tool"] == pair["candidate"]["tool"])
    checks = {side: {key: row[key] for key in PUBLIC_FIELDS} for side, row in pair.items()}
    check_checks(checks)
    return checks


def capture(lab, initial, seeds, read):
    workload = profile()
    metadata = rest_evidence.provenance(lab, initial, seeds, secrets.token_hex(16),
                                        time.monotonic_ns(), profile=workload)
    scope = ledger.check_inventory(lab / "reviewed", workload)
    run = metadata["run"]

    def shards():
        pair = {side: read(side) for side in ledger.SIDES}
        check_pair(pair, initial)
        for side, row in pair.items():
            event = dict(run_id=run["run_id"], case_id=CASE, leg="A", attempt=1,
                         step="sign_in", side=side, state="observed")
            yield ingest.shard(run, "browser", [(event, row)])

    return rest_evidence.write_bundle(lab / "browser-evidence", metadata, scope, workload, shards())


def success(row):
    return row["status"] == 200 and all(row[name] for name in CHECKS)


def verify(lab, pins):
    metadata, scope, _, rows = rest_evidence.open_bundle(lab, lab / "browser-evidence", pins, profile())
    preflight.require(not scope["approved"] and len(rows) == 2)
    preflight.require(all(event["state"] == "observed" and event["attempt"] == 1 for event, _ in rows))
    pair = {event["side"]: row for event, row in rows}
    checks = check_pair(pair, metadata["machine"]["initial"])
    if any(row["blocked"] for row in checks.values()):
        status = "lab_error"
    elif not success(checks["reference"]):
        status = "invalid_oracle"
    else:
        status = "match" if success(checks["candidate"]) else "difference"
    return dict(pins._asdict(), statuses={status: 1}, observed=len(rows), behavioral_passes=0,
                tool=pair["reference"]["tool"], checks=checks)
