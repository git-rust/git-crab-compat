"""Run the Gitaly and work item checks on one new, isolated GitLab CE instance."""
import hashlib
import json
import os
import platform
import re
import signal
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from benchmark.tools.vultr import preflight
from benchmark.tools.vultr import preflight_runtime as runtime
from gitaly import lab_checks

STATE = ('{{.Id}} {{.State.Running}} {{.State.StartedAt}} '
         '{{index .Config.Labels "gitcrab.preflight"}} {{.HostConfig.NetworkMode}}')
FIXTURE_FAILURES = {f"Adapter fixture failed at {stage}": stage for stage in (
    "isolation", "edition", "accounts", "projects", "commits", "history", "storage")}


def adapters(target):
    preflight.require(target.resolve() == target and target.is_dir())
    hashes = {}
    for name in ("forge-gitaly", "libforge_ce_work_items.so"):
        path = target / name
        preflight.require(path.is_file() and not path.is_symlink())
        with path.open("rb") as binary:
            header = binary.read(64)
            preflight.require(len(header) == 64 and header[:7] == b"\x7fELF\x02\x01\x01"
                              and header[18:20] == b"\x3e\x00")
            kind = int.from_bytes(header[16:18], "little")
            if name == "forge-gitaly":
                preflight.require(kind in (2, 3) and os.access(path, os.X_OK))
            else:
                preflight.require(kind == 3)
            binary.seek(0)
            hashes[name] = hashlib.file_digest(binary, "sha256").hexdigest()
    return hashes


def identity(cid):
    preflight.digest(cid)
    actual, running, started, label, network = runtime.docker("inspect", "-f", STATE, cid).split()
    preflight.require(actual == cid and running == "true" and network == "none")
    preflight.digest(label, 32)
    preflight.require(runtime.owned("gitcrab.preflight=" + label) == cid)
    return started, label


def fixture(cid):
    raw = runtime.docker("exec", "-e", "GITCRAB_DISPOSABLE_LAB=1", cid, "/opt/gitlab/bin/gitlab-rails",
                         "runner", "-e", "production", "/inputs/lab_fixture.rb",
                         timeout=600, failure_codes=FIXTURE_FAILURES)
    row = json.loads(raw, object_pairs_hook=lab_checks.unique)
    preflight.fields(row, ("first", "second", "project", "id", "owner", "peer"))
    for name in ("first", "second"):
        preflight.require(re.fullmatch(r"@hashed/([0-9a-f]{2})/([0-9a-f]{2})/\1\2[0-9a-f]{60}\.git", row[name]))
    for name in ("owner", "peer"):
        preflight.require(re.fullmatch("[a-z0-9]+", row[name]))
    preflight.positive(row["id"])
    preflight.require(row["first"] != row["second"] and row["owner"] != row["peer"]
                      and row["project"] == row["owner"] + "/adapter-lab")
    return row


def main(args):
    stage = "arguments"
    try:
        preflight.require(len(args) == 1 and platform.system() == "Linux" and platform.machine() == "x86_64")
        target = Path(args[0])
        preflight.require(target.is_absolute())
        with ExitStack() as stack:
            for number in (signal.SIGINT, signal.SIGTERM):
                stack.callback(signal.signal, number, signal.signal(number, preflight.cancel))
            stage = "adapters"
            hashes = adapters(target)
            stage = "inputs"
            source = HERE / "lab_fixture.rb"
            preflight.require(source.is_file() and not source.is_symlink())
            inputs = Path(stack.enter_context(tempfile.TemporaryDirectory())) / "inputs"
            preflight.require("," not in str(inputs) and '"' not in str(inputs))
            inputs.mkdir()
            inputs.chmod(0o755)
            script = inputs / source.name
            script.write_bytes(source.read_bytes())
            script.chmod(0o644)
            stage = "image"
            runtime.docker("pull", "--platform", "linux/amd64", runtime.IMAGE, timeout=1200)
            image_id = runtime.docker("image", "inspect", "--format", "{{.Id}}", runtime.IMAGE)
            preflight.require(image_id in (runtime.IMAGE_ID, runtime.IMAGE.split("@")[1]))
            stage = "start"
            with runtime.container("ce", inputs) as cid:
                stage = "identity"
                bound = identity(cid)
                stage = "ready"
                runtime.wait_ready(cid, "http://127.0.0.1:8080/-/readiness", "200", 1200, marker=True)
                stage = "identity"
                preflight.require(identity(cid) == bound)
                stage = "fixture"
                row = fixture(cid)
                stage = "identity"
                preflight.require(identity(cid) == bound)
                stage = "exercise"
                checks = lab_checks.exercise(cid, row, target)
                stage = "verify"
                preflight.require(identity(cid) == bound and adapters(target) == hashes)
                preflight.require(json.dumps(checks, sort_keys=True) == json.dumps(lab_checks.EXPECTED, sort_keys=True))
                stage = "cleanup"
        print(json.dumps({"image": runtime.IMAGE, "sha256": hashes, "checks": checks}, sort_keys=True))
    except (OSError, RuntimeError, TypeError, ValueError, LookupError, KeyboardInterrupt, SystemExit) as error:
        if type(error) is RuntimeError and len(error.args) == 1 and isinstance(error.args[0], str):
            code = error.args[0]
            if stage == "fixture" and code in FIXTURE_FAILURES:
                stage += " " + FIXTURE_FAILURES[code]
            elif stage == "exercise" and code in lab_checks.FAILURES:
                stage += " " + code
        print(stage, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
