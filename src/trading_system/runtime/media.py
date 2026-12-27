"""Optional owner-supplied encrypted local media. Refuse ambiguous or same-disk copies."""
from __future__ import annotations

from datetime import date
import os
from pathlib import Path
import plistlib
import re
import shutil
import sqlite3
import subprocess
from uuid import uuid4

from ..core import check, decode, digest
from .book import Book
from .connections import private_config
from .workspace import REPO, private


def _info(volume):
    data = subprocess.run(
        ["/usr/sbin/diskutil", "info", "-plist", str(volume)], check=True, capture_output=True, timeout=10
    )
    return plistlib.loads(data.stdout)


def _physical(root, *, destination=True):
    # Never treat hardware encryption alone as user-enabled volume encryption.
    mount = next((p for p in (root, *root.parents) if p.is_mount()), None)
    check(
        mount is not None and (not destination or mount.parent == Path("/Volumes")),
        "LOCAL_MOUNT_REQUIRED",
    )
    volume = _info(mount)
    if destination:
        check(
            volume.get("Internal") is False
            and volume.get("Encryption") is True
            and (volume.get("FileVault") is True or volume.get("EncryptionThisVolumeProper") is True)
            and volume.get("ReadOnlyVolume") is not True,
            "ENCRYPTED_MEDIA_REQUIRED",
        )
    stores = volume.get("APFSPhysicalStores")
    check(type(stores) is list and stores, "PHYSICAL_MEDIA_REQUIRED")
    parents = set()
    for device in stores:
        ref = device["APFSPhysicalStore"]
        check(type(ref) is str and re.fullmatch("disk[0-9]+s[0-9]+", ref), "BAD_STORE")
        key = _info(ref)["ParentWholeDisk"]
        check(type(key) is str and re.fullmatch("disk[0-9]+", key), "BAD_WHOLE_DISK")
        drive = _info(key)
        check(
            drive.get("WholeDisk") is True
            and drive.get("VirtualOrPhysical") == "Physical"
            and (not destination or drive.get("Internal") is False),
            "PHYSICAL_MEDIA_REQUIRED",
        )
        parents.add(key)
    return parents


def _devices(home):
    config = private_config(home, "backups.json")
    check(
        set(config) == {"directories"}
        and type(config["directories"]) is list
        and len(config["directories"]) == 2,
        "TWO_LOCATIONS_REQUIRED",
    )
    seen = _physical(home, destination=False)
    targets = []
    for name in config["directories"]:
        folder = Path(name)
        check(
            folder.is_absolute()
            and folder.is_dir()
            and folder.resolve(strict=True) == folder
            and Path("/Volumes") in folder.parents
            and REPO not in folder.parents
            and folder.stat().st_uid == os.getuid()
            and not folder.stat().st_mode & 0o077,
            "PRIVATE_LOCAL_MOUNT_REQUIRED",
        )
        drives = _physical(folder)
        check(drives.isdisjoint(seen), "INDEPENDENT_MEDIA_REQUIRED")
        seen.update(drives)
        targets.append((folder, folder.stat().st_dev, drives))
    return targets


def check_copy(folder, mode="local"):
    folder = Path(folder)
    check(folder.is_dir() and not folder.is_symlink(), "COPY_PATH")
    db, receipt = folder / "journal.sqlite3", folder / "receipt.json"
    check(
        all(f.is_file() and not f.is_symlink() and f.stat().st_nlink == 1 for f in (db, receipt))
        and receipt.stat().st_size < 16384,
        "COPY_FILES",
    )
    meta = decode(receipt.read_bytes())
    check(meta["mode"] == mode and digest(db.read_bytes()) == meta["digest"], "BACKUP_CHANGED")
    book = Book(folder, mode, readonly=True)
    try:
        check(book.verify() == meta["entries"], "COPY_JOURNAL")
    finally:
        book.close()
    return meta


def _replicate(location, device, drives, source, day, meta):
    dest = location / day
    check(location.stat().st_dev == device and _physical(location) == drives, "MEDIA_CHANGED")
    if not dest.exists():
        scratch = private(location / (".pending-" + uuid4().hex))
        check(scratch.stat().st_dev == device and scratch.resolve().parent == location, "MEDIA_CHANGED")
        for name in ("journal.sqlite3", "receipt.json"):
            with (source / name).open("rb") as src, (scratch / name).open("xb") as out:
                shutil.copyfileobj(src, out, 1024 * 1024)
                out.flush()
                os.fsync(out.fileno())
        check(check_copy(scratch) == meta and not dest.exists(), "COPY_CHECK")
        scratch.rename(dest)
    check(
        location.stat().st_dev == device and _physical(location) == drives and check_copy(dest) == meta,
        "COPY_CHECK",
    )


def replicate(home, day):
    """Never delete or overwrite an earlier artifact. Only an explicit private profile opts in."""
    state = dict(independent_media_verified=False, copies_verified=0, required=2, deleted=0)
    if not (home / "backups.json").exists():
        return dict(state, reason="NO_MEDIA_PROFILE")
    try:
        check(date.fromisoformat(day).isoformat() == day, "BACKUP_DATE")
        source = home / "backups" / day
        meta = check_copy(source)
        targets = _devices(home)
        for location, device, drives in targets:
            _replicate(location, device, drives, source, day, meta)
            state["copies_verified"] += 1
        check(targets == _devices(home), "MEDIA_CHANGED")
        return dict(state, independent_media_verified=True, reason=None, source=meta["digest"])
    except (
        OSError,
        KeyError,
        TypeError,
        ValueError,
        AttributeError,
        sqlite3.Error,
        subprocess.SubprocessError,
        plistlib.InvalidFileException,
    ) as exc:
        reason = (
            str(exc)
            if type(exc) is ValueError and re.fullmatch("[A-Z_]+", str(exc))
            else "MEDIA_UNVERIFIED"
        )
        return dict(state, reason=reason)
