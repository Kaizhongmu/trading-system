"""Build a new, local macOS review bundle. No data, credentials, or external services."""
import argparse
from hashlib import sha256
from html import escape
import json
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import tempfile
from time import perf_counter


HERE = Path(__file__).resolve().parent
WEB = HERE.parent / "web"
ASSETS = ("base.css", "daily.css", "live.css", "index.html", "daily.html", "live.html",
          "daily.js", "rank.js", "research.js", "live.js", "live_guard.js", "shell.js")
TRIAL = ("review.html", "review.css", "review.js", "overview.css", "overview.js")


def check(ok):
    if not ok:
        raise ValueError("LOCAL_BUILD")


def read_pin(data):
    def unique(pairs):
        check(len(dict(pairs)) == len(pairs))
        return dict(pairs)

    pin = json.loads(data, object_pairs_hook=unique)
    check(type(pin) is dict and set(pin) == {"batch", "sha256"})
    check(type(pin["batch"]) is str and re.fullmatch("[A-Za-z0-9_.-]+", pin["batch"]))
    check(type(pin["sha256"]) is str and re.fullmatch("[a-f0-9]{64}", pin["sha256"]))
    return pin


def resource_bytes(file, history=None):
    data = file.read_bytes()
    if history is None or file != HERE / "review.html":
        return data
    check(data.count(b"</body>") == 1 and type(history) is bytes and history)
    payload = escape(history.decode("utf-8"), quote=True).encode("utf-8")
    return data.replace(b"</body>", b'<template id="replay-data">'+payload+b'</template>\n</body>')


def resources(target, *, history=None):
    target.mkdir(parents=True)
    for folder, names in ((WEB, ASSETS), (HERE, TRIAL)):
        check(not folder.is_symlink())
        for name in names:
            file = folder / name
            check(file.is_file() and not file.is_symlink())
            (target / name).write_bytes(resource_bytes(file, history))


SWIFT = ("xcrun", "swiftc", "-parse-as-library", "-module-cache-path")
ICON = ("xcrun", "iconutil", "-c", "icns")
MAIN = ("ReviewPack.swift", "Research.swift")


def shell_pin():
    """Fingerprint production inputs, excluding per-run output and cache paths."""
    inputs = {}
    for name in ("Icon.swift", *MAIN):
        path = HERE / name
        check(path.is_file() and not path.is_symlink())
        inputs[name] = sha256(path.read_bytes()).hexdigest()
    recipe = dict(platform=sys.platform, machine=os.uname().machine, swift=SWIFT,
                  icon=ICON, main=MAIN, sources=inputs, testing=False)
    return sha256(json.dumps(recipe, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def build(out, pin, *, testing=False, cache=None, shell=None, seconds=None, history=None):
    """The independent pin is supplied over stdin. The pack stays beside the app."""
    check(out.is_dir() and not out.is_symlink() and out.stat().st_uid == os.getuid()
          and not out.stat().st_mode & 0o077)
    label = "试阅核验" if testing else "交易研究"
    destination = out / (label + ".app")
    check(not destination.exists() and not destination.is_symlink())
    with tempfile.TemporaryDirectory(dir=out) as temporary:
        root = Path(temporary)
        stage = root / destination.name
        contents = stage / "Contents"
        executable = contents / "MacOS" / "Research"
        executable.parent.mkdir(parents=True)
        start = perf_counter()
        if history is None:
            resources(contents / "Resources" / "Web")
        else:
            check(pin is not None)
            resources(contents / "Resources" / "Web", history=history)
        info = dict(CFBundleDisplayName=label, CFBundleName=label, CFBundlePackageType="APPL",
                    CFBundleExecutable="Research", CFBundleIconFile="AppIcon", LSMinimumSystemVersion="13.0",
                    CFBundleIdentifier="local.research.desk" + (".check" if testing else ""),
                    CFBundleShortVersionString="3.0", CFBundleVersion="3",
                    NSHighResolutionCapable=True, NSPrincipalClass="NSApplication",
                    NSQuitAlwaysKeepsWindows=False, NSSupportsAutomaticTermination=False)
        if pin:
            info.update(ReviewSHA256=pin["sha256"], ReviewBatch=pin["batch"])
        (contents / "Info.plist").write_bytes(plistlib.dumps(info))
        if seconds is not None:
            seconds["render"] = perf_counter() - start
        icns = contents / "Resources" / "AppIcon.icns"
        if shell is None:
            cmd = [*SWIFT, str(cache or root / "Modules")]
            icon, images = root / "icon", root / "App.iconset"
            subprocess.run([*cmd, str(HERE / "Icon.swift"), "-o", str(icon)], check=True)
            subprocess.run([str(icon), str(images)], check=True)
            subprocess.run([*ICON, str(images), "-o", str(icns)], check=True)
            if testing:
                cmd.extend(["-D", "DESK_TEST"])
            subprocess.run([*cmd, *(str(HERE / name) for name in MAIN),
                            "-o", str(executable)], check=True)
        else:
            check(not testing and pin and cache is None)
            binary, image = shell
            executable.write_bytes(binary)
            executable.chmod(0o700)
            icns.write_bytes(image)
        # Reserve the name exclusively. Never replace an existing app or follow a link.
        destination.mkdir(mode=0o700)
        contents.rename(destination / "Contents")
    return {str(f.relative_to(destination)): sha256(f.read_bytes()).hexdigest()
            for f in sorted(destination.rglob("*")) if f.is_file()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="existing owner-only folder")
    parser.add_argument("--pin", action="store_true", help="read the approved review pin on stdin")
    parser.add_argument("--check-app", action="store_true", help="build a separate UI smoke executable")
    parser.add_argument("--module-cache", type=Path, help="optional Swift compiler module cache")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        report = build(args.directory, read_pin(sys.stdin.buffer.read()) if args.pin else None,
                       testing=args.check_app, cache=args.module_cache)
        print(json.dumps(report, sort_keys=True))
    except (ValueError, OSError, subprocess.CalledProcessError):
        sys.exit("LOCAL_BUILD_FAILED")
