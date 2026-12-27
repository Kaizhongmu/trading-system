"""Exercise company weights, saved choices, daily prior and intraday use in a private fixture."""
import argparse
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread


def exercise(port, width, output, settle, neutral, on_receipt):
    from playwright.sync_api import sync_playwright, expect

    with sync_playwright() as client:
        chrome = client.chromium.launch(channel="chrome", headless=True)
        page = chrome.new_page(
            viewport=dict(width=width, height=920 if width > 500 else 844), locale="zh-CN"
        )
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.set_default_timeout(25000)
        try:
            with page.expect_response(lambda r: "/api/desk?" in r.url) as response:
                page.goto(f"http://127.0.0.1:{port}/#research")
            initial = response.value.json()["research"]
            assert initial["rank"] == 6 and initial["score"] == 3.15, initial["rank"]
            firm = next(c for c in initial["companies"] if c["symbol"] == "UNIT")
            card = page.locator("summary").filter(has_text="UNIT · " + firm["detail"]["name"]).first
            card.click()
            item = card.locator("..")
            if not settle and not neutral:
                assert initial["assessment_at"][11:16] == "13:09"
                assert initial["score_at"][11:16] == "14:01" and firm["score_at"] == initial["score_at"]
                expect(item).to_contain_text("14:01:00 ET")
                peers = item.locator(".company-peers")
                expect(peers).to_contain_text("同业中位数 6.00 · 相差 -3.00 倍")
                expect(peers).to_contain_text("可比 5 家")
                item.locator("summary").filter(has_text="第三方观点 · 2 项").click()
                rating = item.locator(".claim-analyst")
                expect(rating).to_contain_text("缺平均目标价")
                expect(rating).to_contain_text("62.5%")
                expect(rating).to_contain_text("观察日 2026-12-24")
                assert "指引" not in rating.inner_text()
                valuation = item.locator(".claim-valuation")
                expect(valuation).to_contain_text("TTM / EPS growth 3Y")
                assert valuation.locator("tbody td").all_text_contents() == ["3", "11", "1.1"]
                rating.locator("summary").filter(has_text="核对引用原件").first.click()
                expect(rating).to_contain_text("Earnings release UNIT")
                if output:
                    peers.screenshot(path=output / f"company-peers-{width}.png")
                    rating.screenshot(path=output / f"company-rating-{width}.png")
                reading = page.locator(".direction-reading").first
                reading.locator("..").locator(":scope > summary").click()
                for text in ("预期窗口 five", "失效条件", "counter", "13:09:00 ET", "Earnings release UNIT"):
                    expect(reading).to_contain_text(text)
                assert reading.locator(":scope > details").count() == 3
                if output:
                    reading.screenshot(path=output / f"first-direction-{width}.png")
            item.get_by_text("核对公司财季 · 4 季", exact=True).click()
            period = item.locator(".company-fiscal")
            expect(period.locator("table").first.locator("tbody tr")).to_have_count(4)
            expect(period).to_contain_text(f"{firm['detail']['financials']['rule40']:.2f} 个百分点")
            expect(period).to_contain_text(f"贡献 {firm['contributions']['rule40']:.4f} 分")
            card.click()
            page.locator("#change").click()
            row = page.locator("#trial tr").filter(has_text="UNIT")
            expect(row).to_contain_text("3.15")
            controls = page.locator("#weights input")
            assert controls.count() == 6
            for field in controls.all():
                field.fill("100" if field.get_attribute("name") == "barrier" else "0")
            expect(row).to_contain_text("5.00")
            assert row.locator("td").all_text_contents() == ["UNIT", "1", "5.00"]
            with page.expect_response(lambda r: "/api/selection" in r.url) as saved:
                page.locator("#setup [type=submit]").click()
            assert saved.value.ok and saved.value.json()["settings"]["weights"]["barrier"] == 100
            with page.expect_response(
                lambda r: "/api/desk?" in r.url and r.ok and r.json()["activated"], timeout=60000
            ) as updated:
                pass
            assert updated.value.json()["research"]["rank"] == 1
            with page.expect_response(
                lambda r: "/api/result?" in r.url and "slot=" not in r.url
            ) as response:
                page.locator('nav a[href="#day"]').click()
            daily = response.value.json()
            assert (
                daily["downstream"]["count"] == (5 if on_receipt else 4)
                and daily["basis"]["coefficient_inputs"]["multiplier"] == 1.2
            )
            card = daily["card_version"]
            ledger = page.locator(".event-ledger")
            expect(ledger).to_be_visible()
            (entry,) = updated.value.json()["research"]["event_status"]["rows"]
            assert entry["status"] == "eligible" and entry["receipt"]["card"] == card
            assert entry["receipt"]["input"] == daily["basis"]["tracked_events"][0]["version"]
            heading = ledger.locator("summary").filter(has_text=entry["event_id"][:12]).first
            heading.click()
            expect(ledger.locator(".event-entry")).to_be_visible()
            expect(ledger).to_contain_text("已启用日卡 " + card[:12])
            expect(ledger).to_contain_text("事件输入 " + entry["receipt"]["input"][:12])
            if not settle and not neutral:
                observation = page.locator('.observation[data-symbol="UNIT"]')
                notes = observation.locator(".company-checks")
                for line in (
                    "demand < 8 unit",
                    "实测 6 unit",
                    "保留依据可知 2026/12/24 13:24:00 ET",
                    "同日撤件后判定 2026/12/24 13:39:00 ET",
                    "公司重评任务",
                    "实测 15 unit",
                    "未触发",
                    "缺少合格观测 · 待核",
                    "指标补核任务",
                    "当期依据失效 · 待核",
                    "13:39:00 ET · 当期原值已撤下",
                ):
                    expect(notes).to_contain_text(line)
                assert notes.locator(".rule-check").count() == 4
                assert "实测 66" not in notes.inner_text()
                notes.locator("summary").first.click()
                expect(notes).to_contain_text("Earnings release UNIT")
                plans = observation.locator(".company-plans")
                expect(plans).to_contain_text("宏观 · 重大 · 已取消 · 不采用")
                expect(plans).to_contain_text("日卡 " + card[:12] + " 含期权到期标记")
                if output:
                    notes.screenshot(path=output / f"rule-checks-{width}.png")
                    plans.screenshot(path=output / f"plan-checks-{width}.png")
                expect(ledger).to_contain_text("收益增量留空")
                expect(ledger).to_contain_text("Earnings release UNIT")
                assert len(initial["trends"]) == 1
                assert len(initial["companies"]) == 6
            if output:
                ledger.screenshot(path=output / f"event-decision-{width}.png")
            heading.click()
            if settle:
                if on_receipt:
                    assert daily["downstream"]["stopped"] == 187, daily["downstream"]
                    assert "09:40:00" in daily["downstream"]["last"]
                assert daily["event_results"][0]["status"] == "mature" and daily["status"] == "mature"
                assert abs(daily["event_results"][0]["id_bps"] - 23.7613985979) < 1e-8
            else:
                assert (
                    daily["event_results"][0]["reason"] == "BEFORE_CLOSE" and daily["status"] == "pending"
                )
            for context in ("day", "live", "reload"):
                if context != "day":
                    # A poll from the previous document may finish while Chrome
                    # navigates. Only examine a query sent by the next document.
                    fresh = []

                    def capture(request):
                        if request.is_navigation_request() and request.frame == page.main_frame:
                            fresh.clear()
                            fresh.append(request)
                        elif fresh and "/api/result?" in request.url:
                            fresh.append(request)

                    if context == "reload":
                        page.on("request", capture)
                    try:
                        with page.expect_response(
                            lambda r: "/api/result?" in r.url
                            and "slot=" in r.url
                            and (context == "live" or r.request in fresh)
                        ) as slot:
                            if context == "live":
                                page.locator('nav a[href="#live"]').click()
                            else:
                                page.reload()
                        body = slot.value.json()
                    finally:
                        if context == "reload":
                            page.remove_listener("request", capture)
                    if context == "live" and body["slot"] != 0:
                        assert settle and body["slot"] == 1
                        assert body["status"] == "mature"
                        if not on_receipt:
                            assert body["label_cutoff"] != body["label_at"]
                        with page.expect_response(
                            lambda r: "/api/result?" in r.url and "slot=0" in r.url
                        ) as slot:
                            page.get_by_label("本机研究时格时间", exact=True).select_option("0")
                        body = slot.value.json()
                    assert body["slot"] == 0 and body["event_results"] == daily["event_results"]
                    assert body["status"] == "mature" and body["card_version"] == card
                    assert body["basis"] == daily["basis"]
                view = page.locator(".outcome")
                view.locator("summary").filter(has_text="当日公司评分与先验依据").first.click()
                area = view.locator(".linked-scores")
                expect(area).to_be_visible()
                for value in (
                    "第 1 / 6 名",
                    "精度倍率 1.2000",
                    ("中性" if neutral else "冷启动衰减" if settle else "缺少获准幅度"),
                    "同业 OTHERA",
                    "技术壁垒",
                    "100.00%",
                ):
                    expect(area).to_contain_text(value)
                if neutral:
                    assert daily["basis"]["events"] == []
                    assert len(daily["event_windows"]) == 6
                    area.locator(".event-windows summary").first.click()
                    labels = area.locator(".event-followup")
                    expect(labels).to_contain_text("中性事件保留实际反应")
                    expect(labels).to_contain_text("2027-01-12")
                    windows = labels.locator("table").first.locator("tbody tr")
                    expect(windows).to_have_count(6)
                    assert windows.locator("td:first-child").all_text_contents() == [
                        "D+" + str(i) for i in (0, 1, 2, 3, 5, 10)
                    ]
                    calculations = labels.locator(".event-calculation")
                    expect(calculations).to_have_count(1 if settle else 0)
                    if settle:
                        expect(windows.first).to_contain_text("23.76 bp")
                        labels.locator("summary").filter(has_text="核对日内残差").click()
                        expect(calculations).to_be_visible()
                        for index in (0, 1):
                            expect(
                                calculations.locator("table").nth(index).locator("tbody tr")
                            ).to_have_count(3)
                        for role in ("个股 · UNIT", "市场 · MKT", "板块 · SECT"):
                            expect(calculations).to_contain_text(role)
                        if context == "live":
                            calculations.scroll_into_view_if_needed()
                            before = page.evaluate("scrollY")
                            with page.expect_response(
                                lambda r: "/api/result?" in r.url and "slot=0" in r.url, timeout=14000
                            ) as tick:
                                pass
                            assert tick.value.json()["card_version"] == card
                            expect(calculations).to_be_visible()
                            assert abs(page.evaluate("scrollY") - before) < 100
                            labels.locator("summary").filter(has_text="核对日内残差").click()
                            expect(calculations).not_to_be_visible()
                    if output:
                        labels.scroll_into_view_if_needed()
                        page.screenshot(path=str(output / f"neutral{context}{width}.png"))
                expected_close = ("23.76 bp", "391.37 bp", "已成熟")
                if not neutral:
                    expected_close += ("0.90 bp",)
                for expected in expected_close if settle else ("尚未收盘",):
                    expect(area).to_contain_text(expected)
                if settle and context == "day":
                    if on_receipt:
                        assert daily["prices"]["session"]["adjustment"] == "adjusted"
                        assert daily["prices"]["session"]["close"] == 110.9
                        expect(view).to_contain_text("16:17:43")
                        assert "16:17:43.321" in daily["label_at"] and daily["training"] is None
                    else:
                        expect(view).to_contain_text("398 毫秒后登记")
                expect(view).to_contain_text(card[:12])
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                if output:
                    area.scroll_into_view_if_needed()
                    page.screenshot(path=str(output / f"rank{context}{width}{int(settle)}.png"))
            assert not errors, errors
            print(
                width,
                "6 -> 1, 3.15 -> 5.00, precision 1.2, daily and first mature slot",
                card[:12],
                flush=True,
            )
        except Exception:
            print("page errors", errors, page.locator("body").inner_text()[:500], flush=True)
            raise
        finally:
            chrome.close()


