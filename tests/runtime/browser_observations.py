"""Read-only acceptance on a research desk containing two settled market observations."""
import argparse
import math
from pathlib import Path
from playwright.sync_api import sync_playwright, expect


def inspect(page, width, args):
    page.set_default_timeout(25000)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    url = f"http://127.0.0.1:{args.port}/"
    if args.study:
        url += f"?study={args.study}&day={args.day}"
    with page.expect_response(lambda x: "/api/desk?" in x.url) as request:
        page.goto(url + "#day")
    response = request.value.json()
    research = response["research"]
    confirmed = 0
    for group in research["observations"]:
        symbol = group["symbol"]
        area = page.locator(".observation").filter(has=page.get_by_text(symbol + " · 交易观测", exact=True))
        expect(area).to_have_count(1)
        toggle = area.get_by_text("计算依据与收件时间", exact=True)
        toggle.click()
        for x in group["days"]:
            d = x["day"]
            y = research["observation_inputs"].get(symbol, {}).get(d)
            if not y:
                assert not x.get("snapshot_ref")
                expect(area).to_contain_text("缺当日合格行情")
                continue
            assert y["snapshot_ref"] == x["snapshot_ref"]
            text = area.inner_text()
            assert y["source"] in text and y["snapshot_ref"][:12] in text
            assert f"{y['volume_count']} / 20" in text
            assert f"{y['volume']:,}".removesuffix(".0") in text
            if y["previous_close"]:
                for field, k in [("return_bps", "close"), ("gap_bps", "open")]:
                    actual = math.log(y[k] / y["previous_close"]) * 10000
                    assert math.isclose(actual, x[field], abs_tol=1e-8)
                    assert f"{actual:.4f}" in text
            if y["sigma"] and y["ma20"]:
                actual = (1 - y["ma20"] / y["close"]) / y["sigma"]
                assert math.isclose(actual, x["ma_distance_sigma"], abs_tol=1e-8)
                assert f"{actual:.2f}" in text
            if y["high"] != y["low"]:
                position = (y["close"] - y["low"]) / (y["high"] - y["low"])
                assert math.isclose(position, x["close_position"], abs_tol=1e-8)
                assert f"{100*position:.1f}%" in text
            if y["volume_count"] < 20:
                assert x["volume_ratio"] is None and "量比留空" in text
            elif y["volume_mean"]:
                assert math.isclose(x["volume_ratio"], y["volume"] / y["volume_mean"])
            confirmed += 1
        assert area.evaluate(
            "node=>Array.from(node.querySelectorAll('.observation-prices .scroll')).every(x=>x.scrollWidth<=x.clientWidth+1)"
        )
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        if args.output and group["symbol"] == research["symbol"]:
            area.evaluate("a=>a.scrollIntoView()")
            page.screenshot(path=str(args.output / f"obs-{width}.png"))
            toggle.evaluate("s=>s.scrollIntoView()")
            page.screenshot(path=str(args.output / f"obs-detail-{width}.png"))
        toggle.click()
    assert confirmed and not errors, (confirmed, errors)
    print(
        width,
        confirmed,
        "source-bound daily observations, prices, volume eligibility and history",
        flush=True,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=8769)
    p.add_argument("--output", type=Path)
    p.add_argument("--study")
    p.add_argument("--day")
    args = p.parse_args()
    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="chrome", headless=True)
        for width in (1360, 390):
            page = browser.new_page(viewport=dict(width=width, height=880), locale="zh-CN")
            inspect(page, width, args)
            page.close()
        browser.close()
