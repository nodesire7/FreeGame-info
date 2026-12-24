import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "publication_state", ROOT / "deploy/publication_state.py"
)
P = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(P)


class StateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def release(self, name, sha, payload):
        pending = self.root / f"pending-{name}"
        site = pending / "site"
        site.mkdir(parents=True)
        (pending / "release").write_text(name)
        (pending / "source-sha").write_text(sha)
        (site / P.SNAPSHOT).write_bytes(payload)
        (site / P.FEED).write_bytes(b"<rss>" + payload + b"</rss>")
        return pending

    def reader(self, pending, lag=(), bad_feed=()):
        release = (pending / "release").read_text()
        marker = f'<meta name="freegame-build" content="{release}">'.encode()
        def read(base, path):
            key = next(k for k, v in P.HOSTS.items() if v == base)
            if key in lag:
                return b"stale"
            if path == quote(P.SNAPSHOT):
                return (pending / "site" / P.SNAPSHOT).read_bytes()
            if path == P.FEED:
                return (b"stale" if key in bad_feed else
                        (pending / "site" / P.FEED).read_bytes())
            return marker
        return read

    def test_legacy_clock(self):
        self.assertTrue(P.due(self.root, "new", 10800, 1000))
        (self.root / "last-success").write_text("old 1000\n")
        self.assertFalse(P.due(self.root, "old", 10800, 11799))
        self.assertTrue(P.due(self.root, "old", 10800, 11800))
        self.assertTrue(P.due(self.root, "new", 10800, 1001))

    def test_stalled_account_no_repush_and_next_build_due(self):
        (self.root / "last-success").write_text("old 1000\n")
        first = self.release("docker-first", "same", b"first")
        P.record(self.root, first, now=11800)
        self.assertFalse(P.confirm(self.root, self.reader(first, lag=("account",)), 11805))
        data = P.load(self.root)
        self.assertEqual(data["sites"]["project"]["status"], "verified")
        self.assertEqual(data["sites"]["account"]["status"], "pending")
        self.assertEqual((self.root / "last-success").read_text(), "old 1000\n")
        self.assertFalse(P.due(self.root, "same", 10800, 22599))
        self.assertTrue(P.due(self.root, "same", 10800, 22600))
        second = self.release("docker-second", "same", b"second")
        P.record(self.root, second, now=22600)
        data = P.load(self.root)
        self.assertEqual(data["sites"]["project"]["last_verified_release"], "docker-first")
        self.assertIsNone(data["verified_at"])
        self.assertFalse(P.confirm(self.root, self.reader(first), 22610))
        self.assertFalse(P.confirm(self.root, self.reader(second, bad_feed=("account",)), 22620))
        self.assertTrue(P.confirm(self.root, self.reader(second), 22630))
        self.assertEqual((self.root / "last-success").read_text(), "same 22600\n")

    def test_idempotent_restart(self):
        first = self.release("docker-first", "same", b"first")
        P.record(self.root, first, now=1000)
        P.confirm(self.root, self.reader(first, lag=("account",)), 1001)
        previous = P.load(self.root)
        P.record(self.root, first, now=2000)
        self.assertEqual(P.load(self.root), previous)
        (first / "site" / P.SNAPSHOT).write_bytes(b"changed")
        with self.assertRaises(ValueError):
            P.record(self.root, first, now=2000)

    def test_repair_last_success_after_crash(self):
        first = self.release("docker-first", "same", b"first")
        data = P.record(self.root, first, now=1000)
        data["verified_at"] = 1010
        P.save(self.root, data)
        self.assertTrue(P.confirm(self.root, lambda *a: self.fail("unexpected HTTP"), 1100))
        self.assertEqual((self.root / "last-success").read_text(), "same 1000\n")

    def test_host_regression_not_false_success(self):
        first = self.release("docker-first", "same", b"first")
        P.record(self.root, first, now=1000)
        self.assertFalse(P.confirm(self.root, self.reader(first, lag=("account",)), 1001))
        self.assertFalse(P.confirm(self.root, self.reader(first, lag=("project",)), 1002))
        self.assertFalse((self.root / "last-success").exists())
        self.assertTrue(P.confirm(self.root, self.reader(first), 1003))

    def test_shell_entrypoint_keeps_builds_moving(self):
        """Run the real shell entrypoint; stub only Git/network/build inputs."""
        source = self.root / "source"
        deploy = source / "deploy"
        deploy.mkdir(parents=True)
        shutil.copy2(ROOT / "deploy/publish-snapshot.sh", deploy)
        shutil.copy2(ROOT / "deploy/publication_state.py", deploy / "real_state.py")
        # The real CLI handles record/due; substitute HTTP reads only for verify.
        (deploy / "publication_state.py").write_text(
            "import sys\nimport real_state as p\n"
            "from pathlib import Path\n"
            "if sys.argv[1] == 'verify':\n"
            "    def lag(*args): return b'stale'\n"
            "    p.confirm(Path.cwd(), lag)\n"
            "else: p.main()\n"
        )
        (source / "ads.txt").write_text("sample\n")
        (source / "main.py").write_text(
            "import sys\nfrom pathlib import Path\n"
            "site=Path(sys.argv[1]); (site/'history').mkdir(parents=True)\n"
            "(site/'index.html').write_text('<html><head></head></html>')\n"
            "(site/'history/index.html').write_text('<html><head></head></html>')\n"
            f"(site/{P.SNAPSHOT!r}).write_text('{{}}')\n"
            "(site/'feed.xml').write_text('<rss/>')\n"
            "with open('../builds','a') as f: f.write('built\\n')\n"
        )
        (deploy / "sync-account-pages.sh").write_text("#!/bin/bash\ntrue\n")
        for name in ("history-repo", "account", "project"):
            (self.root / name).mkdir()
        binpath = self.root / "bin"
        binpath.mkdir()
        (binpath / "git").write_text(
            '#!/bin/bash\n'
            'if [[ "$*" == *"rev-parse HEAD"* ]]; then echo abc1234567; fi\n'
            'if [[ "$*" == *" push origin "* ]]; then\n'
            '  printf "push\\n" >> "$TRACE_PUSH"\n'
            '  if [[ "$*" == *"-C account push"* && "${FAIL_ACCOUNT:-0}" == 1 ]]; then exit 7; fi\n'
            'fi\n'
            'exit 0\n'
        )
        (binpath / "rsync").write_text("#!/bin/bash\nexit 0\n")
        for executable in binpath.iterdir():
            executable.chmod(0o755)
        env = dict(os.environ, PATH=str(binpath) + ":" + os.environ["PATH"],
                   FREEGAME_STATE_DIR=str(self.root), FETCH_INTERVAL="10800",
                   TRACE_PUSH=str(self.root / "pushes"))
        def run(fail=False):
            return subprocess.run(["bash", str(deploy / "publish-snapshot.sh")],
                                  env=dict(env, FAIL_ACCOUNT="1" if fail else "0"),
                                  check=not fail, capture_output=True, text=True)
        run()
        self.assertFalse((self.root / "pending").exists())
        self.assertEqual((self.root / "builds").read_text().count("built"), 1)
        self.assertEqual((self.root / "pushes").read_text().count("push"), 3)
        self.assertEqual(P.load(self.root)["sites"]["account"]["status"], "pending")
        run()
        self.assertEqual((self.root / "builds").read_text().count("built"), 1)
        self.assertEqual((self.root / "pushes").read_text().count("push"), 3)
        # Make the last push older than the next interval. Still not confirmed.
        old = P.load(self.root)
        old["pushed_at"] -= 10801
        old["release"] = "docker-earlier"
        P.save(self.root, old)
        failed = run(fail=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertTrue((self.root / "pending").exists())
        self.assertEqual(P.load(self.root)["release"], "docker-earlier")
        self.assertEqual((self.root / "builds").read_text().count("built"), 2)
        run()  # Retry the exact pending release after transport failure.
        self.assertFalse((self.root / "pending").exists())
        self.assertEqual((self.root / "builds").read_text().count("built"), 2)
        self.assertEqual((self.root / "pushes").read_text().count("push"), 9)


if __name__ == "__main__":
    unittest.main()
