"""Real-home guards are exercised against disposable protected roots only."""
from __future__ import annotations

import io
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import textwrap

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def protected_home(tmp_path, monkeypatch):
    from tests import conftest

    root = tmp_path / "protected"
    root.mkdir()
    (root / "file.txt").write_text("unchanged", encoding="utf-8")
    (root / "empty").mkdir()
    monkeypatch.setattr(conftest, "_REAL_HERMES_ROOT_CANDIDATES", [root])
    yield root
    # Restore access before tmp_path/pytest cleanup even when an assertion fails.
    monkeypatch.setattr(conftest, "_REAL_HERMES_ROOT_CANDIDATES", [])


def _open_close(path):
    with open(path, encoding="utf-8"):
        pass


def _io_open_close(path):
    # io.open is a separate guarded entry point from builtins.open (HomeIOGuard wraps both);
    # bare `open` would only re-exercise the builtin-open case above.
    with io.open(path, encoding="utf-8"):  # noqa: UP020 — exercise io.open separately
        pass


def _os_open_close(path):
    descriptor = os.open(path, os.O_RDONLY)
    os.close(descriptor)


_OPERATIONS = {
    "builtin-open": _open_close,
    "io-open": _io_open_close,
    "os-open": _os_open_close,
    "read-text": lambda path: path.read_text(encoding="utf-8"),
    "write-text": lambda path: path.write_text("changed", encoding="utf-8"),
    "read-bytes": lambda path: path.read_bytes(),
    "write-bytes": lambda path: path.write_bytes(b"changed"),
    "stat": lambda path: path.stat(),
    "lstat": lambda path: path.lstat(),
    "unlink": lambda path: path.unlink(),
    "remove": lambda path: os.remove(path),
    "rename-out": lambda path: path.rename(path.parent.parent / "moved.txt"),
    "replace-out": lambda path: path.replace(path.parent.parent / "replaced.txt"),
    "mkdir": lambda path: (path.parent / "new").mkdir(),
    "makedirs": lambda path: os.makedirs(path.parent / "deep" / "child"),
    "rmdir": lambda path: (path.parent / "empty").rmdir(),
    "rmtree": lambda path: shutil.rmtree(path.parent),
    "listdir": lambda path: os.listdir(path.parent),
    "scandir": lambda path: list(os.scandir(path.parent)),
    "sqlite": lambda path: sqlite3.connect(path.parent / "state.db").close(),
}


@pytest.mark.parametrize("operation", _OPERATIONS, ids=_OPERATIONS)
def test_io_guard_denies_protected_roots_before_mutation(protected_home, operation):
    with pytest.raises((AssertionError, pytest.fail.Exception), match="REAL hermes home"):
        _OPERATIONS[operation](protected_home / "file.txt")


def test_rename_cannot_overwrite_a_protected_destination(protected_home, tmp_path):
    source = tmp_path / "source.txt"
    source.write_text("external", encoding="utf-8")
    with pytest.raises((AssertionError, pytest.fail.Exception), match="REAL hermes home"):
        source.replace(protected_home / "file.txt")
    assert source.read_text(encoding="utf-8") == "external"


def test_installed_desktop_app_can_be_read_but_never_changed(tmp_path, monkeypatch):
    from tests import conftest

    app = tmp_path / "Applications" / "Hermes.app"
    (app / "Contents").mkdir(parents=True)
    plist = app / "Contents" / "Info.plist"
    plist.write_text("unchanged", encoding="utf-8")
    replacement = tmp_path / "Hermes.app.new"
    replacement.mkdir()
    changes = [lambda: shutil.rmtree(app), plist.unlink, lambda: replacement.replace(app),
               lambda: plist.write_text("clobbered", encoding="utf-8")]
    try:  # Windows without Developer Mode cannot create symlinks
        (tmp_path / "linked").symlink_to(app.parent, target_is_directory=True)
        changes.append(lambda: shutil.rmtree(tmp_path / "linked" / "Hermes.app"))
    except OSError:
        pass
    monkeypatch.setattr(conftest, "_REAL_INSTALLED_GUI_APPS", [os.path.normcase(os.path.realpath(app))])
    assert plist.read_text(encoding="utf-8") == "unchanged"
    for change in changes:
        with pytest.raises(pytest.fail.Exception, match="REAL installed Hermes desktop app"):
            change()
    assert plist.read_text(encoding="utf-8") == "unchanged"


