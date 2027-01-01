import os
from pathlib import Path
import subprocess
import sys
import tempfile


SERVICE = os.environ.get("FBX_SERVICE", "fbx-maker.service")

TESTS = """import sys, unittest
sys.path.insert(0, ".")
suite = unittest.defaultTestLoader.discover("tests")
sys.exit(not (suite.countTestCases() and unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()))
"""


def git(source, *args):
    return subprocess.run(["git", "-C", str(source), *args], check=True, text=True, stdout=subprocess.PIPE).stdout.strip()


def update(source, releases):
    git(source, "fetch", "--no-tags", "origin", "refs/heads/main")
    revision = git(source, "rev-parse", "--verify", "FETCH_HEAD^{commit}")
    releases.mkdir(parents=True, exist_ok=True)
    active = releases / "current"
    previous = active.readlink() if active.is_symlink() else None
    if previous is not None and (active / ".revision").read_text().strip() == revision:
        print(f"Maker already at {revision}", flush=True)
        return

    with tempfile.TemporaryDirectory(dir=releases) as staging:
        stage = Path(staging)
        archive = stage / "source.tar"
        checkout = stage / "checkout"
        checkout.mkdir()
        git(source, "archive", "--format=tar", "-o", str(archive), revision)
        subprocess.run(["tar", "-xf", str(archive), "-C", str(checkout)], check=True)
        test_env = os.environ.copy()
        test_env.pop("FBX_SERVICE", None)
        subprocess.run([sys.executable, "-I", "-B", "-c", TESTS], cwd=checkout, env=test_env, check=True)
        (checkout / ".revision").write_text(f"{revision}\n")
        released = releases / f"{revision}-{stage.name}"
        checkout.rename(released)
        switch = stage / "current"
        switch.symlink_to(released.name)
        switch.replace(active)
        try:
            status = subprocess.run(["systemctl", "--user", "is-active", "--quiet", SERVICE])
            if status.returncode == 0:
                subprocess.run(["systemctl", "--user", "try-restart", SERVICE], check=True)
            elif status.returncode not in (3, 4):
                status.check_returncode()
        except subprocess.CalledProcessError:
            if previous is None:
                active.unlink()
            else:
                switch.symlink_to(previous)
                switch.replace(active)
            raise
        print(f"Maker release {revision} is current", flush=True)


if __name__ == "__main__":
    update(*(Path(argument).resolve() for argument in sys.argv[1:]))
