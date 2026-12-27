"""End-to-end HTTP and real browser exercise against the isolated original-document fixture."""
import argparse
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread


def exercise(port, scenario):
    from playwright.sync_api import sync_playwright, expect
    from math import isclose, log, erfc, sqrt

    with sync_playwright() as client:
        browser = client.chromium.launch(channel="chrome", headless=True)
        for w, h in ((1360, 920), (390, 844)):
            page = browser.new_page(viewport=dict(width=w, height=h), locale="zh-CN")
            failures = []
            page.on("pageerror", lambda error: failures.append(str(error)))
            page.set_default_timeout(12000)
            if scenario == "draft":
                with page.expect_response(lambda r: "/api/desk?" in r.url) as response:
                    page.goto(f"http://127.0.0.1:{port}/#day")
                body = response.value.json()
                (one,) = body["prior_drafts"]
                assert one["issued"] is False and not body["approved"].get("daily")
                expect(page.get_by_text("盘前日卡交接", exact=True)).to_be_visible()
                expect(page.get_by_text(one["prior_card_id"][:12], exact=True)).to_be_visible()
                expect(page.get_by_text("待复核", exact=False).first).to_be_visible()
                assert not failures and page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                print(w, "unreleased draft", one["prior_card_id"][:12], flush=True)
                page.close()
                continue
            if scenario == "withdrawn":
                with page.expect_response(lambda r: "/api/desk?" in r.url) as response:
                    page.goto(f"http://127.0.0.1:{port}/#live")
                approved = response.value.json()["approved"]
                assert "live" not in approved and approved["gaps"] == ["MARKET_MINUTE_EVIDENCE"]
                assert approved["last_valid"]["symbol"] == "AA"
                expect(page.get_by_text("隔离测试 · 核准影子预测 · 当前无结果", exact=True)).to_be_visible()
                expect(page.get_by_text("无法核实三路分钟的原始收件决定", exact=False).first).to_be_visible()
                history = page.locator(".shadow-result")
                expect(history).to_contain_text(f"{10000*log(102.60/102)+0.761849565:.5f}")
                page.reload()
                expect(history).to_contain_text(f"{10000*log(102.60/102)+0.761849565:.5f}")
                assert not failures and page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                print(w, "withdrawn receipt removes current, previous label retained", flush=True)
                page.close()
                continue
            if scenario == "flow":
                with page.expect_response(lambda r: "/api/shadow-result?" in r.url) as http:
                    page.goto(f"http://127.0.0.1:{port}/#live")
                read = http.value.json()
                out = page.locator(".shadow-result")
                expect(out).to_contain_text("独立订单流对照")
                expect(out).to_contain_text("同位置历史 252 / 252 日")
                c = read["issue"]["ofi_control"]
                assert c["mode"] == "TRUE_OFI" and read["issue"]["forecast"]["ofi_mode"] == "MISSING"
                assert read["label"]["controls"]["ofi"]["mean_bps"] == c["mean_bps"]
                expect(out).to_contain_text(f"{c['mean_bps']:.5f}")
                expect(out).to_contain_text(f"{read['label']['controls']['ofi']['error_bps']:.5f}")
                page.reload()
                expect(out).to_contain_text(c["model"][:12])
                assert not failures and page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                print(w, "true order-flow comparison and label", c["mean_bps"], flush=True)
                page.close()
                continue
            if scenario == "execution":
                with page.expect_response(lambda r: "/api/shadow-result?" in r.url) as http:
                    page.goto(f"http://127.0.0.1:{port}/#live")
                read = http.value.json()
                out = page.locator(".shadow-result")
                expect(out).to_contain_text("可执行价格复盘 · 夜间截止")
                expected = -10000 * log(99 / 100) - 0.03
                assert isclose(read["execution"]["outcome"]["net_bps"], expected)
                assert not read["label"] and read["executions"]["net_return"] is None
                expect(out).to_contain_text(f"{expected:.5f}")
                expect(out).to_contain_text("不计算当日净收益")
                page.reload()
                expect(out).to_contain_text(f"{expected:.5f}")
                assert not failures and page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                print(
                    w,
                    "single executable round trip",
                    round(expected, 5),
                    "independent of absent price label",
                    flush=True,
                )
                page.close()
                continue
            if scenario == "missing":
                page.goto(f"http://127.0.0.1:{port}/#live")
                page.get_by_label("核准影子时格时间", exact=True).select_option("3")
                out = page.locator(".shadow-result")
                expect(out).to_contain_text("缺少已核验的同窗价格")
                assert not failures and "尚未结束" not in out.inner_text()
                print(w, "after due time, missing original", flush=True)
                page.close()
                continue
            with page.expect_response(lambda r: "/api/shadow-result?" in r.url) as request:
                page.goto(f"http://127.0.0.1:{port}/#live")
            assert request.value.ok, request.value.status
            read = request.value.json()
            assert read["mode"] == "fixture" and read["status"] == "mature"
            f = read["issue"]["forecast"]
            if scenario in ("auto", "cycle"):
                assert read["issue"]["feature_delivery"]["payload"] == read["issue"]["proof"]["payload"]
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
            expect(out).to_contain_text("签发时市场 β 基准")
            if scenario == "manual":
                before = out.locator("table").first.element_handle()
                with page.expect_response(lambda r: "/api/shadow-result?" in r.url) as refreshed:
                    pass
                assert refreshed.value.json() == read
                expect(out).to_contain_text(f"{price-mu:.5f}")
                assert before.is_visible(), "poll detached unchanged approved result"
                page.route(
                    "**/api/shadow-result?*", lambda route: route.fulfill(status=503, body=""), times=1
                )
                expect(out).to_contain_text("已撤下预测", timeout=13000)
                assert f"{price-mu:.5f}" not in out.inner_text()
                out.get_by_role("button", name="重新核对").click()
                expect(out).to_contain_text(f"{price-mu:.5f}")
            if scenario == "no-review":
                assert "review" not in read and read["training"][0]["decision"] == "RETAIN"
                expect(out).to_contain_text("尚无当日收盘复盘")
                expect(out).to_contain_text("保留原模型 " + read["daily"]["model_digest"][:12])
                expect(out).to_contain_text(read["training"][0]["version"][:12])
                print(w, "nightly decision despite missed review", flush=True)
                page.close()
                continue
            if scenario == "review":
                (note,) = read["training"]
                assert note["decision"] == "RETAIN" and note["complete"] == 0
                assert read["review"]["pairs"]["market"]["n"] == 1
                expect(out).to_contain_text("计划 192 格，发出 4 格")
                expect(out).to_contain_text("收盘核对样本 1")
                expect(out).to_contain_text("上个交易日没有完整样本")
                expect(out).to_contain_text("保留原模型 " + read["daily"]["model_digest"][:12])
                expect(out).to_contain_text(note["version"][:12])
                page.reload()
                expect(out).to_contain_text("有效 0 / 1 个交易日")
                assert not failures and page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                print(
                    w,
                    "registered market pair, training exclusion, retained version and reload",
                    flush=True,
                )
                page.close()
                continue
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
            usage = out.locator(".prior-usage")
            expect(usage).to_contain_text(f["forecast_id"][:12])
            expect(usage).to_contain_text(f["prior_card_id"][:12])
            source = out.locator(".prior-lineage")
            if scenario == "cycle":
                origin = read["daily"]["draft_origin"]
                expect(source).to_contain_text("采用本机草案 " + origin["draft_pin"][:12])
                expect(source).to_contain_text(origin["input_pin"][:12])
                expect(source).to_contain_text("08:45:00")
                expect(source).to_contain_text("08:46:00")
                expect(page.get_by_text("盘前日卡交接", exact=True)).to_have_count(0)
            elif scenario == "auto":
                assert read["daily"]["draft_origin"] is None
                expect(source).to_contain_text("未关联到可核实的本机草案")
            out.locator("summary").filter(has_text="核对获准事件").click()
            baseline = read["daily"]["weekly"]["baseline"]
            for k in ("beta_market", "beta_sector"):
                expect(out.locator("table").filter(has_text="板块 β")).to_contain_text(
                    f"{baseline[k]['estimate']:.4f}"
                )
            event = read["daily"]["source"]["records"][0]
            expect(out).to_contain_text(event["event_id"])
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            if scenario == "cycle":
                with page.expect_response(
                    lambda r: "/api/shadow-result?" in r.url and "slot=0" in r.url
                ) as joined:
                    usage.get_by_role("button", name="查看首格预测与实际值").click()
                assert joined.value.json()["issue"]["forecast"]["forecast_id"] == f["forecast_id"]
                expect(out).to_contain_text(f"{price-mu:.5f}")
                page.reload()
                expect(out).to_contain_text(f"{price-mu:.5f}")
                expect(page.get_by_label("核准影子时格时间", exact=True)).to_have_value("0")
                print(
                    w,
                    origin["draft_pin"][:12],
                    f["prior_card_id"][:12],
                    f["forecast_id"][:12],
                    mu,
                    price,
                    price - mu,
                    flush=True,
                )
            assert not failures, failures
            print(
                w,
                "M2 original → current M3 + pending/settled slot switch → reload → event evidence",
                flush=True,
            )
            page.close()
        browser.close()