def test_checkout_and_the_clones_beside_it_can_be_read_but_never_changed(tmp_path, monkeypatch):
    """A broad single-process run swapped a fixture ZIP into the real checkout (agent-settings#3005)."""
    from tests import conftest
    from tests.home_io_guard import checkout_and_siblings

    checkout, neighbour, temp = (tmp_path / "repos" / name for name in ("hermes-agent", "worktree", "tmp"))
    for tree in (checkout, neighbour, temp):
        (tree / "tools").mkdir(parents=True)
        (tree / "tools" / "code.py").write_text("unchanged", encoding="utf-8")
    staged = tmp_path / "staged"
    staged.mkdir()
    protected = checkout_and_siblings(checkout, str(temp))
    # A checkout directly in the temp dir has unrelated temp files for neighbours, not clones.
    assert len(checkout_and_siblings(checkout, str(checkout.parent))) == 1
    monkeypatch.setattr(conftest, "_REAL_CHECKOUTS", protected)
    for tree in (checkout, neighbour):
        code = tree / "tools" / "code.py"
        for change in (code.unlink, lambda: code.write_text("clobbered", encoding="utf-8"),
                       lambda: shutil.rmtree(tree), lambda: (tree / "tools").rename(tmp_path / "aside"),
                       lambda: staged.replace(tree / "new-entry"), (tree / "new").mkdir,
                       lambda: os.makedirs(tree / "deep" / "child")):
            with pytest.raises(pytest.fail.Exception, match="REAL checkout"):
                change()
        (tree / "tools").mkdir(exist_ok=True)
        assert [p.name for p in tree.rglob("*")] == ["tools", "code.py"]
        assert code.read_text(encoding="utf-8") == "unchanged"
    # Moving a folder that holds the checkout moves the checkout with it.
    with pytest.raises(pytest.fail.Exception, match="REAL checkout"):
        checkout.parent.rename(tmp_path / "moved")
    with pytest.raises(pytest.fail.Exception, match="REAL checkout"):
        shutil.rmtree(checkout.parent)
    assert (checkout / "tools" / "code.py").read_text(encoding="utf-8") == "unchanged"
    code = checkout / "tools" / "code.py"
    with pytest.raises(pytest.fail.Exception, match="REAL checkout"):
        os.truncate(code, 0)
    with pytest.raises(pytest.fail.Exception, match="REAL checkout"):
        os.link(code, tmp_path / "alias.py")  # a second name would let a later write change the checkout
    with pytest.raises(pytest.fail.Exception, match="REAL checkout"):
        sqlite3.connect(checkout / "probe.db")
    with pytest.raises(pytest.fail.Exception, match="REAL checkout"):
        (checkout / "__pycache__sources").mkdir()  # only the exact bytecode folder name is exempt
    with pytest.raises(pytest.fail.Exception, match="REAL checkout"):
        sqlite3.connect(f"file:{checkout / 'uri.db'}?mode=rwc", uri=True)
    with pytest.raises(pytest.fail.Exception, match="REAL checkout"):
        sqlite3.connect(checkout / "plain-uri.db", uri=True)  # uri=True on an ordinary path still writes
    with pytest.raises(pytest.fail.Exception, match="REAL checkout"):
        sqlite3.dbapi2.connect(checkout / "alias.db")  # the module's other name for connect
    assert sqlite3.connect(":memory:").close() is None
    monkeypatch.chdir(checkout)  # a relative name would land in the checkout: in-memory forms must not be judged as files
    for memory_uri in ("file::memory:", "file::memory:?cache=shared", "file:memdb1?mode=memory&cache=shared"):
        assert sqlite3.connect(memory_uri, uri=True).close() is None
    assert sqlite3.connect(":memory:").close() is None
    monkeypatch.chdir(tmp_path)
    assert sqlite3.connect(f"file:{temp / 'reads.db'}?mode=rwc", uri=True).close() is None  # outside the checkout
    assert [p.name for p in checkout.rglob("*")] == ["tools", "code.py"]
    assert code.read_text(encoding="utf-8") == "unchanged"
    shutil.rmtree(temp)
    try:  # Windows without Developer Mode cannot create symlinks
        (tmp_path / "link").symlink_to(checkout, target_is_directory=True)
    except OSError:
        return
    with pytest.raises(pytest.fail.Exception, match="REAL checkout"):
        (tmp_path / "link" / "tools" / "code.py").unlink()
    (tmp_path / "link").unlink()  # removing the test's own link leaves the checkout alone
    external = tmp_path / "external-clone"
    (external / "tools").mkdir(parents=True)
    (external / "tools" / "code.py").write_text("unchanged", encoding="utf-8")
    with pytest.raises(pytest.fail.Exception, match="REAL checkout"):
        os.symlink(external, checkout / "new-link")
    probe_link = tmp_path / "probe" / ".write_test"  # a probe-file name must not hide a link into the checkout
    probe_link.parent.mkdir()
    probe_link.symlink_to(code)
    with pytest.raises(pytest.fail.Exception, match="REAL checkout"):
        probe_link.write_text("clobbered", encoding="utf-8")
    assert code.read_text(encoding="utf-8") == "unchanged"
    cache_link = tmp_path / "scratch" / "__pycache__"  # a bytecode-looking name must not hide a link into the checkout
    cache_link.parent.mkdir()
    cache_link.symlink_to(checkout, target_is_directory=True)
    with pytest.raises(pytest.fail.Exception, match="REAL checkout"):
        (cache_link / "tools" / "code.py").write_text("clobbered", encoding="utf-8")
    assert code.read_text(encoding="utf-8") == "unchanged"
    # ... but a sibling link to the temp dir itself must not put the temp dir under protection.
    (checkout.parent / "tmp-link").symlink_to(temp.parent, target_is_directory=True)
    temp.mkdir(exist_ok=True)
    monkeypatch.setattr(conftest, "_REAL_CHECKOUTS", checkout_and_siblings(checkout, str(temp)))
    (temp / "fixture.txt").write_text("ok", encoding="utf-8")
    (checkout.parent / "tmp-link").unlink()
    # A sibling link that cannot be resolved must not stop the run, and stays protected by its own name.
    loop = checkout.parent / "loop"
    loop.symlink_to(loop)
    real_resolve = type(loop).resolve

    def resolve_or_loop_error(path, *args, **kwargs):  # Python before 3.13 raises on a loop; newer ones do not
        if path.name == "loop":
            raise RuntimeError("Symlink loop")
        return real_resolve(path, *args, **kwargs)

    monkeypatch.setattr(type(loop), "resolve", resolve_or_loop_error)
    protected_with_loop = checkout_and_siblings(checkout, str(temp))
    monkeypatch.setattr(type(loop), "resolve", real_resolve)
    assert os.path.normcase(os.fspath(checkout.parent / "loop")) in protected_with_loop
    (checkout.parent / "loop").unlink()
    # A sibling clone that is a symlink is protected under its resolved name too.
    (checkout.parent / "linked-clone").symlink_to(external, target_is_directory=True)
    monkeypatch.setattr(conftest, "_REAL_CHECKOUTS", checkout_and_siblings(checkout, str(temp)))
    with pytest.raises(pytest.fail.Exception, match="REAL checkout"):
        (external / "tools" / "code.py").unlink()
    with pytest.raises(pytest.fail.Exception, match="REAL checkout"):
        (checkout.parent / "linked-clone" / "tools" / "code.py").unlink()
    assert (external / "tools" / "code.py").read_text(encoding="utf-8") == "unchanged"


