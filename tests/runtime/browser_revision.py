"""Check a new disclosure arriving inside a frozen scoring period, including after reload."""
import argparse
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread


def exercise(port):
    from playwright.sync_api import sync_playwright, expect

    with sync_playwright() as client:
        chrome = client.chromium.launch(channel="chrome", headless=True)
        for width in (1360, 390):
            page = chrome.new_page(viewport=dict(width=width, height=890), locale="zh-CN")
            errors = []
            page.on("pageerror", lambda err: errors.append(str(err)))
            page.set_default_timeout(10000)
            try:
                for again in (False, True):
                    with page.expect_response(lambda r: "/api/desk?" in r.url) as response:
                        if again:
                            page.reload()
                        else:
                            page.goto(f"http://127.0.0.1:{port}/#research")
                    report = response.value.json()["research"]
                    c = next(v for v in report["companies"] if v["symbol"] == "UNIT")
                    assert c["score_source"] != c["source_version"]
                    assert report["assessment_at"] < c["as_of"]
                    assert c["rank"] == 6 and c["scores"]["rule40"] == 2
                    card = page.locator("summary").filter(has_text="UNIT · " + c["detail"]["name"]).first
                    card.click()
                    item = card.locator("..")
                    expect(item).to_contain_text("原评分依据　Rule of 40 为 11.82 个百分点，冻结为 2 分")
                    expect(item).to_contain_text("贡献 0.2000 分")
                    expect(item).to_contain_text("依据 " + c["score_source"][:12])
                    item.get_by_text("最新财季 · 尚未重评 · 4 季", exact=True).click()
                    fiscal = item.locator(".company-fiscal")
                    expect(fiscal).to_contain_text("67.50 个百分点")
                    expect(fiscal).to_contain_text("还未用于评分")
                    expect(fiscal).not_to_contain_text("贡献")
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                assert not errors, errors
                print(
                    width,
                    "frozen 11.82 → 2, contribution 0.2, new 67.50 awaiting reassessment; reload ok",
                    flush=True,
                )
            finally:
                page.close()
        chrome.close()


def serve(driver):
    from test_company_handoff import prepared, lab, et, desk, service, old, Book

    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        e = prepared(root)
        try:

            def projected(at):
                doc = desk.project(e.b, at=lab.clock(at))["research"]
                return next(c for c in doc["companies"] if c["symbol"] == "UNIT")

            original = projected("14:02")
            new = lab.company(
                [lab.article(), lab.article(lab.APPLE)], index=6, available_at=lab.clock("15:00")
            )
            with e.b.transaction():
                for r in lab.checked(new, when=lab.clock("15:20")):
                    e.feed.put(dict(kind="news", available_at=r["available_at"], record=r, fixture=True))
            service.preview(e, old, lab.clock("15:19"))
            assert projected("15:19") == original
            service.preview(e, old, lab.clock("15:21"))
            revised = projected("15:22")
            assert revised["score_source"] == original["source_version"] != revised["source_version"]
            assert revised["score_version"] == original["score_version"]
            e.b.verify()
        finally:
            e.b.close()
        with_book = Book(root / "fixture", "fixture")
        try:
            companies = desk.project(with_book, at=lab.clock("15:23"))["research"]["companies"]
            assert next(v for v in companies if v["symbol"] == "UNIT") == revised
        finally:
            with_book.close()
        web = desk.server(
            root,
            0,
            mode="fixture",
            archive=None,
            clock=lambda: et(lab.DAY, "15:23"),
            stopped=Event(),
            notify=Event(),
            runtime=dict(status="ready", refreshed_at=lab.clock("15:21")),
        )
        Thread(target=web.serve_forever, daemon=True).start()
        try:
            subprocess.run(
                [driver, "-B", str(Path(__file__).resolve()), "--inspect", str(web.server_port)],
                check=True,
                timeout=100,
            )
        finally:
            web.shutdown()
            web.server_close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--driver", default=sys.executable)
    parser.add_argument("--inspect", type=int)
    args = parser.parse_args()
    if args.inspect:
        exercise(args.inspect)
    else:
        serve(args.driver)
