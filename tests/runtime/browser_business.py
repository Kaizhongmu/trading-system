"""Read-only verification against a local run with settled forecasts and an approved archive."""
import argparse
import math
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from playwright.sync_api import sync_playwright


def request_history(page, archived):
    if archived:
        page.get_by_role("button", name="取回历史样本", exact=True).click()


def check_new_trial(page, data):
    """During a legacy weekend, read both versions without changing the selection."""
    from playwright.sync_api import expect

    first = data.get("prepared") or {}
    saved, trial = first.get("card") or {}, data.get("provisional") or {}
    slot = trial.get("day_slot") or {}
    if not (
        data.get("mode") == "local"
        and (data.get("market") or {}).get("phase") == "closed"
        and first.get("revision") == "friday"
        and not saved.get("day_slot")
        and not first.get("holds")
        and not data.get("provisional_holds")
        and saved.get("symbol") == data["selection"]["symbol"] == trial.get("symbol")
        and saved.get("target")
        == data["market"]["next_market"]
        == trial.get("target")
        == slot.get("target")
        and slot.get("p_up") is not None
        and saved.get("at", "") < trial.get("at", "")
    ):
        return
    area = page.locator("#modelPair article").last
    preview = area.locator(".trialPair")
    assert saved["version"] != trial["version"]
    expect(area).to_have_attribute("data-prior", saved["version"])
    expect(preview).to_have_attribute("data-trial", trial["version"])
    p = 0.5 * math.erfc(-trial["mu_close"] / slot["sigma_close"] / math.sqrt(2))
    assert math.isclose(p, slot["p_up"], abs_tol=1e-9)
    expect(preview).to_contain_text(f"{p * 100:.1f}%")
    if slot["heat"]["status"] == "ready":
        expect(preview).to_contain_text(f"{slot['heat']['probability'] * 100:.1f}%")
    expect(preview).to_contain_text("未启用")
    print("independent trial, original Friday version and close probability verified", flush=True)


def replay_result(response, run, symbol, day):
    parsed = urlsplit(response.url)
    return parsed.path == "/api/result" and parse_qs(parsed.query, keep_blank_values=True) == {
        "day": [day],
        "symbol": [symbol],
        "run": [run],
    }


def archived_day(page, symbol, report, target):
    """The home page loads no old journals. Explicitly choose the sealed daily result."""
    trigger = page.get_by_role("button", name=f"按日期核对 {symbol} 的结果", exact=True)
    trigger.wait_for()
    trigger.click()
    versions = page.get_by_label(f"{symbol} 的回放版本", exact=True)
    if versions.input_value() != report["run"]:
        versions.select_option(report["run"])
    page.get_by_label(f"{symbol} 的历史结果日期", exact=True).select_option(target["day"])
    expected = target["actual_id"] - target["mu_id"]
    assert f"{expected:.2f} bp" in page.locator(".company-days").inner_text()
    page.get_by_role("button", name="打开当日日卡", exact=True).click()
    page.get_by_role("button", name="查看事后结果与后续模型", exact=True).first.click()


