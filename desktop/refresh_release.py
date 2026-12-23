"""Publish one pinned, still-current shadow projection and its local Mac app."""
import ctypes
from datetime import timedelta
import os
from pathlib import Path
import plistlib
import shutil
import stat
import struct
import sys
import tempfile
from time import perf_counter

from trading_system.core import ET, canonical, check, decode, digest, instant
from trading_system.desk_audit import audit
from trading_system.shadow_exchange import private_dir, private_read, store_new, timestamp
from . import build

APP = "交易研究.app"


def _publish(stage, target):
    # Ordinary directory rename can silently replace an empty directory.
    libc = ctypes.CDLL(None, use_errno=True)
    src, dst = os.fsencode(stage), os.fsencode(target)
    if sys.platform == "darwin":
        result = libc.renamex_np(src, dst, 0x4)  # RENAME_EXCL
    elif sys.platform == "linux":
        result = libc.renameat2(-100, src, -100, dst, 1)  # AT_FDCWD, RENAME_NOREPLACE
    else:
        raise ValueError("NO_EXCLUSIVE_RENAME")
    if result:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


BINARY = "Contents/MacOS/Research"
ICON = "Contents/Resources/AppIcon.icns"
PLIST = "Contents/Info.plist"
WEB = {"Contents/Resources/Web/" + name: folder / name
       for folder, names in ((build.WEB, build.ASSETS), (build.HERE, build.TRIAL))
       for name in names}
FILES = {BINARY, ICON, PLIST, *WEB}


def _read_tree(fd, prefix, data):
    names = {key[len(prefix):].split("/", 1)[0] for key in FILES if key.startswith(prefix)}
    check(set(os.listdir(fd)) == names, "BUNDLE_LAYOUT")
    for name in names:
        key = prefix + name
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        if key not in FILES:
            child = os.open(name, flags | os.O_DIRECTORY, dir_fd=fd)
            try:
                _read_tree(child, key + "/", data)
            finally:
                os.close(child)
            continue
        with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as stream:
            info = os.fstat(stream.fileno())
            check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid()
                  and info.st_size > 0 and (key != BINARY or info.st_mode & stat.S_IXUSR),
                  "BUNDLE_ENTRY")
            data[key] = stream.read()
            check(len(data[key]) == info.st_size, "BUNDLE_SIZE")