def serve(driver, auto, execution=False, flow=False, cycle=False):
    from approved_slot_fixture import Sample, DAY, et, propose
    from trading_system.runtime.feature_producer import PRODUCER
    from trading_system.runtime.prior_poll import PriorPoll
    from test_prior_producer import prepare
    from trading_system.core import instant
    from trading_system.runtime.book import Book
    from trading_system.runtime.desk import server

    with TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        if cycle:
            from test_service_handoff import exercise as run_session

            state = run_session(root)
            b = state.b
        else:
            b = Book(root / "fixture", "fixture")
        try:
            if not cycle:
                if flow:
                    from test_approved_flow import ROUTES, trained, deliver

                    app = Sample(b, alter=dict(controls=ROUTES))
                    trained(b, app)
                elif execution:
                    from test_approved_execution import evidence, costs

                    app = Sample(b, alter=dict(controls={"execution": ["A", "executable"]}))
                else:
                    app = Sample(b, "current", alter={"producer": PRODUCER} if auto else None)
                if auto:
                    settings, _, _ = prepare(root)
                    (draft,) = PriorPoll(root).tick(app.e, et(DAY, "08:45"), settings)
                    assert not draft["issued"] and draft["prior"] == app.daily["prior"]
                row = app.activate()
                assert row["slot_ready"], row["gaps"]
                if execution:
                    evidence(app, costs(app, 0, spread=0.01))
                if flow:
                    deliver(app, 1)
                    app.deliver(4)
                    app.slot(4)
                for i in range(0 if execution or flow else 4):
                    if auto:
                        propose(app, i)
                    else:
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
                if auto or execution or flow:
                    app.e.execute(app.jobs["review", ""])
                app.e.execute(app.jobs["prepare", "v1"])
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
                runtime=state.frames[state.now] if cycle else dict(approved_shadow=True, status="ready"),
            )
            Thread(target=service.serve_forever, daemon=True).start()
            try:
                scenarios = (
                    (
                        ("draft", "08:46"),
                        ("withdrawn", "09:38:09"),
                        ("auto", "09:38:09"),
                        ("missing", "09:44:08"),
                        ("review", "23:59:05"),
                    )
                    if auto
                    else (("manual", "09:38:09"), ("no-review", "23:59:05"))
                )
                if cycle:
                    scenarios = (("cycle", "09:38:08"),)
                if execution:
                    scenarios = (("execution", "23:59:05"),)
                if flow:
                    scenarios = (("flow", "23:59:05"),)
                for case, stamp in scenarios:
                    now = et(DAY, stamp)
                    if case == "withdrawn":
                        receipt = sorted(app.root.glob("*.receipt"))[-1]
                        withheld = receipt.with_suffix(".held")
                        receipt.rename(withheld)
                    subprocess.run(
                        [
                            driver,
                            "-B",
                            str(Path(__file__).resolve()),
                            "--inspect",
                            str(service.server_port),
                            "--scenario",
                            case,
                        ],
                        check=True,
                        timeout=120,
                    )
                    if case == "withdrawn":
                        withheld.rename(receipt)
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
    parser.add_argument("--auto", action="store_true")
    parser.add_argument("--execution", action="store_true")
    parser.add_argument("--flow", action="store_true")
    parser.add_argument("--cycle", action="store_true")
    parser.add_argument("--scenario", default="manual")
    args = parser.parse_args()
    if args.inspect:
        exercise(args.inspect, args.scenario)
    else:
        serve(args.driver, args.auto, args.execution, args.flow, args.cycle)
