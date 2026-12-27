"""One disposable product ledger, two viewport widths, no live service or external calls."""
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import argparse
import subprocess


def serve(driver):
    from smoke_product import NEXT, first, day, new, from_reviewed_index, lab, market, evidence
    from trading_system.runtime import desk, service, workspace
    from trading_system.runtime.clock import et
    from trading_system.runtime.engine import Engine
    from trading_system.runtime.book import Book
    from trading_system.core import digest, canonical

    with TemporaryDirectory() as directory:
        home = Path(directory).resolve()
        clock = home / "fixture-time"
        clock.write_text(lab.clock("13:00"))
        book = from_reviewed_index(home, alerts=True).b
        try:
            engine = Engine(book, first, NEXT)
            book.select(lab.clock("17:00"), **new)
            service.preview(engine, new, lab.clock("17:01"))
            market(engine)
            book_time = et(day, "16:05").isoformat()
            engine.feed.put(
                dict(kind="learning", fixture=True, record=evidence(), available_at=book_time)
            )
            engine.run(through=et(NEXT, "09:34:08").isoformat())
            saved = digest(canonical(book.read("slot", day + "/0")))
            book.verify()
        finally:
            book.close()
        workspace.replay(
            home,
            "flow-example",
            settings=new,
            start="2026-11-28",
            end="2026-11-28",
            as_of=et("2026-11-30", "17:00").isoformat(),
            publish=False,
        )
        server = desk.server(
            home,
            0,
            mode="fixture",
            archive=None,
            stopped=Event(),
            notify=Event(),
            clock=lambda: datetime.fromisoformat(clock.read_text()),
            runtime=dict(status="ready", workspace="flow-example"),
        )
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            subprocess.run(
                [
                    driver,
                    "-B",
                    str(Path(__file__).resolve()),
                    "--port",
                    str(server.server_port),
                    "--home",
                    str(home),
                ],
                check=True,
                timeout=180,
            )
        finally:
            server.shutdown()
            server.server_close()
        check = Book(home / "fixture", "fixture", readonly=True)
        try:
            check.verify()
            assert saved == digest(canonical(check.read("slot", day + "/0")))
        finally:
            check.close()


