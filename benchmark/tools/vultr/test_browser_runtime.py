"""Offline checks for the disposable browser client and its pinned inputs."""
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import browser_runtime as browser

SERVER = "a" * 64
CLIENT = "b" * 64
PROBE = b"fixture"
IMAGE = "mcr.microsoft.com/playwright:v1.66.1-noble@sha256:6e4815b5ff11cda4a541946976a4d75be8ad3aa034198628327e1e251067d79e"


class BrowserRuntime(unittest.TestCase):
    def setUp(self):
        self.lab = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.client = self.lab / "browser-client"
        self.core = self.lab / "playwright-core.tgz"
        self.source = self.lab / "browser_probe.cjs"
        self.source.write_bytes(PROBE)
        self.enterContext(patch.object(browser, "HERE", self.lab))
        self.archive()
        self.calls = []
        self.owner = ""
        self.image_id = "sha256:ea9839df5edff4a638613428d88861363c2c84ee754423040ee89053b899c569"
        self.state = "exited 0"
        self.result = '{"netns":11,"loopback":true,"status":200}'
        self.fail_at = None
        self.enterContext(patch.object(browser.runtime, "docker", self.docker))

    def archive(self, name="package/lib/.helper.js", kind=tarfile.REGTYPE):
        with tarfile.open(self.core, "w:gz") as archive:
            for path, entry_type in (("package/index.js", tarfile.REGTYPE), (name, kind)):
                member = tarfile.TarInfo(path)
                member.type = entry_type
                member.size = 3
                archive.addfile(member, io.BytesIO(b"abc"))
        self.digest = hashlib.sha256(self.core.read_bytes()).hexdigest()
        self.enterContext(patch.object(browser, "CORE_SHA256", self.digest))

    def docker(self, *args, **kwargs):
        self.calls.append(args)
        if args[0] == "create":
            self.owner = CLIENT
            self.label = args[args.index("--label") + 1]
        if self.fail_at == args[0]:
            raise RuntimeError("docker_" + self.fail_at)
        if args[0] == "ps":
            self.assertIn(args[-1], ("label=" + self.label, "id=" + CLIENT))
            return self.owner
        if args[0] == "rm":
            self.assertEqual(args, ("rm", "-fv", CLIENT))
            self.owner = ""
            return CLIENT
        if args[0] == "start":
            self.assertEqual(args, ("start", "-a", CLIENT))
            self.assertGreaterEqual(kwargs["timeout"], 60)
            return self.result
        return {"pull": "", "image": self.image_id, "create": CLIENT, "inspect": self.state}[args[0]]

    def test_prepare_pins_and_readable_files_under_private_umask(self):
        previous = os.umask(0o077)
        try:
            browser.prepare(self.lab)
        finally:
            os.umask(previous)
        self.assertEqual(self.calls, [("pull", "--platform", "linux/amd64", IMAGE),
                                      ("image", "inspect", "--format", "{{.Id}}", IMAGE)])
        self.assertEqual((self.client / "playwright-core/lib/.helper.js").read_bytes(), b"abc")
        for path in (self.client, *self.client.rglob("*")):
            self.assertEqual(path.stat().st_mode & 0o777, 0o755 if path.is_dir() else 0o644)
        self.assertEqual(browser.config(self.lab), dict(
            image=IMAGE, core_sha256=self.digest, probe_sha256=hashlib.sha256(PROBE).hexdigest(),
            endpoints={"ce": "http://127.0.0.1:8080/users/sign_in", "forge": "http://127.0.0.1:18450/users/sign_in"},
            viewport={"width": 1280, "height": 720}, locale="en-US"))
        with self.assertRaises(FileExistsError):
            browser.prepare(self.lab)

    def test_rejects_archive_digest_and_unexpected_image(self):
        data = self.core.read_bytes()
        self.core.write_bytes(data + b"x")
        with self.assertRaises(ValueError):
            browser.prepare(self.lab)
        self.assertEqual(self.calls, [])
        self.core.write_bytes(data)
        self.image_id = "sha256:" + "0" * 64
        with self.assertRaises(ValueError):
            browser.prepare(self.lab)

    def test_rejects_non_package_duplicate_and_link_entries(self):
        for name, kind in (("other/a", tarfile.REGTYPE), ("package/../../unexpected", tarfile.REGTYPE),
                           ("package/index.js", tarfile.REGTYPE), ("package/link", tarfile.SYMTYPE),
                           ("package/link", tarfile.LNKTYPE)):
            with self.subTest(name=name, kind=kind):
                self.archive(name, kind)
                with self.assertRaises(ValueError):
                    browser.prepare(self.lab)
                self.assertFalse(self.client.exists())
        self.assertEqual(self.calls, [])

    def test_rechecks_prepared_client_before_read_and_after_cleanup(self):
        browser.prepare(self.lab)
        for file in (self.source, self.core, self.client / "browser_probe.cjs",
                     self.client / "playwright-core/index.js"):
            old = file.read_bytes()
            file.write_bytes(old + b"x")
            with self.assertRaises(ValueError):
                browser.config(self.lab)
            file.write_bytes(old)
        (self.client / "private").write_bytes(b"unexpected")
        with self.assertRaises(ValueError):
            browser.read(self.lab, "ce", SERVER, 11)
        self.assertFalse(any(args[0] == "create" for args in self.calls))

    def test_each_side_has_its_own_loopback_only_disposable_client(self):
        self.image_id = IMAGE.split("@")[1]
        browser.prepare(self.lab)
        labels = set()
        for side in ("ce", "forge"):
            self.calls.clear()
            self.assertEqual(browser.read(self.lab, side, SERVER, 11), json.loads(self.result))
            args = self.calls[0]
            self.assertEqual(args[-5:], ("--entrypoint", "node", IMAGE, "/client/browser_probe.cjs", side))
            self.assertEqual(args[args.index("--network") + 1], "container:" + SERVER)
            self.assertEqual(args[args.index("--user") + 1], "1000:1000")
            self.assertEqual(args.count("--mount"), 1)
            self.assertIn(f"type=bind,src={self.client},dst=/client,readonly", args)
            self.assertTrue(args[args.index("--tmpfs") + 1].startswith("/tmp:"))
            for option in ("--pull=never", "--cap-drop=ALL", "no-new-privileges", "--init", "--read-only",
                           "HOME=/tmp", "TMPDIR=/tmp", "PLAYWRIGHT_BROWSERS_PATH=/ms-playwright"):
                self.assertIn(option, args)
            for limit in ("--cpus=", "--memory=", "--pids-limit=", "--shm-size="):
                self.assertTrue(any(value.startswith(limit) for value in args))
            self.assertFalse({"--privileged", "--publish", "-p", "--volume", "-v", "--cap-add"} & set(args))
            self.assertEqual(self.calls[-1][-1], "id=" + CLIENT)
            self.assertFalse(self.owner)
            labels.add(self.label)
        self.assertEqual(len(labels), 2)

    def test_rejects_unbound_inputs_before_create(self):
        browser.prepare(self.lab)
        self.calls.clear()
        for args in (("other", SERVER, 11), ("ce", "host", 11), ("forge", SERVER, True), ("ce", SERVER, 0)):
            with self.assertRaises(ValueError):
                browser.read(self.lab, *args)
        self.assertEqual(self.calls, [])

    def test_cleanup_on_invalid_observations_and_failed_process(self):
        browser.prepare(self.lab)
        for raw in ('{"netns":12,"loopback":true}', '{"netns":11,"loopback":1}',
                    '{"netns":11.0,"loopback":true}', '{"netns":11,"netns":11,"loopback":true}', '[]'):
            self.result = raw
            with self.assertRaises(ValueError):
                browser.read(self.lab, "ce", SERVER, 11)
            self.assertFalse(self.owner)
        self.state = "exited 1"
        self.result = '{"netns":11,"loopback":true}'
        with self.assertRaises(ValueError):
            browser.read(self.lab, "forge", SERVER, 11)
        self.assertFalse(self.owner)

    def test_cleanup_after_docker_timeout_and_propagate_removal_error(self):
        browser.prepare(self.lab)
        for stage in ("create", "start", "inspect", "rm"):
            self.fail_at = stage
            with self.assertRaisesRegex(RuntimeError, "^docker_" + stage + "$"):
                browser.read(self.lab, "forge", SERVER, 11)
            if stage != "rm":
                self.assertFalse(self.owner)
                self.assertEqual(self.calls[-1][-1], "id=" + CLIENT)
