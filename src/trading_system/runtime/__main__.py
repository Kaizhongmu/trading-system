"""Local-only analysis and isolated replay commands."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import re
from pathlib import Path
import subprocess
import sys
import time

from ..core import canonical, check, decode, digest
from .book import Book, selection
from .inputs import Feed
from .service import contact, serve
from .subscription import ROLES
from .workspace import (
    ARCHIVE,
    DEFAULT_PORT,
    HOME,
    REPO,
    child,
    now,
    private,
    read_report,
    replay,
    report_view,
    save,
    snapshot,
    stamp,
)

_SOURCES = {
    "fetch_daily": ("automatic_daily", "请求免费匿名日线"),
    "reader": ("reader", "读取本机已保存的 Apple News 卡片"),
    "public_filings": ("public_filings", "读取私有配置中获准的 SEC 和公司公告地址"),
    "collect_originals": ("collect_originals", "夜间为草稿读取已核准的 SEC 与发行人公开材料"),
}
_SOURCE_SCOPE = (
    "来源开关用于 start、restart、serve。replay 另支持 --reader 和 --no-reader。"
    "手动 research、filings 等命令不接受服务开关。"
)


def _resolve_sources(args):
    """Only service commands default on. Remember explicit requirements separately."""
    starting = args.action in ("start", "restart", "serve")
    explicit = set()
    for flag, (name, _) in _SOURCES.items():
        if getattr(args, flag) is None:
            setattr(args, flag, starting)
        else:
            explicit.add(name)
    if args.subscription or args.no_subscription:
        explicit.add("subscription")
    roles = []
    for role in ROLES:
        key = role + "_search"
        value = getattr(args, key)
        if value is not None and not args.no_subscription:
            explicit.add(key)
        if not args.no_subscription and (value if value is not None else starting):
            roles.append(role)
    if not starting:
        # Manual requests dispatch directly, outside the service's source policy.
        allowed = {"reader"} if args.action == "replay" else set()
        check(not args.require_active and explicit <= allowed, "SOURCE_OPTION_SCOPE")
    args.search_roles = tuple(roles)
    args.subscription = bool(roles)
    args.explicit_sources = explicit
    return args


def _source_options(args):
    for flag in _SOURCES:
        yield ("--" if getattr(args, flag) else "--no-") + flag.replace("_", "-")
    yield "--subscription" if args.subscription else "--no-subscription"
    for role in ROLES:
        yield ("--" if role in args.search_roles else "--no-") + role + "-search"


def _options():
    parser = argparse.ArgumentParser(prog="./trade", description="本地研究，不连接券商。")
    parser.add_argument(
        "action",
        choices=(
            "start",
            "serve",
            "stop",
            "status",
            "restart",
            "select",
            "replay",
            "resume",
            "report",
            "backup",
            "restore",
            "verify",
            "import",
            "library",
            "subscription-status",
            "research",
            "brief-schema",
            "draft",
            "briefs",
            "material",
            "apple-proof",
            "financials",
            "capture-apple",
            "prepare-apple",
            "batch-apple",
            "filings",
            "streak",
            "daily-evidence",
            "revenue-guidance",
            "sec-index",
            "horizon-study",
            "evaluate",
        ),
    )
    parser.add_argument("--root", type=Path, default=HOME)
    parser.add_argument("--archive", type=Path, default=ARCHIVE)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    sources = parser.add_argument_group("只读来源", _SOURCE_SCOPE)
    sources.add_argument("--require-active", action="store_true", help="所选启动开关未生效时返回失败，不自动替换运行中的实例")
    for flag, (_, description) in _SOURCES.items():
        sources.add_argument("--" + flag.replace("_", "-"), action=argparse.BooleanOptionalAction,
                             help=description + "，启动服务时默认请求开启")
    sources.add_argument("--subscription", action="store_true", help="夜间通过已登录的 ChatGPT 订阅检索获准的公开资料")
    sources.add_argument("--no-subscription", action="store_true", help="关闭全部订阅检索，优先于单角色开关")
    for role in ROLES:
        sources.add_argument("--" + role + "-search", action=argparse.BooleanOptionalAction,
                             help=role + " 的公开资料检索，启动服务时默认请求开启")
    parser.add_argument("--prior-producer", action="store_true", help="盘前用已审核的周包、增量和前收生成待审日卡，不启用投递")
    parser.add_argument("--minute-stream", action="store_true", help="从获准的本机逐行导出读取已闭分钟并送入受核通道")
    parser.add_argument("--feature-producer", action="store_true", help="按盘前核定的 R02 原件生成待核特征，仍须由独立渠道验收")
    parser.add_argument("--approved-shadow", action="store_true", help="仅在原件与独立逐格核验已接通时运行本机影子预测")
    parser.add_argument("--minute-bridge", action="store_true", help="从私有 minutes.json 接收已通过核准的分钟流")
    parser.add_argument("--minute-producer", action="store_true", help="从已核准的三路行情导出生成分钟消息，等待独立核验后收取")
    parser.add_argument("--plan", help="私有 apple-plans 目录中的计划名")
    parser.add_argument("--plan-id")
    parser.add_argument("--approve", action="append", default=[], help="逐件批准的 Apple 文章编号，可重复")
    parser.add_argument("--enabled", action="store_true", help="只为本次已批准的 Apple 计划启用读取")
    parser.add_argument("--open-approved", action="store_true", help="仅在 News 已位于前台时，允许其打开逐件批准的页")
    parser.add_argument("--since")
    parser.add_argument("--until")
    parser.add_argument("--per-publisher", type=int, default=1)
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--publisher")
    parser.add_argument("--title")
    parser.add_argument("--url")
    parser.add_argument("--delay", type=int, default=0)
    parser.add_argument("--role", choices=ROLES)
    parser.add_argument("--run", help="回放名称")
    parser.add_argument("--horizons", type=int, nargs="+", help="研究跨度（整分钟，包含原版 6）")
    parser.add_argument("--groups", nargs="+", help="盘中研究的主因子组")
    parser.add_argument("--probe", nargs="+", help="逐一加入或删除的因子组")
    parser.add_argument(
        "--probability-mode",
        choices=("diagnose", "residual-offset", "residual-profile"),
        help="仅原 2→6 网格。拆解权重、比较残差修正或单独比较残差的日内波动尺度",
    )
    parser.add_argument(
        "--opening-market", action="store_true", help="只核对尾盘六分钟窗口能否使用已收市场指数的隔夜与开盘收益"
    )
    parser.add_argument("--bar-study", metavar="SYMBOL", help="仅回放已登记的历史 K 线组。闭柱后 1 秒的模拟时钟不计入实钟。")
    parser.add_argument("--file", type=Path, action="append", default=[])
    parser.add_argument("--lead", help="新闻档案或研究队列中显示的完整来源摘要")
    parser.add_argument("--published-at", help="原文精确发布时间，须含时区")
    parser.add_argument("--download", action="store_true", help="仅从本机已批准的免费公开地址读取")
    parser.add_argument("--cik", help="本次指定的 SEC CIK")
    parser.add_argument("--accession", help="离线核对唯一 SEC 申报号")
    parser.add_argument("--symbol")
    parser.add_argument("--market")
    parser.add_argument("--sector")
    parser.add_argument("--peers", nargs="*", default=[])
    parser.add_argument("--category", default="")
    parser.add_argument("--minutes", type=int, default=2)
    parser.add_argument("--weeks", type=int, default=3)
    parser.add_argument("--cohort", type=int, default=21)
    parser.add_argument("--weights", type=float, nargs=6)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--location", type=Path)
    parser.add_argument("--first")
    parser.add_argument("--last")
    return _resolve_sources(parser.parse_args())


def show(obj):
    print(json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2))


def config(args):
    from .book import WEIGHTS

    if args.config:
        return selection(**decode(args.config.read_bytes()))
    if args.symbol:
        return selection(
            args.symbol,
            args.market,
            args.sector,
            args.peers,
            dict(zip(WEIGHTS, args.weights)) if args.weights else None,
            args.category,
            args.minutes,
            args.weeks,
            dict(cohort_days=args.cohort),
        )
    return None


def _managed_workspace(home, action):
    """An owner may pin a sibling recovery tool for the default desktop only."""
    if home.resolve() != HOME.resolve():
        return
    required = os.environ.get("TRADING_MANAGED_HOME") == "1"
    from .archived_replay import helper

    tool = helper(REPO, required=required)
    if tool is None:
        return
    if action in ("start", "restart"):
        # The helper validates any interrupted install first. No shell command,
        # account, data location, or executable name comes from Git config.
        result = subprocess.run(
            [sys.executable, "-B", "-E", "-s", str(tool)], stdout=sys.stderr, cwd=tool.parent
        )
        check(result.returncode == 0, "WORKSPACE_RESTORE")
    check(
        (home / "local" / "journal.sqlite3").is_file()
        and not (REPO.parent / ".desk-install.json").exists(),
        "WORKSPACE_RESTORE",
    )


def main():
    os.umask(0o077)
    args = _options()
    check(
        not (args.probability_mode or args.opening_market) or args.action == "horizon-study",
        "HORIZON_PLAN",
    )
    if args.bar_study is not None:
        check(
            args.action == "replay"
            and args.bar_study
            and not (
                args.reader
                or args.file
                or args.config
                or args.symbol
                or args.market
                or args.sector
                or args.peers
                or args.weights
            ),
            "BAR_MODE",
        )
    if args.action == "sec-index":
        from .brief_material import read_private
        from .research_sources import sec_index

        check(len(args.file) == 1 and not args.download and args.cik and args.accession, "SEC_SCOPE")
        start = stamp()
        data = read_private(args.file[0].expanduser(), cutoff=start)
        (row,) = sec_index(
            data, cik=args.cik, accession=args.accession, started_at=start, observed_at=stamp()
        )
        check(row.get("kind") != "gap", row.get("reason", "SEC_INDEX"))
        return show(dict(mode="offline", review="not_reviewed", production=False, lead=row))
    check(not args.accession, "SEC_SCOPE")
    if args.action == "horizon-study":
        from .horizon_study import study

        check(
            args.run and args.horizons and args.first and args.last and not args.download, "HORIZON_PLAN"
        )
        if args.probability_mode or args.opening_market:
            check(
                args.horizons == [6]
                and not args.groups
                and not args.probe
                and not (args.probability_mode and args.opening_market),
                "HORIZON_PROBABILITY_SCOPE",
            )
        return show(
            study(
                args.root.expanduser().absolute(),
                args.run,
                first=args.first,
                last=args.last,
                horizons=tuple(args.horizons),
                groups=args.groups,
                probe=args.probe,
                probability_mode=args.probability_mode,
                opening_market=args.opening_market,
            )
        )
    check(not (args.horizons or args.groups or args.probe), "HORIZON_PLAN")
    if args.action == "revenue-guidance":
        # Offline only, before workspace recovery, selection and service startup.
        from .connections import private_config
        from .revenue_guidance import compare

        check(len(args.file) == 1 and not args.download, "ONE_RESEARCH_FILE")
        path = args.file[0].expanduser()
        check(REPO not in path.resolve().parents, "REPOSITORY_IS_PUBLIC")
        return show(compare(private_config(path.parent, path.name)))
    if args.action == "brief-schema":
        from .brief_schema import report_schema, instructions

        check(args.role, "RESEARCH_ROLE")
        return show(
            dict(role=args.role, schema=report_schema(args.role), instructions=instructions(args.role))
        )
    if args.action == "streak":
        from .streak_view import summarize

        return show(summarize(args.root.expanduser().absolute(), at=stamp()))
    home = args.root.expanduser().absolute()
    action, port, archive = args.action, args.port, args.archive.absolute()
    check(1024 <= port < 65536, "PORT")
    # Querying or stopping an absent workspace must not create a partial one.
    if action not in ("status", "stop"):
        _managed_workspace(home, action)
        home = private(home)
    if action == "serve":
        serve(
            home,
            port,
            archive,
            fetch=args.fetch_daily,
            reader=args.reader,
            subscription=args.subscription,
            search_roles=args.search_roles,
            filings=args.public_filings,
            minutes=args.minute_bridge or args.minute_producer,
            producer=args.minute_producer,
            stream=args.minute_stream,
            drafts=args.prior_producer,
            approved_shadow=args.approved_shadow,
            features=args.feature_producer,
            originals=args.collect_originals,
        )
        return
    if action in ("start", "stop", "restart", "status"):
        url = f"http://127.0.0.1:{port}/"
        expected = digest(str(home.resolve()).encode())
        active = contact(port, workspace=expected, ready=action in ("status", "start"))
        if action == "status":
            return show(dict(url=url, status=active or "stopped"))
        if action in ("stop", "restart"):
            if active:
                contact(port, True, workspace=expected)
                for _ in range(120):
                    time.sleep(0.1)
                    try:
                        if not contact(port, workspace=expected):
                            break
                    except ValueError as err:
                        if str(err) != "LOCAL_SERVICE_INTERRUPTED":
                            raise
                        # The old listener can reset an accepted socket while closing.
                        # Recheck until it really refuses connections.
                else:
                    raise ValueError("STOP_TIMEOUT")
                active = None
            if action == "stop":
                return show(dict(status="stopped"))
        if not active:
            cmd = [
                sys.executable,
                "-B",
                "-m",
                "trading_system.runtime",
                "serve",
                "--root",
                str(home),
                "--archive",
                str(archive),
                "--port",
                str(port),
            ]
            cmd.extend(_source_options(args))
            if args.prior_producer:
                cmd.append("--prior-producer")
            if args.feature_producer:
                cmd.append("--feature-producer")
            if args.approved_shadow:
                cmd.append("--approved-shadow")
            if args.minute_stream:
                cmd.append("--minute-stream")
            elif args.minute_producer:
                cmd.append("--minute-producer")
            elif args.minute_bridge:
                cmd.append("--minute-bridge")
            with (home / "service.log").open("ab") as log:
                process = subprocess.Popen(
                    cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True
                )
            for _ in range(150):
                time.sleep(0.1)
                check(process.poll() is None, "SEE_PRIVATE_SERVICE_LOG")
                active = contact(port, workspace=expected, ready=True)
                if active:
                    break
            check(active, "START_TIMEOUT")
        requested = {
            "minute_stream": args.minute_stream,
            "minute_producer": args.minute_producer,
            "prior_producer": args.prior_producer,
            "feature_producer": args.feature_producer,
            "minute_bridge": args.minute_bridge,
            "approved_shadow": args.approved_shadow,
        }
        required = {key for key, enabled in requested.items() if enabled} | args.explicit_sources
        network = {name: getattr(args, flag) for flag, (name, _) in _SOURCES.items()}
        network["subscription"] = args.subscription
        absent = [k for k, enabled in {**requested, **network}.items() if enabled and not active.get(k)]
        different = [k for k, enabled in network.items() if not enabled and active.get(k)]
        configured = active.get("search_roles")
        for role in ROLES:
            key = role + "_search"
            if role in args.search_roles:
                if not active.get("subscription") or role not in (configured or ()):
                    absent.append(key)
            elif (configured is None and active.get("subscription")) or role in (configured or ()):
                different.append(key)
        result = dict(url=url, status=active)
        if absent:
            result["inactive"] = absent
        if different:
            result["configuration_mismatch"] = different
        if absent or different:
            result["instructions"] = "服务保持当前配置。请查看来源权限及实际状态，修改启动参数需手动重启。"
        show(result)
        if args.require_active and required.intersection(absent + different):
            raise SystemExit(2)
        return
    if action == "daily-evidence":
        from .daily_shadow import evidence
        from .clock import date_at

        book = Book(home / "local", "local", readonly=True)
        try:
            at = stamp()
            day = args.last or date_at(at)
            record = book.read("daily", day)
            check(record and day <= date_at(at), "NO_DAILY_ISSUE")
            book.verify()
            return show(evidence(book, record["settings"], day, at))
        finally:
            book.close()
    if action == "subscription-status":
        from .subscription import preflight

        return show(preflight())
    if action in ("replay", "resume"):
        choose = config(args)
        if action == "resume":
            check(
                not (args.reader or args.first or args.last or args.file or choose), "SEALED_OPTIONS_ONLY"
            )
        bar = None
        if args.bar_study:
            from . import bar_replay

            candidates = [x["ref"] for x in bar_replay.available(home) if x["symbol"] == args.bar_study]
            check(len(candidates) == 1, "BAR_GROUP_CHANGED")
            bar = candidates[0]
            saved = None
            if (home / "local" / "journal.sqlite3").is_file():
                book = Book(home / "local", "local", readonly=True)
                try:
                    book.verify()
                    saved = book.latest("selection", stamp())
                finally:
                    book.close()
            choose = bar_replay.choose(home, args.bar_study, bar, saved)
        if action == "replay" and not choose:
            check((home / "local" / "journal.sqlite3").is_file(), "SELECT_FIRST")
            book = Book(home / "local", "local", readonly=True)
            try:
                book.verify()
                choose = book.latest("selection", stamp())
            finally:
                book.close()
            check(choose, "SELECT_FIRST")
        check(action != "resume" or args.run, "RUN_REQUIRED")
        if action == "replay" and args.last and not args.first:
            from .replay_request import _days

            args.first = _days(args.last, stamp())
        if bar and not args.run:
            from uuid import uuid4
            from .clock import fortnight
            from .replay_request import _days

            args.last = args.last or fortnight(stamp())[1]
            args.first = args.first or _days(args.last, stamp())
            args.run = (
                "study-" + args.last.replace("-", "") + "-" + args.bar_study + "-" + uuid4().hex[:16]
            )
        run = args.run or now().strftime("run-%Y%m%d-%H%M%S-%f")
        result = replay(
            home,
            run,
            settings=choose,
            archive=archive,
            reader=args.reader,
            files=args.file,
            start=args.first,
            end=args.last,
            resume=action == "resume",
            bar_study=bar,
            publish=bar is None,
        )
        from .evaluation import export

        summary = {k: result[k] for k in ("run", "first", "last", "counts", "verified", "plan")}
        summary["evaluation"] = export(home, run)["file"]
        return show(summary)
    if action == "evaluate":
        from .evaluation import export

        return show(export(home, args.run))
    if action == "report":
        return show(report_view(home, read_report(home, args.run)))
    if action == "restore":
        check(args.location is not None and not (home / "local").exists(), "RESTORE_NEW_ROOT_ONLY")
        copy = args.location.absolute()
        from .media import check_copy

        check_copy(copy)
        book = Book(copy, "local", readonly=True)
        try:
            Feed(book)
            return show(snapshot(book, home / "local"))
        finally:
            book.close()
    mode = "replay" if action == "verify" and args.run else "local"
    folder = child(home / "replays", args.run) if mode == "replay" else home / mode
    if mode == "replay":
        from .archived_replay import marked

        check((folder / "journal.sqlite3").exists() or marked(folder), "UNKNOWN_RUN")
    book = Book(private(folder), mode, readonly=action == "verify")
    try:
        feed = Feed(book)
        if action == "select":
            choose = config(args)
            check(choose, "SETTINGS_REQUIRED")
            book.select(stamp(), **choose)
            save(home / "selection.json", canonical(choose), replace=True)
            return show(dict(saved=True, effective="next_preparation"))
        if action in ("draft", "briefs", "material", "apple-proof", "financials"):
            from . import brief_material, briefs

            check(not args.run, "LOCAL_ONLY")
            book.verify()
            if action == "financials":
                from .financials import receive, summary

                packet = receive(
                    book,
                    symbol=args.symbol,
                    cik=args.cik,
                    clock=stamp,
                    files=args.file,
                    download=args.download,
                )
                return show(dict(financials=summary(packet), research=briefs.advance(book, stamp())))
            if action == "apple-proof":
                from .apple_material import prepare

                check(
                    args.lead and len(args.file) == 1 and args.config and not args.download,
                    "APPLE_OPTIONS",
                )
                at = stamp()
                raw, _ = brief_material.source(book, args.lead, at)
                config0 = decode(brief_material.read_private(args.config, limit=65536, cutoff=at))
                check(
                    set(config0)
                    <= set(("published_at", "edition", "entities", "authorized", "fragment_offset"))
                    and all(k in config0 for k in ("published_at", "edition", "entities", "authorized")),
                    "APPLE_OPTIONS",
                )
                return show(prepare(raw, path=args.file[0], **config0))
            if action == "material":
                check(args.lead and len(args.file) == (0 if args.download else 1), "ONE_MATERIAL")
                proof = brief_material.acquire(
                    book,
                    args.lead,
                    clock=stamp,
                    path=args.file[0] if args.file else None,
                    download=args.download,
                    published_at=args.published_at,
                )
                return show(
                    dict(
                        material=proof["id"],
                        lead=proof["lead"],
                        at=proof["at"],
                        approved=False,
                        research=briefs.advance(book, stamp()),
                    )
                )
            if action == "draft":
                check(len(args.file) == 1 and args.role and not args.download, "DRAFT_OPTIONS")
                result = briefs.submit(book, args.role, args.file[0], clock=stamp)
                return show(dict(submission=result, research=briefs.advance(book, stamp())))
            check(not args.file and not args.download, "BRIEF_OPTIONS")
            return show(briefs.advance(book, stamp()))
        if action == "filings":
            from .connections import receive_public

            return show(receive_public(feed, home, stamp()))
        if action in ("prepare-apple", "batch-apple"):
            from . import apple_batch

            check(args.plan, "APPLE_PLAN_NAME")
            path = child(private(home / "apple-plans"), args.plan)
            book.verify()
            if action == "prepare-apple":
                check(
                    args.since
                    and len(args.file) <= 1
                    and not args.enabled
                    and not args.open_approved
                    and not args.approve,
                    "APPLE_PLAN_ARGUMENTS",
                )
                return show(
                    apple_batch.prepare(
                        path,
                        since=args.since,
                        until=args.until,
                        per_publisher=args.per_publisher,
                        extra=args.file[0] if args.file else None,
                    )
                )
            check(
                args.plan_id
                and args.approve
                and not args.file
                and (args.enabled or not args.open_approved),
                "APPLE_REQUIRE_ITEM_APPROVAL",
            )
            ingested = 0

            def on_record(row):
                nonlocal ingested
                ingested += feed.news(
                    [row], ref=digest(canonical(["apple_batch", args.plan_id, row])), received=stamp()
                )
                if row.get("item_id"):
                    print(row["item_id"], row.get("reason", "已登记，待复核"), file=sys.stderr, flush=True)

            rows = apple_batch.collect(
                path,
                plan_id=args.plan_id,
                approved=args.approve,
                enabled=args.enabled,
                open_approved=args.open_approved,
                delay_seconds=args.delay,
                timeout_seconds=args.timeout,
                on_record=on_record,
            )
            return show(
                dict(
                    rows=ingested,
                    records=len(rows),
                    approved=0,
                    production=False,
                    gaps=[
                        dict(reason=r["reason"], recovery=r.get("recovery"))
                        for r in rows
                        if r.get("kind") == "gap"
                    ],
                )
            )
        if action == "capture-apple":
            from .apple_intake import collect

            check(args.publisher and 0 <= args.delay <= 30, "PUBLISHER_OR_DELAY")
            rows = collect(
                enabled=True,
                publisher=args.publisher,
                expected_title=args.title,
                expected_url=args.url,
                delay_seconds=args.delay,
            )
            result = dict(
                rows=feed.news(rows, ref=digest(canonical(rows)), received=stamp()),
                gaps=[
                    dict(reason=r["reason"], recovery=r.get("recovery"))
                    for r in rows
                    if r.get("kind") == "gap"
                ],
                approved=0,
                production=False,
            )
            return show(result)
        if action == "research":
            from . import subscription

            revision = book.selection_revision(stamp())
            settings = book.read("selection", revision)
            if args.role == "agent1" and settings is None:
                from .owner_flow import discovery_settings

                settings = discovery_settings()
            check(settings and args.role, "SETTINGS_AND_ROLE_REQUIRED")
            book.verify()
            return show(subscription.run(book, settings, args.role, selection_revision=revision))
        if action == "library":
            from .library import register
            from .learn import propose
            from .clock import calendar, date_at

            check(len(args.file) == 1, "ONE_BOOK_REQUIRED")
            info = register(book, args.file[0], stamp)
            at = stamp()
            settings = book.latest("selection", at)
            study = (
                propose(
                    settings=settings,
                    at=at,
                    calendar=calendar(date_at(at), date_at(at)),
                    previous=None,
                    sources=feed.records("learning", at),
                )
                if settings
                else []
            )
            return show(
                dict(
                    registered_at=info["at"],
                    chapters=len(info["index"]),
                    evidence=info["candidates"],
                    provisional=[p["candidate_id"] for p in study],
                    production=False,
                )
            )
        if action == "import":
            return show(dict(rows=sum(feed.load(path, received=stamp()) for path in args.file)))
        if action == "backup":
            check(args.location is not None, "LOCATION_REQUIRED")
            return show(snapshot(book, args.location))
        if action == "verify":
            result = book.verify()
            if mode == "replay":
                plan = book.read("plan", "plan")
                check(plan and (folder / "plan.json").read_bytes() == canonical(plan), "PLAN_CHANGED")
                check(feed.fingerprint() == plan["inputs"], "REPLAY_CHANGED")
                sealed = book.read("result", "final")
                if sealed or (folder / "report.json").exists():
                    read_report(home, args.run)
                    result["report"] = "verified"
                else:
                    result["report"] = "pending"
            return show(result)
    finally:
        book.close()


def failure(exc):
    """Report operator errors without printing a private path, input record or secret."""
    if isinstance(exc, FileExistsError):
        code = "NO_OVERWRITE"
    elif isinstance(exc, FileNotFoundError):
        code = "FILE_NOT_FOUND"
    elif isinstance(exc, PermissionError):
        code = "FILE_ACCESS_DENIED"
    elif isinstance(exc, BlockingIOError):
        code = "BUSY"
    elif isinstance(exc, sqlite3.Error):
        code = "DATABASE_ERROR"
    elif isinstance(exc, ValueError) and re.fullmatch(r"[A-Z][A-Z0-9_]{1,80}", str(exc)):
        code = str(exc)
    else:
        code = "IO_ERROR" if isinstance(exc, OSError) else "INVALID_INPUT"
    guidance = {
        "SOURCE_OPTION_SCOPE": _SOURCE_SCOPE,
        "RESTORE_CONFIG": "默认工作区的恢复程序与本机登记版本不符，未创建新账本。请检查私有恢复工具。",
        "WORKSPACE_RESTORE": "此工作区需要先恢复原有数据。请从桌面启动入口取回，勿新建空账本。",
        "LOCAL_SERVICE_ACCESS_DENIED": "当前环境禁止访问本机端口。请在允许访问本机回环地址的终端重试 ./trade status，服务状态未知。",
        "LOCAL_SERVICE_TIMEOUT": "工作台未及时响应。请检查本机 service.log，稍后重试 ./trade status。",
        "DESK_UNAVAILABLE": "服务端口已连接，首页未能读取结果。请检查本机 service.log，核对原启动选项，避开正在签发的时格后用 ./trade restart 加原选项重启。",
        "LOCAL_SERVICE_INTERRUPTED": "本机连接中断，未确认服务状态。请重试 ./trade status。",
        "DIFFERENT_WORKSPACE": "这个端口对应另一工作目录。请核对 --root 和 --port，保留原实例。",
        "PORT_OCCUPIED": "端口已被其他程序占用。请通过 --port 指定另一个本机端口。",
        "PORT": "请使用 1024 到 65535 之间的本机端口。",
        "CODE_CHANGED_NEW_RUN_REQUIRED": "回放版本已变化。请用封存的代码版本恢复原回放，或用新名称执行 ./trade replay。",
        "SEALED_OPTIONS_ONLY": "恢复只沿用封存条件。请用 ./trade resume --run 原名称。",
        "NO_OVERWRITE": "目标已存在。请另取新名称或使用 ./trade resume --run 原名称恢复回放。",
        "RESTORE_NEW_ROOT_ONLY": "请指定 --location 备份目录和 --root 新的空目录，避免覆盖现有账本。",
        "OWNER_ONLY_DIRECTORY": "请使用仅当前用户可访问的私有目录，目录权限应为 0700。",
        "REPOSITORY_IS_PUBLIC": "运行数据必须放在仓库外。请指定私有 --root 目录。",
        "SELECT_FIRST": "请先在工作台选股并保存，或指定 --symbol、--market 和 --sector。",
        "SETTINGS_REQUIRED": "请提供 --symbol、--market 和 --sector 或完整的 --config。",
        "UNKNOWN_RUN": "未找到此回放。请核对 --root 和 --run。",
        "RUN_NOT_FOUND": "未找到此回放。请核对 --root 和 --run。",
        "REPORT_MISSING": "未找到完整报告。请核对 --run，检查该回放是否仍待恢复。",
        "RUN_REQUIRED": "请通过 --run 指定已有回放名称。",
        "WEIGHTS": "六项权重各为 0 到 100，合计必须为 100。",
        "TICKER": "请填写目标、市场及行业的有效大写代码。",
        "BUSY": "工作目录或回放正在使用中。请先检查运行状态。",
        "FILE_ACCESS_DENIED": "当前用户无权访问指定文件或目录。请检查访问权限。",
        "FILE_NOT_FOUND": "找不到文件。请核对路径及所在的工作目录。",
        "DATABASE_ERROR": "账本不可用。请核对工作目录，用 ./trade verify 校验，必要时恢复到新目录。",
        "START_TIMEOUT": "未确认启动完成。请检查 ./trade status 和私有目录下的 service.log。",
        "STOP_TIMEOUT": "尚未确认停机。请检查 ./trade status 和私有目录下的 service.log。",
        "STOP_FAILED": "未收到停机回执。请用 ./trade status 核实当前服务。",
        "SEE_PRIVATE_SERVICE_LOG": "启动失败。请检查工作目录中的 service.log 及是否已有实例在使用该目录。",
    }
    return dict(
        status="error", code=code, message=guidance.get(code, "操作未完成。请核对参数与输入文件，运行 ./trade --help 查看用法。")
    )


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, sqlite3.Error, KeyError, TypeError) as exc:
        print(json.dumps(failure(exc), ensure_ascii=False), file=sys.stderr)
        raise SystemExit(2)
