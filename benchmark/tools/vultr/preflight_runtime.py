"""Local-only Docker lifecycle for the disposable preflight host."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import time

HERE = Path(__file__).resolve().parent
IMAGE = "gitlab/gitlab-ce:19.6.2-ce.0@sha256:926ff73d53698c1e3724e65a8be5cc980bd18104f87db6d8d461c6f7a84d7bba"
IMAGE_ID = "sha256:f0e3d703314267518b87f9b46d8065c51e4023d7769f255c1471d16a15922831"
RUBY = "/opt/gitlab/embedded/bin/ruby"
_RESTARTS = {}
REGISTRY = """
path = "/var/opt/gitlab/gitlab-rails/shared/registry"
config = YAML.safe_load_file("/var/opt/gitlab/registry/config.yml")
abort unless config.dig("storage", "filesystem", "rootdirectory") == path
abort unless File.directory?(path)
"""
CALLBACK = r"""
server = TCPServer.new("127.0.0.1", 18770)
loop do
  client = server.accept
  begin
    client.gets("\r\n\r\n", 8192)
    client.write("HTTP/1.1 204 No Content\r\nConnection: close\r\n\r\n")
  ensure
    client.close
  end
end
"""


def docker(*args, timeout=30, probe=False, failure_codes=()):
    observer = "/inputs/observe.rb" in args
    try:
        proc = subprocess.run(
            ["docker", "--host", "unix:///var/run/docker.sock", *args],
            env={"PATH": os.environ["PATH"], "LC_ALL": "C"},
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE if observer or failure_codes else subprocess.DEVNULL, timeout=timeout,
        )
    except InterruptedError:
        raise
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError("docker_" + args[0]) from None
    if proc.returncode:
        if observer:
            code = proc.stderr.strip()
            if re.fullmatch(rb"observe_(network|limits|processes|storage|mail|key|callback|inputs)", code):
                raise RuntimeError(code.decode())
            raise RuntimeError("observation_failed")
        for code in failure_codes:
            if proc.stderr == code.encode() + b"\n":
                raise RuntimeError(code)
        if probe:
            return None
        raise RuntimeError("docker_" + args[0])
    return proc.stdout.decode("utf-8", errors="replace").strip()


def prepare(lab: Path) -> Path:
    binary = lab / "forge-server"
    if lab.resolve() != lab or lab.stat().st_mode & 0o077 or binary.is_symlink() or not binary.is_file():
        raise RuntimeError("invalid_lab")
    data = binary.read_bytes()
    if hashlib.sha256(data).hexdigest() != os.environ.get("APPROVED_BINARY_SHA256"):
        raise RuntimeError("binary_digest")
    inputs = lab / "inputs"
    inputs.mkdir(mode=0o700)
    (inputs / binary.name).write_bytes(data)
    (inputs / binary.name).chmod(0o755)
    for src in (HERE / "forge-empty.sh", HERE.parent / "e7/registry-service.sh", HERE / "observe.rb"):
        dst = inputs / src.name
        dst.write_bytes(src.read_bytes())
        dst.chmod(0o644)
    inputs.chmod(0o755)
    docker("pull", "--platform", "linux/amd64", IMAGE, timeout=1200)
    # Classic Docker reports the config ID, containerd the pinned manifest digest.
    image_id = docker("image", "inspect", "--format", "{{.Id}}", IMAGE)
    if image_id not in (IMAGE_ID, IMAGE.split("@")[1]):
        raise RuntimeError("image_id")
    return inputs


def arguments(side):
    if side == "ce":
        config = (HERE / "ce.rb").read_text() + """
