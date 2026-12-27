"""Local mock-clock browser: two equities, out-of-order reads, stale writes and display-only ticks."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread, Event
from datetime import datetime, timedelta
import argparse
import subprocess
import json
import os


def serve(driver):
    from test_price_board import setup, snapshot
    from trading_system.runtime import desk
    from trading_system.core import digest, canonical
    from trading_system.runtime.clock import et

    for width in (1360, 390):
        with TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            b, at = setup(home)
            from trading_system.runtime.engine import Engine

            # The first twelve minutes are present. At 09:44 all three feeds cease.
            Engine(b, "2026-11-27", "2026-11-30").run(through=et("2026-11-27", "09:44:09").isoformat())
            old = digest(canonical(b.read("slot", "2026-11-27/1")))
            snapshot(home, "AAA", at)
            snapshot(home, "ZZZ", at, close=75.5)
            clock = home / "test-time"
            clock.write_text(at.isoformat())

            def now():
                return datetime.fromisoformat(clock.read_text())

            sv = desk.server(
                home,
                0,
                mode="fixture",
                clock=now,
                archive=None,
                stopped=Event(),
                notify=Event(),
                runtime=dict(
                    approved_shadow=False,
                    status="ready",
                    workspace="fixture-chart",
                    refreshed_at=et("2026-11-27", "13:00").isoformat(),
                ),
            )
            Thread(target=sv.serve_forever, daemon=True).start()
            try:
                subprocess.run(
                    [
                        driver,
                        "-B",
                        str(Path(__file__).resolve()),
                        "--port",
                        str(sv.server_port),
                        "--width",
                        str(width),
                        "--home",
                        str(home),
                    ],
                    check=True,
                    timeout=180,
                )
            finally:
                sv.shutdown()
                sv.server_close()
                b.close()
            from trading_system.runtime.book import Book

            b = Book(home / "fixture", "fixture", readonly=True)
            try:
                b.verify()
                assert b.latest("selection", now().isoformat())["symbol"] == "AAA"
                assert digest(canonical(b.read("slot", "2026-11-27/1"))) == old
            finally:
                b.close()


def browse(port, width, home):
    from playwright.sync_api import sync_playwright, expect

    expect.set_options(timeout=18000)
    clock = home / "test-time"
    start = datetime.fromisoformat(clock.read_text())

    def advance(t):
        temp = clock.with_suffix(".pending")
        temp.write_text(t.isoformat())
        temp.replace(clock)

    with sync_playwright() as f:
        chrome = f.chromium.launch(channel="chrome", headless=True)
        page = chrome.new_page(viewport=dict(width=width, height=900), locale="zh-CN")
        page.set_default_timeout(18000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        url = f"http://127.0.0.1:{port}"
        # Hold two already received responses, then release them in reverse order.
        page.add_init_script(
            """(()=>{
            const original=window.fetch.bind(window);
            window.waiting=[]; window.delayNext=false;
            window.fetch=async(url,options)=>{
              const delay=String(url).startsWith("/api/desk?")&&window.delayNext;
              if(delay)window.delayNext=false;
              const response=await original(url,options);
              if(delay)await new Promise(resolve=>window.waiting.push(resolve));
              return response;
            };
        })()"""
        )
        for minute in (0, 15, 29):
            advance(start.replace(hour=9, minute=minute, second=59 if minute == 29 else 0))
            with page.expect_response(lambda r: "/api/desk" in r.url) as prepared:
                page.goto(url + "/#live") if not minute else page.reload()
            locked = prepared.value.json()
            assert locked["activated"] and locked["chart"]["phase"] == "before"
            expect(page.locator("#modelPair")).to_contain_text(locked["card"]["version"][:12])
            expect(page.locator("#modelPair")).not_to_contain_text("尚无该交易日")
        advance(start)
        with page.expect_response(lambda r: "/api/desk" in r.url) as initial:
            page.reload()
        data = initial.value.json()
        key = data["live"]["prediction"]["card_version"][:12]
        left = page.locator("#tape")
        right = page.locator("#modelPair")
        expect(left.locator("h2")).to_have_text("AAA")
        expect(left).to_contain_text("形成中")
        expect(left).to_contain_text("75.20")
        expect(right).to_contain_text(key)
        expect(right).to_contain_text("09:34:08")
        first = right.locator("article").first
        forecast = data["live"]["prediction"]
        expect(first).to_contain_text("模型方向")
        expect(first).to_contain_text(f"{forecast['p_up']*100:.1f}%")
        assert first.locator(".driver").count() <= 2
        expect(first).to_contain_text("数据截止")
        expect(first).to_contain_text("成本未知")
        if width < 600:
            left.locator(".mobileJump").click()
            expect(first).to_be_in_viewport()
            first.locator(".mobileJump").click()
            expect(left).to_be_in_viewport()
        first.get_by_role("button", name="查看时格依据 ↓").click()
        assert page.locator("#issueEvidence").evaluate("el=>el.open")
        expect(page.locator("#issueEvidence")).to_have_attribute(
            "data-forecast", forecast["digest"]
        )
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        path = home / "quote-display" / "AAA.json"
        new = json.loads(path.read_bytes())
        new["close"] = 75.4
        path.write_text(json.dumps(new))
        os.utime(path, (start.timestamp(), start.timestamp()))
        page.reload()
        expect(left).to_contain_text("75.40")
        expect(right).to_contain_text(key)

        def defer(n):
            page.evaluate("()=>{window.delayNext=true;reload(true)}")
            page.wait_for_function("n=>window.waiting.length===n", arg=n)

        def choose(symbol):
            page.locator("#change").click()
            page.locator("#setup [name=symbol]").fill(symbol)
            # A brand new ticker must supply its own benchmark group.
            for field, value in (("market", "BBB"), ("sector", "CCC"), ("peers", "DDD,EEE")):
                page.locator(f"#setup [name={field}]").fill(value)
            assert page.locator("#setup").evaluate("form=>form.checkValidity()")
            with page.expect_response(lambda r: "/api/selection" in r.url) as response:
                page.locator("#setup button[type=submit]").click()
            assert response.value.status == 200
            expect(left.locator("h2")).to_have_text(symbol)

        # Simulate another tab editing at the same instant. A poll sees the new
        # revision while the first tab's draft still contains the old choice.
        stale = chrome.new_page(viewport=dict(width=width, height=900), locale="zh-CN")
        stale.goto(url + "/#day")
        expect(stale.locator("#tape h2")).to_have_text("AAA")
        stale.locator("#change").click()
        expect(stale.locator("#setup [name=symbol]")).to_have_value("AAA")
        defer(1)
        choose("ZZZ")
        expect(right).not_to_contain_text(key)
        expect(right).to_contain_text("等待下一次准备")
        expect(page.locator("#issueEvidence")).to_have_count(0)
        expect(page.locator("#body")).to_contain_text("等待下一次准备")
        expect(left).to_contain_text("75.50")
        # A's prior selection base is stale. A late POST cannot win even after restart.
        response = page.request.post(
            url + "/api/selection",
            headers={"X-Desk-Token": data["token"], "X-Selection-Revision": data["selection_revision"]},
            data=data["selection"],
        )
        assert response.status == 409
        assert (
            page.request.post(
                url + "/api/selection", headers={"X-Desk-Token": data["token"]}, data=data["selection"]
            ).status
            == 409
        )
        stale.evaluate("()=>reload(true)")
        stale.wait_for_function("()=>state.selection.symbol==='ZZZ'")
        stale.locator("#setup button[type=submit]").click()
        expect(stale.locator("#error")).to_contain_text("未覆盖")
        stale.close()
        assert page.request.get(url + "/api/desk?view=current").json()["selection"]["symbol"] == "ZZZ"
        defer(2)
        choose("AAA")
        expect(right).to_contain_text(key)
        page.evaluate("()=>{window.waiting.reverse().forEach(f=>f());window.waiting=[];}")
        page.wait_for_timeout(150)
        expect(left.locator("h2")).to_have_text("AAA")
        expect(right).to_contain_text(key)
        left.get_by_role("button", name="日 K", exact=True).click()
        expect(left).to_contain_text("2026-11-25 收盘")
        expect(left).to_contain_text("按分钟更新")
        expect(left).to_contain_text("非逐笔成交")
        expect(left).to_contain_text("历史与当日口径分开显示")
        left.get_by_role("button", name="看历史日 K").click()
        expect(left.locator(".barReading")).not_to_contain_text("未闭")
        left.get_by_role("button", name="返回当日 K 线").click()
        expect(left.locator(".barReading")).to_contain_text("未闭")
        left.get_by_role("button", name="1 分钟", exact=True).click()
        expect(left).to_contain_text("75.40")
        advance(start + timedelta(seconds=17))
        page.reload()
        expect(left).to_contain_text("快照已过时")
        expect(left).not_to_contain_text("75.40")
        expect(right).to_contain_text(key)
        advance(start.replace(minute=36, second=2))
        page.reload()
        expect(right).to_be_visible()
        expect(right.locator("article").first).not_to_contain_text(key)
        expect(left).to_contain_text("09:35 已闭")
        advance(start.replace(minute=44, second=9))
        page.reload()
        expect(right.locator("article").first).to_contain_text("本格停报")
        expect(right.locator(".forecastHero,.driver,.evidenceLink")).to_have_count(0)
        expect(right.locator("article").first).not_to_contain_text("上一格已失效")
        advance(start.replace(hour=13, minute=0, second=0))
        page.reload()
        expect(left).to_contain_text("已收盘")
        expect(left).to_contain_text("早收")
        advance(start + timedelta(days=1))
        page.reload()
        expect(left).to_contain_text("休市")
        assert not errors, errors
        print(
            width,
            "A to B to A, stale write 409, daily and intraday, preview, expiry, early close and weekend OK",
            key,
            flush=True,
        )
        chrome.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--driver")
    ap.add_argument("--width", type=int)
    ap.add_argument("--home", type=Path)
    ap.add_argument("--port", type=int)
    args = ap.parse_args()
    if args.driver:
        serve(args.driver)
    else:
        browse(args.port, args.width, args.home)
