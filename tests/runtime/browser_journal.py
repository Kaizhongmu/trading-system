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
            expect(research).to_contain_text("闭合历史不足六分钟")
            expect(research.locator("tbody tr")).to_have_count(2)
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
            with page.expect_response(
                lambda r: "/api/result?" in r.url and "slot=2" in r.url
            ) as window_reply:
                slot.select_option("2")
            paired = window_reply.value.json()["residual_comparison"]["alternative"]
            assert paired["slots"] == 3 and paired["window_start"].endswith("09:30:00-05:00")
            expect(research).to_contain_text("SV136-W6")
            toggle = out.locator("summary").filter(has_text="未来六分钟残差候选")
            if not research.is_visible():
                toggle.click()
            expect(research).to_be_visible()
            expect(research).to_contain_text("09:30:00 至 09:36:00")
            expect(research.locator("tbody tr")).to_have_count(3)
            window = research.locator("tbody tr").last
            expect(window).to_contain_text(f"{paired['forecast']['p_up'] * 100:.2f}%")
            expect(window).to_contain_text(f"{paired['forecast']['error_bps']:.2f} bp")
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
            expect(research).to_contain_text("day-segments/1")
            expect(research).not_to_contain_text("SV136-W6")
            expect(research).to_contain_text("分别保留历史均值")
            expected = daily["alternative"]["forecast"]
            expect(research.locator("tbody tr").last).to_contain_text(f"{expected['error_bps']:.2f} bp")
            expect(research).to_contain_text(f"{daily['forecast']['error_bps']:.2f} bp")
            expect(research).to_contain_text("事件材料不完整")
            expect(out).to_contain_text("已核实际值")
            expect(out).to_contain_text("2026-11-30")
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            page.locator('nav a[href="#report"]').click()
            runs = page.locator("#environment")
            expect(runs.locator('option[value="catalog"]')).to_have_count(1)
            with page.expect_response(
                lambda r: "/api/desk?" in r.url and "run=catalog" in r.url
            ) as summary:
                runs.select_option("catalog")
            scores = summary.value.json()["report"]["accuracy"]
            page.locator("summary").filter(has_text="隔离研究 · 残差候选").click()
            comparisons = page.locator(".matched-candidates")
            expect(comparisons).to_have_count(2)
            expect(comparisons.first).to_contain_text("day-segments/1")
            expect(comparisons.last).to_contain_text("SV136-W6")
            expect(comparisons.last).to_contain_text("6 / 6 / 4")
            expect(comparisons.last).to_contain_text("闭合历史不足六分钟 2")
            loss = scores["six_minutes"]["window_comparison"]["brier"]["alternative"]
            expect(comparisons.last).to_contain_text(f"{loss:.6f}")
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            assert not errors, errors
            print(
                w,
                "pending, matured minute, reload, next day, three-way sealed replay scores OK",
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
        # Add one tiny sealed bar-clock study, never the default journal.
        from test_bar_clock import ArchivedClock, workspace

        case = ArchivedClock()
        case.setUp()
        try:
            ref = case.catalog()
            workspace.replay(case.home, "catalog", bar_study=ref, publish=False, **case.kw)
            (case.home / "replays").rename(fixture.home / "replays")
        finally:
            case.doCleanups()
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