@pytest.mark.platforms("posix")
def test_checkout_refuses_new_special_files(tmp_path, monkeypatch):
    from tests import conftest
    from tests.home_io_guard import checkout_and_siblings

    checkout = tmp_path / "repos" / "hermes-agent"
    checkout.mkdir(parents=True)
    monkeypatch.setattr(conftest, "_REAL_CHECKOUTS", checkout_and_siblings(checkout, str(tmp_path / "tmp")))
    for make in (os.mkfifo, lambda path: os.mknod(path, 0o600)):
        with pytest.raises(pytest.fail.Exception, match="REAL checkout"):
            make(checkout / "special")
    assert list(checkout.iterdir()) == []
    os.mkfifo(tmp_path / "allowed-pipe")  # outside the checkout it still works


def test_unprotected_paths_and_open_descriptors_still_work(protected_home, tmp_path):
    target = tmp_path / "allowed" / "file.txt"
    target.parent.mkdir()
    target.write_text("ok", encoding="utf-8")
    assert target.read_text(encoding="utf-8") == "ok"
    fd = os.open(target, os.O_RDONLY)
    with os.fdopen(fd, "r", encoding="utf-8") as stream:
        assert stream.read() == "ok"
    moved = target.replace(target.with_name("moved.txt"))
    assert list(moved.parent.iterdir()) == [moved]
    moved.unlink()
    moved.parent.rmdir()
    connection = sqlite3.connect(tmp_path / "allowed.db")
    connection.close()


@pytest.mark.allow_real_home_io
def test_explicit_opt_out_allows_only_the_disposable_canary(protected_home):
    target = protected_home / "file.txt"
    target.write_text("opted out", encoding="utf-8")
    assert target.read_text(encoding="utf-8") == "opted out"


