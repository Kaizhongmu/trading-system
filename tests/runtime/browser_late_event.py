"""Keep the same event open while an independent late trade receipt arrives."""
from argparse import ArgumentParser
from datetime import timedelta
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread
from unittest.mock import patch


def inspect(port, output):
    from playwright.sync_api import sync_playwright, expect

    with sync_playwright() as pw:
        chrome = pw.chromium.launch(channel="chrome", headless=True)
        pages = {}
        errors = []
        for width in (1360, 390):
            page = chrome.new_page(viewport={"width": width, "height": 870}, locale="zh-CN")
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.clock.install(time="2026-12-28T15:18:00Z")
            page.goto(f"http://127.0.0.1:{port}/#day")
            block = page.locator(".panel").filter(has=page.locator("h3", has_text="事件跟踪 · 按交易日")).last
            entry = block.locator(".event-windows > details").first
            entry.locator(":scope > summary").click()
            first = entry.locator("tr").filter(has_text="D+0").first
            expect(first).to_be_visible()
            expect(first).to_contain_text("缺首笔合格成交")
            pages[width] = (page, first)
        print("waiting", flush=True)
        assert input() == "settled"
        for width, (page, first) in pages.items():
            with page.expect_response(lambda r: "/api/desk?" in r.url, timeout=15000) as response:
                page.clock.fast_forward(36000)
            data = response.value.json()
            row = data["research"]["event_tracking"]["windows"][0]
            assert data["mode"] == "fixture" and row["status"] == "mature"
            assert abs(row["id_bps"] + 301.944767) < 1e-5
            expect(first).to_be_visible(timeout=12500)
            expect(first).to_contain_text("-301.94 bp")
            expect(first).to_contain_text("10:18:01")
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            if output:
                first.scroll_into_view_if_needed()
                page.screenshot(path=output / f"late-event-{width}.png")
            print(width, "event only", row["day"], row["label_at"], row["id_bps"], "same open window")
        assert not errors, errors
        chrome.close()


def run(driver, output):
    from trading_system.runtime import desk
    from trading_system.runtime.clock import et
    import test_company_handoff as case

    lab = case.lab
    clock = lab.clock

    def earlier(t, day=lab.DAY):
        return clock("12" + t[2:] if t.startswith("13:") else t, day)

    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        with patch.object(lab, "clock", side_effect=earlier):
            e = case.prepared(root, amplitude=True)
        book = e.b
        book.select(clock("17:00"), **case.new)
        case.scheduled(e, case.new)
        now = et(case.day, "10:18:00")
        e.run(through=now.isoformat())
        before = desk.project(book, at=now.isoformat())["research"]
        (event,) = before["events"]
        assert before["event_tracking"]["windows"][0]["reason"] == "PARTIAL_TRADE_MISSING"
        web = desk.server(
            root,
            0,
            mode="fixture",
            archive=None,
            clock=lambda: now,
            stopped=Event(),
            notify=Event(),
            runtime=dict(status="ready", refreshing_daily=False),
        )
        Thread(target=web.serve_forever, daemon=True).start()
        args = [driver, "-B", str(Path(__file__).resolve()), "--inspect", str(web.server_port)]
        if output:
            args += ["--output", str(output)]
        child = subprocess.Popen(args, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            assert child.stdout.readline().strip() == "waiting"
            trade = dict(
                at=clock("12:19"),
                available_at=clock("12:20"),
                event_id=event["event_id"],
                symbols=["UNIT", "MKT", "SECT"],
                adjusted=[110.0, 112.0, 114.0],
                verified_ref="first-verified",
                first_executable=True,
                adjustment="adjusted",
                adjustment_version="fixture",
                interruptions=[],
            )
            received = (now + timedelta(seconds=1)).isoformat()
            e.feed.put(dict(kind="event_trade", record=trade, fixture=True, available_at=received))
            assert e.settle_received(received)
            now += timedelta(seconds=36)
            text, _ = child.communicate("settled\n", timeout=65)
            print(text, flush=True)
            assert child.returncode == 0
            book.verify()
        finally:
            if child.poll() is None:
                child.terminate()
                child.wait()
            web.shutdown()
            web.server_close()
            book.close()


if __name__ == "__main__":
    p = ArgumentParser()
    p.add_argument("--driver")
    p.add_argument("--inspect", type=int)
    p.add_argument("--output", type=Path)
    args = p.parse_args()
    if args.inspect:
        inspect(args.inspect, args.output)
    else:
        run(args.driver, args.output)
