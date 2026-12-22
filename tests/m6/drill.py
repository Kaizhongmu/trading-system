"""Local technical drill on trusted, already reviewed commits only.

From the repository root run python3 -B tests/m6/drill.py MILESTONE BASE TIP.
MILESTONE is an integer from 1 to 6. Optionally supply --validators DIR for
the approved contract dependencies. No evidence files or original data enter
the checkout. This tests source recovery only, never deployed state or a PR.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from time import monotonic
from unicodedata import normalize


def require(ok):
    if not ok:
        raise ValueError("DRILL_FAILED")


def drill(milestone, base, tip, validators, scratch):
    """Use a fresh private scratch directory. All Git mutations stay in its clone."""
    deadline = monotonic() + 30 * 60
    source = Path.cwd().resolve()
    require((source / ".git").is_dir() and not (source / ".git").is_symlink())
    require(source not in scratch.parents and source != scratch and not any(scratch.iterdir()))
    require(not scratch.is_symlink() and not scratch.stat().st_mode & 0o077)
    require(1 <= milestone <= 6 and all(re.fullmatch("[0-9a-f]{7,40}", v) for v in (base, tip)))
    work = scratch / "restored"
    paths = ["src", "tests/contracts"]
    if validators:
        require(validators.is_dir() and os.pathsep not in str(validators.resolve()))
        paths.append(str(validators.resolve()))
    env = dict(PATH=os.environ["PATH"], HOME=str(scratch), TMPDIR=str(scratch),
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0",
               PYTHONPATH=os.pathsep.join(paths), PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1")

    def run(cwd, *args):
        remaining = deadline - monotonic()
        require(remaining > 0)
        result = subprocess.run(args, cwd=cwd, env=env, capture_output=True,
                                stdin=subprocess.DEVNULL, timeout=remaining)
        require(result.returncode == 0)
        return result.stdout if args[0] == "git" else result.stdout + result.stderr

    def git(cwd, *args):
        return run(cwd, "git", "-c", "user.name=Isolated QA", "-c", "user.email=qa@example.invalid",
                   "-c", "commit.gpgSign=false", "-c", "core.hooksPath=" + os.devnull,
                   *args).decode().strip()

    def verify(commit):
        tree = git(source, "rev-parse", commit + "^{tree}")
        require(git(work, "rev-parse", "HEAD^{tree}") == tree)
        expected = git(source, "ls-tree", "-rz", commit)
        require(git(work, "ls-tree", "-rz", "HEAD") == expected)
        checks = {}
        for entry in expected.rstrip("\0").split("\0"):
            meta, name = entry.split("\t", 1)
            mode, kind, oid = meta.split()
            require(kind == "blob" and mode in ("100644", "100755"))
            path = work / name
            require(path.is_file() and not path.is_symlink() and path.stat().st_nlink == 1)
            require(bool(path.stat().st_mode & 0o111) == (mode == "100755"))
            blob = path.read_bytes()
            header = b"blob " + str(len(blob)).encode() + b"\0"
            require(hashlib.sha1(header + blob).hexdigest() == oid)
            key = normalize("NFC", name)
            require(key not in checks)
            checks[key] = hashlib.sha256(blob).hexdigest()
        files = {normalize("NFC", p.relative_to(work).as_posix()) for p in work.rglob("*")
                 if ".git" not in p.relative_to(work).parts and (p.is_file() or p.is_symlink())}
        require(files == set(checks))
        require({"DECISIONS.md", "PROGRESS.md", "MEMORY.md", "config/parameters/registry.json"} <= files)
        require(not git(work, "status", "--porcelain", "--untracked-files=all"))
        return dict(tree=tree, files=len(files), contracts=sum(p.startswith("contracts/") for p in files),
                    sha256=hashlib.sha256(json.dumps(checks, sort_keys=True).encode()).hexdigest())

    def regression():
        folder = "tests/m" + str(milestone)
        log = run(work, sys.executable, "-B", "-m", "unittest", "discover", "-s", folder).decode()
        count = re.search(r"Ran (\d+) tests?", log)
        require(count and int(count[1]) > 0 and "OK" in log)
        # M1's controlled v1 case group is deliberately omitted from every technical clone.
        require(("skipped=1" in log) if milestone == 1 else ("skipped" not in log))
        tests = sorted(p.relative_to(work).as_posix() for p in (work / folder).glob("test*.cjs"))
        report = dict(python=int(count[1]), v1_group_omitted=milestone == 1)
        if tests:
            log = run(work, "node", "--test", *tests).decode()
            passed = re.search(r"pass (\d+)", log)
            require(passed and int(passed[1]) > 0 and "skipped 0" in log and "fail 0" in log)
            report["node"] = int(passed[1])
        return report

    base, tip = (git(source, "rev-parse", "--verify", v + "^{commit}") for v in (base, tip))
    require(base != tip)
    git(scratch, "clone", "-q", "--no-local", "--no-checkout", "--", str(source), str(work))
    require(not (work / ".git/objects/info/alternates").exists())
    git(work, "merge-base", "--is-ancestor", base, tip)
    git(work, "switch", "-q", "--detach", tip)
    restored = verify(tip)
    counts = regression()
    require(restored == verify(tip))
    git(work, "switch", "-q", "-c", "isolated-drill", base)
    baseline = verify(base)
    git(work, "merge", "--no-ff", "-m", "Isolated technical verification", tip)
    merge = git(work, "rev-parse", "HEAD")
    require(git(work, "rev-parse", "HEAD^1") == base and git(work, "rev-parse", "HEAD^2") == tip)
    require(restored == verify(tip))
    git(work, "revert", "-m", "1", "--no-edit", merge)
    require(git(work, "rev-parse", "HEAD^") == merge and baseline == verify(base))
    require(monotonic() <= deadline)
    return dict(scope="TECHNICAL_CLONE_ONLY", milestone=milestone, base=base, tip=tip,
                restored=restored, reverted=baseline, regression=counts,
                production_changed=False, business_data_verified=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("milestone", type=int)
    parser.add_argument("base")
    parser.add_argument("tip")
    parser.add_argument("--validators", type=Path)
    args = parser.parse_args()
    try:
        with tempfile.TemporaryDirectory(prefix="technical-drill-") as directory:
            report = drill(args.milestone, args.base, args.tip, args.validators, Path(directory).resolve())
    except (OSError, ValueError, subprocess.SubprocessError):
        parser.exit(1, "DRILL_FAILED\n")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
