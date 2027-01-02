"""Close two independently prepared merge requests outside the DB Swap workload."""
import argparse
from functools import partial
import json
import os
from pathlib import Path
import re
import signal
import sys
import tempfile
import time
import traceback

import bench
import client
import compare
import lab
import runtime_probe
import workload


def _read(fixture, stage):
    session, ids, main, topic = fixture
    path = f"/projects/{ids['projects.id']}/merge_requests/{ids['mr.iid']}"
    token = session.reader_token if stage == "reader" else session.token
    close = stage == "close"
    with lab.readiness_timer("MR " + stage, 5):
        status, _, body = client.request(session.base, token, "PUT" if close else "GET", path,
                                         body={"state_event": "close"} if close else None, timeout=5)
    if status != 200 or not isinstance(body, dict) or not isinstance(body.get("author"), dict):
        raise ValueError("invalid MR response")
    keys = {"project_id": "projects.id", "id": "mr.id", "iid": "mr.iid"}
    author = body["author"].get("id")
    if (not all(workload.positive(body.get(k)) and body[k] == ids[v] for k, v in keys.items())
            or not workload.positive(author) or author != ids["auth.owner"]
            or body.get("state") != ("opened" if stage == "before" else "closed")
            or body.get("source_branch") != "topic" or body.get("target_branch") != "main"
            or body.get("sha") != topic):
        raise ValueError("unexpected MR identity or state")
    refs = body.get("diff_refs")
    if refs is not None and (not isinstance(refs, dict) or refs.get("base_sha") != main
                             or refs.get("start_sha") != main or refs.get("head_sha") != topic):
        raise ValueError("unexpected MR refs")
    return compare.mr_observation(body)


def observe(fixtures):
    if not isinstance(fixtures, dict) or fixtures.keys() != {"ce", "rust"}:
        raise ValueError("expected both MR fixtures")
    for _, ids, main, topic in fixtures.values():
        if (not isinstance(ids, dict) or not all(workload.positive(ids.get(key))
                for key in ("auth.owner", "projects.id", "mr.id", "mr.iid"))
                or main == topic or not all(isinstance(sha, str) and re.fullmatch("[0-9a-f]{40}", sha)
                                           and sha != "0"*40 for sha in (main, topic))):
            raise ValueError("invalid MR fixture")
    if fixtures["ce"][2:] != fixtures["rust"][2:] or fixtures["ce"][0].base == fixtures["rust"][0].base:
        raise ValueError("expected identical branches on independent origins")

    result = {side: {} for side in fixtures}
    for stage in ("before", "close", "owner", "reader"):
        for side, fixture in fixtures.items():
            for attempt in range(compare.MR_ATTEMPTS):
                if attempt:
                    time.sleep(1)
                row = _read(fixture, stage)
                state = row.pop("state")
                if stage != "before" or (state == "ready" and row["merge_status"] == "can_be_merged"
                                          and row["detailed_merge_status"] == "mergeable"):
                    result[side][stage] = row
                    break
            else:
                raise ValueError("MR did not become mergeable")
    return result


def _seed(work, base, admin, ssh, expiry):
    work.mkdir(mode=0o700)
    session = client.Client(base, client.token_set(base, admin, expiry=expiry), ssh, bench.record("seed"))
    workload.run(session, work, "seed")
    cases = session.record["cases"]
    expected = json.loads(Path(__file__).with_name("cases.json").read_text())["seed"]
    if (session.record["errors"] or cases.keys() != set(expected) - {"perf.success"}
            or not all(case["ok"] is True for case in cases.values())):
        raise ValueError("incomplete MR seed")
    ids = json.loads((work / "fixture-ids.json").read_text(), object_pairs_hook=lab.unique)
    if not workload.positive(ids.get("projects.id")):
        raise ValueError("invalid project")
    branches = []
    for name in ("main", "topic"):
        path = f"/projects/{ids['projects.id']}/repository/branches/{name}"
        with lab.readiness_timer("fixture branch", 5):
            code, _, branch = client.request(base, session.token, "GET", path, timeout=5)
        if code != 200 or not isinstance(branch, dict) or branch.get("name") != name:
            raise ValueError("missing fixture branch")
        branches.append(branch["commit"]["id"])
    return session, ids, *branches


def run(root, ce):
    ce_run = {"runtime": runtime_probe.omnibus(ce)}
    admin = ce.admin()
    runtime_probe.workers(ce.url, "ce", admin)
    env = dict(bench.native_environment(), HOME=str(root), TMPDIR=str(root))
    guard = partial(lab.defer_interrupts, True)
    with bench.smoke.cluster(root, env, guard=guard) as dsn:
        env["DATABASE_URL"] = dsn
        cluster = runtime_probe.separate(env, ce_run, ce)
        expiry = client.token_expiry()
        reference = _seed(root / "ce", ce.url, admin, ce.ssh, expiry)
        token = bench.smoke.run(bench.smoke.BINARY, "create-user", "swapadmin", env=env).stdout.decode().strip()
        bench.smoke.run(bench.smoke.BINARY, "grant-instance-admin", "swapadmin", env=env)
        repos = root / "repos"
        repos.mkdir(mode=0o700)
        created = repos.lstat()
        with bench.smoke.application(root, env, guard=guard) as base:
            startup = (root / "app.log").read_text()
            ssh = int(startup.split("SSH listening on 127.0.0.1:")[1].split()[0])
            runtime_probe.repository_host_key(repos, created, env, ssh, startup)
            runtime_probe.native(env, ssh, base, expected=cluster)
            runtime_probe.workers(base, "rust", token)
            candidate = _seed(root / "rust", base, token, ssh, expiry)
            runtime_probe.separate(env, ce_run, ce, expected=cluster)
            return observe({"ce": reference, "rust": candidate})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    out = parser.parse_args().out.absolute()
    if (out.exists() or out.resolve() != out or not out.parent.is_dir()
            or out.is_relative_to(bench.BENCHMARK.parent) or out.is_relative_to(bench.SERVER)
            or any(os.getenv(k) for k in ("BASE_URL", "DATABASE_URL", "FORGE_REPOS", "SWAP_LAB_JOURNAL"))):
        parser.error("use an isolated lab and a fresh output file outside both checkouts")
    os.umask(0o077)
    signal.signal(signal.SIGTERM, bench.interrupt)
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="mr-") as tmp, lab.Lab().clean() as ce:
        result = run(Path(tmp), ce)
    with out.open("x") as stream:
        print(json.dumps(result, separators=(",", ":"), sort_keys=True), file=stream)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        frame = traceback.extract_tb(exc.__traceback__)[-1]
        print(f"Closed MR diagnostic failed: {type(exc).__name__} at {Path(frame.filename).name}:{frame.lineno}",
              file=sys.stderr)
        sys.exit(2)
