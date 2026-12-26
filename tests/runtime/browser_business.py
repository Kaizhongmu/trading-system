"""Read-only verification against a local run with settled forecasts and an approved archive."""
import argparse
import math
from pathlib import Path
from playwright.sync_api import sync_playwright


def exercise(page, width, destination, port):
    failures = []
    page.set_default_timeout(25000)
    page.on("pageerror", lambda error: failures.append(error.name))
    page.on(
        "console", lambda msg: failures.append(msg.type) if msg.type in ("error", "warning") else None
    )
    with page.expect_response(lambda r: "/api/result?" in r.url) as pending:
        page.goto("http://127.0.0.1:" + str(port) + "/#day")
    row = pending.value.json()
    assert pending.value.ok and row["run"] and row["status"] == "mature"
    group = page.locator(".outcome").first
    group.wait_for()
    point = next(p for p in row["points"] if p["target"] == "intraday")
    actual = 10000 * math.log(row["prices"]["session"]["close"] / row["prices"]["session"]["open"])
    assert math.isclose(point["actual_bps"], actual, abs_tol=1e-8)
    assert math.isclose(point["model"]["error_bps"], actual - point["model"]["mean_bps"], abs_tol=1e-8)
    assert row["symbol"] in group.inner_text() and row["day"] in group.inner_text()
    assert f"{point['model']['error_bps']:.2f} bp" in group.inner_text()
    assert row["card_version"][:12] in group.inner_text()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    group.scroll_into_view_if_needed()
    if destination:
        page.screenshot(path=str(destination / ("actual" + str(width) + ".png")))
    group.locator("summary").filter(has_text="当日公司评分与先验依据").first.click()
    panel = group.locator(".linked-scores")
    panel.wait_for()
    basis = row["basis"]
    assert basis["company"]["version"][:12] in panel.inner_text()
    assert basis["fitted_company"]["version"][:12] in panel.inner_text()
    assert basis["cohort"]["end"] in panel.inner_text()
    chosen = basis["precision"]["alpha_id_bps"]
    p = 1 / chosen["prior_variance"]
    q = basis["coefficient_inputs"]["multiplier"] / chosen["data_variance"]
    estimate = (chosen["prior"] * p + chosen["local"] * q) / (p + q)
    assert math.isclose(estimate, row["parameters"]["alpha_id_bps"]["estimate"], abs_tol=1e-8)
    assert f"{estimate:.2f} bp" in panel.inner_text()
    if basis["company"]["score"] is None:
        assert "暂无完整排名" in panel.inner_text()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    if destination:
        panel.scroll_into_view_if_needed()
        page.screenshot(path=str(destination / ("basis" + str(width) + ".png")))
    select = page.get_by_label("核对交易日", exact=True).first
    if select.locator("option").count() > 1:
        with page.expect_response(lambda r: "/api/result?" in r.url) as pending:
            select.select_option(index=1)
        previous = pending.value.json()
        assert previous["day"] != row["day"]
        group.wait_for()
        assert previous["day"] in group.inner_text()
        if previous["next_activation"]:
            assert previous["next_activation"]["card_version"] == row["card_version"]
            assert row["card_version"][:12] in group.inner_text()
    print(width, "daily adjusted for exact issue, observed price and follow-up", flush=True)
    with page.expect_response(lambda r: "/api/history-point?" in r.url) as pending:
        page.locator('nav a[href="#live"]').click()
    source = pending.value.json()
    assert source["status"] == "verified" and source["history_only"] and not source["eligible"]
    p = source["point"]
    assert math.isclose(
        p["intercept_bps"] + sum(x["contribution_bps"] for x in p["inputs"]), p["mean_bps"], abs_tol=1e-9
    )
    assert math.isclose(p["actual_bps"] - p["mean_bps"], p["error_bps"], abs_tol=1e-9)
    assert math.isclose(
        p["p_up"], 0.5 * math.erfc(-p["mean_bps"] / p["sigma_bps"] / math.sqrt(2)), abs_tol=1e-10
    )
    panel = page.locator(".panel").filter(has=page.get_by_text("按股票和时格复盘", exact=True))

    def field(k):
        return page.get_by_label("复盘" + k, exact=True)

    field("时格").wait_for()
    assert p["version"][:12] in panel.inner_text()
    assert f"{p['mean_bps']:.4f} bp" in panel.inner_text()
    assert f"{p['error_bps']:.2f} bp" in panel.inner_text()
    if source["follow_up"]["next_version"]:
        assert source["follow_up"]["next_version"][:12] in panel.inner_text()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    panel.scroll_into_view_if_needed()
    if destination:
        page.screenshot(path=str(destination / ("stock" + str(width) + ".png")))

    def change(key, i):
        with page.expect_response(lambda r: "/api/history-point?" in r.url) as pending:
            field(key).select_option(index=i)
        result = pending.value.json()
        field("时格").wait_for()
        return result

    assert change("时格", 0)["status"] == "gap"
    assert p["version"][:12] not in panel.inner_text()
    assert "不足 30 分钟" in panel.inner_text()
    other = change("股票", 1)
    assert other["symbol"] != source["symbol"] and other["symbol"] in panel.inner_text()
    new = change("日期", 1)
    assert new["day"] != source["day"] and new["day"] in panel.inner_text()
    end = change("时格", len(new["slots"]) - 1)
    assert int(field("时格").input_value()) == end["slot"]
    if end.get("point"):
        assert end["point"]["version"][:12] in panel.inner_text()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    print(
        width,
        "history selection, four contributions, probability, gap, change, date and last slot",
        flush=True,
    )
    page.locator("#environment").select_option(index=1)
    page.get_by_label("查看时格", exact=True).wait_for()
    assert not field("股票").count()
    assert not page.locator("canvas.ohlc").count()
    assert not failures, failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    parser.add_argument("--port", type=int, default=8769)
    args = parser.parse_args()
    with sync_playwright() as c:
        browser = c.chromium.launch(channel="chrome", headless=True)
        for w, h in ((1360, 920), (390, 844)):
            screen = browser.new_page(viewport=dict(width=w, height=h), locale="zh-CN")
            try:
                exercise(screen, w, args.output, args.port)
            finally:
                screen.close()
        browser.close()
