"""Check that a failed slot cannot inherit a previous success on the actual page."""
import argparse
from pathlib import Path
import subprocess
import sys


def inspect(ports, output):
    from playwright.sync_api import sync_playwright, expect

    with sync_playwright() as browser_api:
        browser = browser_api.chromium.launch(channel="chrome", headless=True)
        for width in (1360, 390):
            errors = []
            page = browser.new_page(viewport=dict(width=width, height=880), locale="zh-CN")
            page.set_default_timeout(12000)
            page.on("pageerror", lambda error: errors.append(str(error)))
            status = page.locator(".slot-notice")
            for part, state in enumerate(("预测分解", "输入缺失", "计算失败", "未收到时格结果"), 1):
                page.goto(f"http://127.0.0.1:{ports[part-1]}/#live")
                if part == 1:
                    expect(page.get_by_text(state, exact=True)).to_be_visible()
                    expect(status).to_have_count(0)
                else:
                    expect(status).to_contain_text(state)
                    expect(page.get_by_text("预测分解", exact=True)).to_have_count(0)
                    expect(status).to_contain_text("同股最近签发时格")
                    expect(status).to_contain_text("2026-11-27 09:34:00")
                    if part == 3:
                        expect(status).to_contain_text("ValueError")
                    elif part == 2:
                        for leg in ("AAA", "BBB", "CCC"):
                            expect(status).to_contain_text(leg)
                        pair = page.locator("#modelPair")
                        expect(pair).to_contain_text("各路最后闭柱")
                        expect(pair).to_contain_text("缺柱或重复")
                        expect(pair).to_contain_text("09:34:00")
                        expect(status).to_contain_text("过格不补发")
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                if output and part in (2, 3):
                    page.screenshot(path=str(output / f"slot-{part}-{width}.png"))
            assert not errors, errors
            print(width, "09:34 issued, 09:36 missing, 09:38 failure, 09:40 no receipt", flush=True)
            page.close()
        browser.close()


def serve(driver, output):
    from test_application import Integration, fill, FIRST, et
    from test_slot_status import fault
    from trading_system.runtime import desk
    from threading import Thread, Event

    test = Integration()
    test.setUp()
    try:
        test.select()
        fill(test.engine, n=4)
        test.engine.run(through=et(FIRST, "09:36:08").isoformat())
        fault(test.b, test.engine, 3, et(FIRST, "09:38:08").isoformat())
        test.now = et(FIRST, "09:40:15")
        ports = []
        for point in ("09:34:08", "09:36:08", "09:38:08"):
            app = desk.server(
                test.home,
                0,
                mode="fixture",
                archive=None,
                clock=lambda point=point: et(FIRST, point),
                stopped=Event(),
                notify=Event(),
                runtime={},
            )
            Thread(target=app.serve_forever, daemon=True).start()
            test.addCleanup(app.server_close)
            test.addCleanup(app.shutdown)
            ports.append(str(app.server_port))
        original = test.b.verify()
        subprocess.run(
            [
                driver,
                "-B",
                str(Path(__file__).resolve()),
                "--inspect",
                *ports,
                str(test.web.server_port),
                *(["--output", str(output)] if output else []),
            ],
            check=True,
            timeout=90,
        )
        assert original == test.b.verify()
    finally:
        test.doCleanups()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--driver", default=sys.executable)
    parser.add_argument("--inspect", type=int, nargs=4)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.inspect:
        inspect(args.inspect, args.output)
    else:
        serve(args.driver, args.output)
