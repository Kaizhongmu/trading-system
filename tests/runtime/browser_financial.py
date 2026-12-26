"""Trace a later pair through the real local desk, using only fixture issuers and private temporary data."""
import argparse
from pathlib import Path
import subprocess
import sys
from threading import Event, Thread


def inspect(port, active, output, intake):
    from playwright.sync_api import sync_playwright, expect

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        try:
            for width in (1360, 390):
                page = browser.new_page(
                    locale="zh-CN", timezone_id="Asia/Tokyo", viewport=dict(width=width, height=890)
                )
                errors = []
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                page.set_default_timeout(12000)
                if intake:
                    from datetime import datetime

                    page.clock.set_fixed_time(datetime.fromisoformat(intake))
                with page.expect_response(lambda r: "/api/desk?" in r.url) as response:
                    page.goto(f"http://127.0.0.1:{port}/#research")
                data = response.value.json()
                if intake:
                    panel = page.locator(".filing-refresh")
                    event = data["financial_intake"][0]
                    if event["symbol"] == "NEXT":
                        expect(panel).to_contain_text("NEXT")
                        expect(panel).not_to_contain_text("UNIT")
                        expect(panel).not_to_contain_text("此前快照")
                    else:
                        expect(panel).to_contain_text("07:10:00 ET")
                    if event["status"] == "missed":
                        expect(panel).to_contain_text("原定 2026/12/26 " + event["planned"][11:19] + " ET")
                        expect(panel).to_contain_text("本轮漏收")
                        expect(panel).to_contain_text("DEADLINE")
                    elif event["status"] == "no_quarters":
                        expect(panel).to_contain_text("无可核财季")
                        expect(panel).to_contain_text(event["previous"]["version"][:12])
                        expect(panel).not_to_contain_text("未查到此前")
                    elif event.get("first_received_at"):
                        expect(panel).to_contain_text("本版收齐 2026/12/27 07:10:00 ET")
                        expect(panel).to_contain_text(data["financials"][0]["version"][:12])
                        page.locator("summary").filter(has_text="UNIT · SEC 财季原始测算").click()
                        expect(page.locator(".filing-usage")).to_contain_text(
                            "同份文件首次收齐于 2026/12/26 07:10:00 ET"
                        )
                        expect(page.locator(".filing-usage")).to_contain_text(
                            event["replaced_version"][:12]
                        )
                    else:
                        expect(panel).to_contain_text("23:50:00 ET")
                        expect(panel).to_contain_text("SEC_UNAVAILABLE_OR_INVALID")
                        expect(panel).to_contain_text(data["financials"][0]["version"][:12])
                    if data["financials"]:
                        expect(
                            page.locator("summary").filter(has_text="UNIT · SEC 财季原始测算")
                        ).to_contain_text("当前未引用")
                        assert not data["financials"][0]["usage"]
                    else:
                        assert event["status"] == "missed" and event["planned"][11:16] == "07:10"
                    assert len(data["research"]["news"]) == 8
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                    assert not errors, errors
                    if output:
                        panel.screenshot(path=output / f"scheduled-filing-{event['status']}-{width}.png")
                    print(
                        width,
                        "after restart",
                        event["status"],
                        event["symbol"],
                        event.get("planned", "")[11:16],
                        event.get("reason", event.get("quarters")),
                        flush=True,
                    )
                    page.close()
                    continue
                firm = next(x for x in data["research"]["companies"] if x["symbol"] == "UNIT")
                new = data["financials"][0]
                assert new["usage"][0]["profile"] and new["usage"][0]["scored"] == active
                heading = (
                    page.locator("summary").filter(has_text="UNIT · " + firm["detail"]["name"]).first
                )
                heading.click()
                item = heading.locator("..")
                item.locator("summary").filter(has_text=("核对公司财季" if active else "最新财季")).first.click()
                section = item.locator(".company-fiscal")
                expect(section).to_contain_text("48.46 个百分点")
                expect(section).to_contain_text("SEC 快照 " + new["version"][:12])
                if active:
                    expect(section).to_contain_text("此项 4 分")
                else:
                    expect(section).to_contain_text("还未用于评分")
                    expect(item).to_contain_text("冻结为 3 分")
                section.locator("summary").filter(has_text="申报和财务数据到齐时间").first.click()
                clocks = section.locator(".filing-clocks:visible")
                if width < 500:
                    assert clocks.locator(".scroll").evaluate_all(
                        "a=>a.every(x=>x.scrollWidth<=x.clientWidth+1)"
                    )
                for text in ("13:01:00", "13:07:00", "13:25:00", "2025Q4"):
                    expect(clocks).to_contain_text(text)
                assert (
                    clocks.locator("table")
                    .last.locator("tbody tr")
                    .last.locator("td")
                    .all_text_contents()[2]
                    == "28"
                )
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                if output:
                    section.screenshot(path=output / f"financial-{int(active)}-{width}.png")
                heading.click()
                sections = page.locator("summary").filter(has_text="UNIT · SEC 财季原始测算")
                expect(sections).to_have_count(len(data["financials"]))
                for i, sheet in enumerate(data["financials"]):
                    line = sections.nth(i)
                    usage = sheet["usage"][0]
                    expect(line).to_contain_text("当前资料与评分依据" if active else "上期资料" if i else "未用于当前评分")
                    line.click()
                    card = line.locator("..").locator(".filing-usage")
                    expect(card).to_contain_text("公司声明 2026/12/24 13:07:00 ET")
                    if not i:
                        expect(card).to_contain_text("送审 2026/12/24 13:26:00 ET")
                    for code in ("packet", "company_version", "score_version"):
                        if usage[code]:
                            expect(card).to_contain_text(usage[code][:12])
                    expect(card).to_contain_text("13:25:00" if not i else "13:05:00")
                    if width < 500:
                        assert card.locator(":scope > .scroll").evaluate_all(
                            "a=>a.every(x=>x.scrollWidth<=x.clientWidth+1)"
                        )
                    assert "尚未成为评分依据" not in card.inner_text()
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                    if output:
                        card.screenshot(path=output / f"filing-{int(active)}-{i}-{width}.png")
                    line.click()
                if active:
                    with page.expect_response(
                        lambda r: "/api/result?" in r.url and "slot=" not in r.url
                    ) as daily:
                        page.locator('nav a[href="#day"]').click()
                    body = daily.value.json()
                    assert body["basis"]["company"]["score_version"] == firm["score_version"]
                    with page.expect_response(
                        lambda r: "/api/result?" in r.url and "slot=" in r.url
                    ) as slot:
                        page.locator('nav a[href="#live"]').click()
                    point = slot.value.json()
                    assert point["status"] == "mature" and point["slot"] == 0
                    assert (
                        point["basis"] == body["basis"] and point["card_version"] == body["card_version"]
                    )
                    page.locator(".outcome summary").filter(has_text="当日公司评分与先验依据").first.click()
                    expect(page.locator(".linked-scores")).to_contain_text("第 3 / 6 名")
                assert not errors, errors
                print(
                    width,
                    "scheduled" if active else "preview",
                    firm["score_version"][:12],
                    firm["total"],
                    body["card_version"][:12] if active else "new filing plus frozen score",
                    flush=True,
                )
                page.close()
        finally:
            browser.close()


