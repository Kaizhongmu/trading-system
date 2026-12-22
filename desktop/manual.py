"""Entry point for the owner's manual refresh. No scheduler or background process."""
from pathlib import Path
import sys
import os
import subprocess

from trading_system.core import check, decode, digest
from trading_system.desk_inputs import inside
from trading_system.desk_refresh import update_once
from trading_system.refresh_sources import check_once
from trading_system.shadow_exchange import private_read
from . import build, refresh_release


def read_setup(path, pin):
    """The launcher supplies its own expected digest, independent of the setup."""
    check(type(pin) is str and len(pin) == 64, "NO_CONFIG_PIN")
    data = decode(private_read(path, pin))
    check(set(data) == {"version", "base", "release", "template"}
          and data["version"] == "mac-v3", "MANUAL_CONFIG")
    root = path.parent
    name, origin = data["base"]
    release = inside(root, data["release"])
    folder, manifest, code = data["template"]
    check(inside(root, name).parent == root == release.parent
          and inside(release, folder).parent == release, "MANUAL_PATH")
    return inside(root, name), origin, release, (inside(release, folder), manifest, code)


def prepare(path, pin, *, once=False):
    base, origin, release, template = read_setup(path, pin)
    refresh_release._template(template, build.shell_pin())
    if not once:
        info = check_once(base, origin)
        print("已离线核对输入和应用，未联网。目标交易日", info["target_session"])
        if info["issues"]:
            print("缓存存在缺口。单次刷新会重新核对行情与交易状态。")
        return None
    print("正在核对日线、证券目录和停复牌，并生成新的本机快照。", flush=True)
    proof, proof_pin = update_once(base, origin, release=release, template=template)
    record = decode(private_read(proof, proof_pin))
    target = inside(release, record["run_id"])
    name, expected = record["published"]
    check(release.name == name and type(expected) is str and len(expected) == 64, "RELEASE_MANIFEST")
    meta = decode(private_read(target / "manifest.json", expected))
    review = private_read(target / "review.json", record["projection"])
    check(meta["receipt_sha256"] == record["receipt"] and meta["template_sha256"] == template[1]
          and meta["review"]["sha256"] == digest(review) and meta["run_id"] == target.name
          and meta["app"] == refresh_release.APP, "RELEASE_CHECK")
    app = target / refresh_release.APP
    refresh_release._verify_app(app, meta["review"], meta["files"])
    print("研究快照已核验。新闻与评分保留原截止。未生成盘中预测。", flush=True)
    return app


def main(args):
    os.umask(0o077)
    try:
        path, pin, action = args
        check(action in ("--check", "--once"), "MANUAL_ACTION")
        app = prepare(Path(path), pin, once=action == "--once")
    except Exception:
        print("未通过核验。旧版不变，请保留本轮记录供核对。", file=sys.stderr)
        return 1
    if app is not None:
        try:
            subprocess.run(["/usr/bin/open", "-n", str(app)], check=True)
        except (OSError, subprocess.SubprocessError):
            print("本机已封存新版本。可从发布目录手动打开。", file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
