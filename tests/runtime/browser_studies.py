"""Read-only check of dated, settled, locally saved studies in a private test workspace."""
from argparse import ArgumentParser
from math import log, isclose
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
from playwright.sync_api import sync_playwright, expect


def inspect_saved(page, port, output, width):
    site = f"http://127.0.0.1:{port}/"
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.goto(site + "#day")
    pick = page.get_by_label("按股票查回放", exact=True)
    pick.wait_for()
    initial = page.evaluate("()=>state.selection.symbol")
    choices = pick.locator("option").evaluate_all("xs=>xs.map(x=>x.value).filter(Boolean)")
    assert len(choices) == len(set(choices)) >= 2
    assert initial in choices
    for symbol in choices:
        with page.expect_response(lambda r: "/api/desk?run=" in r.url) as view:
            pick.select_option(symbol)
        data = view.value.json()
        assert data["selection"]["symbol"] == symbol
        assert data["mode"] == "replay"
        ids = [x for x in data["studies"] if x["symbol"] == symbol]
        recent = max(ids, key=lambda v: v["last"])
        assert data["run"] == recent["run"]
        daily = bool(data.get("price_study"))
        assert bool(recent.get("daily_only")) == daily
        for menu in (pick, page.locator("#environment")):
            assert ("仅日线" in menu.locator("option:checked").inner_text()) == daily
        expect(page.locator("#day")).to_have_value(recent["last"])
        check = page.get_by_role("button", name="查看事后结果与后续模型")
        with page.expect_response(lambda r: "/api/result?" in r.url) as response:
            check.click()
        row = response.value.json()
        assert row["run"] == data["run"] and row["day"] == data["day"]
        assert row["symbol"] == symbol and row["status"] == "mature"
        result = page.locator(".outcome").first
        version = row["card_version"][:12]
        expect(result).to_contain_text(version)
        quote = row["prices"]["session"]
        actual = 10000 * log(quote["close"] / quote["open"])
        point = next(p for p in row["points"] if p["target"] == "intraday")
        error = actual - point["model"]["mean_bps"]
        assert isclose(error, point["model"]["error_bps"], abs_tol=1e-8)
        expect(result).to_contain_text(f"{error:.2f} bp")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        link = urlsplit(page.url)
        q = parse_qs(link.query)
        assert q == {"study": [data["study_key"]], "day": [data["day"]]}
        assert link.fragment == "day" and data["run"] not in link.query
        print(
            width,
            symbol,
            data["day"],
            version,
            data["run"][-6:],
            data["study_key"],
            round(error, 4),
            flush=True,
        )
        if output and symbol == choices[-1]:
            page.screenshot(path=str(output / f"study-day{width}.png"))
        if daily:
            page.locator('nav a[href="#live"]').click()
            page.get_by_text(symbol + " · 本次未运行盘中预测", exact=True).wait_for()
            expect(page.get_by_label("查看时格", exact=True)).to_have_count(0)
            page.get_by_role("button", name="查看每日跟踪").click()
            check.wait_for()
            expect(pick).to_have_value(symbol)
            assert parse_qs(urlsplit(page.url).query) == q
        if symbol == choices[0]:
            selected = page.locator("#day")
            with page.expect_response(lambda r: "/api/desk?run=" in r.url):
                selected.select_option(index=1)
            page.wait_for_function("d=>state?.day&&state.day!==d", arg=data["day"])
            chosen = selected.input_value()
            with page.expect_response(lambda r: "/api/desk?study=" in r.url) as restored:
                page.reload()
            assert restored.value.json()["day"] == chosen
            expect(pick).to_have_value(symbol)
            expect(selected).to_have_value(chosen)
            check.wait_for()
            check.click()
            expect(result).to_contain_text(chosen)
            page.locator('nav a[href="#report"]').click()
            page.get_by_label("评估目标").wait_for()
            page.reload()
            page.get_by_label("评估目标").wait_for()
            expect(page.locator("#environment")).to_have_value(data["run"])
            page.locator('nav a[href="#day"]').click()
            expect(selected).to_have_value(chosen)
            pick.select_option(choices[1])
            page.wait_for_function(
                "s=>state?.mode==='replay'&&state.selection.symbol===s", arg=choices[1]
            )
            expect(selected).to_have_value(chosen)
            page.reload()
            expect(pick).to_have_value(choices[1])
            expect(selected).to_have_value(chosen)
            if output:
                page.screenshot(path=str(output / f"study-picker{width}.png"))
        page.locator("#environment").select_option("")
        page.wait_for_function("s=>state?.mode==='local'&&state?.selection.symbol===s", arg=initial)
        assert not urlsplit(page.url).query
    # Back from a stock shortcut needs to restore the initial local page,
    # which carries neither a query nor a custom history state.
    page.goto(site + "#research")
    page.wait_for_function("()=>!reading&&page==='research'&&state?.mode==='local'")
    pick.select_option(choices[-1])
    page.wait_for_function(
        "s=>!reading&&state?.mode==='replay'&&state.selection.symbol===s&&page==='day'", arg=choices[-1]
    )
    page.go_back()
    page.wait_for_function(
        "s=>!reading&&state?.mode==='local'&&page==='research'&&state.selection.symbol===s", arg=initial
    )
    assert not urlsplit(page.url).query and urlsplit(page.url).fragment == "research"
    page.go_forward()
    page.wait_for_function(
        "s=>!reading&&state?.mode==='replay'&&state.selection.symbol===s&&page==='day'", arg=choices[-1]
    )
    page.goto(site + "?study=" + "0" * 24 + "&day=2026-11-30#day")
    page.get_by_text("该回放暂时未能核验", exact=False).first.wait_for()
    assert not page.locator(".outcome").count()
    page.get_by_role("button", name="回到本机研究").click()
    page.wait_for_function("s=>state?.mode==='local'&&state.selection.symbol===s", arg=initial)
    assert not urlsplit(page.url).query
    assert not errors, errors


if __name__ == "__main__":
    ap = ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--output", type=Path)
    args = ap.parse_args()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        for w in (1360, 390):
            page = browser.new_page(viewport={"width": w, "height": 875}, locale="zh-CN")
            page.set_default_timeout(18000)
            inspect_saved(page, args.port, args.output, w)
            page.close()
        browser.close()
