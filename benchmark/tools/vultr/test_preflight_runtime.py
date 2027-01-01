"""Offline controls for the two disposable preflight containers."""
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import preflight_runtime as runtime


CID = "a" * 64
OTHER = "b" * 64
DIGEST = hashlib.sha256(b"approved").hexdigest()


class Runtime(unittest.TestCase):
    def setUp(self):
        self.lab = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, APPROVED_BINARY_SHA256=DIGEST,
                                     DOCKER_HOST="tcp://invalid", DOCKER_CONTEXT="unexpected"))
        (self.lab / "forge-server").write_bytes(b"approved")
        tools = self.lab / "tools"
        for path in ("vultr/forge-empty.sh", "vultr/observe.rb", "e7/registry-service.sh", "vultr/ce.rb"):
            source = tools / path
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text(path)
        self.enterContext(patch.object(runtime, "HERE", tools / "vultr"))
        self.calls = []
        self.owned = ""
        self.survivor = False
        self.create_reply = CID
        self.create_error = self.start_error = self.remove_error = False
        self.image_id = runtime.IMAGE_ID
        self.observation = '{"ready":true}'
        self.started = "2026-01-01T00:00:00Z"
        self.puma = "37"
        self.entry = "/usr/bin/bash"
        self.restart_result = "ok"
        self.enterContext(patch.object(runtime.subprocess, "run", side_effect=self.docker))

    def docker(self, argv, **kwargs):
        self.assertEqual(argv[:3], ["docker", "--host", "unix:///var/run/docker.sock"])
        self.assertNotIn("DOCKER_CONTEXT", kwargs["env"])
        self.assertNotIn("DOCKER_HOST", kwargs["env"])
        self.assertGreater(kwargs["timeout"], 0)
        if "/inputs/observe.rb" not in argv:
            self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        args = argv[3:]
        self.calls.append(args)
        result = ""
        if args[0] == "image":
            result = self.image_id
        elif args[0] == "create":
            self.owned = CID
            self.label = args[args.index("--label") + 1]
            if self.create_error:
                raise subprocess.TimeoutExpired(argv, 3, output=b"private")
            result = self.create_reply
        elif args[0] == "ps":
            self.assertIn("--no-trunc", args)
            if args[-1] == "id=" + CID:
                result = CID if self.survivor or self.owned == CID else ""
            else:
                self.assertIn("label=" + self.label, args)
                result = self.owned
        elif args[0] == "rm":
            self.assertEqual(args, ["rm", "-fv", CID])
            if not self.remove_error:
                self.owned = ""
            result = CID
        elif args[0] == "start" and self.start_error:
            return subprocess.CompletedProcess(argv, 1, b"private")
        elif args == ["kill", "--signal=USR1", CID] or args == ["exec", CID, "/opt/gitlab/bin/gitlab-ctl", "restart", "puma"]:
            if self.restart_result == "failed":
                return subprocess.CompletedProcess(argv, 1, b"private")
            if self.restart_result != "unchanged":
                self.puma = "53"
                self.entry = "/inputs/forge-server"
            if self.restart_result == "recreated":
                self.started += "-recreated"
        elif args[0] == "exec":
            if "curl" in args:
                result = "204" if "18770" in args[-1] else "200"
            elif args[2:] == ["cat", "/opt/gitlab/service/puma/supervise/pid"]:
                result = self.puma
            elif args[2:] == ["cat", "/lab/forge/server.pid"]:
                result = "32"
            elif args[2:] == ["readlink", "/proc/1/exe"]:
                result = self.entry
            elif "/inputs/observe.rb" in args:
                if isinstance(self.observation, bytes):
                    return subprocess.CompletedProcess(argv, 2, b"private", self.observation)
                result = self.observation
        elif args[0] == "inspect":
            result = self.started if "{{.State.StartedAt}}" in args else "true"
        return subprocess.CompletedProcess(argv, 0, (result + "\n").encode() if result else b"")

    def test_prepare_and_both_lifecycles(self):
        (runtime.HERE / "ce.rb").write_bytes(Path(__file__).with_name("ce.rb").read_bytes())
        inputs = runtime.prepare(self.lab)
        self.assertEqual(inputs, self.lab / "inputs")
        self.assertEqual(inputs.stat().st_mode & 0o777, 0o755)
        self.assertEqual({p.name: p.stat().st_mode & 0o777 for p in inputs.iterdir()},
                         {"forge-server": 0o755, "observe.rb": 0o644,
                          "forge-empty.sh": 0o644, "registry-service.sh": 0o644})
        self.assertEqual((inputs / "forge-server").read_bytes(), b"approved")
        self.assertEqual(self.calls[:2], [["pull", "--platform", "linux/amd64", runtime.IMAGE],
                                         ["image", "inspect", "--format", "{{.Id}}", runtime.IMAGE]])
        labels = []
        for side in ("ce", "forge"):
            with runtime.container(side, inputs) as cid:
                self.assertEqual(cid, CID)
                labels.append(self.label)
                self.assertEqual(runtime.observe(side, cid), {"ready": True})
            self.assertFalse(self.owned)
        self.assertNotEqual(*labels)
        self.assertEqual(sum(call[0] == "pull" for call in self.calls), 1)
        ce, forge = [call for call in self.calls if call[0] == "create"]
        for call in (ce, forge):
            self.assertEqual(call[call.index("--network") + 1], "none")
            self.assertEqual(call[call.index("--platform") + 1], "linux/amd64")
            self.assertIn(f"type=bind,src={inputs},dst=/inputs,readonly", call)
            self.assertIn(runtime.IMAGE, call)
            for flag in ("--no-healthcheck", "--pull=never", "--cpus=3", "--memory=12g", "--shm-size=256m"):
                self.assertIn(flag, call)
            self.assertFalse(any(arg.startswith(("--publish", "--restart", "-p")) for arg in call))
        self.assertIn("/var/opt/gitlab:exec,mode=0755", ce)
        self.assertIn("/etc/gitlab:mode=0755", ce)
        self.assertIn("GITLAB_POST_RECONFIGURE_SCRIPT=touch /tmp/e8-configured", ce)
        config, = [arg for arg in ce if arg.startswith("GITLAB_OMNIBUS_CONFIG=")]
        self.assertEqual([line for line in config.splitlines() if line.startswith("gitlab_rails['env']")],
                         ["gitlab_rails['env'] = { 'GITLAB_PRODUCT_USAGE_DATA_ENABLED' => 'false' }"])
        self.assertNotIn("GITLAB_PRODUCT_USAGE_DATA_ENABLED", " ".join(forge))
        registry, = [i for i, call in enumerate(self.calls) if "-ryaml" in call]
        self.assertIn("/var/opt/gitlab/registry/config.yml", self.calls[registry][-1])
        self.assertIn("rootdirectory", self.calls[registry][-1])
        ready = next(i for i, call in enumerate(self.calls) if "http://127.0.0.1:8080/-/readiness" in call)
        observe = next(i for i, call in enumerate(self.calls) if "/inputs/observe.rb" in call)
        self.assertLess(ready, registry)
        self.assertLess(registry, observe)
        self.assertIn("registry_nginx['listen_addresses'] = ['127.0.0.1']", " ".join(ce))
        self.assertIn("65534:65534", forge)
        self.assertIn("/lab:uid=65534,gid=65534,mode=0700,exec", forge)
        self.assertIn("APPROVED_BINARY_SHA256=" + DIGEST, forge)
        self.assertEqual(forge[-2:], [runtime.IMAGE, "/inputs/forge-empty.sh"])
        self.assertEqual(sum("-d" in call for call in self.calls if call[0] == "exec"), 2)
        for port in (8080, 18450):
            self.assertTrue(any(f"http://127.0.0.1:{port}/-/readiness" in call for call in self.calls))

    def test_restart_reuses_container_and_callback(self):
        inputs = runtime.prepare(self.lab)
        for side in ("ce", "forge"):
            self.calls.clear()
            self.entry = "/usr/bin/bash"
            with runtime.container(side, inputs, restartable=side == "forge") as cid:
                before = runtime.observe(side, cid, restartable=side == "forge")
                if side == "forge":
                    self.assertIn("--restartable", self.calls[0])
                    self.assertEqual(self.calls[-1][-1], "forge-restartable")
                self.assertEqual(runtime.restart(side, cid), before)
                self.assertEqual(sum("-d" in call for call in self.calls), 1)
                self.assertEqual(sum("/-/readiness" in call[-1] for call in self.calls), 2)
                self.assertEqual(sum(call[0] == "start" for call in self.calls), 1)
                self.assertFalse(any(call[0] in ("stop", "restart", "rm") for call in self.calls))
                self.assertIn(["exec", cid, runtime.RUBY, "/inputs/observe.rb", side], self.calls)
                with self.assertRaises(RuntimeError):
                    runtime.restart(side, cid)

    def test_restart_rejects_wrong_side_or_unowned_container(self):
        inputs = runtime.prepare(self.lab)
        for side, cid in (("ce", CID), ("forge", OTHER), ("invalid", CID), ("ce", "-d")):
            with self.assertRaises(RuntimeError):
                runtime.restart(side, cid)
        with self.assertRaises(RuntimeError), runtime.container("ce", inputs, restartable=True):
            self.fail("unexpected launch")
        for side, option in (("ce", True), ("forge", "true")):
            with self.assertRaises(RuntimeError):
                runtime.observe(side, CID, restartable=option)
        with runtime.container("forge", inputs, restartable=True) as cid:
            self.entry = "/inputs/forge-server"
            with self.assertRaises(RuntimeError):
                runtime.restart("forge", cid)
        with runtime.container("forge", inputs) as cid, self.assertRaises(RuntimeError):
            runtime.restart("forge", cid)
        with runtime.container("forge", inputs, restartable=True) as cid:
            with self.assertRaises(RuntimeError):
                runtime.restart("ce", cid)
            self.owned = ""
            with self.assertRaises(RuntimeError):
                runtime.restart("forge", cid)
        self.assertFalse(any(call[0] == "kill" or "restart" in call for call in self.calls))

    def test_restart_requires_new_application_and_same_container(self):
        inputs = runtime.prepare(self.lab)
        for side in ("ce", "forge"):
            for result in ("failed", "unchanged", "recreated"):
                self.restart_result = result
                self.entry = "/usr/bin/bash"
                with self.subTest(side=side, result=result), runtime.container(side, inputs, restartable=side == "forge") as cid:
                    runtime.observe(side, cid, restartable=side == "forge")
                    with patch.object(runtime.time, "sleep"), patch.object(runtime.time, "monotonic",
                            side_effect=range(0, 100000, 10)), self.assertRaises(RuntimeError):
                        runtime.restart(side, cid)

    def test_containerd_returns_pinned_manifest_id(self):
        self.image_id = runtime.IMAGE.split("@")[1]
        self.assertEqual(runtime.prepare(self.lab), self.lab / "inputs")
        self.assertEqual(self.calls, [["pull", "--platform", "linux/amd64", runtime.IMAGE],
                                      ["image", "inspect", "--format", "{{.Id}}", runtime.IMAGE]])

    def test_wrong_binary_or_image_prevents_launch(self):
        with patch.dict(os.environ, APPROVED_BINARY_SHA256="0" * 64), self.assertRaises(RuntimeError):
            runtime.prepare(self.lab)
        self.assertFalse(self.calls)
        manifest = runtime.IMAGE.split("@")[1]
        for image_id in ("wrong", "", "sha256:" + "0" * 64, manifest[:-1], runtime.IMAGE,
                         manifest + "\n" + runtime.IMAGE_ID):
            with self.subTest(image_id=image_id), tempfile.TemporaryDirectory(dir=self.lab) as tmp:
                self.image_id = image_id
                lab = Path(tmp)
                (lab / "forge-server").write_bytes(b"approved")
                with self.assertRaisesRegex(RuntimeError, "^image_id$"):
                    runtime.prepare(lab)
        self.assertNotIn("create", [c[0] for c in self.calls])

    def test_partial_create_and_failed_start_are_cleaned(self):
        inputs = runtime.prepare(self.lab)
        for failure in ("create_error", "start_error"):
            setattr(self, failure, True)
            with self.subTest(failure=failure), self.assertRaisesRegex(RuntimeError, "^docker_(create|start)$"):
                with runtime.container("forge", inputs):
                    self.fail("unexpected launch")
            self.assertFalse(self.owned)
            setattr(self, failure, False)

    def test_partial_cid_is_never_passed_to_docker(self):
        inputs = runtime.prepare(self.lab)
        self.create_reply = CID[:12]
        with self.assertRaisesRegex(RuntimeError, "owner"):
            with runtime.container("ce", inputs):
                self.fail("unexpected launch")
        self.assertFalse(self.owned)
        self.assertFalse(any(self.create_reply in call for call in self.calls))

    def test_cleanup_rechecks_ownership_and_absence(self):
        inputs = runtime.prepare(self.lab)
        with self.assertRaisesRegex(RuntimeError, "owner"):
            with runtime.container("ce", inputs):
                self.owned = OTHER
        self.assertFalse(any(c[0] == "rm" for c in self.calls))
        self.remove_error = True
        with self.assertRaisesRegex(RuntimeError, "cleanup"):
            with runtime.container("ce", inputs):
                pass

    def test_cleanup_rejects_lost_label_with_live_cid(self):
        inputs = runtime.prepare(self.lab)
        self.survivor = True
        with self.assertRaisesRegex(RuntimeError, "cleanup"):
            with runtime.container("ce", inputs):
                self.owned = ""
        self.assertFalse(any(c[0] == "rm" for c in self.calls))

    def test_cleanup_rejects_surviving_cid_after_rm(self):
        inputs = runtime.prepare(self.lab)
        self.survivor = True
        with self.assertRaisesRegex(RuntimeError, "cleanup"):
            with runtime.container("ce", inputs):
                pass
        self.assertIn(["rm", "-fv", CID], self.calls)
        self.assertFalse(self.owned)

    def test_observe_only_reads_ce_registry(self):
        runtime.observe("ce", CID)
        registry, = [call[-1] for call in self.calls if "-ryaml" in call]
        self.assertIn("YAML.safe_load_file", registry)
        self.assertIn("File.directory?(path)", registry)
        self.assertNotRegex(" ".join(" ".join(call) for call in self.calls), r"mkdir|chown|chmod|install")

    def test_readiness_is_bounded(self):
        with patch.object(runtime.time, "monotonic", side_effect=[0, 10000]):
            with self.assertRaisesRegex(RuntimeError, "readiness"):
                runtime.observe("ce", CID)
        self.assertFalse(any("-d" in call for call in self.calls))

    def test_fixture_failure_accepts_only_exact_codes(self):
        for stderr, expected in ((b"fail-accounts\n", "fail-accounts"), (b"fail-accounts private\n", "docker_exec"),
                                 (b"private\nfail-accounts\n", "docker_exec"), (b"fail-unknown\n", "docker_exec")):
            response = subprocess.CompletedProcess([], 1, b"private body", stderr)
            with self.subTest(stderr=stderr), patch.object(runtime.subprocess, "run", return_value=response) as run:
                with self.assertRaisesRegex(RuntimeError, "^" + expected + "$"):
                    runtime.docker("exec", CID, runtime.RUBY, "/inputs/project_fixture.rb", "ce", "seed",
                                   failure_codes=("fail-accounts",))
                self.assertEqual(run.call_args.kwargs["stderr"], subprocess.PIPE)

    def test_observer_failure_discloses_only_known_codes(self):
        for message, code in ((b"observe_mail\n", "observe_mail"),
                              (b"observe_mail private", "observation_failed")):
            self.observation = message
            with self.assertRaisesRegex(RuntimeError, f"^{code}$"):
                runtime.observe("ce", CID)

    def test_observation_failure_still_removes_container(self):
        inputs = runtime.prepare(self.lab)
        for data in ("private", "[]"):
            self.observation = data
            with self.subTest(data=data), self.assertRaisesRegex(RuntimeError, "^observation_json$"):
                with runtime.container("forge", inputs) as cid:
                    runtime.observe("forge", cid)
            self.assertFalse(self.owned)


if __name__ == "__main__":
    unittest.main()
