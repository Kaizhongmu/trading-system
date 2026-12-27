"""Two synthetic sales on one live daily candle, using the real loopback desk and a controlled clock."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread


def serve(driver, prior=False, screenshot=None):
    from test_price_board import setup
    from test_application import FIRST, SETTINGS
    from trading_system.core import canonical, digest
    from trading_system.runtime import desk
    from trading_system.runtime.inputs import Feed

    with TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        book, at = setup(home)
        slot = FIRST + "/1"
        # Separately delivered raw daily display history; the pre-open card remains frozen.
        feed = Feed(book)
        panel = feed.panel(SETTINGS, at.isoformat(), FIRST)
        with book.transaction():
            for day in sorted(panel)[-21:]:
                row = dict(
                    panel[day]["AAA"],
                    adjustment="raw",
                    currency="USD",
                    venue_scope="fixture",
                    available_at=(at - timedelta(seconds=1)).isoformat(),
                )
                row.pop("adjustment_version", None)
                feed.put(row)
        before = book.verify()
        ref = digest(canonical(book.read("slot", slot)))
        signal = home / "clock"
        signal.write_text(at.isoformat())
        server = desk.server(
            home,
            0,
            mode="fixture",
            clock=lambda: datetime.fromisoformat(signal.read_text()),
            archive=None,
            stopped=Event(),
            notify=Event(),
            runtime=dict(status="ready", workspace="fixture-day", refreshed_at=at.isoformat()),
        )
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            args = [
                driver,
                "-B",
                str(Path(__file__).resolve()),
                "--port",
                str(server.server_port),
                "--home",
                str(home),
            ]
            if prior:
                args.append("--prior")
            if screenshot:
                args += ["--screenshot", screenshot]
            subprocess.run(args, check=True, timeout=105)
            # Changing the stock saves exactly one selection. No sale enters the book.
            expected = dict(before)
            if not prior:
                for field in ("jobs", "messages", "receipts"):
                    expected[field] += 1
                assert book.latest("selection", signal.read_text())["symbol"] == "ZZZ"
            assert book.verify() == expected
            assert digest(canonical(book.read("slot", slot))) == ref
        finally:
            server.shutdown()
            server.server_close()
            book.close()


def browser(port, home, prior, screenshot):
    from playwright.sync_api import sync_playwright, expect

    clock = home / "clock"
    at = datetime.fromisoformat(clock.read_text())
    folder = home / "quote-display"
    folder.mkdir(mode=0o700)

    def write(path, obj, now):
        pending = path.with_suffix(".tmp")
        pending.write_text(json.dumps(obj) if isinstance(obj, dict) else obj)
        pending.chmod(0o600)
        os.utime(pending, (now.timestamp(), now.timestamp()))
        pending.replace(path)

    def sale(seconds, n, price, vol, *, symbol="AAA", delay=0, full=True, halted=False, action="trade"):
        now = at + timedelta(seconds=seconds)
        when = (now - timedelta(seconds=1)).isoformat()
        f = dict(
            source="fixture",
            mode="fixture",
            purpose="display_only",
            currency="USD",
            basis="raw",
            venue_scope="fixture",
        )
        opening = now.replace(hour=9, minute=30, second=0).isoformat()
        access = dict(
            f,
            trades=True,
            symbols=["AAA", "ZZZ"],
            delay_seconds=delay,
            until=now.replace(hour=13, minute=0, second=0).isoformat(),
            **{"from": opening},
        )
        tick = dict(
            id=f"sale-{n}",
            sequence=n,
            exchange_at=when,
            received_at=now.isoformat(),
            action=action,
            eligible=True,
            price=price,
            size=20,
        )
        today = dict(
            start=opening,
            as_of=when,
            complete=True,
            sequence=n,
            open=74.9,
            low=74.5,
            high=max(75.6, price),
            close=price,
            volume=vol,
        )
        minute = dict(
            start=now.replace(second=0).isoformat(),
            as_of=when,
            open=74.8,
            high=max(75.6, price),
            low=74.6,
            close=price,
            volume=vol - 400,
        )
        if halted:
            minute["halted"] = True
        write(folder / "access.json", access, now)
        write(
            folder / (symbol + ".json"),
            dict(f, symbol=symbol, trade=tick, regular=today if full else None, **minute),
            now,
        )
        write(clock, now.isoformat(), now)

    with sync_playwright() as api:
        chrome = api.chromium.launch(channel="chrome", headless=True)
        page = chrome.new_page(viewport=dict(width=1390, height=940), locale="zh-CN")
        page.set_default_timeout(12000)
        expect.set_options(timeout=12000)
        errors, documents = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("request", lambda req: documents.append(req.url) if req.is_navigation_request() else None)
        page.add_init_script(
            """(()=>{
          const proto=HTMLCanvasElement.prototype, cap=Object.getOwnPropertyDescriptor(proto,'width');
          window.probe={sizing:0,history:0,live:0};
          Object.defineProperty(proto,'width',{...cap,set(v){if(this.classList.contains('priceCanvas'))probe.sizing++;cap.set.call(this,v);}});
          for(const op of ['fillRect','strokeRect']){
            const f=CanvasRenderingContext2D.prototype[op];
            CanvasRenderingContext2D.prototype[op]=function(...a){
              if(op==='strokeRect'&&this.canvas.classList.contains('priceCanvas'))probe.live++;
              if(op==='fillRect'&&!this.canvas.isConnected)probe.history++;
              return f.apply(this,a);
            };
          }
          const request=window.fetch.bind(window);
          window.fetch=async(url,o)=>{
            const response=await request(url,o);
            if(window.holdSale&&url==='/api/day-quote'){
              window.holdSale=false;
              await new Promise(r=>window.releaseSale=r);
            }
            return response;
          };
        })()"""
        )
        sale(0, 1, 75.0, 470)
        url = "http://127.0.0.1:" + str(port)
        with page.expect_response(lambda r: "/api/desk?" in r.url) as initial:
            page.goto(url + "/#day")
        first = initial.value.json()
        print(
            "initial desk transferred",
            initial.value.headers.get("content-length"),
            "encoding",
            initial.value.headers.get("content-encoding", "identity"),
            flush=True,
        )
        left = page.locator("#tape")
        last = left.locator("#lastPrice")
        readout = left.locator(".barReading")
        model = page.locator("#modelPair article").first
        expect(model).to_contain_text("09:34:08")
        expect(left.locator(".priceCanvas")).to_be_visible()
        assert first["selection"]["symbol"] == "AAA"
        if not prior:
            expect(readout).to_contain_text("未闭")
            expect(last).to_have_text("75.00")
            assert first["chart"]["daily"]["prices"][-1]["day"] == "2026-11-25"
            assert first["chart"]["today"]["state"] == "trade"
            expect(model).to_have_attribute("data-forecast", first["live"]["prediction"]["digest"])
            page.wait_for_function("()=>probe.live>=1&&probe.history>0")
        page.evaluate(
            """()=>{
          window.initialCanvas=document.querySelector('#plotFrame canvas');
          window.initialModels=[...document.querySelectorAll('#modelPair article')];
          window.probe={sizing:0,history:0,live:0};
        }"""
        )
        sizes = []
        transfers = []
        page.on(
            "response",
            lambda r: transfers.append(
                (r.url.split("/api/")[1].split("?")[0], int(r.headers.get("content-length", 0)))
            )
            if "/api/" in r.url
            else None,
        )
        begin = page.evaluate("performance.now()")

        def quote(r):
            return r.url == url + "/api/day-quote"

        for seconds, n, p, v in [(2, 2, 75.2, 490), (4, 3, 75.5, 510)]:
            with page.expect_response((lambda r: "/api/desk?" in r.url) if prior else quote) as seen:
                sale(seconds, n, p, v)

            resp = seen.value
            assert resp.status == 200
            sizes.append(int(resp.headers["content-length"]))
            packet = resp.json()
            if prior:
                assert packet["chart"]["preview"]["bar"]["close"] == p
                expect(last).not_to_have_text(f"{p:.2f}")
                page.wait_for_timeout(120)
            else:
                assert (
                    "live" not in packet and "history" not in packet and "trade_id" not in packet["quote"]
                )
                expect(last).to_have_text(f"{p:.2f}")
                expect(readout).to_contain_text(f"现 {p:.2f}")
                expect(readout).to_contain_text(f"量 {v}")
                expect(left.locator("#barTag")).to_contain_text("09:34:" + str(7 + seconds).zfill(2))
                page.wait_for_function("n=>probe.live>=n", arg=n - 1)
                if screenshot and n == 2:
                    path = Path(screenshot)
                    page.screenshot(path=str(path.with_name("first-" + path.name)))
        diff = page.evaluate(
            """()=>({...probe,sameCanvas:initialCanvas===document.querySelector('#plotFrame canvas'),
          sameModels:initialModels.every(x=>x.isConnected)})"""
        )
        print(
            "prior" if prior else "incremental",
            "two updates JSON bytes",
            sizes,
            "renders",
            diff,
            flush=True,
        )
        page.wait_for_timeout(max(0, 10600 - (page.evaluate("performance.now()") - begin)))
        regular = [size for key, size in transfers if key == "desk"]
        deltas = [size for key, size in transfers if key == "day-quote"]
        print(
            "10.6s API bodies",
            sum(n for _, n in transfers),
            "desk",
            regular,
            "delta",
            len(deltas),
            "other",
            [t for t in transfers if t[0] not in ("desk", "day-quote")],
            flush=True,
        )
        assert regular and (not deltas if prior else len(deltas) >= 2)
        if prior:
            assert not errors, errors
            chrome.close()
            return
        assert diff == dict(sizing=0, history=0, live=2, sameCanvas=True, sameModels=True)
        assert page.evaluate("initialCanvas.isConnected&&initialModels.every(x=>x.isConnected)")
        expect(page.locator("#agentFlow")).to_be_visible()
        if screenshot:
            page.screenshot(path=screenshot)
        with page.expect_response(quote):
            pass
        page.wait_for_timeout(75)
        assert page.evaluate("probe.live") == 2
        # Revoke at the same clock while an older request is still on the wire.
        page.evaluate("window.holdSale=true")
        page.wait_for_function("()=>!!window.releaseSale")
        sale(4, 3, 75.5, 510, delay=900)
        page.evaluate("()=>reload(true)")
        expect(left).to_contain_text("延迟行情")
        page.evaluate("()=>{releaseSale();window.releaseSale=null;}")
        page.wait_for_timeout(180)
        expect(last).not_to_have_text("75.50")
        left.get_by_role("button", name="1 分钟", exact=True).click()
        left.get_by_role("button", name="日 K", exact=True).click()
        expect(left).to_contain_text("延迟行情")
        expect(last).not_to_have_text("75.50")
        with page.expect_response(quote):
            sale(5, 4, 75.55, 530, full=False)
        expect(last).to_have_text("75.55")
        expect(left).to_contain_text("未画当日柱")
        expect(readout).not_to_contain_text("未闭")
        sale(6, 5, 75.58, 550, delay=900)
        expect(left).to_contain_text("延迟行情")
        expect(last).not_to_have_text("75.58")
        (folder / "AAA.json").unlink()
        expect(left).to_contain_text("显示源断线")
        sale(7, 6, 75.6, 570)
        expect(last).to_have_text("75.60")
        # The minute preview and the last sale came in one envelope.
        # Neither a chart switch nor a later full response can undo the withdrawal.
        sale(8, 7, 75.62, 590, halted=True)
        expect(left).to_contain_text("停牌")
        left.get_by_role("button", name="1 分钟", exact=True).click()
        expect(left.locator("#barTag")).not_to_contain_text("形成中")
        page.evaluate("()=>reload(true)")
        expect(left).to_contain_text("停牌")
        expect(last).not_to_have_text("75.62")
        sale(9, 8, 75.64, 610, action="cancel")
        page.evaluate("()=>reload(true)")
        expect(left).to_contain_text("本笔成交已撤销")
        expect(left.locator("#barTag")).not_to_contain_text("形成中")
        expect(last).not_to_have_text("75.64")
        sale(10, 9, 75.66, 630)
        page.evaluate("()=>reload(true)")
        expect(left.locator("#barTag")).to_contain_text("形成中")
        left.get_by_role("button", name="日 K", exact=True).click()
        expect(last).to_have_text("75.66")
        expect(model).to_have_attribute("data-forecast", first["live"]["prediction"]["digest"])
        page.evaluate("window.holdSale=true")
        page.wait_for_function("()=>!!window.releaseSale")
        sale(11, 1, 87.4, 800, symbol="ZZZ")
        page.locator("#change").click()
        for field, value in (("symbol", "ZZZ"), ("market", "BBB"), ("sector", "CCC"), ("peers", "DDD,EEE")):
            page.locator("#setup [name=" + field + "]").fill(value)
        page.locator("#setup button[type=submit]").click()
        expect(left.locator("h2")).to_have_text("ZZZ")
        expect(last).to_have_text("87.40")
        page.evaluate("()=>window.releaseSale()")
        page.wait_for_timeout(180)
        expect(last).to_have_text("87.40")
        expect(model).to_contain_text("等待下一次准备")
        expect(model.locator(".forecastHero")).to_have_count(0)
        for width in (390, 1280):
            page.set_viewport_size(dict(width=width, height=900))
            expect(readout).to_contain_text("未闭")
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        # An unprivileged or late stream cannot read the new selection.
        delta = url + "/api/day-quote"
        assert page.request.get(delta).status == 403
        old_headers = {
            "X-Desk-Token": first["token"],
            "X-Session-Day": first["day"],
            "X-Desk-Symbol": "AAA",
            "X-Selection-Revision": first["selection_revision"],
        }
        assert page.request.get(delta, headers=old_headers).status == 409
        assert page.request.get(delta + "?run=fixture", headers=old_headers).status == 404
        assert len(documents) == 1 and not errors, (documents, errors)
        print("Duplicate, missing open, delayed, disconnect, halt, cancellation, resume, late switch OK")
        chrome.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--driver")
    p.add_argument("--port", type=int)
    p.add_argument("--home", type=Path)
    p.add_argument("--prior", action="store_true")
    p.add_argument("--screenshot")
    args = p.parse_args()
    if args.driver:
        serve(args.driver, args.prior, args.screenshot)
    else:
        browser(args.port, args.home, args.prior, args.screenshot)
