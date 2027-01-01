"""One disposable browser in the network namespace of each isolated server."""
import io
from pathlib import Path
import secrets
import sys
import tarfile

import preflight
import preflight_runtime as runtime

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "tests/compat/benchmark"))
import ledger

IMAGE = "mcr.microsoft.com/playwright:v1.66.1-noble@sha256:6e4815b5ff11cda4a541946976a4d75be8ad3aa034198628327e1e251067d79e"
IMAGE_ID = "sha256:ea9839df5edff4a638613428d88861363c2c84ee754423040ee89053b899c569"
CORE_SHA256 = "278b23535e0c0047aba3e773dc6733320afcc029d045664ee56b6e0d272ec743"


def _files(lab):
    preflight.require(lab.resolve() == lab and lab.is_dir() and not lab.stat().st_mode & 0o077
                      and "," not in str(lab) and '"' not in str(lab))
    core = lab / "playwright-core.tgz"
    probe = HERE / "browser_probe.cjs"
    for path in (core, probe):
        preflight.require(path.is_file() and not path.is_symlink())
    data = core.read_bytes()
    preflight.require(ledger.digest(data) == CORE_SHA256)
    files = {Path("browser_probe.cjs"): probe.read_bytes()}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for entry in archive:
            root, *parts = entry.name.split("/")
            preflight.require(entry.isfile() and root == "package" and parts
                              and not {"", ".", ".."}.intersection(parts))
            path = Path("playwright-core", *parts)
            preflight.require(path not in files)
            files[path] = archive.extractfile(entry).read()
    return files


def prepare(lab: Path) -> None:
    files = _files(lab)
    client = lab / "browser-client"
    client.mkdir()
    for path, data in files.items():
        dest = client / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as stream:
            stream.write(data)
        dest.chmod(0o644)
    for path in client.rglob("*"):
        if path.is_dir():
            path.chmod(0o755)
    client.chmod(0o755)
    runtime.docker("pull", "--platform", "linux/amd64", IMAGE, timeout=1200)
    image_id = runtime.docker("image", "inspect", "--format", "{{.Id}}", IMAGE)
    preflight.require(image_id in (IMAGE_ID, IMAGE.split("@")[1]))


def config(lab: Path) -> dict:
    files = _files(lab)
    client = lab / "browser-client"
    preflight.require(client.is_dir() and not client.is_symlink())
    expected = set(files)
    for path in files:
        expected.update(path.parents)
    actual = {Path(".")}
    for path in client.rglob("*"):
        relative = path.relative_to(client)
        preflight.require(not path.is_symlink() and relative in expected)
        if relative in files:
            preflight.require(path.is_file() and path.read_bytes() == files[relative])
        else:
            preflight.require(path.is_dir())
        actual.add(relative)
    preflight.require(expected == actual)
    return dict(image=IMAGE, core_sha256=CORE_SHA256, probe_sha256=ledger.digest(files[Path("browser_probe.cjs")]),
                endpoints={"ce": "http://127.0.0.1:8080/users/sign_in", "forge": "http://127.0.0.1:18450/users/sign_in"},
                viewport={"width": 1280, "height": 720}, locale="en-US")


def read(lab: Path, side: str, cid: str, netns: int) -> dict:
    preflight.require(side in preflight.SIDES)
    preflight.digest(cid)
    preflight.positive(netns)
    config(lab)
    label = "gitcrab.browser=" + secrets.token_hex(16)
    client = None
    try:
        reply = runtime.docker(
            "create", "--pull=never", "--platform", "linux/amd64", "--label", label,
            "--network", "container:" + cid, "--user", "1000:1000", "--init", "--read-only",
            "--cap-drop=ALL", "--security-opt", "no-new-privileges", "--no-healthcheck",
            "--cpus=1", "--memory=2g", "--pids-limit=256", "--shm-size=256m",
            "--tmpfs", "/tmp:uid=1000,gid=1000,mode=0700,size=512m",
            "--env", "HOME=/tmp", "--env", "TMPDIR=/tmp", "--env", "PLAYWRIGHT_BROWSERS_PATH=/ms-playwright",
            "--mount", f"type=bind,src={lab}/browser-client,dst=/client,readonly",
            "--entrypoint", "node", IMAGE, "/client/browser_probe.cjs", side)
        preflight.digest(reply)
        client = reply
        preflight.require(client != cid and runtime.owned(label) == client)
        raw = runtime.docker("start", "-a", client, timeout=90)
        state = runtime.docker("inspect", "-f", "{{.State.Status}} {{.State.ExitCode}}", client)
        preflight.require(state == "exited 0")
        row = ledger.decode(raw)
        preflight.require(type(row) is dict and type(row.get("netns")) is int
                          and row["netns"] == netns and row.get("loopback") is True)
        return row
    finally:
        try:
            runtime.cleanup(label, client)
        except InterruptedError:
            runtime.cleanup(label, client)
            raise
