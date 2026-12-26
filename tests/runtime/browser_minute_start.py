"""Desktop service cycle, preflight, independent arrival and the six-minute result in Chrome."""
import argparse
import contextlib
from math import isclose, log
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch
from threading import Event, Thread


def exercise(ports):
    from playwright.sync_api import sync_playwright, expect

    with sync_playwright() as client:
        browser = client.chromium.launch(channel="chrome", headless=True)
        for width in (1360, 390):
            page = browser.new_page(viewport=dict(width=width, height=890), locale="zh-CN")
            page.set_default_timeout(10000)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            before = None
            try:
                for port, state in zip(
                    ports[:7],
                    ("盘前独立核验未就绪", "等待首根闭合分钟柱", "等待完整三路原件", "待独立核验", "最近已核收件", "最近已核收件", "最近已核收件"),
                ):
                    url = f"http://127.0.0.1:{port}/#live"
                    latest = None
                    if state == "最近已核收件":
                        with page.expect_response(
                            lambda r: "/api/result?" in r.url and "slot=0" in r.url
                        ) as response:
                            if page.url == url:
                                page.reload()
                            else:
                                page.goto(url)
                        latest = response.value.json()
                    else:
                        page.goto(url)
                    panel = page.locator(".minute-receipt")
                    expect(panel).to_contain_text(state)
                    expect(panel).to_contain_text("逐行三路行情")
                    if state == "等待完整三路原件":
                        expect(panel).to_contain_text("按证券分别接收")
                        expect(panel).to_contain_text("尚未收齐的原件有板块指数")
                        expect(page.locator(".outcome")).to_have_count(0)
                    if state == "等待首根闭合分钟柱":
                        expect(panel).to_contain_text("当日来源范围已核，尚未收件")
                    if state == "盘前独立核验未就绪":
                        expect(panel).to_contain_text("opening.json")
                    if latest:
                        expect(panel).to_contain_text("已核 3 路")
                        expect(panel).to_contain_text("8.000 秒" if before is None else "3.000 秒")
                        for label in ("个股", "市场指数", "板块指数"):
                            expect(panel).to_contain_text(label + "发布 +0.250 秒，收件 +1.000 秒")
                        result = page.locator(".outcome").first
                        expect(result).to_contain_text(latest["card_version"][:12])
                        if before is None:
                            assert (
                                latest["status"] == "pending"
                                and latest["points"][0]["actual_bps"] is None
                            )
                            expect(result).to_contain_text("窗口尚未结束")
                            before = latest
                        else:
                            assert latest["status"] == "mature"
                            assert latest["prediction_ref"] == before["prediction_ref"]
                            row = latest["points"][0]
                            actual = 10000 * log(75.14 / 75.02)
                            model = row["model"]
                            assert isclose(actual, row["actual_bps"], abs_tol=1e-9)
                            assert isclose(actual - model["mean_bps"], model["error_bps"], abs_tol=1e-9)
                            expect(result).to_contain_text(f"{model['error_bps']:.2f} bp")
                            expect(result).to_contain_text("往返成本不可核，不提供方向建议")
                            print(
                                width,
                                latest["card_version"][:12],
                                model["mean_bps"],
                                actual,
                                model["error_bps"],
                                flush=True,
                            )
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                with page.expect_response(lambda r: "/api/desk?" in r.url):
                    page.locator('nav a[href="#log"]').click()
                expect(page.locator(".minute-receipt")).to_contain_text("已核 3 路")
                with page.expect_response(lambda r: "/api/result?" in r.url) as disputed:
                    page.goto(f"http://127.0.0.1:{ports[-3]}/#live")
                expect(page.locator(".minute-receipt")).to_contain_text("同格分钟行情冲突")
                result = disputed.value.json()
                assert result["reason"] == "MARKET_MINUTE_CONFLICT"
                if result["slot"] != 0:
                    with page.expect_response(lambda r: "/api/result?" in r.url and "slot=0" in r.url) as first:
                        page.get_by_label("本机研究时格时间", exact=True).select_option("0")
                    result = first.value.json()
                assert result["reason"] == "MARKET_MINUTE_CONFLICT"
                assert result["slot"] == 0 and result["points"][0]["actual_bps"] is None
                expect(page.locator(".outcome")).to_contain_text("同格行情冲突 · 未计分")
                expect(page.locator(".outcome")).not_to_contain_text("16.13 bp")
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                print(width, "conflicting settlement", result["reason"], flush=True)
                # Keep the same tab. A held index cannot leave the healthy result on screen.
                with page.expect_response(lambda r: "/api/result?" in r.url) as refused:
                    page.goto(f"http://127.0.0.1:{ports[-2]}/#live")
                expect(page.locator(".minute-receipt")).to_contain_text("全部标的暂停收件")
                assert refused.value.json()["status"] == "stopped"
                expect(page.locator("body")).to_contain_text("已停报 · " + before["day"])
                expect(page.locator(".outcome")).to_have_count(0)
                expect(page.locator("body")).not_to_contain_text("16.13 bp")
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                print(width, "held index", "stopped", flush=True)
                with page.expect_response(lambda r: "/api/result?" in r.url) as rejected:
                    page.goto(f"http://127.0.0.1:{ports[-1]}/#live")
                assert rejected.value.json()["status"] == "stopped"
                expect(page.locator(".slot-notice")).to_contain_text("旧收件记录含未解除")
                panel = page.locator(".minute-receipt")
                expect(panel).to_contain_text("旧批次")
                expect(panel).not_to_contain_text("最近已核收件")
                expect(page.locator(".outcome")).to_have_count(0)
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                print(width, "old minutes never reach new dispatch", flush=True)
                assert not errors, errors
            except Exception:
                print(errors, page.locator("body").inner_text()[:1250], flush=True)
                raise
            finally:
                page.close()
        browser.close()


