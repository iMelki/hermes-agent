"""Guard Python filesystem calls in tests, not arbitrary native/subprocess I/O."""
from __future__ import annotations

import builtins
from functools import lru_cache, wraps
import io
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import threading
import urllib.parse


def _pm_generation_dirs(prefixes) -> set[Path]:
    """The PM generation dir (``<installs>/<key>/{environments,test-environment}/<gen>``) around
    each prefix that is a generation's ``venv``."""
    found = set()
    for prefix in prefixes:
        venv = Path(prefix).resolve()
        if venv.name in ("venv", ".venv") and venv.parent.parent.name in ("environments", "test-environment"):
            found.add(venv.parent)
    return found


_INTERPRETER_PREFIXES = tuple({
    Path(p).resolve() for p in (sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix)
} | {
    # A PM-activated developer shell runs sys.prefix's python against a dependency generation
    # whose site-packages sits under the (real) Hermes home; third-party imports from it are the
    # interpreter's installation, not Hermes state.
    Path(p).resolve() for p in sys.path if p and Path(p).name in ("site-packages", "dist-packages")
} | {
    # scripts/run_tests.sh runs a PM generation venv (<installs>/<key>/{environments,test-environment}
    # /<gen>/venv) that sits under the home whenever HOME is the run's fake home. The generation dir
    # around the venv is that interpreter's installation too: `hermes update` probes
    # <venv>/../hermes_cli/main.py to find the checkout owning its venv (update_owning_install).
    *_pm_generation_dirs((sys.prefix, sys.exec_prefix)),
} | {
    # The default install checks the repo out INSIDE the home (install.sh:
    # INSTALL_DIR=$HERMES_HOME/hermes-agent). Reading test data, sources for tracebacks, or the
    # checkout's own .venv is not Hermes state; without this every run from a default install
    # trips on its first traceback.
    Path(__file__).resolve().parent.parent,
})
# The same prefixes as plain strings for the check() fast path. PurePath comparison folds case on
# Windows; ``os.path.normcase`` (identity on POSIX) reproduces that for string compares. Prefixes
# resolve once at import, as before: they are fixed for the process lifetime.
_normcase = os.path.normcase
_INTERPRETER_PREFIX_STRS = tuple(_normcase(os.fspath(p)) for p in _INTERPRETER_PREFIXES)


def _within(path: str, prefix: str) -> bool:
    """``Path(path).is_relative_to(prefix)`` for two normalized, case-folded absolute strings."""
    if path == prefix:
        return True
    return path.startswith(prefix) if prefix == os.sep else path.startswith(prefix + os.sep)


def _contains(path: str, prefix: str) -> bool:
    """``Path(prefix).is_relative_to(path)``: *path* is *prefix* or one of its ancestors."""
    if path == prefix:
        return True
    return prefix.startswith(path) if path == os.sep else prefix.startswith(path + os.sep)


def checkout_and_siblings(checkout: Path, temp_dir: str) -> list[str]:
    """What a test must never change: the checkout under test and the visible entries beside it (other
    clones and worktrees). An entry holding the temp dir is left out; so are all siblings when the
    parent IS the temp dir or the filesystem root, where neighbours are not checkouts."""
    def resolved(entry: Path) -> Path:
        try:
            return entry.resolve()
        except (OSError, RuntimeError):  # a link loop must not stop the run: keep the literal name
            return entry

    checkout, temp = checkout.resolve(), Path(temp_dir).resolve()
    siblings = [] if checkout.parent in (temp, Path(checkout.anchor)) else [
        entry for entry in checkout.parent.iterdir()
        if not entry.name.startswith(".") and entry != checkout
        and not temp.is_relative_to(entry) and not temp.is_relative_to(resolved(entry))]
    # A sibling exposed as a symlink is protected under both names: a caller that resolves first
    # must not reach the same files unguarded.
    named = [checkout, *siblings, *(resolved(entry) for entry in siblings)]
    return list(dict.fromkeys(_normcase(os.fspath(path)) for path in named))


