"""Anonymous fixture served from an isolated loopback application. No real approvals."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread, Event
import argparse
import subprocess


def serve(driver):
    from test_hold_recovery import trigger, Receipt, Book, Engine, stamp, FIRST, SETTINGS, fill, desk, et

    with TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        b = Book(root / "fixture", "fixture")
        b.select(stamp("00:00"), **SETTINGS)
        e = Engine(b, FIRST, FIRST)
        fill(e, n=12)
        e.run(through=stamp("09:00"))
        k = trigger(e, stamp("09:31"))
        e.run(through=stamp("09:32:08"))
        item = Receipt(e, k, stamp("09:32:11")).review(stamp("09:32:13"))
        e.feed.put(
            dict(kind="review_receipt", fixture=True, record=item.row, available_at=stamp("09:32:12"))
        )
        assert not e.receive_clearances(stamp("09:32:14"), SETTINGS)
        b.close()
        b = Book(root / "fixture", "fixture")
        e = Engine(b, FIRST, FIRST)
        item.approved(stamp("09:33"))
        assert e.receive_clearances(stamp("09:33:01"), SETTINGS) == [k]
        e.run(through=stamp("09:40:08"))
        before = b.verify()
        now = et(FIRST, "09:32:08")
        service = desk.server(
            root,
            0,
            mode="fixture",
            clock=lambda: now,
            archive=None,
            stopped=Event(),
            notify=Event(),
            runtime=dict(status="ready"),
        )
        Thread(target=service.serve_forever, daemon=True).start()
        try:
            for case, at in [("waiting", "09:32:15"), ("resumed", "09:34:08"), ("mature", "09:40:08")]:
                now = et(FIRST, at)
                subprocess.run(
                    [
                        driver,
                        "-B",
                        str(Path(__file__).resolve()),
                        "--inspect",
                        str(service.server_port),
                        "--case",
                        case,
                    ],
                    check=True,
                    timeout=90,
                )
            assert b.verify() == before
        finally:
            service.shutdown()
            service.server_close()
            b.close()


def exercise(port, case):
    from playwright.sync_api import sync_playwright, expect
    from math import isclose

    with sync_playwright() as p:
        b = p.chromium.launch(channel="chrome", headless=True)
        for w in [1360, 390]:
            x = b.new_page(viewport=dict(width=w, height=860), locale="zh-CN")
            x.set_default_timeout(14000)
            errors = []
            x.on("pageerror", lambda e: errors.append(str(e)))
            with x.expect_response(lambda r: "/api/desk?" in r.url) as res:
                x.goto(f"http://127.0.0.1:{port}/#live")
            state = res.value.json()
            note = x.locator(".recovery")
            if case == "waiting":
                assert state["incidents"][0]["progress"]["stage"] == "MU"
                expect(note).to_contain_text("待 Mu 确认")
                assert state["live"]["prediction"]["mean_bps"] is None
                assert not state["clearances"]
                print(w, "scoped hold after independent review, before confirmation", flush=True)
            else:
                assert not state["incidents"]
                assert "09:33:01" in state["clearances"][0]["clearance"]["at"]
                expect(note).to_contain_text("解除")
                f = state["live"]["prediction"]
                assert f["card_version"] == state["card"]["version"]
                if case == "resumed":
                    assert state["live"]["slot"] == 1
                    expect(x.locator("#body")).to_contain_text(f["card_version"][:12])
                    expect(x.locator("#body")).to_contain_text(f"{f['mean_bps']:.2f} bp")
                    print(w, "next slot only", f["card_version"][:12], f["mean_bps"], flush=True)
                else:
                    picker = x.get_by_label("本机研究时格时间", exact=True)
                    expect(picker).to_have_value("1")
                    with x.expect_response(lambda r: "/api/result?" in r.url and "slot=1" in r.url) as rr:
                        x.reload()
                    history = rr.value.json()
                    assert history["status"] == "mature" and history["card_version"] == f["card_version"]
                    z = history["points"][0]
                    error = z["actual_bps"] - z["model"]["mean_bps"]
                    assert isclose(error, z["model"]["error_bps"])
                    expect(x.locator(".outcome").first).to_contain_text(f"{error:.2f} bp")
                    print(w, "post-restart first actionable label", z["actual_bps"], error, flush=True)
            x.locator('nav a[href="#log"]').click()
            expect(x.locator("#body")).to_contain_text("停报与恢复")
            expect(x.locator(".recovery")).to_contain_text("待 Mu 确认" if case == "waiting" else "解除")
            assert not errors and x.evaluate("document.documentElement.scrollWidth<=innerWidth"), errors
            x.close()
        b.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--driver")
    parser.add_argument("--inspect", type=int)
    parser.add_argument("--case")
    args = parser.parse_args()
    if args.inspect:
        exercise(args.inspect, args.case)
    else:
        serve(args.driver)
