"""Optional isolated browser acceptance against a running loopback service."""
import argparse
from pathlib import Path
from playwright.sync_api import sync_playwright

parser = argparse.ArgumentParser()
parser.add_argument("--port", type=int, default=8769)
parser.add_argument("--output", type=Path)
parser.add_argument("--replay", action="store_true")
parser.add_argument(
    "--historical", action="store_true", help="Require a verified local anonymous archive"
)
args = parser.parse_args()
with sync_playwright() as p:
    browser = p.chromium.launch(channel="chrome", headless=True)
    for width, height in ((1360, 920), (390, 844)):
        page = browser.new_page(viewport=dict(width=width, height=height), locale="zh-CN")
        failed = []
        page.on("pageerror", lambda error: failed.append(error.name))
        page.on(
            "console", lambda msg: failed.append(msg.type) if msg.type in ("warning", "error") else None
        )
        page.goto("http://127.0.0.1:" + str(args.port) + "/")
        page.locator("nav [aria-current]").wait_for(timeout=8000)
        # The service rejects inline styles. Both candle strokes must render under its policy.
        strokes = page.locator("h1 svg path").evaluate_all(
            "paths=>paths.map(p=>parseFloat(getComputedStyle(p).strokeWidth))"
        )
        assert len(strokes) == 2 and 0 < strokes[0] < strokes[1]
        if page.url.endswith("#live"):
            page.locator("#modelPair").wait_for()
        for key in ("research", "day", "live", "report", "log"):
            page.locator('nav a[href="#' + key + '"]').click()
            page.wait_for_function(
                "() => document.querySelector('nav [aria-current]')?.hash===location.hash"
            )
            if key == "research":
                page.locator("#body .stats").first.wait_for(timeout=8000)
            if key == "research" and page.evaluate("!!state.market?.instruments[0].close"):
                chart = page.locator("canvas.ohlc")
                chart.wait_for()
                page.wait_for_function("() => document.querySelector('canvas.ohlc').width>0")
                assert page.evaluate("state.market.last_close<=state.day")
            if key == "live" and args.historical:
                page.locator("details[data-studies]>summary").click()
                page.get_by_text("既有盘中研究 · 匿名历史样本", exact=True).wait_for(timeout=22000)
                page.get_by_text("原个股模型", exact=True).first.wait_for()
                page.locator("summary").filter(has_text="分钟线、中间价和盘口深度").click()
                assert page.get_by_text("中间价 · S57", exact=True).count() >= 1
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (width, key)
            if args.output:
                page.screenshot(path=str(args.output / (key + str(width) + ".png")))
            if key == "research":
                page.locator("#change").click()
                page.locator("[name=barrier]").fill("10")
                assert "100%" in page.locator("#trial").inner_text()
                page.locator("#reset").click()
                assert "100%" in page.locator("#trial").inner_text()
                page.locator("#cancel").click()
            if key == "report" and args.replay:
                scheduled = page.evaluate("state.report.run")
                assert page.evaluate("state.report.counts.planned>0")
                page.locator('[aria-label="评估目标"]').select_option("six_minutes")
                page.locator('[aria-label="评估目标"]').select_option("intraday")
                assert page.locator("table").count() >= 3
        if args.replay:
            page.locator("#environment").select_option(value=scheduled)
            page.wait_for_function("()=>document.querySelector('#mode').textContent==='隔离回放'")
            page.locator('nav a[href="#day"]').click()
            page.locator("#day").wait_for(state="visible")
            page.locator("#day").select_option(index=1)
            page.wait_for_function(
                "()=>document.querySelector('#body h2')?.textContent.includes(document.querySelector('#day').value)"
            )
            page.locator('nav a[href="#live"]').click()
            page.locator('[aria-label="查看时格"]').wait_for()
            assert not page.get_by_text("原个股模型", exact=True).count()
            assert not page.locator("canvas.ohlc").count()
            picker = page.locator('[aria-label="查看时格"]')
            total = picker.locator("option").count()
            assert total > 1
            for index in (0, 1, total - 1):
                with page.expect_response(
                    lambda r: "/api/desk?" in r.url and ("slot=" + str(index)) in r.url
                ) as response:
                    picker.select_option(index=index)
                body = response.value.json()
                assert len(body["navigation"]) == total and all(len(x) == 2 for x in body["navigation"])
                assert all(x[0] <= index for x in body["series"]) and body["report"] is None
                page.get_by_role("button", name="返回日末").wait_for()
                assert picker.locator("option").count() == total
            page.get_by_role("button", name="返回日末").click()
            page.get_by_role("button", name="返回日末").wait_for(state="hidden")
        print("width", width, "failures", failed)
        assert not failed
        page.close()
    browser.close()
