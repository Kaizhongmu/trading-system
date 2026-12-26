"""Desktop service cycle, preflight, independent arrival and the six-minute result in Chrome."""
import argparse
import contextlib
from math import isclose, log
from pathlib import Path
import subprocess
import sys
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
                    ports, ("盘前独立核验未就绪", "等待首根闭合分钟柱", "待独立核验", "最近已核收件", "最近已核收件", "最近已核收件")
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
                    if state == "等待首根闭合分钟柱":
                        expect(panel).to_contain_text("当日来源范围已核，尚未收件")
                    if state == "盘前独立核验未就绪":
                        expect(panel).to_contain_text("opening.json")
                    if latest:
                        expect(panel).to_contain_text("已核 3 路")
                        expect(panel).to_contain_text("8.000 秒" if before is None else "3.000 秒")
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

    sample = source.Stream()
    sample.setUp()
    with contextlib.ExitStack() as clean:
        clean.callback(sample.doCleanups)
        frames = run_clock(sample, STREAM, cross=True, recover_opening=True)
        ports = []
        for moment in (
            END - MINUTE - 10 * SECOND,
            END - MINUTE,
            END + SECOND,
            END + MINUTE + 8 * SECOND,
            max(frames),
        ):
            app = desk.server(
                sample.c.home,
                0,
                mode="fixture",
                archive=None,
                clock=lambda at=moment: at,
                stopped=Event(),
                notify=Event(),
                runtime=frames[moment],
            )
            Thread(target=app.serve_forever, daemon=True).start()
            clean.callback(app.server_close)
            clean.callback(app.shutdown)
            ports.append(str(app.server_port))
        subprocess.run(
            [driver, "-B", str(Path(__file__).resolve()), "--ports", *ports, ports[-1]],
            check=True,
            timeout=95,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--ports", nargs=6)
    parser.add_argument("--driver", default=sys.executable)
    args = parser.parse_args()
    if args.ports:
        exercise(args.ports)
    else:
        serve(args.driver)
