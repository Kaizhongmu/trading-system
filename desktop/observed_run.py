"""Read one pinned real news batch, prepare a local QA packet and write an offline report.

No timer, network, model, authorization or day credit. Inputs and results stay off Git.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import sys

from trading_system import live_book
from trading_system.core import SafeParser, canonical, check, decode, digest, instant
from trading_system.desk_inputs import inside
from trading_system.live_policy import live_settings
from trading_system.news_receipts import assess_run
from trading_system.route_intake import audit_route_intake, build_route_intake
from trading_system.shadow_exchange import private_dir, private_read, store_new, timestamp

from .forward_projection import _manifest, project
from .shadow_report import render


def _verified_pin(value):
    check(type(value) is str and re.fullmatch("[a-f0-9]{64}", value), "EXTERNAL_PIN")
    return value


def _batch(path, pin):
    root = private_dir(path.parent)
    cfg = decode(private_read(path, _verified_pin(pin)))
    check(cfg.keys() == {"version", "anchor", "confirmation", "book", "seals", "history_root",
                         "prices_root", "news_root", "output", "keys", "code_version"}
          and cfg["version"] == live_settings()["version"]
          and re.fullmatch("[a-f0-9]{40}", cfg["code_version"]), "LOCAL_PLAN")
    paths = {k: private_dir(inside(root, cfg[k])) for k in
             ("book", "seals", "history_root", "prices_root", "news_root", "output")}
    target = paths.pop("output")
    check(all(target != p and p not in target.parents and target not in p.parents
              for p in paths.values()), "OUTPUT_SCOPE")
    anchor, keys = cfg["anchor"], cfg["keys"]
    check(keys.keys() == {"apple", "web", "apple_log", "web_log", "merged", "trace"}
          and len(set(keys.values())) == len(keys), "NEWS_KEYS")
    rows = live_book.read(paths["book"], anchor=anchor)
    active = next((r for r in reversed(rows) if r["kind"] == "news_run"), None)
    check(active is not None, "NO_NEWS")
    data = active["data"]
    files = _manifest(paths["news_root"], data["routes"])
    check(set(keys.values()) <= files.keys(), "NEWS_KEYS")
    named = {k: files[name] for k, name in keys.items()}
    report = decode(named["merged"])
    check(instant(report["cutoff"]) <= instant(active["recorded_at"])
          and canonical(report["summary"]) == canonical(data["access"])
          and type(data["admitted"]) is int and data["admitted"] == 0
          and type(data["day_credit"]) is int and data["day_credit"] == 0, "NEWS_RELEASED")
    metrics = assess_run(report, apple=decode(named["apple_log"]), web=decode(named["web_log"]),
                         trace=named["trace"], at=report["cutoff"])
    check(metrics["web"]["attempts"] == data["web_attempts"], "REQUEST_COUNT")
    reference = digest(named["merged"])
    args = (named["apple"], named["web"], named["merged"])
    kwargs = dict(run_id="pair-" + reference, code_version=cfg["code_version"],
                  report_sha256=reference)
    # project independently rereads the originals, including the unmodified route rows.
    inputs = dict(**paths, anchor=anchor, confirmation=cfg["confirmation"],
                  apple_key=keys["apple_log"], web_key=keys["web_log"],
                  merged_key=keys["merged"], trace_key=keys["trace"])
    return target, args, kwargs, inputs, metrics


def _sync(folder):
    fd = os.open(folder, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _check_time(inputs, packet, as_of):
    rows = live_book.read(inputs["book"], anchor=inputs["anchor"])
    news = next(r for r in reversed(rows) if r["kind"] == "news_run")
    view = instant(as_of)
    check(instant(news["recorded_at"]) <= instant(packet["cutoff"])
          <= instant(packet["frozen_at"]) <= view
          and instant(rows[-1]["recorded_at"]) <= view
          and instant(inputs["confirmation"]["synced_at"]) <= view, "VIEW_TIME")


def _audit(folder, receipt, args, kwargs, inputs, as_of):
    packet = decode(private_read(folder / "qa.json", _verified_pin(receipt)))
    _check_time(inputs, packet, as_of)
    return audit_route_intake(packet, *args, packet_sha256=receipt, **kwargs)


def materialize(path, *, pin, previous_qa_pin=None):
    """Persist one package per news original. Refreshes require its external digest."""
    path = Path(path)
    output, args, kwargs, inputs, metrics = _batch(path, pin)
    package = output / kwargs["run_id"]
    if previous_qa_pin is None:
        check(not package.exists(), "QA_ALREADY_CAPTURED")
        payload = build_route_intake(*args, **kwargs)
        # Finish all source & gate checks before creating the first output.
        summary = project(**inputs)
        _check_time(inputs, payload, summary["as_of"])
        raw = canonical(payload)
        folder = private_dir(package, create=True)
        previous_qa_pin = store_new(folder / "qa.json", raw)
        _sync(folder)
        _sync(output)
    else:
        folder = private_dir(package)
        summary = project(**inputs)
    count = _audit(folder, previous_qa_pin, args, kwargs, inputs, summary["as_of"])
    html = render(summary)
    # No stale view if a later observation was appended during recomputation.
    live_book.read(inputs["book"], anchor=inputs["anchor"])
    name = "view-" + inputs["confirmation"]["anchor"]["head"]
    meta = folder / (name + ".json")
    page = folder / (name + ".html")
    check(not meta.exists() and not page.exists(), "SNAPSHOT_EXISTS")
    page_pin = store_new(page, html)
    _sync(folder)
    record = dict(version=live_settings()["version"], plan_pin=pin, anchor=inputs["anchor"],
                  report_pin=kwargs["report_sha256"], qa_pin=previous_qa_pin, audit=count,
                  metrics=metrics, summary=summary, html_sha256=page_pin, day_credit=0)
    proof = store_new(meta, canonical(record))
    _sync(folder)
    return dict(report=page, receipt=meta, receipt_pin=proof, qa_pin=previous_qa_pin)


def verify(path, *, pin, receipt_pin):
    """Check immutable inputs and the full output bytes, not a caller's claimed counts."""
    output, args, kwargs, inputs, metrics = _batch(Path(path), pin)
    folder = private_dir(output / kwargs["run_id"])
    name = "view-" + inputs["confirmation"]["anchor"]["head"]
    record = decode(private_read(folder / (name + ".json"), _verified_pin(receipt_pin)))
    summary = project(**inputs)
    prior = record["summary"]["as_of"]
    check(instant(prior) <= instant(summary["as_of"]), "VIEW_TIME")
    counts = _audit(folder, record["qa_pin"], args, kwargs, inputs, prior)
    summary["as_of"] = prior
    page = private_read(folder / (name + ".html"), record["html_sha256"])
    expected = dict(version=live_settings()["version"], plan_pin=pin, anchor=inputs["anchor"],
                    report_pin=kwargs["report_sha256"], qa_pin=record["qa_pin"], audit=counts,
                    metrics=metrics, summary=summary, html_sha256=digest(page), day_credit=0)
    check(canonical(record) == canonical(expected) and page == render(summary), "VIEW_REPLAY")
    return counts


def main():
    cli = SafeParser(description=__doc__)
    cli.add_argument("plan", type=Path)
    m = cli.add_mutually_exclusive_group(required=True)
    m.add_argument("--capture", action="store_true")
    m.add_argument("--refresh", action="store_true")
    m.add_argument("--verify", action="store_true")
    opts = cli.parse_args()
    os.umask(0o077)
    try:
        pins = decode(sys.stdin.buffer.read(512))
        names = {"plan"} if opts.capture else {"plan", "qa" if opts.refresh else "receipt"}
        check(pins.keys() == names, "PINS")
        if opts.verify:
            verify(opts.plan, pin=pins["plan"], receipt_pin=pins["receipt"])
            print("VERIFIED QA_ONLY NO_DAY_CREDIT")
        else:
            created = materialize(opts.plan, pin=pins["plan"], previous_qa_pin=pins.get("qa"))
            print("SEALED QA_ONLY NO_DAY_CREDIT", created["qa_pin"], created["receipt_pin"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, ArithmeticError,
            RuntimeError):
        cli.exit(1, "OBSERVATION_REJECTED\n")


if __name__ == "__main__":
    main()
