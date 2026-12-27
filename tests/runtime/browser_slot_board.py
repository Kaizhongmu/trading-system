"""Watch two genuine fixture issues in the daily view, then interrupt a poll with a historical cursor."""
import argparse
from contextlib import closing
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread
from urllib.parse import parse_qs, urlsplit


def serve(driver):
    from test_price_board import setup, app
    from test_day_quote import trade
    from trading_system.runtime import desk
    from trading_system.runtime.clock import et
    from trading_system.runtime.engine import Engine

    os.umask(0o077)
    with TemporaryDirectory() as directory:
        home = Path(directory).resolve()
        book, start = setup(home)
        with closing(book):
            Engine(book, app.FIRST, app.LAST).run(through=et(app.FIRST, "09:44:09").isoformat())
            before = book.verify()
            issues = [book.read("slot", app.FIRST + "/" + key)["prediction"] for key in ("1", "2")]
            assert issues[0]["digest"] != issues[1]["digest"]
            assert book.read("slot", app.FIRST + "/6")["prediction"]["status"] == "NO_PREDICTION"
            (home / "expected").write_text(json.dumps(issues))
            # The first issued slot cannot see this later display sale.
            trade(home, "AAA", start.replace(minute=36, second=8), price=88.17)
            clock = home / "clock"
            clock.write_text(start.isoformat())
            server = desk.server(
                home,
                0,
                mode="fixture",
                clock=lambda: datetime.fromisoformat(clock.read_text()),
                archive=None,
                stopped=Event(),
                notify=Event(),
                runtime=dict(status="ready", workspace="slot-fixture", refreshed_at=start.isoformat()),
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
                    timeout=150,
                )
            finally:
                server.shutdown()
                server.server_close()
            assert book.verify() == before


def browse(port, home):
    from playwright.sync_api import expect, sync_playwright

    clock = home / "clock"
    start = datetime.fromisoformat(clock.read_text())
    earlier, later = json.loads((home / "expected").read_text())
    base = f"http://127.0.0.1:{port}"
    run = "fixture-cursor"

    def advance(moment):
        pending = clock.with_suffix(".tmp")
        pending.write_text(moment.isoformat())
        pending.replace(clock)

    def menu(route):
        # Only the replay selector / envelope is simulated. The historical
        # projection itself comes from the app's time-bounded fixture book.
        params = parse_qs(urlsplit(route.request.url).query)
        if params.get("run") == [run]:
            response = route.fetch(url=f"{base}/api/desk?day={start.date()}&slot=1")
            value = response.json()
            assert value["chart"]["historical"] and value["live"]["prediction"] == earlier
            value.update(mode="replay", run=run)
        else:
            response = route.fetch()
            value = response.json()
        route.fulfill(response=response, json=dict(value, runs=[run]))

    with sync_playwright() as client:
        browser = client.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport=dict(width=1360, height=900), locale="zh-CN")
        page.set_default_timeout(18000)
        expect.set_options(timeout=18000)
        errors, documents = [], []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("request", lambda req: documents.append(req.url) if req.is_navigation_request() else None)
        page.route("**/api/desk*", menu)
        page.add_init_script(
            """(() => {
              const request = window.fetch.bind(window);
              window.fetch = async (url, options) => {
                const response = await request(url,options);
                if (url === '/api/day-quote') {
                  window.saleReads=(window.saleReads||0)+1;
                  if (window.delaySale) {
                    window.delaySale=false;
                    await new Promise(resolve => {window.releaseSale=resolve;});
                  }
                }
                if (window.delayCurrent && String(url).startsWith('/api/desk')) {
                  window.delayCurrent = false;
                  window.heldDigest = (await response.clone().json()).live.prediction.digest;
                  await new Promise(resolve => { window.releaseCurrent = resolve; });
                }
                return response;
              };
            })()"""
        )
        card = page.locator("#modelPair article").first

        def confirmed(p, label):
            def stamp(value):
                return datetime.fromisoformat(value).astimezone(start.tzinfo).strftime("%H:%M:%S")

            expect(card).to_contain_text(label)
            expect(card.locator(".pairStamp")).to_contain_text(stamp(p["issued_at"]))
            end = datetime.fromisoformat(p["slot_end"]) + timedelta(minutes=6)
            assert datetime.fromisoformat(p["horizon_end"]) == end
            expect(card).to_contain_text(stamp(p["slot_end"]) + " – " + stamp(p["horizon_end"]))
            expect(card.locator(".forecastChance")).to_contain_text(f"{p['p_up']*100:.1f}%")
            expect(card).to_have_attribute("data-model", p["model_version"])
            expect(card).to_have_attribute("data-forecast", p["digest"])
            expect(card).to_have_attribute("data-prior", p["card_version"])
            assert page.evaluate("state.live.prediction.digest") == p["digest"]
            print(label, stamp(p["issued_at"]), p["digest"][:12], f"{p['p_up']*100:.1f}%", flush=True)

        def withdrawn(reason):
            expect(card).to_contain_text(reason)
            expect(card.locator(".forecastHero,.driver,.evidenceLink")).to_have_count(0)
            assert not card.get_attribute("data-model")

        page.goto(base + "/#day")
        confirmed(earlier, "隔离测试")
        expect(page.locator("#lastPrice")).not_to_have_text("88.17")
        advance(start.replace(minute=36, second=2))
        withdrawn(re.compile("失效|过期|等待"))
        advance(start.replace(minute=36, second=8))
        confirmed(later, "隔离测试")

        # A genuine automatic refresh has already received the second issue.
        # Release it after switching into the earlier historical cursor.
        expect(page.locator("#lastPrice")).to_have_text("88.17")
        page.evaluate("window.delayCurrent=window.delaySale=true")
        page.wait_for_function("()=>!!window.releaseCurrent&&!!window.releaseSale")
        assert page.evaluate("window.heldDigest") == later["digest"]
        page.locator("#environment").select_option(run)
        confirmed(earlier, "历史模拟")
        expect(page.locator("#tapeMeta")).to_contain_text("历史回看")
        count = page.evaluate("window.saleReads")
        page.evaluate("()=>{releaseCurrent();releaseSale()}")
        page.wait_for_timeout(1300)
        assert page.evaluate("window.saleReads") == count
        expect(page.locator("#lastPrice")).not_to_have_text("88.17")
        assert page.evaluate("state.run") == run
        assert page.evaluate("state.live.prediction.digest") == earlier["digest"]
        expect(card).not_to_contain_text("09:36:08")
        page.locator("#environment").select_option("")
        confirmed(later, "隔离测试")
        expect(page.locator("#lastPrice")).to_have_text("88.17")
        advance(start.replace(minute=44, second=9))
        withdrawn("本格停报")
        assert page.evaluate("state.slot_status.slot") == 6
        advance(start.replace(hour=13, minute=0, second=0))
        withdrawn("已收盘")
        advance(start + timedelta(days=1))
        withdrawn("休市")
        assert len(documents) == 1, documents
        assert not errors, errors
        print("Two slots, expiry, historical fixture cursor + late poll, stop, close and weekend OK")
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--driver")
    parser.add_argument("--port", type=int)
    parser.add_argument("--home", type=Path)
    args = parser.parse_args()
    if args.driver:
        serve(args.driver)
    else:
        browse(args.port, args.home)
