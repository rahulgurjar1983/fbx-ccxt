import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


DEPLOY = Path(__file__).resolve().parents[1] / "deploy"


class MakerUpdate(unittest.TestCase):
    def git(self, directory, *args):
        return subprocess.run(
            ["git", "-C", str(directory), "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
            check=True, capture_output=True, text=True,
        ).stdout.strip()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.remote = self.directory / "remote"
        self.remote.mkdir()
        self.git(self.remote, "init", "-b", "main")
        self.commit(True)
        self.source = self.directory / "source"
        self.git(self.directory, "clone", str(self.remote), str(self.source))
        self.releases = self.directory / "releases"
        self.log = self.directory / "restarts"
        self.calls = self.directory / "systemctl-args"
        commands = self.directory / "bin"
        commands.mkdir()
        systemctl = commands / "systemctl"
        systemctl.write_text(f"""#!/bin/sh
printf '%s\\n' "$*" >> "{self.calls}"
case "$1:$2:$#" in
    --user:is-active:4) [ "$3" = --quiet ] && [ -n "$4" ] ;;
    --user:try-restart:3) [ -n "$3" ] && printf '%s\\n' "$*" >> "{self.log}" ;;
    *) exit 1 ;;
esac
""")
        systemctl.chmod(0o755)
        self.env = dict(os.environ, PATH=f"{commands}:{os.environ['PATH']}")
        self.env.pop("FBX_SERVICE", None)

    def commit(self, passing):
        tests = self.remote / "tests"
        tests.mkdir(exist_ok=True)
        (tests / "test_candidate.py").write_text(
            "import os\nimport unittest\n\nclass Candidate(unittest.TestCase):\n"
            "    def test_candidate(self):\n"
            "        self.assertFalse('FBX_SERVICE' in os.environ, 'FBX_SERVICE leaked into candidate tests')\n"
            f"        self.assertTrue({passing}, 'candidate rejected')\n"
        )
        self.git(self.remote, "add", "tests")
        self.git(self.remote, "commit", "--allow-empty", "-m", "candidate")
        return self.git(self.remote, "rev-parse", "HEAD")

    def update(self):
        return subprocess.run(
            [sys.executable, "-I", str(DEPLOY / "maker-update.py"), str(self.source), str(self.releases)],
            env=self.env, capture_output=True, text=True,
        )

    def test_restarts_only_for_a_new_commit_whose_tests_pass(self):
        first = self.update()
        self.assertEqual(first.returncode, 0, first.stderr)
        active = self.releases / "current"
        previous = active.resolve()
        self.assertEqual(self.update().returncode, 0)
        self.assertEqual(active.resolve(), previous)
        self.commit(False)
        self.assertNotEqual(self.update().returncode, 0)
        self.assertEqual(active.resolve(), previous)
        self.assertEqual(self.log.read_text().splitlines(), ["--user try-restart fbx-maker.service"])
        revision = self.commit(True)
        self.assertEqual(self.update().returncode, 0)
        self.assertNotEqual(active.resolve(), previous)
        self.assertEqual((active / ".revision").read_text().strip(), revision)
        self.assertEqual(self.log.read_text().splitlines(), ["--user try-restart fbx-maker.service"] * 2)

    def test_the_service_to_restart_can_be_named(self):
        service = "fbx-momentum.service"
        self.env["FBX_SERVICE"] = service
        first = self.update()
        self.assertEqual(first.returncode, 0, first.stderr)
        active = self.releases / "current"
        previous = active.resolve()
        calls = [f"--user is-active --quiet {service}", f"--user try-restart {service}"]
        self.assertEqual(self.calls.read_text().splitlines(), calls)

        self.commit(False)
        rejected = self.update()
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("AssertionError: False is not true : candidate rejected", rejected.stderr)
        self.assertEqual(active.resolve(), previous)
        self.assertEqual(self.calls.read_text().splitlines(), calls)

        revision = self.commit(True)
        accepted = self.update()
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        self.assertNotEqual(active.resolve(), previous)
        self.assertEqual((active / ".revision").read_text().strip(), revision)
        self.assertEqual(self.calls.read_text().splitlines(), calls * 2)

    def test_user_timer_runs_every_five_minutes(self):
        self.assertIn("OnCalendar=*:0/5", (DEPLOY / "fbx-maker-update.timer").read_text())
        service = (DEPLOY / "fbx-maker-update.service").read_text()
        self.assertIn("maker-update.py", service)
        self.assertIn("%h/fbx-ccxt/current", service)
