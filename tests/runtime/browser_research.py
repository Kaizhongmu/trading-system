"""Optional real, read-only acceptance of licensed local research extracts."""
import argparse
from pathlib import Path
from playwright.sync_api import sync_playwright, expect


def exercise(page, port, width, where, leads):
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.set_default_timeout(15000)
    with page.expect_response(lambda r: "/api/desk?" in r.url) as response:
        page.goto(f"http://127.0.0.1:{port}/#research")
    assert response.value.ok
    data = response.value.json()
    r = data["research"]
    history = r["history"]
    rows = history["directions"]
    assert rows and not history["approved_for_prediction"]
    if leads:
        note = next(n for n in data["notes"] if n["role"] == "agent1" and n.get("checks"))
        source = page.get_by_label("检索新闻", exact=True)
        route = page.get_by_label("新闻来源", exact=True)
        source.wait_for()
        route.select_option("Web Search")
        for i, item in enumerate(note["items"]):
            ref = note["checks"][i]["article_ref"]
            record = next(x for x in r["news"] if x["ref"] == ref)
            assert not record["usable"] and record["reference"]["url"] == item["url"]
            source.fill(item["finding"][:17])
            line = page.locator(".feed details").filter(has_text=item["title"]).first
            line.locator("summary").click()
            expect(line).to_contain_text("待核线索 · 未供预测")
            expect(line).to_contain_text(item["finding"])
            expect(line).to_contain_text(item["limitation"])
            expect(line.locator("a")).to_have_attribute("href", item["url"])
            expect(line.locator("a")).to_have_attribute("referrerpolicy", "no-referrer")
            expect(line).to_contain_text("关联草稿")
            if i == 0 and where:
                line.scroll_into_view_if_needed()
                page.screenshot(path=str(where / f"lead{width}.png"))
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        route.select_option("Apple News")
        assert not page.locator(".feed .lead-note").count()
        source.fill("")
        route.select_option("")
        print(width, len(note["items"]), "live lead references, preview and limits OK", flush=True)
    direction = page.get_by_label("历史研究方向", exact=True)
    direction.wait_for()
    first = next(x for x in rows if x["selected"])
    expect(direction).to_have_value(first["ref"])
    doc = next(
        x
        for x in history["items"]
        if x["ref"] in first["source_refs"] and x.get("facts") and x.get("attributed_opinions")
    )
    expect(page.get_by_text(first["logic"], exact=True)).to_be_visible()
    page.locator("summary").filter(has_text=doc["article_ref"] + " · ").first.click()
    fact = page.get_by_text(doc["facts"][0], exact=True).first
    expect(fact).to_be_visible()
    expect(page.get_by_text(doc["attributed_opinions"][0]["speaker"], exact=False).first).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    if where:
        fact.scroll_into_view_if_needed()
        page.screenshot(path=str(where / f"fact{width}.png"))
    for item in rows:
        direction.select_option(item["ref"])
        expect(page.get_by_text(item["logic"], exact=True)).to_be_visible()
        expect(page.get_by_text(item["falsifiers"][0], exact=True)).to_be_visible()
    firms = r["archive"]["companies"]
    for firm in firms:
        summary = (
            page.locator("summary").filter(has_text=firm["symbol"] + " · " + firm["detail"]["name"]).last
        )
        summary.click()
        expect(page.get_by_text(firm["reasons"]["rule40"], exact=True).last).to_be_visible()
        record = summary.locator("..")
        record.get_by_text("核对四个财季", exact=True).click()
        fiscal = record.locator(".company-fiscal")
        data = firm["detail"]["rule40_inputs"]
        expect(fiscal).to_be_visible()
        amounts = fiscal.locator("tbody tr")
        expect(amounts).to_have_count(5)
        for i, line in enumerate([*data["periods"], data["total"]]):
            expect(amounts.nth(i)).to_contain_text(line.get("quarter", "四季合计"))
            cells = amounts.nth(i).locator("td").all_text_contents()
            rate = lambda x: f"{x:.2f}%" if x is not None else "—"
            assert cells[1:] == [
                line["revenue"],
                rate(line["growth_pct"]),
                line["operating_income"],
                rate(line["operating_margin_pct"]),
                line["prior_revenue"] or "—",
            ]
        assert ("上年仅有四季营收合计" in fiscal.inner_text()) == (data["prior_detail"] == "total_only")
        expect(fiscal).to_contain_text(f"{firm['detail']['rule40_pct']:.2f} 个百分点")
        expect(fiscal).to_contain_text(f"贡献 {firm['contributions']['rule40']:.4f} 分")
        from decimal import Decimal
        from statistics import median

        def score(row):
            raw = row["detail"]["rule40_inputs"]["total"]
            sales = Decimal(raw["revenue"])
            growth = sales / Decimal(raw["prior_revenue"]) - 1
            return 100 * (growth + Decimal(raw["operating_income"]) / sales)

        peers = [
            x
            for x in firms
            if x["symbol"] != firm["symbol"]
            and x["category"] == firm["category"]
            and x["detail"]["rule40_inputs"]["quarters"] == data["quarters"]
            and x["detail"]["rule40_inputs"]["unit"] == data["unit"]
        ]
        group = record.locator(".company-peers")
        expect(group).to_contain_text("试阅")
        assert firm["rank"] is None and firm["total"] is None
        if peers:
            difference = score(firm) - median(score(other) for other in peers)
            (found,) = r["archive"]["comparisons"][firm["symbol"]]
            assert abs(float(difference) - found["difference"]) < 1e-8
            expect(group).to_contain_text(f"相差 {difference:+.2f} 个百分点" if difference else "相差 0.00 个百分点")
            group.locator("summary").first.click()
            for row in [firm, *peers]:
                line = group.locator("tbody tr").filter(has_text=row["symbol"])
                expect(line).to_contain_text(f"{score(row):.4f}")
                for source in row["detail"]["rule40_inputs"]["source_ids"]:
                    expect(line).to_contain_text(source)
            if where and firm == firms[0]:
                group.screenshot(path=where / f"trial-peers-{width}.png")
            print(width, "comparison", len(peers), f"{difference:+.4f}", flush=True)
        else:
            expect(group).to_contain_text("没有同口径")
        if where and firm == firms[0]:
            fiscal.screenshot(path=where / f"quarters-{width}.png")
        summary.click()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    page.locator("#change").click()
    trial = page.locator("#trial")
    before = trial.inner_text()
    page.locator("[name=barrier]").fill("5")
    page.locator("[name=rule40]").fill("30")
    assert before != trial.inner_text() and "合计 100%" in trial.inner_text()
    for firm in firms:
        scores = firm["scores"]
        w = dict(firm["weights"], barrier=5, rule40=30)
        expected = [
            sum((value if value is not None else limit) * w[k] for k, value in scores.items()) / 100
            for limit in (1, 5)
        ]
        assert " – ".join(f"{x:.2f}" for x in expected) in trial.inner_text()
    page.locator("#cancel").click()
    page.locator('nav a[href="#day"]').click()
    old = page.get_by_label("历史更新记录", exact=True)
    old.wait_for()
    for company in r["old_changes"]:
        old.select_option(company["symbol"])
        entry = company["changes"]
        expect(page.get_by_text(entry[0]["facts"][0], exact=True).last).to_be_visible()
        for item in entry[1:]:
            expect(page.get_by_text(item["title"], exact=True).last).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    page.locator("#environment").select_option(index=1)
    page.get_by_label("选择观察日").wait_for()
    assert not old.count()
    if leads:
        page.locator('nav a[href="#research"]').click()
        page.get_by_label("检索新闻", exact=True).wait_for()
        assert not page.locator(".feed .lead-note").count()
    assert not errors, errors
    print(
        width,
        len(rows),
        "directions, fact, attributed view,",
        len(firms),
        "trial scores, weights, dated changes OK",
        flush=True,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8769)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--leads", action="store_true")
    args = parser.parse_args()
    with sync_playwright() as client:
        browser = client.chromium.launch(channel="chrome", headless=True)
        for w, h in ((1360, 920), (390, 844)):
            page = browser.new_page(viewport=dict(width=w, height=h), locale="zh-CN")
            try:
                exercise(page, args.port, w, args.output, args.leads)
            finally:
                page.close()
        browser.close()