def serve(driver, output):
    from test_financials import FinancialPackets, desk
    from test_company_handoff import et, lab, day

    case = FinancialPackets()
    case.setUp()
    try:
        engine, _ = case.revised_company()
        for active, intake in (
            (False, None),
            (True, None),
            (False, "fail_night"),
            (False, "missed"),
            (False, "first_missed"),
            (False, "switched"),
            (False, "empty"),
            (False, "recovered"),
        ):
            if intake:
                source = FinancialPackets()
                source.setUp()
                case.addCleanup(source.doCleanups)
            else:
                source = case
            now = (
                source.scheduled_company(**{intake: True})
                if intake
                else et(day, "09:38:08")
                if active
                else et(lab.DAY, "13:31")
            )
            if active:
                engine.run(through=now.isoformat())
            web = desk.server(
                source.home,
                0,
                mode="local" if intake else "fixture",
                archive=source.home / "empty" if intake else None,
                clock=lambda: now,
                stopped=Event(),
                notify=Event(),
                runtime=dict(status="ready", refreshed_at=now.isoformat()),
            )
            Thread(target=web.serve_forever, daemon=True).start()
            try:
                cmd = [driver, "-B", str(Path(__file__).resolve()), "--inspect", str(web.server_port)]
                if active:
                    cmd.append("--active")
                if intake:
                    cmd.extend(["--intake", now.isoformat()])
                if output:
                    cmd += ["--output", str(output)]
                subprocess.run(cmd, check=True, timeout=90)
            finally:
                web.shutdown()
                web.server_close()
        case.b.verify()
    finally:
        case.doCleanups()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--inspect", type=int)
    parser.add_argument("--active", action="store_true")
    parser.add_argument("--intake")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--driver", default=sys.executable)
    args = parser.parse_args()
    if args.inspect:
        inspect(args.inspect, args.active, args.output, args.intake)
    else:
        serve(args.driver, args.output)