def serve(driver):
    from test_desktop_minute import run_clock, STREAM, END, SECOND, MINUTE, source
    from trading_system.runtime import desk
    from trading_system.runtime.book import Book
    from trading_system.core import instant
    from test_minute_resume import Recovery

    sample = source.Stream()
    sample.setUp()
    with contextlib.ExitStack() as clean:
        clean.callback(sample.doCleanups)
        frames = run_clock(sample, STREAM, cross=True, recover_opening=True, separate=True)
        conflict = source.Stream()
        conflict.setUp()
        clean.callback(conflict.doCleanups)
        record = conflict._at_settlement()
        assert record["reason"] == "MARKET_MINUTE_CONFLICT"
        snapshot = Book(conflict.c.home / "fixture", "fixture")
        conflict.c.book.conn.backup(snapshot.conn)
        snapshot.close()
        held = source.Stream()
        configure = source.base.Producer.configure
        guard = {"global": None, "instruments": {"CCC": ["FIXTURE_HOLD"]}}
        with patch.object(source.base.Producer, "configure", lambda c: configure(c, guard=guard)):
            held.setUp()
        clean.callback(held.doCleanups)
        locked = run_clock(held, STREAM)
        assert held.c.book.verify()["imports"] == 0
        old = Recovery()
        clean.callback(old.doCleanups)
        previous = old.legacy("BBB")
        _, stopped, at = old.dispatch(previous)
        assert stopped["status"] == "stopped"
        # The M3 producer test uses "book". A browser fixture uses "fixture".
        snapshot = Book(previous.home / "fixture", "fixture")
        previous.book.conn.backup(snapshot.conn)
        snapshot.close()
        prior = source.Stream()
        prior.c = previous
        now = instant(at)
        earlier = {now: dict(frames[max(frames)], minute_notice=None)}
        ports = []
        for worker, history, moment in [
            (sample, frames, END - MINUTE - 10 * SECOND),
            (sample, frames, END - MINUTE),
            (sample, frames, END + SECOND / 2),
            (sample, frames, END + SECOND),
            (sample, frames, END + MINUTE + 8 * SECOND),
            (sample, frames, max(frames)),
            (conflict, frames, max(frames)),
            (held, locked, max(locked)),
            (prior, earlier, now),
        ]:
            app = desk.server(
                worker.c.home,
                0,
                mode="fixture",
                archive=None,
                clock=lambda at=moment: at,
                stopped=Event(),
                notify=Event(),
                runtime=history[moment],
            )
            Thread(target=app.serve_forever, daemon=True).start()
            clean.callback(app.server_close)
            clean.callback(app.shutdown)
            ports.append(str(app.server_port))
        subprocess.run(
            [driver, "-B", str(Path(__file__).resolve()), "--ports", *ports[:-3], ports[-4], *ports[-3:]],
            check=True,
            timeout=95,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--ports", nargs=10)
    parser.add_argument("--driver", default=sys.executable)
    args = parser.parse_args()
    if args.ports:
        exercise(args.ports)
    else:
        serve(args.driver)