nginx['listen_addresses'] = ['127.0.0.1']
registry_nginx['listen_addresses'] = ['127.0.0.1']
gitlab_rails['env'] = { 'GITLAB_PRODUCT_USAGE_DATA_ENABLED' => 'false' }
"""
        return ["--hostname", "gitlab", "--tmpfs", "/var/opt/gitlab:exec,mode=0755",
                "--tmpfs", "/etc/gitlab:mode=0755", "--env", "GITLAB_OMNIBUS_CONFIG=" + config,
                "--env", "GITLAB_POST_RECONFIGURE_SCRIPT=touch /tmp/e8-configured", IMAGE]
    if side == "forge":
        return ["--tmpfs", "/lab:uid=65534,gid=65534,mode=0700,exec", "--user", "65534:65534",
                "--env", "APPROVED_BINARY_SHA256=" + os.environ["APPROVED_BINARY_SHA256"],
                "--entrypoint", "/bin/bash", IMAGE, "/inputs/forge-empty.sh"]
    raise RuntimeError("invalid_side")


def owned(label):
    return docker("ps", "-aq", "--no-trunc", "--filter", "label=" + label)


def cleanup(label, cid):
    # A failed create may have reached the daemon before the CLI returned a CID.
    actual = owned(label)
    if actual:
        if not re.fullmatch("[0-9a-f]{64}", actual) or (cid and cid != actual):
            raise RuntimeError("container_owner")
        cid = actual
        docker("rm", "-fv", cid, timeout=60)
        actual = owned(label)
    present = cid and docker("ps", "-aq", "--no-trunc", "--filter", "id=" + cid)
    if actual or present:
        raise RuntimeError("container_cleanup")


@contextmanager
def container(side: str, inputs: Path, *, restartable=False):
    options = arguments(side)
    if type(restartable) is not bool or (restartable and side != "forge"):
        raise RuntimeError("invalid_restart")
    if restartable:
        options.append("--restartable")
    label = "gitcrab.preflight=" + secrets.token_hex(16)
    cid = None
    try:
        reply = docker("create", "--pull=never", "--platform", "linux/amd64",
                     "--network", "none", "--no-healthcheck", "--label", label,
                     "--cpus=3", "--memory=12g", "--shm-size=256m",
                     "--mount", f"type=bind,src={inputs},dst=/inputs,readonly", *options)
        if not re.fullmatch("[0-9a-f]{64}", reply):
            raise RuntimeError("container_owner")
        cid = reply
        if owned(label) != cid:
            raise RuntimeError("container_owner")
        docker("start", cid, timeout=90)
        if side == "ce" or restartable:
            _RESTARTS[cid] = (side, label)
        yield cid
    finally:
        _RESTARTS.pop(cid, None)
        try:
            cleanup(label, cid)
        except InterruptedError:
            cleanup(label, cid)
            raise


def wait_ready(cid, url, expected, seconds, marker=False):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if docker("inspect", "-f", "{{.State.Running}}", cid) != "true":
            raise RuntimeError("container_stopped")
        if not marker or docker("exec", cid, "test", "-f", "/tmp/e8-configured", probe=True) is not None:
            code = docker("exec", cid, "curl", "-qs", "--noproxy", "*", "--max-time", "8",
                          "-o", "/dev/null", "-w", "%{http_code}", url, probe=True)
            if code == expected:
                return
        time.sleep(1 if expected == "204" else 5)
    raise RuntimeError("readiness_timeout")


def observe(side: str, cid: str, *, restartable=False) -> dict:
    if side not in ("ce", "forge") or not re.fullmatch("[0-9a-f]{64}", cid):
        raise RuntimeError("invalid_observation")
    if type(restartable) is not bool or (restartable and side != "forge"):
        raise RuntimeError("invalid_restart")
    return _observe(side, cid, restartable, start_callback=True)


def _observe(side, cid, restartable, *, start_callback):
    port = 8080 if side == "ce" else 18450
    wait_ready(cid, f"http://127.0.0.1:{port}/-/readiness", "200", 1200, marker=side == "ce")
    if side == "ce":
        docker("exec", cid, RUBY, "-ryaml", "-e", REGISTRY)
    if start_callback:
        docker("exec", "-d", cid, RUBY, "-rsocket", "-e", CALLBACK)
    wait_ready(cid, "http://127.0.0.1:18770/", "204", 30)
    mode = "forge-restartable" if restartable else side
    raw = docker("exec", cid, RUBY, "/inputs/observe.rb", mode, timeout=90)
    try:
        result = json.loads(raw)
    except json.JSONDecodeError:
        raise RuntimeError("observation_json") from None
    if not isinstance(result, dict):
        raise RuntimeError("observation_json")
    return result


def _pid(cid, path):
    pid = docker("exec", cid, "cat", path)
    if not re.fullmatch("[1-9][0-9]*", pid) or pid == "1":
        raise RuntimeError("invalid_pid")
    return pid


def restart(side: str, cid: str) -> dict:
    if not isinstance(cid, str) or cid not in _RESTARTS or _RESTARTS[cid][0] != side:
        raise RuntimeError("invalid_restart")
    _, label = _RESTARTS.pop(cid)
    started = docker("inspect", "-f", "{{.State.StartedAt}}", cid)
    if not started or owned(label) != cid:
        raise RuntimeError("container_owner")
    path = "/lab/forge/server.pid" if side == "forge" else "/opt/gitlab/service/puma/supervise/pid"
    before = _pid(cid, path)
    if side == "forge":
        if docker("exec", cid, "readlink", "/proc/1/exe") not in ("/bin/bash", "/usr/bin/bash"):
            raise RuntimeError("invalid_restart")
        docker("kill", "--signal=USR1", cid)
        deadline = time.monotonic() + 60
        while docker("exec", cid, "readlink", "/proc/1/exe") != "/inputs/forge-server":
            if time.monotonic() >= deadline:
                raise RuntimeError("restart_timeout")
            time.sleep(1)
    else:
        docker("exec", cid, "/opt/gitlab/bin/gitlab-ctl", "restart", "puma", timeout=180)
    facts = _observe(side, cid, False, start_callback=False)
    if side == "ce" and _pid(cid, path) == before:
        raise RuntimeError("unchanged_pid")
    if docker("inspect", "-f", "{{.State.StartedAt}}", cid) != started:
        raise RuntimeError("container_restarted")
    return facts
