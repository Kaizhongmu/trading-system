"""Optional UI acceptance. The parent always starts a fresh loopback fixture with no subscriptions."""
import argparse
import subprocess
import sys
from pathlib import Path


def exercise(url):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as client:
        browser = client.chromium.launch(channel="chrome", headless=True)
        for width, height in ((1360, 920), (390, 844)):
            page = browser.new_page(viewport=dict(width=width, height=height), locale="zh-CN")
            page.set_default_timeout(6500)
            failures = []
            page.on("pageerror", lambda error: failures.append(str(error)))
            page.goto(url)
            page.get_by_text("方向与公司覆盖", exact=True).wait_for()
            page.get_by_text("未上市标杆 · 不计排名", exact=True).wait_for()
            page.locator("summary").filter(has_text="方向清单 · ").first.click()
            page.get_by_role("button", name="选用此方向", exact=True).click()
            assert page.locator("[name=category]").input_value() == "other"
            assert page.locator("[name=symbol]").input_value() == "UNIT"
            assert not page.locator("[name=sector]").input_value()
            assert not page.locator("[name=peers]").input_value()
            page.locator("#cancel").click()
            page.locator("summary").filter(has_text="核对公司来源").first.click()
            row = page.locator("tr").filter(has=page.get_by_text("FIND", exact=True))
            assert "原文线索" in row.inner_text()
            row.locator("summary").first.click()
            assert "Synthetic observation" in row.inner_text()
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            row.get_by_role("button", name="研究此公司").click()
            assert page.locator("[name=symbol]").input_value() == "FIND"
            for key in ("market", "sector", "peers"):
                assert page.locator(f"[name={key}]").input_value() == ""
            assert not page.locator("#setup").evaluate("x=>x.checkValidity()")
            page.locator("[name=market]").fill("BASE")
            page.locator("[name=symbol]").fill("UNIT")
            assert page.locator("[name=market]").input_value() == "BASE"
            assert page.locator("[name=sector]").input_value() != ""
            page.locator("[name=symbol]").fill("FIND")
            assert page.locator("[name=market]").input_value() == "BASE"
            assert not page.locator("[name=sector]").input_value()
            page.locator("#cancel").click()
            assert not failures, failures
            print(width, "scope, sources, unlisted and settings OK")
            page.close()
        browser.close()


def test_server(driver):
    from threading import Event, Thread
    from tempfile import TemporaryDirectory
    from trading_system.core import instant
    from trading_system.runtime import desk
    from trading_system.runtime.book import Book
    from test_research_runtime import article, company, checked, run, clock, SETTINGS, APPLE

    with TemporaryDirectory() as td:
        home = Path(td).resolve()
        a = article(symbols=["UNIT", "FIND"])
        b = article(APPLE, symbols=["UNIT"], domains=["other"])
        private = company([a, b], symbol="BENCH", exchange="unlisted", status="unlisted")
        private["symbol"] = None
        scene = run(checked(a) + checked(b) + checked(private))
        stamp = clock("23:59")
        book = Book(home / "fixture", "fixture")
        try:
            book.select(clock("12:00"), **SETTINGS)
            book.once("preview/test", stamp, lambda: book.send("preview", stamp, scene))
            initial = book.verify()
            web = desk.server(
                home,
                0,
                mode="fixture",
                archive=None,
                clock=lambda: instant(stamp),
                stopped=Event(),
                notify=Event(),
                runtime={},
            )
            Thread(target=web.serve_forever, daemon=True).start()
            try:
                subprocess.run(
                    [driver, "-B", str(Path(__file__).resolve()), "--inspect", str(web.server_port)],
                    check=True,
                    timeout=60,
                )
                assert book.verify() == initial
            finally:
                web.shutdown()
                web.server_close()
        finally:
            book.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--driver", default=sys.executable)
    parser.add_argument("--inspect", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.inspect:
        exercise("http://127.0.0.1:" + str(args.inspect) + "/")
    else:
        test_server(args.driver)
