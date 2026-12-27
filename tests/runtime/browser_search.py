"""Read Web Search intake from the normal research page. GET only, no external page opens."""
import argparse
from pathlib import Path

from playwright.sync_api import sync_playwright, expect


def inspect(page, port, width, output):
    page.set_default_timeout(22000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on(
        "request",
        lambda q: errors.append("external or write")
        if q.method != "GET" or not q.url.startswith(f"http://127.0.0.1:{port}/")
        else None,
    )
    earlier = None
    for _ in range(2):
        with page.expect_response(lambda r: "/api/desk?" in r.url) as got:
            if earlier:
                page.reload()
            else:
                page.goto(f"http://127.0.0.1:{port}/#research")
        d = got.value.json()
        assert d["mode"] == "local" and not d["production"] and not d["orders"]
        batch = d["web_index"]
        if earlier:
            assert batch == earlier
        earlier = batch
        seen = {}
        news = {n["ref"]: n for n in d["research"]["news"]}
        panel = page.locator(".web-index")
        expect(panel).to_be_visible()
        expect(panel).to_contain_text(batch["batch"][:12])
        expect(panel).to_contain_text("实查 " + str(batch["attempted"]))
        expect(panel).to_contain_text("返回 " + str(batch["hits"]) + " 项")
        expect(panel).to_contain_text("新增 " + str(batch["added"]) + " 条")
        entries = panel.locator(":scope>details")
        expect(entries).to_have_count(batch["attempted"])
        inspected = 0
        for i, item in enumerate(t for t in batch["topics"] if t["status"] != "not_requested"):
            row = entries.nth(i)
            row.locator("summary").first.click()
            body = row.locator(".web-result")
            expect(body).to_be_visible()
            expect(body.locator(".lead-note")).to_have_count(len(item["results"]))
            for j, hit in enumerate(item["results"]):
                article = news[hit["lead"]]
                assert article["status"] == "lead" and article["method"] == hit["method"]
                assert article["in_window"] is hit["in_window"]
                assert not article["usable"] and not article["body_seen_at"]
                card = body.locator(".lead-note").nth(j)
                expect(card).to_contain_text(article["title"])
                expect(card.locator("a.reference")).to_have_attribute("href", article["reference"]["url"])
                expect(card).to_contain_text(hit["lead"][:12])
                expect(card).to_contain_text("本轮窗口内" if hit["in_window"] else "已过窗")
                if not seen:
                    card.get_by_role("button", name="核对这条档案").click()
                    exact = page.locator(".feed>details[open]")
                    expect(exact).to_have_count(1)
                    expect(exact).to_have_attribute("data-ref", hit["lead"])
                    expect(exact.locator("a.reference")).to_have_attribute(
                        "href", hit["reference"]["url"]
                    )
                    page.get_by_role("searchbox", name="检索新闻").fill("")
                seen[hit["lead"]] = hit
            if item["unlinked"]:
                body.locator("details summary").click()
                for text in item["unlinked"]:
                    expect(body.locator("details")).to_contain_text(text)
                assert not body.locator("details a").count()
                inspected += len(item["unlinked"])
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            if output and item["topic"] == "Issuer IR":
                row.screenshot(path=output / f"search-{width}.png")
            row.locator("summary").first.click()
        assert len(seen) == batch["visible"]
        if seen:
            sample = next(iter(seen.values()))
            find = page.get_by_role("searchbox", name="检索新闻")
            for query in (sample["lead"][:12], sample["lead"], sample["title"]):
                find.fill(query)
                result = find.locator("../..").locator(".feed>details").filter(has_text=sample["lead"])
                expect(result).to_have_count(1)
            expect(result).to_be_visible()
            result.locator("summary").first.click()
            expect(result).to_contain_text("仅供核对线索")
            expect(result).to_contain_text(sample["lead"])
            expect(result.locator("a.reference")).to_have_attribute("href", sample["reference"]["url"])
        print(
            width,
            batch["batch"][:12],
            batch["attempted"],
            batch["hits"],
            len(seen),
            inspected,
            batch["at"],
            flush=True,
        )
        assert not errors, errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8769)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    with sync_playwright() as driver:
        browser = driver.chromium.launch(channel="chrome", headless=True)
        for width in (1360, 390):
            page = browser.new_page(viewport=dict(width=width, height=880), locale="zh-CN")
            try:
                inspect(page, args.port, width, args.output)
            finally:
                page.close()
        browser.close()