def exercise(page, width, destination, port, archived=False):
    failures = []
    page.set_default_timeout(180000 if archived else 25000)
    page.on("pageerror", lambda error: failures.append(error.name))
    page.on(
        "console", lambda msg: failures.append(msg.type) if msg.type in ("error", "warning") else None
    )
    with page.expect_response(lambda r: "/api/desk?view=current" in r.url) as opened:
        page.goto(f"http://127.0.0.1:{port}/")
    current = opened.value.json()
    assert current["view"] == "current" and current["report"] is None
    assert current["mode"] == "local" and current["selection"] and current["research"]
    if current.get("chart") and not current["chart"].get("error"):
        page.locator("#tape h2").wait_for()
        assert page.url.endswith("#live")
        page.locator('nav a[href="#research"]').click()
    page.get_by_label("历史研究方向", exact=True).wait_for()
    report_query = "/api/desk?view=report" if archived else "/api/desk?"
    with page.expect_response(lambda r: report_query in r.url) as checked:
        page.locator('nav a[href="#report"]').click()
    report = checked.value.json()["report"]
    assert report and report["run"] in current["runs"]
    page.get_by_label("评估目标", exact=True).wait_for()
    print(width, "first page and sealed replay independent", flush=True)
    # A local journal can return its own day first. Never accept it for this run.
    symbol = current["selection"]["symbol"]
    target = next(
        d
        for d in reversed(report["days"])
        if d.get("symbol") == symbol and d.get("daily") and d.get("settled")
    )
    with page.expect_response(
        lambda r: replay_result(r, report["run"], symbol, target["day"])
    ) as pending:
        with page.expect_response(lambda r: "/api/desk?" in r.url) as today:
            page.locator('nav a[href="#day"]').click()
        if archived:
            check_new_trial(page, today.value.json())
            archived_day(page, symbol, report, target)
    row = pending.value.json()
    assert pending.value.ok and row["run"] == report["run"] and row["status"] == "mature"
    box = (
        page.locator(".panel")
        .filter(has=page.locator("p").filter(has_text="隔离回放 · " + report["run"] + "　·　单独查看事后结果"))
        .last
    )
    group = box.locator(".outcome").first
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
    select = box.get_by_label("核对交易日", exact=True).first
    if select.locator("option").count() > 1:
        date = select.locator("option").nth(1).get_attribute("value")
        with page.expect_response(lambda r: replay_result(r, report["run"], symbol, date)) as pending:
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
        if archived:
            page.locator("#environment").select_option(value="")
            request_history(page, archived)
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

    def day_review(value, capture=False):
        section = panel.locator(".history-day")
        r = value["day_review"]
        if not r:
            assert not section.count()
            return
        assert (
            r["symbol"] == value["symbol"]
            and r["day"] == value["day"]
            and r["version"] == value["point"]["version"]
        )
        assert r["issued"] == sum(z["issued"] for z in value["slots"])
        assert (
            r["labeled"] == r["issued"] - r["missing_targets"]
            and r["paired"] == r["labeled"] - r["unpaired"]
        )
        text = section.inner_text()
        assert r["symbol"] in text and r["day"] in text and r["version"][:12] in text
        assert f"缺实际值 {r['missing_targets']} 格" in text
        for key in ("all_labeled", "common"):
            item = r[key]
            if item:
                for k, m in item["sides"].items():
                    assert f"{m['mae_bps']:.2f}" in text
                    assert f"{m['rmse_bps']:.2f}" in text
                    assert f"{m['log_score']:.6f}" in text
                    assert f"{m['width_90_bps']:.2f}" in text
                    if m["votes"]:
                        assert f"{m['hits']}/{m['votes']}" in text
                    if k != "model":
                        assert f"{item['delta'][k]:.6f}" in text
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        if destination and capture:
            section.scroll_into_view_if_needed()
            section.screenshot(path=str(destination / ("daily-study-" + str(width) + ".png")))
        return text

    field("时格").wait_for()
    day_review(source, True)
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
        day_review(result)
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
    assert end["day_review"] == new["day_review"]
    if end.get("point"):
        assert end["point"]["version"][:12] in panel.inner_text()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    print(
        width,
        "history selection, four contributions, probability, gap, change, date and last slot",
        flush=True,
    )

    def revisit(previous):
        with page.expect_response(lambda r: "/api/history-point?" in r.url) as response:
            page.reload()
            request_history(page, archived)
        readback = response.value.json()
        field("时格").wait_for()
        for k in ("day", "symbol", "slot", "point", "day_review", "follow_up", "status", "reason"):
            assert readback[k] == previous[k], k
        assert readback["checked_at"] > previous["checked_at"]
        assert field("股票").input_value() == previous["symbol"]
        assert field("日期").input_value() == previous["day"]
        assert field("时格").input_value() == ("" if previous["slot"] is None else str(previous["slot"]))
        if previous["point"]:
            expected = previous["point"]
            assert expected["version"][:12] in panel.inner_text()
            assert f"{expected['mean_bps']:.4f} bp" in panel.inner_text()
        day_review(readback)

    revisit(end)
    # Simulate withdrawal on manual refresh without touching the archive or
    # actually requesting downloads. Reload must verify the same issued record.
    page.route("**/api/refresh", lambda r: r.fulfill(json={}), times=1)
    page.route("**/api/history-point?*", lambda r: r.fulfill(json={"status": "missing"}), times=1)
    with page.expect_response(lambda r: "/api/history-point?" in r.url):
        page.locator("#refresh").click()
        request_history(page, archived)
    panel.get_by_text("本机缺完整研究原件。", exact=True).wait_for()
    assert not panel.locator(".history-day").count()
    revisit(end)
    # The last requested record, even if unavailable, takes priority over a
    # previously returned price. Suppress just that read without changing the server.
    page.route("**/api/history-point?*", lambda r: r.fulfill(json={}), times=1)
    field("时格").select_option(index=0)
    panel.get_by_role("button", name="重新读取", exact=True).wait_for()
    assert not panel.locator(".history-day").count()
    with page.expect_response(lambda r: "/api/history-point?" in r.url) as retried:
        page.reload()
        request_history(page, archived)
    preheat = retried.value.json()
    assert preheat["symbol"] == end["symbol"] and preheat["day"] == end["day"]
    assert preheat["slot"] == 0 and preheat["status"] == "gap"
    field("时格").wait_for()
    revisit(preheat)
    assert "不足 30 分钟" in panel.inner_text() and preheat["point"] is None

    # Visit a discontinuous member-day and a full outage inside the approved prefix.
    change("股票", 2)
    partial = change("日期", 4)
    if partial["day_review"] and partial["day_review"]["missing_targets"]:
        assert partial["day_review"]["gap_slots"] > 0
        print(
            width,
            "interrupted",
            partial["day_review"]["issued"],
            partial["day_review"]["labeled"],
            flush=True,
        )
    missing = change("日期", len(source["days"]) - 1)
    if missing["reason"] == "NO_ISSUED_SLOT":
        assert not missing["point"] and not missing["day_review"]
        assert "没有可核的已发时格" in panel.inner_text()
    # Leave during a real poll. The outgoing request may be canceled by
    # navigation, unlike a read failure on the newly loaded page.
    page.wait_for_event("request", predicate=lambda q: "/api/desk?view=current" in q.url)
    revisit(missing)
    if missing["reason"] == "NO_ISSUED_SLOT":
        assert "没有可核的已发时格" in panel.inner_text() and "全天未发" in field("时格").inner_text()
    with page.expect_response(lambda r: "/api/history-point?" in r.url) as pending:
        panel.get_by_role("button", name="回到初始样本", exact=True).click()
    again = pending.value.json()
    field("时格").wait_for()
    assert again["day_review"] == source["day_review"]
    day_review(again)
    print(width, "restored selected record, gap and full outage from a new source read", flush=True)
    # A more recent saved result may cover daily prices only. Reopen the
    # exact intraday journal identified on the report tab above.
    with page.expect_response(lambda r: "/api/desk?run=" + report["run"] in r.url) as replay:
        page.locator("#environment").select_option(value=report["run"])
    result = replay.value.json()
    assert result["run"] == report["run"] and result["navigation"] and not result.get("price_study")
    page.get_by_label("查看时格", exact=True).wait_for()
    assert not field("股票").count()
    assert not page.locator("canvas.ohlc").count()
    assert not failures, failures


