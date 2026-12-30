"""Exercise the empty GitCrab entry point without a container or live services."""
import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


HERE = Path(__file__).resolve().parent


class EmptyForge(unittest.TestCase):
    def executable(self, path, body):
        path.write_text("#!/bin/bash\nset -eu\n" + body)
        path.chmod(0o755)

    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.lab, self.inputs, self.bin = root/"lab", root/"inputs", root/"bin"
        for directory in (self.lab, self.inputs, self.bin):
            directory.mkdir(mode=0o700)
        self.forge = self.lab/"forge"
        shutil.copyfile(HERE.parent/"e7/registry-service.sh", self.inputs/"registry-service.sh")
        for tool in ("cat", "grep", "head", "mkdir", "sleep"):
            (self.bin/tool).symlink_to(shutil.which(tool))
        self.executable(self.bin/"id", 'echo "$IDENTITY"\n')
        self.executable(self.bin/"sha256sum", f"""
if [[ $1 == "$PATH/registry" ]]; then
    echo "70c58e8c38410925901a0121d23d5141d17684bafe453b891830bc8c100451a4  $1"
else
    exec {shutil.which("sha256sum")} "$@"
fi
""")
        self.executable(self.bin/"openssl", """
case $1 in
    rand) echo synthetic-password ;;
    req)
        while (( $# )); do
            case $1 in
                -keyout|-out) echo fixture > "$2" ;;
            esac
            shift
        done ;;
    *) exit 1 ;;
esac
""")
        self.executable(self.bin/"initdb", """
echo "$*" > "$HOME/init.args"
mkdir "$HOME/forge/db"
""")
        self.executable(self.bin/"pg_ctl", """
echo "$*" > "$HOME/start.args"
echo 4321 > "$HOME/forge/db/postmaster.pid"
""")
        self.executable(self.bin/"registry", """
[[ $* == "serve $HOME/forge/registry/config.yml" ]] || exit 1
echo served > "$HOME/registry.started"
exec sleep 0.2
""")
        self.executable(self.bin/"curl", """
[[ $* == *http://127.0.0.1:18454/v2/ && -e $HOME/registry.started ]] || exit 1
echo 'WWW-Authenticate: Bearer realm="http://127.0.0.1:18450/jwt/auth"'
""")
        self.server = self.inputs/"forge-server"
        self.executable(self.server, """
[[ $* == serve && $$ == "$START_PID" && $PWD == "$HOME" && $TMPDIR == "$HOME" ]] || exit 1
[[ $FORGE_SENDMAIL == /bin/false && $FORGE_GRAVATAR_ENABLED == false ]] || exit 1
[[ $FORGE_LISTEN == 127.0.0.1:18450 && $FORGE_SSH_LISTEN == 127.0.0.1:18451 ]] || exit 1
[[ $FORGE_PUBLIC_URL == http://127.0.0.1:18450 && $FORGE_REPOS == "$HOME/forge/repos" ]] || exit 1
[[ $FORGE_WEBHOOK_LOCAL_ORIGINS == http://127.0.0.1:18770 ]] || exit 1
[[ $FORGE_REGISTRY_API_URL == http://127.0.0.1:18454 && $FORGE_REGISTRY_PUBLIC_URL == "$FORGE_REGISTRY_API_URL" ]] || exit 1
[[ $FORGE_REGISTRY_KEY_FILE == "$HOME/forge/registry/issuer.key" && -s $FORGE_REGISTRY_KEY_FILE ]] || exit 1
[[ $FORGE_REGISTRY_CERT_FILE == "$HOME/forge/registry/issuer.crt" && -s $FORGE_REGISTRY_CERT_FILE ]] || exit 1
[[ $FORGE_REGISTRY_ISSUER == forge-e7 ]] || exit 1
[[ $DATABASE_URL == "postgres://bench:synthetic-password@127.0.0.1:18452/postgres?sslmode=disable" ]] || exit 1
echo ready > "$HOME/launched"
""")
        self.digest = hashlib.sha256(self.server.read_bytes()).hexdigest()

    def invoke(self, *options, **changes):
        env = dict(PATH=str(self.bin), IDENTITY="65534", APPROVED_BINARY_SHA256=self.digest)
        return subprocess.run(
            ["/bin/bash", "-ec", 'source "$1"; shift; export START_PID=$$; forge_empty "$@"',
             "fixture", HERE/"forge-empty.sh", self.inputs, self.lab, *options],
            env=env | changes, capture_output=True, text=True, timeout=5,
        )

    def test_only_the_approved_server_becomes_the_entry_process(self):
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("synthetic-password", result.stdout + result.stderr)
        self.assertTrue((self.lab/"launched").is_file())
        init = (self.lab/"init.args").read_text()
        for arg in ("-E UTF8", "-U bench", "--auth-host=scram-sha-256", f'--pwfile={self.forge}/password'):
            self.assertIn(arg, init)
        self.assertIn(f"-h 127.0.0.1 -k {self.forge} -p 18452", (self.lab/"start.args").read_text())
        self.assertEqual((self.forge/"postgres.pid").read_text().strip(), "4321")
        config = (self.forge/"registry/config.yml").read_text()
        self.assertIn("addr: 127.0.0.1:18454", config)
        self.assertIn(f"rootdirectory: {self.forge}/registry/blobs", config)
        for name in ("password", "registry/issuer.key"):
            self.assertEqual((self.forge/name).stat().st_mode & 0o077, 0)

    def test_restart_executes_the_same_server_without_reinitializing(self):
        self.executable(self.server, """
[[ $* == serve && $DATABASE_URL == *synthetic-password* ]] || exit 1
echo "$$" >> "$HOME/launches"
if [[ $$ != "$START_PID" ]]; then
    [[ $PPID == "$START_PID" ]] || exit 1
    echo persisted > "$HOME/forge/repos/example"
    trap 'echo stopped > "$HOME/stopped"; exit 0' TERM
    sleep 0.1
    kill -USR1 "$PPID"
    for i in {1..15}; do sleep 0.1; done
    exit 1
fi
[[ -s $HOME/stopped && -s $HOME/forge/repos/example ]] || exit 1
""")
        result = self.invoke("--restartable", APPROVED_BINARY_SHA256=hashlib.sha256(self.server.read_bytes()).hexdigest())
        self.assertEqual(result.returncode, 0, result.stderr)
        first, second = (self.lab/"launches").read_text().splitlines()
        self.assertNotEqual(first, second)
        self.assertEqual((self.forge/"server.pid").read_text().strip(), first)

    def test_restart_mode_requires_an_explicit_signal(self):
        self.assertNotEqual(self.invoke("--unknown").returncode, 0)
        self.assertFalse(self.forge.exists())
        self.assertNotEqual(self.invoke("--restartable").returncode, 0)
        self.assertFalse((self.lab/"launched").exists())

    def test_wrong_digest_or_user_blocks_before_initialization(self):
        for changes in ({"APPROVED_BINARY_SHA256": "0"*64}, {"APPROVED_BINARY_SHA256": ""}, {"IDENTITY": "0"}):
            with self.subTest(changes=changes):
                self.assertNotEqual(self.invoke(**changes).returncode, 0)
                self.assertEqual(list(self.lab.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