def test_close_keeps_a_reused_descriptors_new_owner(tmp_path, monkeypatch):
    from tests.home_io_guard import HomeIOGuard

    first, second = tmp_path / "first", tmp_path / "second"
    first.touch()
    second.touch()
    original_close = os.close
    reopened = []

    def close_and_reopen(fd):
        original_close(fd)
        reopened.append(os.open(second, os.O_RDONLY))

    guard = HomeIOGuard(list)
    try:
        with monkeypatch.context() as patcher:
            patcher.setattr(os, "close", close_and_reopen)
            guard.install(patcher)
            fd = os.open(first, os.O_RDONLY)
            os.close(fd)
            assert reopened == [fd], "the test must exercise descriptor reuse"
            assert guard.directories[fd] == second
    finally:
        for fd in reopened:
            original_close(fd)


def test_path_metadata_exemption_tracks_path_changes(protected_home, monkeypatch):
    from tests.home_io_guard import HomeIOGuard

    target = protected_home / "file.txt"
    guard = HomeIOGuard(lambda: [protected_home])
    monkeypatch.setenv("PATH", str(protected_home))
    guard.check(target, metadata=True)  # executable lookup, not a state read
    monkeypatch.setenv("PATH", str(protected_home.parent))
    with pytest.raises(AssertionError, match="REAL hermes home"):
        guard.check(target, metadata=True)


def test_relative_path_metadata_exemption_tracks_working_directory(protected_home, tmp_path, monkeypatch):
    from tests.home_io_guard import HomeIOGuard

    target = protected_home / "file.txt"
    guard = HomeIOGuard(lambda: [protected_home])
    other = tmp_path / "other"
    other.mkdir()
    (other / "nested").mkdir()
    monkeypatch.setenv("PATH", "../protected")
    monkeypatch.chdir(other)
    guard.check(target, metadata=True)
    monkeypatch.chdir(other / "nested")
    with pytest.raises(AssertionError, match="REAL hermes home"):
        guard.check(target, metadata=True)


def test_resolving_a_path_entry_under_the_home_is_command_lookup(protected_home, monkeypatch):
    """Command resolution realpath()s a PATH entry under the home (``~/.hermes/tools/<tool>``)
    to tell Hermes-managed bin dirs apart; that lstats the entry and each of its ancestors."""
    from tests.home_io_guard import HomeIOGuard

    entry = protected_home / "tools" / "npm" / "bin"
    guard = HomeIOGuard(lambda: [protected_home])
    monkeypatch.setenv("PATH", str(entry))
    guard.check(entry, metadata=True)
    guard.check(entry.parent, metadata=True)
    with pytest.raises(AssertionError, match="REAL hermes home"):
        guard.check(protected_home / "tools" / "other", metadata=True)
    with pytest.raises(AssertionError, match="REAL hermes home"):
        guard.check(entry.parent, metadata=False)


def test_checkout_inside_a_guarded_root_is_not_hermes_state():
    """The default install checks the repo out INSIDE the home (install.sh:
    INSTALL_DIR=$HERMES_HOME/hermes-agent): the checkout, its .venv and test
    data are exempt even when the guarded root contains them; siblings under
    that root are still refused."""
    from tests.home_io_guard import HomeIOGuard

    guard = HomeIOGuard(lambda: [PROJECT_ROOT.parent])
    guard.check(PROJECT_ROOT / "tests" / "home_io_guard.py")
    guard.check(PROJECT_ROOT / ".venv" / "bin" / "python", metadata=True)
    with pytest.raises(AssertionError, match="REAL hermes home"):
        guard.check(PROJECT_ROOT.parent / "config.yaml")


@pytest.mark.parametrize("kind", ["environments", "test-environment"])
def test_pm_generation_dir_around_the_running_venv_is_the_interpreter(tmp_path, kind):
    """scripts/run_tests.sh runs ``<home>/installs/<key>/<kind>/<gen>/venv`` with HOME pointed at the
    run's fake home, so that venv sits under the guarded root. `hermes update` probes
    ``<venv>/../hermes_cli/main.py`` (update_owning_install) and must not trip the guard."""
    from tests.home_io_guard import _pm_generation_dirs

    generation = tmp_path / ".hermes" / "installs" / "0123456789abcdef" / kind / "gen-1"
    venv = generation / "venv"
    venv.mkdir(parents=True)
    assert _pm_generation_dirs([venv]) == {generation.resolve()}
    # Only a generation venv: a checkout's .venv or a venv elsewhere adds nothing new.
    assert _pm_generation_dirs([tmp_path / "checkout" / ".venv", tmp_path / "other" / "venv"]) == set()