def _verify_app(app, pin, report):
    private_dir(app)
    data = {}
    fd = os.open(app, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _read_tree(fd, "", data)
    finally:
        os.close(fd)
    check({k: digest(v) for k, v in data.items()} == report, "BUNDLE_FILES")
    info = plistlib.loads(data[PLIST])
    required = dict(CFBundleIdentifier="local.research.desk", CFBundleExecutable="Research",
                    CFBundlePackageType="APPL", CFBundleShortVersionString="3.0",
                    CFBundleVersion="3", ReviewBatch=pin["batch"], ReviewSHA256=pin["sha256"])
    check(all(info.get(k) == v for k, v in required.items()), "BUNDLE_INFO")
    return data


def _unsigned(binary):
    # Only a thin, native, unsigned MH_EXECUTE may be copied. Never strip signatures.
    native = {"x86_64": 0x01000007, "arm64": 0x0100000c}.get(os.uname().machine)
    check(len(binary) >= 32, "MACH_HEADER")
    magic, cpu, _, kind, count, size = struct.unpack_from("<6I", binary)
    check(magic == 0xfeedfacf and cpu == native and kind == 2 and count > 0
          and 32 + size <= len(binary), "MACH_HEADER")
    offset = 32
    for _ in range(count):
        check(offset + 8 <= 32 + size, "MACH_COMMAND")
        cmd, length = struct.unpack_from("<II", binary, offset)
        check(cmd != 0x1d and length >= 8 and length % 8 == 0, "SIGNED_OR_INVALID")
        offset += length
    check(offset == 32 + size, "MACH_COMMAND")


def _template(template, current):
    folder, manifest_pin, build_pin = template
    private_dir(folder)
    check(build_pin == current and type(manifest_pin) is str and len(manifest_pin) == 64
          and {p.name for p in folder.iterdir()} == {APP, "review.json", "manifest.json"},
          "TEMPLATE_SCOPE")
    old = decode(private_read(folder / "manifest.json", manifest_pin))
    check(old["schema"] == 1 and old["run_id"] == folder.name and old["app"] == APP
          and old["mode"] == "shadow" and old["effective_sessions"] == 0
          and old.get("build_pin", build_pin) == build_pin, "TEMPLATE_MANIFEST")
    pin = build.read_pin(canonical(old["review"]))
    private_read(folder / "review.json", pin["sha256"])
    data = _verify_app(folder / APP, pin, old["files"])
    _unsigned(data[BINARY])
    icon = data[ICON]
    check(icon[:4] == b"icns" and len(icon) > 8
          and int.from_bytes(icon[4:8], "big") == len(icon), "TEMPLATE_ICON")
    return data[BINARY], icon


def _check_session(stamp, target_session):
    if target_session is not None:
        from trading_system.desk_inputs import settings
        from trading_system.refresh_sources import _sessions
        check(_sessions(stamp, settings()["calendar_version"])[-1] == target_session,
              "SESSION_CHANGED")


def create_release(source: Path, receipt_pin: str, destination: Path, *, template=None,
                   target_session=None, replay=None, risk=None, historical=None,
                   studies=None, paired=None, bands=None, pool=None, policy=None, center=None, stock=None, phase=None,
                   amplitude=None) -> tuple[Path, dict]:
    """Both paths must already exist. The caller supplies the independent receipt hash."""
    check(risk is None or (replay is None and template is not None and len(risk) == 5), "RISK_INPUTS")
    check(historical is None or (replay is risk is None and template is not None
          and len(historical)==3 and len(historical[0])==len(historical[1])==4), "HISTORICAL_INPUTS")
    check(studies is None or (replay is risk is historical is None and template is not None
          and type(studies) is tuple and len(studies)==4
          and all(type(r) is tuple and len(r)==6 for r in studies[:3])), "STUDY_INPUTS")
    check(paired is None or (replay is risk is historical is studies is None and template is not None
          and type(paired) is tuple and len(paired)==5
          and all(type(r) is tuple and len(r)==n for r,n in zip(paired,(6,2,6,2)))
          and type(paired[4]) is str and len(paired[4])==64), "PAIRED_INPUTS")
    check(bands is None or (replay is risk is historical is studies is paired is None and template is not None
          and type(bands) is tuple and len(bands)==3 and type(bands[0]) is type(bands[1]) is tuple
          and len(bands[0])==6 and len(bands[1])==2 and type(bands[2]) is str and len(bands[2])==64),
          "BAND_INPUTS")
    check(pool is None or (replay is risk is historical is studies is paired is bands is None
          and template is not None and type(pool) is tuple and len(pool)==2 and type(pool[0]) is tuple
          and len(pool[0])==6 and type(pool[1]) is str and len(pool[1])==64),"POOL_INPUTS")
    check(policy is None or (replay is risk is historical is studies is paired is bands is pool is None
          and template is not None and type(policy) is tuple and len(policy)==2 and type(policy[0]) is tuple
          and len(policy[0])==12 and type(policy[1]) is str and len(policy[1])==64),"POLICY_INPUTS")
    check(center is None or (replay is risk is historical is studies is paired is bands is pool is policy is None
          and template is not None and type(center) is tuple and len(center)==2 and type(center[0]) is tuple
          and len(center[0])==6 and type(center[1]) is str and len(center[1])==64),"CENTER_INPUTS")
    check(stock is None or (replay is risk is historical is studies is paired is bands is pool is policy is center is None
          and template is not None and type(stock) is tuple and len(stock)==2 and type(stock[0]) is tuple
          and len(stock[0])==5 and type(stock[1]) is str and len(stock[1])==64),"STOCK_INPUTS")
    check(phase is None or (replay is risk is historical is studies is paired is bands is pool is policy is center is stock is None
          and template is not None and type(phase) is tuple and len(phase)==2 and type(phase[0]) is tuple
          and len(phase[0])==5 and type(phase[1]) is str and len(phase[1])==64),"PHASE_INPUTS")
    check(amplitude is None or (replay is risk is historical is studies is paired is bands is pool is policy is center is stock is phase is None
          and template is not None and type(amplitude) is tuple and len(amplitude)==2 and type(amplitude[0]) is tuple
          and len(amplitude[0])==5 and type(amplitude[1]) is str and len(amplitude[1])==64),"AMPLITUDE_INPUTS")
    private_dir(source)
    private_dir(destination)
    check(source.parent not in (destination, *destination.parents), "LEDGER_OUTPUT")
    target = destination / source.name
    check(not os.path.lexists(target), "RELEASE_EXISTS")
    start_audit = perf_counter()
    audit(source, receipt_pin)
    seconds = dict(audit=perf_counter() - start_audit)
    receipt = decode(private_read(source / "receipt.json", receipt_pin))
    raw = private_read(source / "review.json", receipt["projection"])
    review = decode(raw)
    pin = build.read_pin(canonical(dict(batch=review["batch"], sha256=receipt["projection"])))
    runtime = review["runtime"]
    start = instant(review["as_of"]).astimezone(ET)
    stop = instant(review["valid_until"])
    sealed = instant(receipt["sealed"])
    if receipt.get("versions", {}).get("rules") == "desk-refresh-v3":
        check(target_session is not None, "TARGET_REQUIRED")
    _check_session(receipt["started"], target_session)
    now = timestamp()
    _check_session(now, target_session)
    check(review["purpose"] == "candidate_review" and runtime["mode"] == "shadow"
          and runtime["run_id"] == receipt["run_id"] == source.name
          and type(runtime["effective_sessions"]) is int and runtime["effective_sessions"] == 0
          and review["as_of"] == start.isoformat(timespec="seconds")
          and review["valid_until"] == (start + timedelta(days=21)).isoformat()
          and instant(review["as_of"]) <= instant(receipt["started"])
          <= instant(runtime["as_of"]) <= sealed <= instant(now) < stop, "RELEASE_SCOPE")

    stage = Path(tempfile.mkdtemp(prefix=".release-", dir=destination))
    try:
        store_new(stage / "review.json", raw)
        started = perf_counter()
        current = build.shell_pin()
        shell = None if template is None else _template(template, current)
        history = None
        extra = {}
        if replay is not None:
            from .replay_projection import project
            check(len(replay) in (5, 6, 7, 8), "REPLAY_INPUT_COUNT")
            daily, daily_sha, minute, minute_sha, projection_sha = replay[:5]
            midpoint = replay[5] if len(replay) >= 6 else None
            depth = replay[6] if len(replay) >= 7 else None
            filings = replay[7] if len(replay) == 8 else None
            history = project(daily, daily_sha, minute, minute_sha, midpoint=midpoint,
                              depth=depth, filings=filings)
            check(digest(history) == projection_sha, "REPLAY_PROJECTION")
            extra["history"] = history
        if risk is not None:
            from .replay_projection import risk_overlay
            parent = decode(private_read(template[0]/"manifest.json", template[1]))
            base = parent["replay"]
            bundle = _verify_app(template[0]/APP, parent["review"], parent["files"])
            history = risk_overlay(bundle["Contents/Resources/Web/review.html"], base, *risk[:4])
            check(digest(history) == risk[4], "RISK_PROJECTION")
            extra["history"] = history
        if historical is not None:
            from .replay_projection import historical_overlay
            parent = decode(private_read(template[0]/"manifest.json", template[1]))
            base = parent["replay"]
            check(parent["review"]==pin and parent["receipt_sha256"]==receipt_pin
                  and parent["run_id"]==source.name, "HISTORICAL_PARENT")
            bundle = _verify_app(template[0]/APP, parent["review"], parent["files"])
            schedule, earlier, expected = historical
            history = historical_overlay(bundle["Contents/Resources/Web/review.html"],base,schedule,earlier)
            check(digest(history)==expected, "HISTORICAL_PROJECTION")
            extra["history"] = history
        if studies is not None:
            from . import study_projection
            parent = decode(private_read(template[0]/"manifest.json", template[1]))
            base = parent["replay"]
            check(parent["review"]==pin and parent["receipt_sha256"]==receipt_pin
                  and parent["run_id"]==source.name, "STUDY_PARENT")
            bundle = _verify_app(template[0]/APP, parent["review"], parent["files"])
            history = study_projection.overlay(bundle["Contents/Resources/Web/review.html"],base,*studies[:3])
            check(digest(history)==studies[3], "STUDY_PROJECTION")
            extra["history"] = history
        if paired is not None or bands is not None or pool is not None or policy is not None or center is not None or stock is not None or phase is not None or amplitude is not None:
            from . import paired_studies, band_study, pool_study, policy_study, center_view, stock_view, phase_view, amplitude_view
            refs,reader = next((arg,impl) for arg,impl in ((paired,paired_studies),(bands,band_study),
                                                           (pool,pool_study),(policy,policy_study),
                                                           (center,center_view),(stock,stock_view),(phase,phase_view),
                                                           (amplitude,amplitude_view)) if arg is not None)
            parent = decode(private_read(template[0]/"manifest.json", template[1]))
            base = parent["replay"]
            check(parent["review"]==pin and parent["receipt_sha256"]==receipt_pin
                  and parent["run_id"]==source.name and parent["mode"]=="shadow"
                  and type(parent["effective_sessions"]) is int and parent["effective_sessions"]==0,
                  "PAIRED_PARENT")
            bundle = _verify_app(template[0]/APP, parent["review"], parent["files"])
            history = reader.overlay(bundle["Contents/Resources/Web/review.html"],base,*refs[:-1])
            check(digest(history)==refs[-1], "PAIRED_PROJECTION")
            extra["history"] = history
        files = build.build(stage, pin.copy(), shell=shell, seconds=seconds, **extra)
        seconds["build"] = perf_counter() - started - seconds["render"]
        data = _verify_app(stage / APP, pin, files)
        check(all(data[k] == build.resource_bytes(path, history) for k, path in WEB.items()), "WEB_RESOURCE")
        check(build.shell_pin() == current and (shell is None or shell == (data[BINARY], data[ICON])),
              "SHELL_CHANGED")
        manifest = dict(schema=1, run_id=source.name, mode="shadow", effective_sessions=0,
                        receipt_sha256=receipt_pin, review=pin, as_of=review["as_of"],
                        runtime_as_of=runtime["as_of"], valid_until=review["valid_until"],
                        app=APP, files=files, seconds=seconds, build_pin=current,
                        template_sha256=None if template is None else template[1])
        if replay is not None:
            manifest["replay"] = dict(schema="HIST-03", projection_sha256=projection_sha,
                                      daily_sha256=daily_sha, minute_sha256=minute_sha, day_credit=0)
            if midpoint is not None:
                manifest["replay"].update(midpoint_sha256=midpoint[1], quality_plan_sha256=midpoint[3])
            if depth is not None:
                manifest["replay"].update(depth_sha256=depth[1], depth_plan_sha256=depth[3])
            if filings is not None:
                manifest["replay"].update(filing_input_sha256=filings[1],
                                          filing_snapshot_sha256=filings[3],
                                          filing_calendar_sha256=filings[5])
        if risk is not None:
            manifest["replay"] = dict(base, projection_sha256=risk[4], risk_sha256=risk[1],
                                      risk_plan_sha256=risk[3], parent_projection=base["projection_sha256"])
        if historical is not None:
            manifest["replay"] = dict(base, projection_sha256=expected, schedule_sha256=schedule[1],
                                      schedule_plan_sha256=schedule[3], early_sha256=earlier[1],
                                      early_plan_sha256=earlier[3], risk_projection=base["projection_sha256"])
        if studies is not None:
            manifest["replay"] = study_projection.lineage(base,studies)
        if paired is not None or bands is not None or pool is not None or policy is not None or center is not None or stock is not None or phase is not None or amplitude is not None:
            manifest["replay"] = reader.lineage(base,refs)
        store_new(stage / "manifest.json", canonical(manifest))
        check({p.name for p in stage.iterdir()} == {APP, "manifest.json", "review.json"}
              and private_read(stage / "review.json", pin["sha256"]) == raw, "RELEASE_CONTENT")
        private_dir(destination)
        final = timestamp()
        check(instant(now) <= instant(final) < stop, "RELEASE_EXPIRED")
        _check_session(final, target_session)
        _publish(stage, target)
    except BaseException:
        shutil.rmtree(stage)
        raise
    return target, manifest