def browse(port, home):
    from playwright.sync_api import sync_playwright, expect

    clock = home / "fixture-time"
    url = f"http://127.0.0.1:{port}"
    expect.set_options(timeout=12000)
    errors = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport=dict(width=1360, height=930), locale="zh-CN")
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.add_init_script(
            """(() => {
          const get = window.fetch.bind(window); window.pending = [];
          window.fetch = async (url, options) => {
            const hold = window.hold && String(url).startsWith('/api/desk?');
            if (hold) window.hold = false;
            const response = await get(url, options);
            if (hold) await new Promise(resolve => window.pending.push(resolve));
            return response;
          };
        })()"""
        )
        root = page.locator("#agentFlow")
        agent = root.locator("[data-node=agent3]")
        trace = root.locator(".af-receipt")

        def tick(stamp, auto=False):
            pending = clock.with_suffix(".pending")
            pending.write_text(stamp + "-05:00")
            pending.replace(clock)
            if not auto:
                page.evaluate("() => reload(true)")
            page.wait_for_function("at => state?.as_of.startsWith(at)", arg=stamp, timeout=12000)
            expect(root).to_have_attribute("data-status", "current")
            return page.evaluate("state.agent_flow")

        def sized(width):
            page.set_viewport_size(dict(width=width, height=930))
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert page.evaluate(
                """() => {
              const rect = id => document.getElementById(id).getBoundingClientRect();
              return rect("agentFlow").bottom <= rect("deskLayout").top;
            }"""
            )

        def defer():
            page.evaluate("()=>{window.hold=true; reload(true)}")
            page.wait_for_function("()=>window.pending.length===1")

        def release():
            page.evaluate("()=>window.pending.pop()()")
            page.wait_for_timeout(130)

        def choose(symbol):
            page.locator("#change").click()
            page.locator("#setup [name=symbol]").fill(symbol)
            for name, value in (("market", "MKT"), ("sector", "SECT"), ("peers", "OTHERA,OTHERB")):
                page.locator(f"#setup [name={name}]").fill(value)
            page.locator("#setup button[type=submit]").click()
            expect(root).to_have_attribute("data-symbol", symbol)

        page.goto(url)
        expect(root).to_be_visible()
        expect(root).to_have_attribute("data-symbol", "UNIT")
        expect(root.locator(".af-detail")).to_have_count(0)
        root.locator(".af-toggle").click()
        expect(agent).to_have_attribute("data-state", "waiting")
        tick("2026-12-24T13:11:00", auto=True)
        expect(agent).to_have_attribute("data-state", "review")
        agent.click()
        expect(trace).to_contain_text("等待")
        tick("2026-12-24T13:17:00")
        expect(agent).to_have_attribute("data-state", "delivered")
        edge = root.locator('[data-edge="agent3>check"]')
        expect(edge).to_have_attribute("data-state", "delivered")
        edge.click()
        expect(trace).to_contain_text("复核通过")
        expect(root.locator('[data-edge="check>part1"]')).to_have_attribute("data-state", "missing")
        at = tick("2026-12-28T09:32:08")
        expect(root.locator('[data-edge="check>part1"]')).to_have_attribute("data-state", "delivered")
        expect(root.locator('[data-edge="part1>part2"]')).to_have_attribute("data-state", "delivered")
        expect(root.locator('[data-edge="part2>evaluation"]')).to_have_attribute("data-state", "missing")
        point = next(n["output"] for n in at["nodes"] if n["id"] == "part2")
        assert point
        root.locator("[data-node=part2]").click()
        expect(trace).to_contain_text(point)
        settled = tick("2026-12-28T09:38:08")
        expect(root.locator('[data-edge="part2>evaluation"]')).to_have_attribute(
            "data-state", "delivered"
        )
        sized(390)
        root.locator(".af-fold").click()
        expect(root.locator(".af-events")).to_have_count(0)
        expect(root).to_contain_text(settled["events"][0]["text"])
        root.locator(".af-fold").click()
        page.reload()
        expect(root).to_have_attribute("data-status", "current")
        assert page.evaluate("state.agent_flow") == settled
        assert page.evaluate("location.hash") == ""
        print("Home: waiting / review / delivery / prior / issue / maturity / reload OK", flush=True)

        page.locator('nav a[href="#live"]').click()
        expect(page.locator("#tape")).to_be_visible()
        expect(page.locator("#modelPair")).to_be_visible()
        for width in (390, 1360):
            sized(width)
        page.context.set_offline(True)
        expect(root).to_contain_text("连接中断")
        expect(root).to_contain_text("最后确认")
        expect(root.locator("[data-event]")).to_have_count(0)
        page.context.set_offline(False)
        page.evaluate("()=>reload(true)")
        expect(root).to_have_attribute("data-status", "current")
        defer()
        page.locator("#environment").select_option("flow-example")
        expect(root).to_have_attribute("data-status", "history")
        release()
        expect(root).to_have_attribute("data-mode", "replay")
        expect(root).to_contain_text("回放")
        expect(root).to_have_attribute("data-day", "2026-11-28")
        assert page.evaluate("state?.report?.run") == "flow-example"
        root.locator(".af-toggle").click()
        expect(root.locator("[data-state=running]")).to_have_count(0)
        trace.locator("a").click()
        page.wait_for_function("()=>location.hash==='#log' && state?.mode==='replay'")
        expect(root).to_have_attribute("data-mode", "replay")
        page.locator("#environment").select_option("")
        expect(root).to_have_attribute("data-status", "current")
        page.locator('nav a[href="#live"]').click()
        expect(page.locator("#modelPair")).to_be_visible()
        train = tick("2026-12-29T09:32:08")
        assert next(n for n in train["nodes"] if n["id"] == "training")["reason"] == "预热样本不足"
        assert next(n for n in train["nodes"] if n["id"] == "review")["state"] == "waiting"
        tick("2026-12-29T09:34:08")
        if not root.locator(".af-detail").count():
            root.locator(".af-toggle").click()
        expect(root.locator("[data-node=part2]")).to_have_attribute("data-state", "blocked")
        defer()
        choose("ZZZ")
        release()
        expect(root).to_have_attribute("data-symbol", "ZZZ")
        expect(root).not_to_contain_text(point)
        expect(page.locator("#body")).to_contain_text("等待下一次准备")
        defer()
        choose("UNIT")
        release()
        expect(root).to_have_attribute("data-symbol", "UNIT")
        assert not errors, errors
        print("390/1360: chart clearance, disconnect, replay, log, withheld, A-B-A delayed reads OK")
        browser.close()


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--driver")
    cli.add_argument("--port", type=int)
    cli.add_argument("--home", type=Path)
    args = cli.parse_args()
    if args.driver:
        serve(args.driver)
    else:
        browse(args.port, args.home)
