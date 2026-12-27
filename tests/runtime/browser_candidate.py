"""Open the isolated full_signal_cycle output. Never launch or modify a local service."""
from argparse import ArgumentParser
from pathlib import Path
from threading import Event, Thread
from math import log, isclose
import subprocess


def inspect(port, output):
    from playwright.sync_api import sync_playwright, expect

    url = f"http://127.0.0.1:{port}"
    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="chrome", headless=True)
        try:
            for width in (1360, 390):
                page = browser.new_page(viewport=dict(width=width, height=895), locale="zh-CN")
                page.set_default_timeout(10000)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(url + "/#log")
                body = page.locator("#body")
                expect(body).to_contain_text("核对主预测 64 格，共同比较 63 格")
                expect(body).to_contain_text("未计入实钟有效日")

                def decision(panel):
                    for label in (
                        "最近一次候选取舍",
                        "2026/11/20 23:59",
                        "适用日 2026-11-23",
                        "状态门控",
                        "扣成本增益未达门槛",
                        "基础形态组合",
                        "进入影子观察",
                    ):
                        expect(panel).to_contain_text(label)
                    assert panel.locator(".decision-list>.scroll").first.evaluate(
                        "n=>n.scrollWidth<=n.clientWidth"
                    )

                decision(body)
                page.locator('nav a[href="#live"]').click()
                days = page.get_by_label("本机研究时格交易日", exact=True)
                slots = page.get_by_label("本机研究时格时间", exact=True)
                out = page.locator(".outcome")
                days.select_option("2026-11-23/TEST")
                slots.select_option("0")
                expect(out).to_contain_text("本格不在共同窗口内")
                expect(out).to_contain_text("往返成本不可核，不提供方向建议")
                expect(out).not_to_contain_text("签发时的成本依据")
                with page.expect_response(
                    lambda r: "/api/result?" in r.url and "slot=1" in r.url
                ) as response:
                    slots.select_option("1")
                trace = response.value.json()
                trial = trace["candidate"]
                assert trace["cost_coverage"]["outcome"] == "BELOW_COST"
                expect(out).to_contain_text("未覆盖往返成本，不提供方向建议")
                out.get_by_text("签发时的成本依据", exact=True).click()
                expect(out).to_contain_text("价差 0.1000 bp ＋ 入场滑点 0.1000 bp ＋ 退出滑点 0.1000 bp")
                expect(out).to_contain_text("0.2510 bp ≤ 0.3000 bp")
                expect(out).to_contain_text("本格仅有漂移贡献")
                bar = trace["prices"]
                actual = 10000 * log(bar["last"]["close"] / bar["base"])
                assert isclose(
                    actual - trial["point"]["mean_bps"], trial["point"]["error_bps"], abs_tol=1e-8
                )
                assert trial["version"] == trace["training"]["candidate"]["version"]
                source = trace["training"]["last_decision"]
                assert trial["version"] == source["candidate_version"]
                assert source["decisions"][1]["review"]["comparisons"]["net_increment"]["passed"] is False
                expect(out).to_contain_text(source["model_version"][:12])
                decision(out)
                for text in (
                    trial["version"][:12],
                    trace["card_version"][:12],
                    f'{trial["point"]["error_bps"]:.2f} bp',
                    "样本外共同检验",
                    "核对主预测 64 格",
                    "63 格",
                    "09:36",
                    "0 / 10",
                ):
                    expect(out).to_contain_text(text)
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                if output:
                    out.get_by_text("同期影子候选", exact=False).scroll_into_view_if_needed()
                    page.screenshot(path=str(output / f"candidate-{width}.png"))
                page.reload()
                expect(slots).to_have_value("1")
                expect(out).to_contain_text(trial["version"][:12])
                slots.select_option("50")
                expect(out).to_contain_text("已覆盖估计往返成本，仅作历史复盘")
                expect(out).to_contain_text("0.6808 bp > 0.3000 bp")
                days.select_option("2026-11-24/TEST")
                expect(out).to_contain_text("2026-11-24")
                slots.select_option("1")
                expect(out).to_contain_text(trial["version"][:12])
                decision(out)
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                if output:
                    out.get_by_text("最近一次候选取舍", exact=True).scroll_into_view_if_needed()
                    page.screenshot(path=str(output / f"decision-{width}.png"))
                assert not errors, errors
                print(
                    width,
                    trial["version"][:12],
                    round(actual, 6),
                    "same model, reload, next session OK",
                    flush=True,
                )
                page.close()
        finally:
            browser.close()


def serve(args):
    from trading_system.runtime import desk
    from trading_system.runtime.book import Book
    from trading_system.runtime.clock import et

    home = args.home.resolve(strict=True)

    def stamp():
        b = Book(home / "fixture", "fixture", readonly=True)
        try:
            assert b.read("daily", "2026-11-23")["symbol"] == "TEST"
            return b.verify()
        finally:
            b.close()

    before = stamp()
    stop = Event()
    web = desk.server(
        home,
        0,
        mode="fixture",
        clock=lambda: et("2026-11-24", "09:54:08"),
        archive=None,
        stopped=stop,
        notify=Event(),
        runtime={},
    )
    Thread(target=web.serve_forever, daemon=True).start()
    try:
        subprocess.run(
            [
                args.driver,
                "-B",
                str(Path(__file__).resolve()),
                "--inspect",
                str(web.server_port),
                *(["--output", str(args.output)] if args.output else []),
            ],
            check=True,
            timeout=100,
        )
        assert stamp() == before
    finally:
        stop.set()
        web.shutdown()
        web.server_close()


if __name__ == "__main__":
    options = ArgumentParser()
    options.add_argument("--home", type=Path)
    options.add_argument("--output", type=Path)
    options.add_argument("--driver")
    options.add_argument("--inspect", type=int)
    args = options.parse_args()
    if args.inspect:
        inspect(args.inspect, args.output)
    else:
        serve(args)