def exercise_address(page, width, destination, port, unselected=False, archived=False):
    from playwright.sync_api import expect

    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.set_default_timeout(180000 if archived else 32000)
    base = f"http://127.0.0.1:{port}"
    query = lambda response: "/api/history-point?" in response.url
    writes = []
    if unselected:
        page.on("request", lambda req: writes.append(req.url) if req.method == "POST" else None)
        page.goto(base + "/")
        expect(page.get_by_role("button", name="设置股票", exact=True)).to_be_visible()
    with page.expect_response(query) as opened:
        if unselected:
            page.get_by_role("link", name="查看历史六分钟结果").click()
        else:
            page.goto(base + "/#live")
        request_history(page, archived)
    initial = opened.value.json()
    p = initial["point"]
    assert initial["status"] == "verified" and p["actual_bps"] is not None
    assert math.isclose(p["actual_bps"] - p["mean_bps"], p["error_bps"], abs_tol=1e-9)
    jump = page.get_by_role("link", name="打开本格结果链接")
    address = jump.get_attribute("href")
    parts = urlsplit(address)
    assert not parts.netloc and parts.fragment == "live"
    assert parse_qs(parts.query) == dict(
        sample=[initial["sample"]], day=[initial["day"]], slot=[str(initial["slot"])]
    )
    # A different choice already in the tab must not override the explicit link.
    with page.expect_response(query) as changed:
        page.get_by_label("复盘股票", exact=True).select_option(index=1)
    assert changed.value.json()["symbol"] != initial["symbol"]
    for i in range(2):
        with page.expect_response(query) as source:
            if i:
                page.reload()
            else:
                page.goto(base + address)
        x = source.value.json()
        assert (
            x["point"] == p
            and x["evidence"] == initial["evidence"]
            and x["follow_up"] == initial["follow_up"]
        )
        expect(page.locator("#mode")).to_have_text("历史复盘")
        area = page.locator(".panel").filter(has=page.get_by_text("按股票和时格复盘", exact=True))
        expect(area).to_contain_text(p["version"][:12])
        expect(area).to_contain_text(f'{p["error_bps"]:.2f} bp')
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    if destination:
        page.screenshot(path=str(destination / f"point-link-{width}.png"))
    with page.expect_response(query) as restored:
        page.get_by_role("link", name="返回盘中预测，改选历史时格").click()
        request_history(page, archived)
    assert restored.value.json()["point"] == p and not urlsplit(page.url).query
    if unselected:
        expect(page.get_by_role("button", name="设置股票", exact=True)).to_be_visible()
        expect(page.get_by_label("复盘股票", exact=True)).to_have_value(initial["symbol"])
        expect(page.get_by_label("复盘时格", exact=True)).to_have_value(str(initial["slot"]))
        expect(area).to_contain_text(f'{p["error_bps"]:.2f} bp')
        assert not writes, writes
        if destination:
            page.screenshot(path=str(destination / f"empty-ledger-{width}.png"))
        with page.expect_response(query) as reread:
            page.reload()
            request_history(page, archived)
        assert reread.value.json()["point"] == p and not writes
    with page.expect_response(query) as unissued:
        page.get_by_label("复盘时格", exact=True).select_option("0")
    gap = unissued.value.json()
    assert gap["slot"] == 0 and gap["point"] is None and gap["reason"] == "SHORT_WINDOW"
    expect(area).to_contain_text("09:32:00 ET · 未发")
    with page.expect_response(query) as linked_gap:
        jump.click()
    assert linked_gap.value.json()["sample"] == gap["sample"]
    expect(area).to_contain_text("09:32:00 ET · 未发")
    expect(area).to_contain_text("开盘后尚不足 30 分钟")
    expect(area).not_to_contain_text(p["version"][:12])
    for wrong in [address.replace(initial["sample"], "0" * 24), address.replace("#live", "&slot=0#live")]:
        page.goto(base + wrong)
        expect(page.locator("body")).to_contain_text("此链接与已核材料、日期或时格不符")
        expect(page.locator("body")).not_to_contain_text(p["version"][:12])
        expect(page.get_by_label("复盘股票", exact=True)).to_have_count(0)
    assert not failures, failures
    print(width, address, p["version"][:12], p["mean_bps"], p["actual_bps"], p["error_bps"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    parser.add_argument("--address", action="store_true")
    parser.add_argument("--unselected", action="store_true")
    parser.add_argument(
        "--archived",
        action="store_true",
        help="Select a sealed remote study and opt into temporary history reads",
    )
    parser.add_argument("--port", type=int, default=8769)
    args = parser.parse_args()
    with sync_playwright() as c:
        browser = c.chromium.launch(channel="chrome", headless=True)
        for w, h in ((1360, 920), (390, 844)):
            screen = browser.new_page(viewport=dict(width=w, height=h), locale="zh-CN")
            # This verifier may be pointed at the owner's working desk.
            # Only the explicit one-shot refresh mock below handles a POST.
            screen.route(
                "**/api/**",
                lambda route: route.continue_() if route.request.method == "GET" else route.abort(),
            )
            try:
                if args.address or args.unselected:
                    exercise_address(screen, w, args.output, args.port, args.unselected, args.archived)
                else:
                    exercise(screen, w, args.output, args.port, args.archived)
            finally:
                screen.close()
        browser.close()
