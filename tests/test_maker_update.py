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
        commands = self.directory / "bin"
        commands.mkdir()
        systemctl = commands / "systemctl"
        systemctl.write_text(f'#!/bin/sh\nif [ "$2" = try-restart ]; then echo "$*" >> "{self.log}"; fi\n')
        systemctl.chmod(0o755)
        self.env = dict(os.environ, PATH=f"{commands}:{os.environ['PATH']}")

    def commit(self, passing):
        tests = self.remote / "tests"
        tests.mkdir(exist_ok=True)
        (tests / "test_candidate.py").write_text(
            f"import unittest\n\nclass Candidate(unittest.TestCase):\n    def test_candidate(self):\n        self.assertTrue({passing})\n"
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
        self.env["FBX_SERVICE"] = "fbx-momentum.service"
        self.assertEqual(self.update().returncode, 0)
        self.commit(True)
        self.assertEqual(self.update().returncode, 0)
        self.assertEqual(self.log.read_text().splitlines(), ["--user try-restart fbx-momentum.service"])

    def test_user_timer_runs_every_five_minutes(self):
        self.assertIn("OnCalendar=*:0/5", (DEPLOY / "fbx-maker-update.timer").read_text())
        service = (DEPLOY / "fbx-maker-update.service").read_text()
        self.assertIn("maker-update.py", service)
        self.assertIn("%h/fbx-ccxt/current", service)
