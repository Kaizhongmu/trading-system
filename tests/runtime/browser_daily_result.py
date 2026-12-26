"""GET-only cross-check of a prepared card and a saved mature study in the local browser."""
import argparse
from math import isclose, log, fsum, sqrt
from pathlib import Path

from playwright.sync_api import sync_playwright, expect


def verify(page, parent, issue, width, output=None):
    a = issue["attribution"]
    assert a["version"] == issue["card_version"]
    assert a["target"] == issue["day"] and a["symbol"] == issue["symbol"]
    prices = a["inputs"][a["market"]]
    beta = issue["parameters"]["beta_market"]["estimate"]
    market = fsum(10000 * log(x["close"] / x["open"]) for x in prices[1:]) / 21
    expected = a["terms"]["id"]
    alpha = issue["parameters"]["alpha_id_bps"]["estimate"]
    event = fsum(x["id"] for x in issue["basis"]["events"] if x["id"] is not None)
    intra = (
        alpha
        + event
        + issue["basis"]["weak"]["id"]
        - a["terms"]["phi"] * a["terms"]["on"]["final"]
        + beta * market
    ) / 2
    assert isclose(intra, expected["final"], abs_tol=1e-8)
    assert isclose(sqrt(fsum(x * x for x in a["slots"])), a["sigma"], abs_tol=1e-9)
    assert isclose(a["close"], intra + a["terms"]["on"]["final"], abs_tol=1e-8)
    parent.locator("summary").filter(has_text="隔夜与日内预期如何算出").first.click()
    panel = parent.locator(".day-terms").first
    expect(panel).to_be_visible()
    expect(panel).to_contain_text(a["version"][:12])
    expect(panel).to_contain_text(f"{intra:.4f} bp")
    expect(panel).to_contain_text(f"{market*beta:.4f} bp")
    assert panel.locator(".scroll").first.evaluate("n=>n.scrollWidth<=n.clientWidth+1")
    if output:
        panel.scroll_into_view_if_needed()
        panel.screenshot(path=str(output / f"prior-{width}.png"))
    panel.locator("summary").filter(has_text="估计所用的三路").click()
    for symbol, rows in a["inputs"].items():
        choice = panel.get_by_text(f'{symbol} · {rows[0]["day"]} 至 {rows[-1]["day"]}', exact=True)
        choice.click()
        entries = choice.locator("..").locator("tbody tr")
        expect(entries).to_have_count(22)
        assert entries.first.evaluate(
            "n=>n.closest('.scroll').scrollWidth<=n.closest('.scroll').clientWidth+1"
        )
        expect(entries.last).to_contain_text(rows[-1]["day"])
        expect(entries.first).to_contain_text(rows[0]["day"])
        expect(entries.last).to_contain_text(f'{int(rows[-1]["volume"]):,}')
        choice.click()
    panel.locator("summary").filter(has_text="日内分时波动").click()
    risk = panel.locator("table").filter(has_text="每格波动")
    assert risk.evaluate("n=>n.parentElement.scrollWidth<=n.parentElement.clientWidth+1")
    expect(risk.locator("tbody tr")).to_have_count(len(a["slots"]) * a["minutes"] // 30)
    expect(risk).to_contain_text(f'{a["slots"][0]:.4f} bp')
    parent.locator("summary").filter(has_text="当日公司评分与先验依据").first.click()
    expect(parent.locator(".linked-scores").first).to_contain_text(
        issue["basis"]["company"]["version"][:12]
    )
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    print(width, a["target"], a["version"][:12], len(a["slots"]), round(intra, 6), flush=True)


def main(port, output):
    with sync_playwright() as client:
        browser = client.chromium.launch(channel="chrome", headless=True)
        for width in (1360, 390):
            page = browser.new_page(viewport=dict(width=width, height=860), locale="zh-CN")
            failures = []
            page.on("pageerror", lambda error: failures.append(str(error)))
            page.on(
                "request",
                lambda request: failures.append(request.method) if request.method != "GET" else None,
            )
            page.set_default_timeout(25000)
            with page.expect_response(lambda r: "/api/desk?" in r.url) as home, page.expect_response(
                lambda r: "/api/result?" in r.url and "run=" in r.url
            ) as daily:
                page.goto(f"http://127.0.0.1:{port}/#day")
            view = home.value.json()
            future = view["prepared"]
            original = future["evidence"]
            assert future["card"]["version"] == original["card_version"]
            assert original["basis"]["company"]["version"] == future["card"]["research_version"]
            assert future["card"]["mu_id"] == original["attribution"]["terms"]["id"]["final"]
            verify(page, page.locator(".day-origin").first, original, width, output)
            saved = daily.value.json()
            assert saved["status"] == "mature"
            assert saved["attribution"]["terms"]["id"]["final"] == next(
                p["model"]["mean_bps"] for p in saved["points"] if p["target"] == "intraday"
            )
            verify(
                page,
                page.locator(".outcome").filter(has_text=saved["card_version"][:12]).first,
                saved,
                width,
            )
            trial = view.get("provisional_basis")
            if trial:
                page.locator("summary").filter(has_text="比较最新非定时试算").first.click()
                assert trial["card_version"] == view["provisional"]["version"]
                verify(page, page.locator(".day-origin").last, trial, width)
            with page.expect_response(lambda r: "/api/desk?" in r.url) as again:
                page.reload()
            assert again.value.json()["prepared"] == future and not failures, failures
            page.close()
        browser.close()


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--port", type=int, default=8769)
    cli.add_argument("--output", type=Path)
    args = cli.parse_args()
    main(args.port, args.output)
