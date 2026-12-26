"""End-to-end HTTP and real browser exercise against the isolated original-document fixture."""
import argparse
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread


def exercise(port):
    from playwright.sync_api import sync_playwright, expect
    from math import isclose, log, erfc, sqrt

    with sync_playwright() as client:
        browser = client.chromium.launch(channel="chrome", headless=True)
        for w, h in ((1360, 920), (390, 844)):
            page = browser.new_page(viewport=dict(width=w, height=h), locale="zh-CN")
            failures = []
            page.on("pageerror", lambda error: failures.append(str(error)))
            page.set_default_timeout(12000)
            with page.expect_response(lambda r: "/api/shadow-result?" in r.url) as request:
                page.goto(f"http://127.0.0.1:{port}/#live")
            assert request.value.ok, request.value.status
            read = request.value.json()
            assert read["mode"] == "fixture" and read["status"] == "mature"
            f = read["issue"]["forecast"]
            label = read["label"]
            price = 10000 * log(102.60 / 102)
            mu = f["drift_bps"] + sum(i["contribution_bps"] for i in f["contributions"])
            assert isclose(f["p_up"], 0.5 * erfc(-mu / f["sigma_6min_bps"] / sqrt(2)), abs_tol=1e-10)
            assert isclose(price - mu, label["error_bps"], abs_tol=1e-9)
            assert f["prior_card_id"] == read["daily"]["prior"]["prior_card_id"]
            assert f["cost"]["direction"] == "NONE"
            out = page.locator(".shadow-result")
            expect(out).to_contain_text(f"{mu:.5f} bp")
            expect(out).to_contain_text(f"{price-mu:.5f}")
            expect(out).to_contain_text("成本未知")
            expect(out).to_contain_text("同版先验实际进入 4 个预测")
            expect(page.get_by_text("隔离测试 · 核准影子预测", exact=True)).to_be_visible()
            sl = page.get_by_label("核准影子时格时间", exact=True)
            sl.select_option("3")
            expect(out).to_contain_text("等待同标的")
            assert f"{price-mu:.5f}" not in out.inner_text()
            page.reload()
            expect(sl).to_have_value("3")
            expect(out).to_contain_text("等待同标的")
            sl.select_option("0")
            expect(out).to_contain_text(f"{price-mu:.5f}")
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            page.locator('nav a[href="#day"]').click()
            expect(out).to_contain_text(f["prior_card_id"][:12])
            expect(out).to_contain_text("同版先验实际进入 4 个预测")
            out.locator("summary").filter(has_text="核对获准事件").click()
            event = read["daily"]["source"]["records"][0]
            expect(out).to_contain_text(event["event_id"])
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            assert not failures, failures
            print(
                w,
                "M2 original → current M3 + pending/settled slot switch → reload → event evidence",
                flush=True,
            )
            page.close()
        browser.close()


def serve(driver):
    from approved_slot_fixture import Sample, DAY, et
    from trading_system.core import instant
    from trading_system.runtime.book import Book
    from trading_system.runtime.desk import server

    with TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        b = Book(root / "fixture", "fixture")
        try:
            app = Sample(b, "current")
            row = app.activate()
            assert row["slot_ready"], row["gaps"]
            for i in range(4):
                app.deliver(i)
                task = app.jobs["slot", str(i)]
                from datetime import timedelta

                app.e.shadow.prime(app.e, task.when - timedelta(seconds=5))
                assert app.e.shadow.prepared and not b.read("approved_forecast", DAY + "/" + str(i))
                issue = app.slot(i)
                assert issue["forecast"]["kind"] == "PREDICTION", issue["forecast"]
                if i == 1:
                    b.close()
                    b = Book(root / "fixture", "fixture")
                    app.reopen(b)
            before = b.verify()
            now = instant(et(DAY, "09:38:09").isoformat())
            service = server(
                root,
                0,
                mode="fixture",
                clock=lambda: now,
                archive=None,
                stopped=Event(),
                notify=Event(),
                runtime=dict(approved_shadow=True, status="ready"),
            )
            Thread(target=service.serve_forever, daemon=True).start()
            try:
                subprocess.run(
                    [driver, "-B", str(Path(__file__).resolve()), "--inspect", str(service.server_port)],
                    check=True,
                    timeout=120,
                )
            finally:
                service.shutdown()
                service.server_close()
            assert b.verify() == before
        finally:
            b.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--driver", default=sys.executable)
    parser.add_argument("--inspect", type=int)
    args = parser.parse_args()
    if args.inspect:
        exercise(args.inspect)
    else:
        serve(args.driver)
