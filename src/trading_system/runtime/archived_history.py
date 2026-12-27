"""Temporary input set for the original, read-only historical sample viewer."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
from threading import Lock, Timer
from zipfile import ZipFile

from ..core import canonical, check, decode, digest
from ..shadow_exchange import private_dir, private_read
from . import archived_replay

POINTER = "history.remote.json"
FOLDERS = ["系统逐日回放-01/因子", "历史回放-01/分钟", "同格市场基准-01/配对", "个股时段验证-01/时序-01"]
FILES = ["同格市场基准-01/运行前约束.json", "个股时段验证-01/事前登记-01.json", "个股时段验证-01/复演-02.json", "分钟历史验收/2022H2.zip"]
_LIMIT = 160 * 1024 * 1024
_lock = Lock()
_cached = None
_timer = None


def marked(root):
    return root is not None and os.path.lexists(Path(root) / POINTER)


def _identity(root):
    from .workspace import ARCHIVE

    check(root == ARCHIVE and private_dir(root) == root, "HISTORY_SCOPE")
    value = decode(private_read(root / POINTER))
    check(
        set(value) == {"version", "files", "bytes", "digest"}
        and value["version"] == "history-inputs/1"
        and type(value["files"]) is int
        and 0 < value["files"] <= 5000
        and type(value["bytes"]) is int
        and 0 < value["bytes"] <= _LIMIT
        and isinstance(value["digest"], str)
        and re.fullmatch("[0-9a-f]{64}", value["digest"]),
        "HISTORY_POINTER",
    )
    for name in FOLDERS + FILES:
        path = root / name
        check(not os.path.lexists(path) and path.resolve() == path, "HISTORY_CONFLICT")
    return value


def _extract(stream, target, proof):
    # Fixed allowlist, owner-only modes and a digest for the entire reviewed set.
    # Never trust member names as arbitrary paths or unpack the inner source archive.
    seen = set()
    rows = []
    total = 0
    with ZipFile(stream) as bundle:
        check(len(bundle.infolist()) == proof["files"], "HISTORY_COUNT")
        for info in bundle.infolist():
            name = info.filename
            parent, _, leaf = name.rpartition("/")
            check(
                name == info.orig_filename
                and name not in seen
                and (
                    name in FILES
                    or (parent in FOLDERS and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*\.json", leaf))
                ),
                "HISTORY_MEMBER",
            )
            seen.add(name)
            total += info.file_size
            mode = 0o400 if name == FILES[1] else 0o600
            check(
                info.external_attr >> 16 == (stat.S_IFREG | mode)
                and info.compress_type == 0
                and 0 < info.file_size <= total <= proof["bytes"],
                "HISTORY_ENTRY",
            )
            data = bundle.read(info)
            rows.append([name, mode, len(data), digest(data)])
            dest = target / name
            dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with dest.open("xb") as f:
                f.write(data)
            dest.chmod(mode)
    check(
        total == proof["bytes"]
        and set(FILES) <= seen
        and all(any(k.startswith(d + "/") for k in seen) for d in FOLDERS)
        and digest(canonical(sorted(rows))) == proof["digest"],
        "HISTORY_DIGEST",
    )


def _fetch(target, proof):
    from .workspace import REPO

    tool = archived_replay.helper(REPO, required=True)
    with TemporaryFile("w+b") as f:
        try:
            result = subprocess.run(
                [sys.executable, "-B", "-E", "-s", str(tool), "--history"],
                cwd=tool.parent,
                stdin=subprocess.DEVNULL,
                stdout=f,
                stderr=subprocess.DEVNULL,
                timeout=150,
            )
        except subprocess.TimeoutExpired:
            raise ValueError("HISTORY_UNAVAILABLE") from None
        check(
            result.returncode == 0 and 0 < os.fstat(f.fileno()).st_size <= _LIMIT + 4 * 1024 * 1024,
            "HISTORY_UNAVAILABLE",
        )
        _extract(f, target, proof)


def _clear():
    global _cached, _timer
    if _timer:
        _timer.cancel()
        _timer = None
    if _cached:
        _cached[1].cleanup()
        _cached = None


def release(expected=None):
    with _lock:
        if expected is None or expected is _timer:
            _clear()


@contextmanager
def inputs(root):
    """Cache input bytes briefly. The original viewer must still revalidate each result."""
    global _cached, _timer
    if not marked(root):
        yield root
        return
    with _lock:
        proof = _identity(root)
        if not _cached or _cached[0] != proof:
            _clear()
            folder = TemporaryDirectory(prefix="research-read-")
            try:
                _fetch(private_dir(Path(folder.name).resolve()), proof)
                check(proof == _identity(root), "HISTORY_CHANGED")
            except BaseException:
                folder.cleanup()
                raise
            _cached = proof, folder
        if _timer:
            _timer.cancel()
        try:
            yield Path(_cached[1].name).resolve()
            check(proof == _identity(root), "HISTORY_CHANGED")
        finally:
            timer = Timer(archived_replay.IDLE_SECONDS, lambda: release(timer))
            timer.daemon = True
            _timer = timer
            timer.start()