def serve(driver, output, settle, neutral, on_receipt):
    from test_company_handoff import prepared, scheduled, day, lab, et, desk, close_and_settle

    from test_company_handoff import from_reviewed_index

    for width in (1360, 390):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            e = (
                prepared(root, amplitude=settle, neutral=neutral)
                if settle or neutral
                else from_reviewed_index(root, comparisons=True, alerts=True)
            )
            arrived = Event()
            now = et(lab.DAY, "17:00")
            status = dict(status="ready", refreshed_at=lab.clock("14:01"))
            web = desk.server(
                root,
                0,
                mode="fixture",
                archive=None,
                clock=lambda: now,
                stopped=Event(),
                notify=arrived,
                runtime=status,
            )
            Thread(target=web.serve_forever, daemon=True).start()
            cmd = [
                driver,
                "-B",
                str(Path(__file__).resolve()),
                "--inspect",
                str(web.server_port),
                "--width",
                str(width),
            ]
            if settle:
                cmd += ["--settle"]
            if neutral:
                cmd += ["--neutral"]
            if on_receipt:
                cmd += ["--on-receipt"]
            if output:
                cmd += ["--output", str(output)]
            child = subprocess.Popen(cmd)
            try:
                for _ in range(90):
                    if arrived.wait(0.5) or child.poll() is not None:
                        break
                assert arrived.is_set(), "no posted weight change"
                settings = e.b.latest("selection", now.isoformat())
                preview = scheduled(e, settings)
                assert preview["research"]["rank"] == 1
                if on_receipt:
                    from test_company_handoff import add_closes

                    from test_close_prices import raw_close

                    cutoff = et(day, "16:17:43.321")
                    raw_close(e, et(day, "16:00:17.100"))
                    add_closes(e, available=cutoff.isoformat())
                    e.run(through=cutoff.isoformat())
                    now = cutoff
                else:
                    now = close_and_settle(e, settings, delayed=True) if settle else et(day, "09:38:08")
                status["refreshed_at"] = now.isoformat()
                assert child.wait(timeout=100) == 0
                e.b.verify()
            finally:
                if child.poll() is None:
                    child.terminate()
                    child.wait()
                web.shutdown()
                web.server_close()
                e.b.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--inspect", type=int)
    parser.add_argument("--width", type=int)
    parser.add_argument("--settle", action="store_true")
    parser.add_argument("--neutral", action="store_true")
    parser.add_argument("--on-receipt", action="store_true")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--driver", default=sys.executable)
    args = parser.parse_args()
    if args.inspect:
        exercise(
            args.inspect,
            args.width,
            args.output,
            args.settle or args.on_receipt,
            args.neutral,
            args.on_receipt,
        )
    else:
        serve(args.driver, args.output, args.settle or args.on_receipt, args.neutral, args.on_receipt)
