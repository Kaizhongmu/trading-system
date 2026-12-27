"""Owner-pinned recovery and read-only, transient access to one sealed replay."""
from __future__ import annotations

from contextlib import contextmanager
from hashlib import file_digest
import os
import re
import sqlite3
import subprocess
import sys
from tempfile import TemporaryFile
from threading import Lock, Timer

from ..core import check, decode, digest

POINTER = "journal.remote.json"
IDLE_SECONDS = 120
LOCK = Lock()
_active = None
_timer = None


def helper(repo, required=False):
    """Only the pinned sibling program can be run. Config cannot name a command."""
    if not (repo / ".git").exists():
        check(not required, "RESTORE_CONFIG")
        return
    config = subprocess.run(
        ["git", "config", "--local", "--get", "trading.recoveryDigest"],
        cwd=repo,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    if config.returncode == 1:
        check(not required, "RESTORE_CONFIG")
        return
    check(
        config.returncode == 0 and re.fullmatch(r"[a-f0-9]{64}", config.stdout.strip()), "RESTORE_CONFIG"
    )
    tool = repo.with_name(repo.name + "-data")
    check(
        tool.resolve() == tool
        and tool.is_dir()
        and tool.stat().st_uid == os.getuid()
        and not tool.stat().st_mode & 0o077,
        "RESTORE_CONFIG",
    )
    files = [tool / n for n in ("restore_workspace.py", "delivery.py", "snapshot.py")]
    check(
        all(
            f.resolve() == f
            and f.is_file()
            and f.stat().st_uid == os.getuid()
            and not f.stat().st_mode & 0o022
            for f in files
        ),
        "RESTORE_CONFIG",
    )
    check(
        digest(b"".join(bytes.fromhex(digest(f.read_bytes())) for f in files)) == config.stdout.strip(),
        "RESTORE_CONFIG",
    )
    return files[0]


def marked(folder):
    return os.path.lexists(folder / POINTER)


def reference(folder):
    """The small menu and plan are hints. The helper and Book verify the real journal."""
    from .workspace import HOME, child

    check(
        folder.parent == HOME / "replays"
        and child(folder.parent, folder.name) == folder
        and folder.resolve() == folder,
        "ARCHIVE_SCOPE",
    )
    for path in (HOME, folder.parent, folder):
        info = path.lstat()
        check(path.is_dir() and info.st_uid == os.getuid() and not info.st_mode & 0o077, "ARCHIVE_SCOPE")
    check(
        not any(
            os.path.lexists(folder / ("journal.sqlite3" + part))
            for part in ("", "-wal", "-shm", "-journal")
        ),
        "ARCHIVE_CONFLICT",
    )
    for name in (POINTER, "plan.json", "report.json"):
        path = folder / name
        info = path.lstat()
        check(
            path.is_file()
            and not path.is_symlink()
            and info.st_nlink == 1
            and info.st_uid == os.getuid()
            and not info.st_mode & 0o077,
            "ARCHIVE_FILES",
        )
    data = decode((folder / POINTER).read_bytes())
    check(
        set(data) == {"version", "size", "journal", "plan", "report"}
        and data["version"] == "sealed-replay/1"
        and type(data["size"]) is int
        and 0 < data["size"] <= 160 * 1024 * 1024
        and all(
            isinstance(data[k], str) and re.fullmatch("[0-9a-f]{64}", data[k])
            for k in ("journal", "plan", "report")
        )
        and data["report"] == digest((folder / "report.json").read_bytes())
        and data["plan"] == digest((folder / "plan.json").read_bytes()),
        "ARCHIVE_REFERENCE",
    )
    return data["report"], data["plan"], data["journal"], data["size"]


def _take(key):
    from .workspace import REPO

    tool = helper(REPO, required=True)
    stream = TemporaryFile("w+b")
    try:
        # Only the digest of the archived report crosses the process boundary.
        # The helper independently verifies the encrypted release and its member.
        report, _, fingerprint, size = key
        try:
            result = subprocess.run(
                [sys.executable, "-B", "-E", "-s", str(tool), "--journal", report],
                cwd=tool.parent,
                stdin=subprocess.DEVNULL,
                stdout=stream,
                stderr=subprocess.DEVNULL,
                timeout=120,
            )
        except subprocess.TimeoutExpired:
            raise ValueError("ARCHIVE_UNAVAILABLE") from None
        check(result.returncode == 0 and os.fstat(stream.fileno()).st_size == size, "ARCHIVE_UNAVAILABLE")
        stream.seek(0)
        check(file_digest(stream, "sha256").hexdigest() == fingerprint, "ARCHIVE_DIGEST")
        return stream
    except BaseException:
        stream.close()
        raise


def _clear():
    global _active, _timer
    if _timer:
        _timer.cancel()
        _timer = None
    if _active:
        _active[1].close()
        _active = None


def release(expected=None):
    with LOCK:
        if expected is None or _timer is expected:
            _clear()


@contextmanager
def _lease(folder):
    """The cache token belongs to this anonymous file, never to its persistent pointer."""
    global _active, _timer
    key = reference(folder)
    with LOCK:
        if not _active or _active[0] != key:
            _clear()
            _active = (key, _take(key), object())
        if _timer:
            _timer.cancel()
        timer = Timer(IDLE_SECONDS, lambda: release(timer))
        timer.daemon = True
        _timer = timer
        timer.start()
        check(key == reference(folder), "ARCHIVE_CHANGED")
        yield _active


def token(folder, ref):
    with _lease(folder) as (key, _, issue):
        check(ref == key, "ARCHIVE_CHANGED")
        return issue


def connect(folder):
    """SQLite retains its own descriptor during a concurrent switch."""
    with _lease(folder) as (_, stream, _):
        # No WAL, writes, filesystem-visible database name, or persistent remote cache.
        path = f"file:/dev/fd/{stream.fileno()}?mode=ro&immutable=1"
        return sqlite3.connect(path, uri=True, isolation_level=None, timeout=15)