def test_hermes_exported_scratch_tmp_is_not_the_test_temp_root(tmp_path):
    """A Hermes-launched shell hands pytest TMPDIR=<home>/cache/scratch (tagged by
    HERMES_SCRATCH_DIR). With that home guarded, honoring it would put the session
    sandbox, basetemp and every tempfile default inside the guarded root; the
    conftest must drop Hermes' own export before anything allocates temp space."""
    home = tmp_path / "home"
    scratch = home / "cache" / "scratch"
    scratch.mkdir(parents=True)
    probe = tmp_path / "test_probe.py"
    probe.write_text(textwrap.dedent(f"""
        import tempfile
        from pathlib import Path

        def test_temp_root_is_outside_the_honored_home():
            home = Path({str(home)!r}).resolve()
            assert not Path(tempfile.gettempdir()).resolve().is_relative_to(home)
            with tempfile.TemporaryDirectory() as made:
                assert not Path(made).resolve().is_relative_to(home)
        """), encoding="utf-8")
    env = {k: v for k, v in os.environ.items()
           if k not in ("TMPDIR", "TMP", "TEMP", "HERMES_SCRATCH_DIR", "HERMES_TEST_SANDBOX_HOME")}
    env.update(HERMES_HOME=str(home), TMPDIR=str(scratch), HERMES_SCRATCH_DIR=str(scratch))
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "tests.conftest", "-p", "no:cacheprovider", "-q", str(probe)],
        cwd=PROJECT_ROOT, env=env, capture_output=True, text=True, timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout


def test_a_hermes_rooted_pythonpath_entry_is_hermes_owned(tmp_path):
    """Ownership is by provenance: an entry under a guarded Hermes root is Hermes', one outside it is the
    developer's, and this checkout is never Hermes' even when the default install put it under the home."""
    from tests.conftest import PROJECT_ROOT, _hermes_exported_pythonpath

    home = tmp_path / "home"
    install = home / "installs" / "0123456789abcdef" / "hermes-agent"
    install.mkdir(parents=True)
    developer = tmp_path / "developer" / "lib"
    developer.mkdir(parents=True)
    entries = [str(install), str(developer), str(PROJECT_ROOT)]
    assert _hermes_exported_pythonpath(entries, [home]) == [str(install)]
    assert _hermes_exported_pythonpath(entries, []) == []


def test_the_guarded_root_itself_stays_on_pythonpath(tmp_path):
    """``scripts/run_tests.sh`` exports ``PYTHONPATH=~/.hermes`` with ``PYTEST_PLUGINS=pytest_live_guard``
    when the developer has that guard; a child pytest of any test inherits both and must still import it."""
    from tests.conftest import _hermes_exported_pythonpath

    home = tmp_path / "home"
    home.mkdir()
    assert _hermes_exported_pythonpath([str(home)], [home]) == []


def test_hermes_exported_pythonpath_is_not_the_test_search_path(tmp_path):
    """A Hermes-hosted shell exports its own install on PYTHONPATH so its interpreter can import the
    installed copy. Handed to pytest, those entries shadow the checkout for every child of a test and put
    reads of the guarded home on the import path, where the tripwire's ``TEST BUG: file I/O against the REAL
    hermes home`` reads as a product bug. The conftest drops Hermes' entries and keeps the developer's."""
    home = tmp_path / "home"
    install = home / "installs" / "0123456789abcdef" / "hermes-agent"
    install.mkdir(parents=True)
    developer = tmp_path / "developer" / "lib"
    developer.mkdir(parents=True)
    probe = tmp_path / "test_probe.py"
    probe.write_text(textwrap.dedent(f"""
        import os
        import sys

        def test_only_the_developer_entry_survives():
            assert {str(install)!r} not in os.environ.get("PYTHONPATH", "").split(os.pathsep)
            assert {str(developer)!r} in os.environ.get("PYTHONPATH", "").split(os.pathsep)
            assert {str(install)!r} not in sys.path
        """), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    # Append, don't replace: the runner may export ``~/.hermes`` for the PYTEST_PLUGINS env keeps.
    inherited = [entry for entry in os.environ.get("PYTHONPATH", "").split(os.pathsep) if entry]
    env.update(HERMES_HOME=str(home), PYTHONPATH=os.pathsep.join([str(install), str(developer), *inherited]))
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "tests.conftest", "-p", "no:cacheprovider", "-q", str(probe)],
        cwd=PROJECT_ROOT, env=env, capture_output=True, text=True, timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout
    assert "dropped Hermes-owned PYTHONPATH entries" in result.stdout
