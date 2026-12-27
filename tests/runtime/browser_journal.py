"""Browser acceptance of local issued history (on a separate synthetic loopback application)."""
import argparse
from pathlib import Path
import subprocess
import sys


def exercise(port):
    from playwright.sync_api import sync_playwright, expect

    with sync_playwright() as client:
        browser = client.chromium.launch(channel="chrome", headless=True)
        for w, h in ((1360, 920), (390, 844)):
            errors = []
            page = browser.new_page(viewport=dict(width=w, height=h), locale="zh-CN")
            page.set_default_timeout(9000)
            page.on("pageerror", lambda x: errors.append(str(x)))
            page.goto(f"http://127.0.0.1:{port}/#live")
            date = page.get_by_label("本机研究时格交易日", exact=True)
            slot = page.get_by_label("本机研究时格时间", exact=True)
            out = page.locator(".outcome")
            expect(out).to_contain_text("窗口尚未结束")
            expect(out).to_contain_text("09:38:00")
            expect(out).to_contain_text("往返成本不可核，不提供方向建议")
            with page.expect_response(
                lambda r: "/api/result?" in r.url and "2026-11-27" in r.url
            ) as first:
                date.select_option("2026-11-27/AAA")
            assert first.value.json()["run"] is None
            with page.expect_response(
                lambda r: "/api/result?" in r.url and "slot=0" in r.url
            ) as response:
                slot.select_option("0")
            result = response.value.json()
            assert (
                result["status"] == "mature"
                and result["slot"] == 0
                and result["next_activation"]["issued"]
            )
            expect(out).to_contain_text(f"{result['points'][0]['model']['error_bps']:.2f} bp")
            expect(out).to_contain_text(result["card_version"][:12])
            out.locator("summary").filter(has_text="未来六分钟残差候选").click()
            research = out.locator(".residual")
            expect(research).to_contain_text("SV133-R1")
            expected = result["residual_comparison"]["forecast"]
            expect(research).to_contain_text(f"{expected['error_bps']:.2f} bp")
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            expect(out).to_contain_text("102")
            page.reload()
            expect(date).to_have_value("2026-11-27/AAA")
            expect(slot).to_have_value("0")
            expect(out).to_contain_text("已核实际值")
            expect(out).to_contain_text("往返成本不可核，不提供方向建议")
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            page.locator('nav a[href="#day"]').click()
            d = page.get_by_label("本机研究日卡交易日", exact=True)
            with page.expect_response(
                lambda r: "/api/result?" in r.url and "2026-11-27" in r.url and "slot=" not in r.url
            ) as day_reply:
                d.select_option("2026-11-27/AAA")
            daily = day_reply.value.json()["residual_comparison"]
            out.locator("summary").filter(has_text="次日收盘残差候选").click()
            expect(research).to_contain_text("day-residual/1")
            expect(research).to_contain_text(f"{daily['forecast']['error_bps']:.2f} bp")
            expect(research).to_contain_text("事件材料不完整")
            expect(out).to_contain_text("已核实际值")
            expect(out).to_contain_text("2026-11-30")
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            assert not errors, errors
            print(
                w,
                "local journal: pending, day switch, matured minute, reload, daily and next model OK",
                flush=True,
            )
            page.close()
        browser.close()


def serve(driver):
    from test_application import Integration, fill, et, FIRST, LAST
    from datetime import timedelta

    fixture = Integration()
    fixture.setUp()
    try:
        fixture.select()
        fill(fixture.engine)
        last = et(FIRST, "09:38")
        for symbol in ("AAA", "BBB", "CCC"):
            bar = fixture.engine.feed.price(
                symbol, FIRST, (last + timedelta(seconds=2)).isoformat(), end=last.isoformat()
            )
            fixture.engine.feed.put(
                dict(bar, source="another-source", available_at=(last + timedelta(seconds=3)).isoformat())
            )
        fixture.now = et(LAST, "09:32:08")
        fixture.engine.run(through=fixture.now.isoformat())
        before = fixture.b.verify()
        subprocess.run(
            [driver, "-B", str(Path(__file__).resolve()), "--inspect", str(fixture.web.server_port)],
            check=True,
            timeout=90,
        )
        assert before == fixture.b.verify()
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--driver", default=sys.executable)
    parser.add_argument("--inspect", type=int)
    args = parser.parse_args()
    if args.inspect:
        exercise(args.inspect)
    else:
        serve(args.driver)
