"""Read licensed local trials and past results. Never change a selection or submit a new run."""
import argparse
from pathlib import Path
from math import isclose, log
from urllib.parse import parse_qs, urlsplit
from playwright.sync_api import sync_playwright, expect


def check(page, port, width, output):
    site = f"http://127.0.0.1:{port}/#research"
    wrote, failed = [], []
    page.on("request", lambda r: wrote.append(r.method) if r.method != "GET" else None)
    page.on("pageerror", lambda e: failed.append(str(e)))
    page.set_default_timeout(28000)
    with page.expect_response(lambda r: "/api/desk?" in r.url) as initial:
        page.goto(site)
    data = initial.value.json()
    assert data["mode"] == "local"
    choices = [
        c
        for c in data["research"]["archive"]["companies"]
        if any(x["symbol"] == c["symbol"] for x in data["studies"])
    ]
    assert len(choices) >= 2
    for i, company in enumerate(choices):
        if i:
            page.goto(site)
            page.get_by_label("历史研究方向", exact=True).wait_for()
        symbol = company["symbol"]
        summaries = page.locator("summary").filter(has_text=symbol + " · " + company["detail"]["name"])
        section = summaries.last
        section.click()
        owner = section.locator("..")
        cfg = data["selection"]
        if symbol != cfg["symbol"]:
            owner.get_by_role("button", name="设置为关注股票", exact=True).click()
            form = page.locator("#setup")
            expect(form.locator("[name=symbol]")).to_have_value(symbol)
            if symbol in cfg["peers"]:
                for name in ["market", "sector", "category"]:
                    expect(form.locator("[name=" + name + "]")).to_have_value(cfg[name])
                swapped = [cfg["symbol"] if x == symbol else x for x in cfg["peers"]]
                expect(form.locator("[name=peers]")).to_have_value(", ".join(swapped))
            else:
                for name in ["market", "sector", "peers"]:
                    expect(form.locator("[name=" + name + "]")).to_have_value("")
                assert not form.evaluate("el=>el.checkValidity()")
            page.locator("#cancel").click()
        with page.expect_response(lambda r: r.url.endswith("/api/replay")) as req:
            owner.get_by_role("button", name="按 " + symbol + " 回放", exact=True).click()
        options = req.value.json()
        expect(page.locator("#replaySymbol")).to_have_value(symbol)
        scope = page.locator("#replayScope")
        if symbol in [cfg["symbol"], *cfg["peers"]]:
            expect(scope).to_contain_text("板块 " + cfg["sector"])
        else:
            choice = options["price_list"].get("choices", {}).get(symbol)
            if choice:
                expect(scope).to_contain_text("板块 " + choice["sector"])
                for peer in choice["peers"]:
                    expect(scope).to_contain_text(peer)
                expect(scope).to_contain_text("不运行盘中预测")
            else:
                expect(scope).to_contain_text("无法新建")
                expect(page.locator("#runReplay")).to_be_disabled()
        print(width, symbol, scope.inner_text()[:106], flush=True)
        page.locator("#closeReplay").click()
        root = owner.locator(".company-days")
        pick = root.get_by_label(symbol + " 的历史结果日期", exact=True)
        if i == 0 and width == 390:
            page.route("**/api/desk?run=*", lambda req: req.abort(), times=1)
            root.get_by_role("button", name="按日期核对 " + symbol + " 的结果").click()
            expect(root).to_contain_text("未能核验")
            assert not pick.count() and not root.locator(".stats").count()
            trigger = root.get_by_role("button", name="重读公司结果")
        else:
            trigger = root.get_by_role("button", name="按日期核对 " + symbol + " 的结果")
        with page.expect_response(lambda r: "/api/desk?run=" in r.url) as verify:
            trigger.click()
        rep = verify.value.json()["report"]
        pick.wait_for()
        expect(pick).to_have_value(rep["last"])
        assert pick.locator("option").count() == 14
        for item in rep["days"]:
            pick.select_option(item["day"])
            expect(root).to_contain_text(symbol + " · " + item["day"])
            if item["session"] == "closed":
                expect(root).to_contain_text("休市")
                assert not root.locator("button").count() and not root.locator(".stats").count()
            elif not item["daily"]:
                expect(root).to_contain_text("无可用日卡")
                assert not root.locator(".stats").count()
            else:
                expect(root).to_contain_text(item["card"][:12])
                expect(root).to_contain_text(f"{item['mu_id']:.2f} bp")
                if item.get("actual_id") is not None:
                    expect(root).to_contain_text(f"{item['actual_id']-item['mu_id']:.2f} bp")
            if item["minute_scheduled"] is False and item["session"] != "closed":
                expect(root).to_contain_text("仅安排日线")
                assert not root.get_by_text("查看当日盘中").count()
        observed = [r for r in rep["days"] if r.get("actual_id") is not None]
        selected = observed[0 if width < 500 else -1]
        pick.select_option(selected["day"])
        if i == 0 and output:
            root.screenshot(path=output / f"company-day-{width}.png")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        with page.expect_response(lambda r: "/api/desk?run=" in r.url) as chosen:
            root.get_by_role("button", name="打开当日日卡").click()
        d = chosen.value.json()
        assert (
            d["run"] == rep["run"] and d["day"] == selected["day"] and d["selection"]["symbol"] == symbol
        )
        with page.expect_response(lambda r: "/api/result?" in r.url) as detail:
            page.get_by_role("button", name="查看事后结果与后续模型").click()
        view = detail.value.json()
        assert view["card_version"] == selected["card"] and view["run"] == rep["run"]
        quote = view["prices"]["session"]
        actual = 10000 * log(quote["close"] / quote["open"])
        assert isclose(actual, selected["actual_id"], abs_tol=1e-8)
        expect(page.locator(".outcome").first).to_contain_text(f"{actual-selected['mu_id']:.2f} bp")
        assert parse_qs(urlsplit(page.url).query) == {"study": [d["study_key"]], "day": [selected["day"]]}
        print(
            width,
            symbol,
            selected["day"],
            selected["card"][:12],
            round(actual - selected["mu_id"], 6),
            flush=True,
        )
        closing = view["closing"]
        last = closing["days"][-1]
        entry = closing["inputs"][selected["day"]]
        assert closing["symbol"] == symbol and last["day"] == selected["day"]
        assert entry["snapshot_ref"] == last["snapshot_ref"] and closing["at"] == view["label_cutoff"]
        assert entry["open"] == quote["open"] and entry["close"] == quote["close"]
        assert isclose(last["return_bps"], selected["actual_close"], abs_tol=1e-8)
        assert isclose(last["gap_bps"] + actual, last["return_bps"], abs_tol=1e-8)
        facts = page.locator(".closing-facts").first
        expect(facts).to_contain_text("同一份日线")
        expect(facts).to_contain_text(f"{last['return_bps']:.2f} bp")
        facts.locator("summary").first.click()
        expect(facts).to_contain_text(last["snapshot_ref"][:12])
        expect(facts).to_contain_text(f"{last['close_position']:.1%}")
        if i == 0 and output:
            facts.screenshot(path=output / f"closing-facts-{width}.png")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        unissued = next((x for x in rep["days"] if not x["daily"] and x["session"] != "closed"), None)
        if unissued:
            date = unissued["day"]
            with page.expect_response(lambda r: "/api/desk?run=" in r.url) as navigation:
                page.locator("#day").select_option(date)
            assert navigation.value.json()["day"] == date
            with page.expect_response(lambda r: "/api/result?" in r.url) as prior:
                page.get_by_role("button", name="查看事后收盘行情").click()
            stopped = prior.value.json()
            assert stopped["day"] == date and stopped["status"] == "stopped" and "points" not in stopped
            assert stopped["closing"]["day"] == date and stopped["closing"]["symbol"] == symbol
            expect(facts).to_contain_text("不计入预测成绩")
            expect(facts).to_contain_text(date)
            assert not page.locator(".outcome").count()
            print(width, symbol, date, "observation only", stopped["closing"]["at"], flush=True)
        page.locator("#environment").select_option("")
        page.wait_for_function(
            "s=>state?.mode==='local'&&state.selection.symbol===s", arg=data["selection"]["symbol"]
        )
    page.locator("#openReplay").click()
    page.locator("#runReplay:enabled").wait_for()
    sel = page.locator("#replaySymbol")
    code = next(c["symbol"] for c in choices if c["symbol"] != data["selection"]["symbol"])
    sel.select_option(code)
    date = page.locator("#replayEnd")
    date.fill("2025-01-15")
    expect(page.locator("#reuseReplay")).to_be_hidden()
    end = next(x["last"] for x in data["studies"] if x["symbol"] == code)
    date.fill(end)
    with page.expect_response(lambda r: "/api/desk?run=" in r.url) as saved:
        page.locator("#reuseReplay").click()
    result = saved.value.json()
    assert result["selection"]["symbol"] == code and result["day"] == end
    expect(page.locator("#day")).to_have_value(end)
    assert not wrote and not failed, (wrote, failed)
    print(width, "dialog", code, end, "no POST, no selection change", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8769)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    with sync_playwright() as session:
        browser = session.chromium.launch(channel="chrome", headless=True)
        for w, h in [(1360, 920), (390, 844)]:
            x = browser.new_page(viewport=dict(width=w, height=h), locale="zh-CN")
            try:
                check(x, args.port, w, args.output)
            finally:
                x.close()
        browser.close()
