"""An open score sheet must survive polling. Label changes and read failures still replace it."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread, Event
import subprocess
import sys


def serve(driver):
    from test_company_handoff import weekend_peer, day, et, desk

    with TemporaryDirectory() as d:
        root = Path(d)
        e = weekend_peer(root)
        try:
            e.b.verify()
        finally:
            e.b.close()
        flag = root / "settled"

        def clock():
            return et(day, "09:38:08" if flag.exists() else "09:37:45")

        web = desk.server(
            root,
            0,
            mode="fixture",
            archive=None,
            clock=clock,
            stopped=Event(),
            notify=Event(),
            runtime={"status": "ready", "refreshed_at": clock().isoformat()},
        )
        Thread(target=web.serve_forever, daemon=True).start()
        try:
            subprocess.run(
                [driver, "-B", str(Path(__file__).resolve()), str(web.server_port), str(flag)],
                check=True,
                timeout=140,
            )
        finally:
            web.shutdown()
            web.server_close()


def exercise(port, flag):
    from playwright.sync_api import sync_playwright, expect

    with sync_playwright() as client:
        browser = client.chromium.launch(channel="chrome", headless=True)
        for width in (1360, 390):
            flag.unlink(missing_ok=True)
            page = browser.new_page(viewport=dict(width=width, height=885), locale="zh-CN")
            page.set_default_timeout(16000)
            errors = []
            page.on("pageerror", lambda err: errors.append(str(err)))

            def result(resp):
                return "/api/result?" in resp.url and "slot=0" in resp.url

            page.goto("http://127.0.0.1:" + port + "/#live")
            control = page.get_by_label("本机研究时格时间", exact=True)
            with page.expect_response(result) as opened:
                control.select_option("0")
            prior = opened.value.json()
            assert prior["status"] == "pending" and prior["points"][0]["actual_bps"] is None
            outcome = page.locator(".outcome")
            outcome.locator("summary").filter(has_text="当日公司评分与先验依据").first.click()
            details = outcome.locator(".linked-scores")
            expect(details).to_be_visible()
            details.scroll_into_view_if_needed()
            opened_panel = details.element_handle()
            with page.expect_response(result) as same:
                pass
            assert same.value.json() == prior
            # This is the actual opened element, not a later matching selector.
            expect(details).to_be_visible()
            assert opened_panel.is_visible(), "unchanged journal detached on a poll"
            with page.expect_response(result) as settled:
                flag.touch()
            value = settled.value.json()
            assert value["status"] == "mature" and value["card_version"] == prior["card_version"]
            expect(outcome).to_contain_text("已核实际值")
            expect(details).to_be_visible()
            item = value["points"][0]
            error = item["actual_bps"] - prior["points"][0]["model"]["mean_bps"]
            assert abs(error - item["model"]["error_bps"]) < 1e-8
            expect(outcome).to_contain_text(f"{error:.2f} bp")
            page.route("**/api/result?*", lambda route: route.fulfill(status=503, body=""), times=1)
            page.get_by_text("无法核对同一标的和窗口的记录。", exact=True).wait_for()
            expect(outcome).to_have_count(0)
            page.get_by_role("button", name="重读该日").click()
            expect(outcome).to_contain_text("已核实际值")
            assert not errors, errors
            print(
                width,
                prior["card_version"][:12],
                round(error, 7),
                "stable, matured, withdrawn, recovered",
                flush=True,
            )
            page.close()
        browser.close()


if __name__ == "__main__":
    if len(sys.argv) == 3:
        exercise(sys.argv[1], Path(sys.argv[2]))
    else:
        serve(sys.argv[1] if len(sys.argv) > 1 else sys.executable)
