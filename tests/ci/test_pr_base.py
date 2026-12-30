"""scripts/ci/pr_base.sh: which commit a pull request is judged against."""
from pathlib import Path
import shutil
import subprocess

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ci" / "pr_base.sh"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


@pytest.fixture
def repo(tmp_path):
    def git(*args):
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
            cwd=tmp_path, check=True, capture_output=True, text=True, timeout=30).stdout.strip()

    def commit(message, **files):
        for name, text in files.items():
            path = tmp_path / {"marker": ".github/upstream-base"}.get(name, name)
            path.parent.mkdir(exist_ok=True)
            path.write_text(text, encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", message)
        return git("rev-parse", "HEAD")

    git("init", "-q", "-b", "dev")
    return git, commit, tmp_path


def _merge_pr(git):
    """The merge commit GitHub checks out: first parent dev, second parent the pull request."""
    git("checkout", "-q", "--detach", "dev")
    git("merge", "-q", "--no-ff", "-m", "merge", "pr")


def _base(cwd):
    return subprocess.run(["bash", str(SCRIPT)], cwd=cwd, capture_output=True, text=True, timeout=30, check=False)


def test_an_ordinary_pull_request_is_judged_against_the_base_branch_tip(repo):
    git, commit, cwd = repo
    old_upstream = commit("upstream", a="1")
    tip = commit("dev", marker=old_upstream + "\n")
    git("checkout", "-q", "-b", "pr")
    commit("change", b="1")
    _merge_pr(git)
    assert _base(cwd).stdout.strip() == tip


def test_an_upstream_sync_is_judged_against_the_upstream_commit_it_names(repo):
    git, commit, cwd = repo
    commit("start", a="1")
    git("checkout", "-q", "-b", "pr")
    upstream = commit("upstream work", a="2")
    commit("name the sync", marker=upstream + "\n")
    git("checkout", "-q", "dev")
    commit("dev", c="1")
    _merge_pr(git)
    assert _base(cwd).stdout.strip() == upstream


def test_a_marker_that_is_not_a_commit_id_fails(repo):
    git, commit, cwd = repo
    commit("start", a="1")
    git("checkout", "-q", "-b", "pr")
    commit("bad", marker="main\n")
    _merge_pr(git)
    result = _base(cwd)
    assert result.returncode == 1 and "full commit id" in result.stderr
