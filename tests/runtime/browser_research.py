"""Optional real, read-only acceptance of licensed local research extracts."""
import argparse
from pathlib import Path
from playwright.sync_api import sync_playwright, expect


def exercise(page, port, width, where):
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
    args = parser.parse_args()
    with sync_playwright() as client:
        browser = client.chromium.launch(channel="chrome", headless=True)
        for w, h in ((1360, 920), (390, 844)):
            page = browser.new_page(viewport=dict(width=w, height=h), locale="zh-CN")
            try:
                exercise(page, args.port, w, args.output)
            finally:
                page.close()
        browser.close()
