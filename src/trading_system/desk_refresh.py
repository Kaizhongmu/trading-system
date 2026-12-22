"""One manual update from a pinned base plan. Default mode only inspects cached inputs."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from uuid import uuid4

from .closed_session import market_rows
from .core import SafeParser, canonical, check, decode, digest, instant
from .desk import run_notices, sweep
from .desk_audit import audit
from .desk_inputs import inside, load_plan
from .refresh_sources import check_once, refresh_once, selected_daily
from .shadow_exchange import private_dir, private_read, store_new, timestamp


@contextmanager
def _collector(root):
    private_dir(root)
    fd = os.open(root, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        check(os.path.samestat(os.fstat(fd), root.lstat()), "PLAN_MOVED")
        yield
    finally:
        os.close(fd)


def _record(path, pin, batch):
    """Write alongside the original so every relative reference keeps its scope."""
    check(batch["mode"] == "refresh", "NO_OFFLINE_PUBLICATION")
    details = {k: v for k, v in batch.items() if k != "plan"}
    plan = dict(batch["plan"], refresh=dict(details, origin=[path.name, pin]))
    target = path.with_name("refresh-" + uuid4().hex + ".json")
    return target, store_new(target, canonical(plan))


def _inputs(folder, receipt, path, pin):
    """Recheck the external sources at the original cutoff, including the entity ledger."""
    data = load_plan(path, pin, receipt["started"])
    check(receipt["versions"]["data"] == pin, "REFRESH_CHAIN")
    server = decode(private_read(folder / "messages.json", receipt["archive"]))
    display = decode(private_read(folder / "review.json", receipt["projection"]))
    runtime = display.pop("runtime")
    target = data["refresh"]["target_session"]
    check(runtime["notices"] == run_notices(target, receipt["failures"])
          and receipt["versions"]["rules"] in ("desk-shadow", "desk-refresh-v3"),
          "REFRESH_TARGET")
    check(canonical(display) == canonical(data["review"]), "REFRESH_DOCUMENT")
    messages = {}
    for item in server["messages"]:
        env = item["envelope"]
        messages.setdefault((env["message_type"], env["consumer"]), []).append(item)
    sent = messages["news.score", "review"]
    check(canonical([p["payload"] for p in sent]) == canonical(data["scores"])
          and all(p["envelope"]["input_snapshot_refs"] ==
                  [p["payload"]["company_snapshot_ref"], data["plan"]["evidence"][1]]
                  for p in sent), "REFRESH_SCORES")
    articles = messages.get(("news.article", "agent3"), [])
    check(len(articles) == len(data["articles"]), "REFRESH_ARTICLES")
    links = {symbol: [] for symbol in data["groups"]}
    for (article, symbols, entry), sent in zip(data["articles"], articles):
        check(canonical(article) == canonical(sent["payload"])
              and sent["envelope"]["input_snapshot_refs"] == [entry["sha256"]], "REFRESH_ARTICLES")
        for symbol in symbols:
            links[symbol].append(sent["envelope"]["message_id"])
    observed = messages["news.observation", "review"]
    _check_links(links, [p["payload"] for p in observed])
    directory = [item["result"] for item in server["notices"].values() if item["kind"] == "directory"]
    expected_names = set(data["groups"]).union(data["funds"])
    check(len(directory) == 1 and _screen_key(directory[0], expected_names) ==
          _screen_key(data["screen"], expected_names), "REFRESH_SCREEN")
    sessions = [p["payload"] for p in messages["markets.session", "data"]]
    prices = {}
    for item in messages.get(("markets.bar", "part1"), []):
        row = item["payload"]
        prices.setdefault(row["instrument_id"], []).append(row)
    check(set(prices).isdisjoint(receipt["failures"])
          and set(prices).union(receipt["failures"]) == set(data["groups"]).union(data["funds"]),
          "REFRESH_QUOTES")
    for symbol, prices_sent in prices.items():
        quote = selected_daily(symbol, data["prices"], receipt["started"], data["refresh"])
        expected = market_rows(quote, sessions, kind="equity" if symbol in data["groups"] else "etf",
                               as_of=receipt["started"])
        check(canonical(expected) == canonical(prices_sent), "REFRESH_QUOTES")


def _screen_key(screen, expected):
    """The directory is a keyed set. Retain original row order on disk."""
    rows = screen["rows"]
    check(type(rows) is list and type(screen["issues"]) is list, "REFRESH_SCREEN")
    if screen["status"] == "unknown":
        check(not rows and screen["issues"], "REFRESH_SCREEN")
        return canonical(screen)
    by_symbol = {r["symbol"]: r for r in rows}
    problems = sorted(k for k, v in by_symbol.items() if v["issues"])
    check(screen["status"] == "screened" and len(rows) == len(by_symbol)
          and by_symbol.keys() == expected and sorted(screen["issues"]) == problems,
          "REFRESH_SCREEN")
    return canonical(dict(screen, rows=by_symbol, issues=problems))


def _check_links(links, observed):
    check(len(links) == len(observed) and links == {
        p["instrument_id"]: [item["article_ref"] for item in p["news"]] for p in observed
    }, "REFRESH_LINKS")


def verify_update(path: Path, pin: str):
    """Check a sealed update, including the original plan and the permanent ledger."""
    check(type(pin) is str and len(pin) == 64, "REFRESH_PIN")
    result = decode(private_read(path, pin))
    plan_file, plan_pin = result["plan"]
    check(all(type(v) is str and len(v) == 64 for v in
              (plan_pin, result["receipt"], result["projection"])), "REFRESH_PIN")
    plan = decode(private_read(inside(path.parent, plan_file), plan_pin))
    folder = inside(inside(path.parent, plan["output"]), result["run_id"])
    receipt = decode(private_read(folder / "receipt.json", result["receipt"]))
    check(receipt["versions"]["data"] == plan_pin
          and receipt["projection"] == result["projection"]
          and instant(plan["refresh"]["finished_at"]) <= instant(receipt["started"])
          <= instant(receipt["sealed"]) <= instant(result["verified_at"]) <= instant(timestamp()),
          "REFRESH_CHAIN")
    if "published" in result:
        name, expected = result["published"]
        published = inside(path.parent, name)
        check(type(expected) is str and len(expected) == 64
              and published.parent == path.parent, "REFRESH_MANIFEST")
        manifest = decode(private_read(published / folder.name / "manifest.json", expected))
        check(manifest["run_id"] == folder.name
              and manifest["receipt_sha256"] == result["receipt"]
              and manifest["review"]["sha256"] == result["projection"], "REFRESH_MANIFEST")
    _inputs(folder, receipt, inside(path.parent, plan_file), plan_pin)
    return audit(folder, result["receipt"])


def update_once(path: Path, pin: str, *, directory=None, release=None, template=None):
    """No retries, fallbacks, publication to other systems, or mutation of old runs."""
    root = path.parent
    with _collector(root):
        check(template is None or release is not None, "TEMPLATE_SCOPE")
        if release is not None:
            private_dir(release)
            check(release.parent == root, "RELEASE_SCOPE")
            source = decode(private_read(path, pin))
            for name in [source["output"], source["candidates"], source["prices"],
                         source.get("directory", [directory])[0]]:
                target = inside(root, name)
                check(release != target and release not in target.parents, "RELEASE_SCOPE")
            from desktop.refresh_release import create_release
        batch = refresh_once(path, pin, directory=directory)
        plan, plan_pin = _record(path, pin, batch)
        folder, receipt = sweep(plan, plan_pin)
        receipt_pin = digest(canonical(receipt))
        _inputs(folder, receipt, plan, plan_pin)
        if release is not None:
            _, manifest = create_release(folder, receipt_pin, release, template=template,
                                         target_session=batch["target_session"])
        else:
            audit(folder, receipt_pin)
        check(receipt["versions"]["data"] == plan_pin, "REFRESH_CHAIN")
        record = dict(plan=[plan.name, plan_pin], receipt=receipt_pin, run_id=folder.name,
                      projection=receipt["projection"], verified_at=timestamp())
        if release is not None:
            record["published"] = [release.name, digest(canonical(manifest))]
        target = root / ("verified-" + folder.name + ".json")
        return target, store_new(target, canonical(record))


def main():
    parser = SafeParser(description=__doc__)
    parser.add_argument("plan", type=Path, help="original plan or verified update, SHA-256 on stdin")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--once", action="store_true", help="one explicit source refresh and shadow sweep")
    modes.add_argument("--verify", action="store_true", help="check a sealed update offline")
    parser.add_argument("--release", type=Path, help="optional existing private Mac release root")
    parser.add_argument("--template", nargs=3, metavar=("FOLDER", "MANIFEST_PIN", "BUILD_PIN"),
                        help="optional verified same-machine unsigned production shell")
    parser.add_argument("--directory", help="source vault if the original plan has none")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        pin = sys.stdin.readline(67).strip()
        check(args.once or not (args.release or args.directory or args.template), "READ_ONLY")
        if args.once:
            template = None
            if args.template:
                folder, manifest, build = args.template
                template = (Path(folder), manifest, build)
            path, _ = update_once(args.plan, pin, directory=args.directory,
                                  release=args.release, template=template)
            print("SEALED", path.name, "SHADOW", "NO_SESSION_CREDIT")
        elif args.verify:
            verify_update(args.plan, pin)
            print("VERIFIED SHADOW NO_SESSION_CREDIT")
        else:
            item = check_once(args.plan, pin)
            print("OFFLINE", item["target_session"], *item["issues"])
        return 0
    except (ValueError, KeyError, OSError, TypeError, IndexError, AttributeError, OverflowError,
            sqlite3.Error, ImportError, RuntimeError, subprocess.SubprocessError):
        print("REFRESH_BLOCKED", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