class HomeIOGuard:
    def __init__(self, roots, installed_apps=lambda: (), checkouts=lambda: ()):
        self.roots = roots
        # Same contract as installed_apps, for ``checkout_and_siblings()``: an updater test that lost
        # its ``PROJECT_ROOT`` patch swapped a fixture ZIP into the real checkout.
        self.checkouts = checkouts
        # The machine's installed desktop app (``packaged_gui_app_paths()`` before any test ran):
        # deleting, replacing or writing into it is refused. Reads stay allowed: several update
        # paths only probe it.
        self.installed_apps = installed_apps
        self.checking = threading.local()
        self.directories: dict[int, Path] = {}

    def check(self, value, *, dir_fd=None, metadata=False, destructive=False):
        if value is None or isinstance(value, int) or getattr(self.checking, "active", False):
            return
        self.checking.active = True
        try:
            candidate = os.fsdecode(value)
            if candidate.startswith("~"):
                # A test may have patched Path.expanduser to fail; the guard must not
                # turn that into its own crash — the unexpanded path is checked instead.
                try:
                    candidate = os.fspath(Path(candidate).expanduser())
                except Exception:
                    pass
            if dir_fd is not None and not os.path.isabs(candidate):
                parent = self.directories.get(dir_fd)
                if parent is None:
                    raise AssertionError("TEST BUG: untracked dir_fd in guarded filesystem I/O")
                candidate = os.path.join(os.fspath(parent), candidate)
            absolute = _normcase(os.path.abspath(candidate))
            # /proc/<pid>/fd/N is descriptor inspection (deleted-WAL holder scans stat the magic
            # link to compare inode identity); resolving it names whatever file that fd holds,
            # which is not I/O against the home.
            if metadata and (absolute == "/proc" or absolute.startswith("/proc" + os.sep)):
                return
            resolved = self._refuse_protected_change(value, absolute, destructive) if destructive else None
            roots = tuple(_normcase(os.fspath(r)) for r in self.roots())
            # Resolving the root itself (get_default_hermes_root's relative_to
            # probe) reads no state; only its contents are guarded.
            if metadata and absolute in roots:
                return
            # ``shutil.which`` stats/accesses ``<PATH entry>/<name>``, and command resolution
            # realpath()s the entry itself (is it a Hermes-managed bin dir?), which lstats each of
            # its ancestors. A developer shell puts PM's tool store (~/.hermes/tools/...) on PATH;
            # probing there is command lookup, not reading Hermes state. CI has no such entries.
            if metadata:
                path = os.environ.get("PATH", "")
                cwd = os.getcwd() if self._relative_path_entries(path) else None
                entries = self._path_entries(path, cwd)
                if os.path.dirname(absolute) in entries or any(_contains(absolute, entry) for entry in entries):
                    return
            # The interpreter's own installation (a PM-managed python under ~/.hermes/tools):
            # stdlib source reads (linecache, traceback) are not Hermes state either, nor is
            # realpath() walking up through its ancestors.
            for prefix in _INTERPRETER_PREFIX_STRS:
                if _within(absolute, prefix) or (metadata and _contains(absolute, prefix)):
                    return
            # Check the lexical path first: resolving must not probe a protected
            # tree merely to decide that the original path was forbidden.
            for root in roots:
                if _within(absolute, root):
                    self.refuse(value)
            if resolved is None:
                resolved = _normcase(os.path.realpath(absolute))
            if metadata and resolved in roots:
                return
            # A fixture symlink to the running interpreter resolves into its installation.
            for prefix in _INTERPRETER_PREFIX_STRS:
                if _within(resolved, prefix):
                    return
            for root in roots:
                if _within(resolved, root):
                    self.refuse(value)
        finally:
            self.checking.active = False

    def _refuse_protected_change(self, value, absolute, change):
        """Fail on a change to an installed app or a checkout (already normalized, literal and
        resolved); returns the resolved path so check() does not resolve it again, or None."""
        # Not a change to the checkout: pytest's rewritten bytecode, and the writability probes of
        # resolve_whatsapp_bridge_dir and photon's dir_writable (created and removed on the spot).
        # Exact ``__pycache__`` folder names only, and never a symlink named like a probe file.
        # A link named ``__pycache__`` only counts when it still lands in a real bytecode folder.
        transient = ("__pycache__" in absolute.split(os.sep)
                     and "__pycache__" in _normcase(os.path.realpath(absolute)).split(os.sep)) or (
            os.path.basename(absolute) in (".write_test", ".hermes-write-probe") and not os.path.islink(absolute))
        apps, checkouts = self.installed_apps(), () if transient else self.checkouts()
        if not (apps or checkouts):
            return None
        resolved = target = _normcase(os.path.realpath(absolute))
        if change == "entry" and os.path.islink(absolute):  # acts on the link itself, not on what it names
            parent, name = os.path.split(absolute)
            target = _normcase(os.path.join(os.path.realpath(parent), name))
        for trees, what in (
            (apps, "installed Hermes desktop app: {}\n"
                   "Stub hermes_cli.gui_uninstall.packaged_gui_app_paths to a temporary path."),
            (checkouts, "checkout (or its neighbour): {}\n"
                        "Write under tmp_path; patch the module that is live now, not a stale import of it."),
        ):
            # Removing or moving an ancestor takes the protected tree with it.
            if any(_within(absolute, tree) or _within(target, tree)
                   or (change == "entry" and (_contains(absolute, tree) or _contains(target, tree)))
                   for tree in trees):
                import pytest
                # pytest.fail, not AssertionError: removal helpers catch Exception and would log
                # the refusal as a warning while the test passed.
                pytest.fail("TEST BUG: changing the REAL " + what.format(value))
        return resolved

    @staticmethod
    def refuse(value):
        raise AssertionError(
            f"TEST BUG: file I/O against the REAL hermes home: {value}\n"
            "Use the isolated HERMES_HOME or a temporary fixture instead."
        )

    @staticmethod
    @lru_cache(maxsize=8)
    def _relative_path_entries(path: str) -> bool:
        return any(entry and not os.path.isabs(entry) for entry in path.split(os.pathsep))

    @staticmethod
    @lru_cache(maxsize=8)
    def _path_entries(path: str, cwd: str | None):
        # Relative PATH entries change meaning after chdir; absolute ones need no cwd.
        return frozenset(
            _normcase(os.path.normpath(os.path.join(cwd or "", entry)))
            for entry in path.split(os.pathsep) if entry
        )

    def install(self, monkeypatch):
        def wrap(module, name, parameters, *, metadata=False, destructive=False):
            original = getattr(module, name)

            @wraps(original)
            def guarded(*args, **kwargs):
                for index, (parameter, descriptor) in enumerate(parameters):
                    value = args[index] if index < len(args) else kwargs.get(parameter)
                    self.check(value, dir_fd=kwargs.get(descriptor) if descriptor else None, metadata=metadata,
                               destructive=destructive(args, kwargs) if callable(destructive) else destructive)
                return original(*args, **kwargs)

            monkeypatch.setattr(module, name, guarded)

        def open_writes(args, kwargs):
            mode = args[1] if len(args) > 1 else kwargs.get("mode", "r")
            return any(flag in mode for flag in "wax+")

        def creates(args, kwargs):  # ``exist_ok`` on a directory already there changes nothing
            path = args[0] if args else kwargs.get("path", kwargs.get("name"))
            return kwargs.get("dir_fd") is not None or not os.path.lexists(path)

        for module in (builtins, io):
            wrap(module, "open", (("file", None),), destructive=open_writes)
        for name, change in (("mkdir", creates), ("unlink", "entry"), ("remove", "entry"), ("rmdir", "entry"),
                             ("chmod", True), ("utime", True)):
            wrap(os, name, (("path", "dir_fd"),), destructive=change)
        for name in ("stat", "lstat", "readlink", "access"):
            wrap(os, name, (("path", "dir_fd"),), metadata=True)
        for name in ("makedirs", "listdir", "scandir"):
            wrap(os, name, (("name" if name == "makedirs" else "path", None),),
                 destructive=creates if name == "makedirs" else False)
        for name in ("rename", "replace"):
            wrap(os, name, (("src", "src_dir_fd"), ("dst", "dst_dir_fd")), destructive="entry")
        wrap(shutil, "rmtree", (("path", "dir_fd"),), destructive="entry")

        original_connect = sqlite3.connect

        @wraps(original_connect)
        def guarded_connect(*args, **kwargs):
            database = args[0] if args else kwargs.get("database")
            uri = kwargs.get("uri", args[7] if len(args) > 7 else False)
            if isinstance(database, (str, bytes, os.PathLike)):
                name = os.fsdecode(database)
                writes = name not in ("", ":memory:")
                if uri and name.startswith("file:"):
                    # ``file:<path>?mode=rwc`` creates or changes the file; only ``mode=ro``, ``mode=memory``
                    # and ``immutable=1`` leave it alone.
                    parts = urllib.parse.urlsplit(name)
                    query = urllib.parse.parse_qs(parts.query)
                    name = urllib.parse.unquote(parts.path)
                    if re.match(r"/[A-Za-z]:", name):  # file:///C:/x keeps a slash before the drive letter
                        name = name[1:]
                    writes = bool(name) and name != ":memory:" and not (
                        query.get("mode", [""])[0] in ("ro", "memory") or query.get("immutable") == ["1"])
                self.check(name if writes else database, destructive=writes)
            else:
                self.check(database)
            return original_connect(*args, **kwargs)

        monkeypatch.setattr(sqlite3, "connect", guarded_connect)
        monkeypatch.setattr(sqlite3.dbapi2, "connect", guarded_connect)  # the same function under its other name
        wrap(os, "truncate", (("path", None),), destructive=True)
        for name in ("mkfifo", "mknod"):  # special files are new entries beside the protected ones
            if hasattr(os, name):
                wrap(os, name, (("path", "dir_fd"),), destructive=True)
        # A hard link makes a second name for a protected file; a symlink adds an entry beside it.
        wrap(os, "link", (("src", "src_dir_fd"), ("dst", "dst_dir_fd")), destructive=True)
        original_symlink = os.symlink

        @wraps(original_symlink)
        def guarded_symlink(src, dst, *args, **kwargs):
            self.check(dst, dir_fd=kwargs.get("dir_fd"), destructive=True)
            return original_symlink(src, dst, *args, **kwargs)

        monkeypatch.setattr(os, "symlink", guarded_symlink)

        original_open, original_close = os.open, os.close

        @wraps(original_open)
        def guarded_open(path, flags, *args, **kwargs):
            self.check(path, dir_fd=kwargs.get("dir_fd"), destructive=bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC)))
            fd = original_open(path, flags, *args, **kwargs)
            candidate = Path(os.fsdecode(path))
            if kwargs.get("dir_fd") is not None and not candidate.is_absolute():
                candidate = self.directories[kwargs["dir_fd"]] / candidate
            self.directories[fd] = candidate.absolute()
            return fd

        @wraps(original_close)
        def guarded_close(fd):
            # Forget the old owner before close releases the number for reuse
            # by another thread's open; afterwards we could erase its mapping.
            self.directories.pop(fd, None)
            return original_close(fd)

        monkeypatch.setattr(os, "open", guarded_open)
        monkeypatch.setattr(os, "close", guarded_close)
