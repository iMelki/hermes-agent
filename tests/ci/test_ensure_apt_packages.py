"""scripts/ci/ensure_apt_packages.sh on a machine where sudo is forbidden."""

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/ci/ensure_apt_packages.sh"
STUBS = {
    "dpkg-query": r"printf 'installed\txvfb, \n'",
    "sudo": "exit 1",
    # `apt-get ... download zsh` leaves the package in the current folder.
    "apt-get": 'case "$*" in *" download zsh") touch zsh_5.9_amd64.deb ;; *" update -qq") ;; *) exit 1 ;; esac',
    # dpkg-deb -x PACKAGE FOLDER
    "dpkg-deb": r"""mkdir -p "$3/bin"; printf '#!/bin/sh\necho works\n' > "$3/bin/zsh"; chmod +x "$3/bin/zsh" """,
}


@pytest.fixture
def ensure(tmp_path):
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    for name, body in STUBS.items():
        (stubs / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (stubs / name).chmod(0o755)
    github_path = tmp_path / "github-path"
    github_path.touch()

    def run(*packages: str) -> tuple[subprocess.CompletedProcess[str], str]:
        env = {**os.environ, "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
               "RUNNER_TEMP": str(tmp_path), "GITHUB_PATH": str(github_path)}
        done = subprocess.run(["bash", str(SCRIPT), *packages], env=env, capture_output=True, text=True,
                              encoding="utf-8", timeout=60, check=False)
        return done, github_path.read_text(encoding="utf-8-sig").strip()

    return run


def test_a_missing_zsh_is_unpacked_for_the_job(ensure):
    done, added = ensure("xvfb", "zsh")
    assert done.returncode == 0, done.stdout + done.stderr
    assert Path(added, "zsh").is_file()


def test_any_other_missing_package_fails_and_is_named(ensure):
    done, added = ensure("zsh", "patchelf")
    assert done.returncode == 1
    assert "Add these to the machine: zsh patchelf" in done.stdout
    assert added == ""
