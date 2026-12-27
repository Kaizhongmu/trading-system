"""Open pending public Web evidence on both layouts. Only GETs against a local research copy."""
import argparse
from pathlib import Path
from playwright.sync_api import sync_playwright, expect


def paper_display(page, papers, width, output, section):
    if not papers:
        return
    pane = page.locator(".paper-handoff")
    pane.wait_for()
    entries = pane.locator(":scope > details")
    assert entries.count() == len(papers)
    for i, item in enumerate(papers):
        row = entries.nth(i)
        expect(row.locator("summary").first).to_contain_text(item["title"])
        assert not item["usable"] and len(item["missing"]) == 6
        row.locator("summary").first.click()
        expect(row).to_contain_text(item["lead"][:12])
        expect(row.locator("a.reference")).to_have_attribute("href", item["reference"]["url"])
        if item.get("edition"):
            expect(row).to_contain_text(item["edition"][:12])
            expect(row).to_contain_text("原件已到，待补提案")
        elif item["status"] == "awaiting_material":
            expect(row).to_contain_text("待收原件")
            assert "实收" not in row.inner_text()
        previous = item.get("previous")
        if previous:
            assert previous["same_edition"] is None
            expect(row).to_contain_text(previous["reference"][:12])
            for d in previous["decisions"]:
                expect(row).to_contain_text(d["rule"][:12])
                expect(row).to_contain_text(d["model"][:12])
                if d["status"] == "PENDING":
                    expect(row).to_contain_text("待补样本")
                if d["reasons"] == ["S31_S34_WARMUP"]:
                    expect(row).to_contain_text("有效交易日不足")
            if output:
                row.screenshot(path=output / f"paper-{section}-{width}.png")
        else:
            assert "此前单独登记" not in row.inner_text()
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        row.locator("summary").first.click()
    print(
        width,
        section,
        [(p["lead"][:12], p["status"], len(p.get("previous", {}).get("decisions", []))) for p in papers],
        flush=True,
    )


def check(page, port, width, output):
    page.set_default_timeout(20000)
    errors, writes = [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("request", lambda x: writes.append(x.method) if x.method != "GET" else None)
    previous = None
    for _ in range(2):
        with page.expect_response(lambda r: "/api/desk?" in r.url) as found:
            if previous:
                page.reload()
            else:
                page.goto(f"http://127.0.0.1:{port}/#research")
        d = found.value.json()
        rows = d["briefs"]["rows"]
        summary = d["briefs"]["counts"]
        if previous:
            assert previous == rows
        previous = rows
        assert d["mode"] == "local" and not d["production"]
        panel = page.locator(".brief-list")
        panel.wait_for()
        assert panel.locator(":scope > details").count() == len(rows)
        count = 0
        claims, revisions = {}, []
        for i, row in enumerate(rows):
            if not row.get("support"):
                continue
            item = panel.locator(":scope > details").nth(i)
            item.locator("summary").first.click()
            detail = item.locator(".brief-detail")
            expect(detail).to_contain_text("未经独立复核")
            if any(s["host_in_topics"] for s in row["support"]):
                expect(detail).to_contain_text("行业栏含网址")
            if row["status"] == "awaiting_review":
                count += 1
                expect(detail).to_contain_text(row["packet"][:12])
                copies = [x for x in row["support"] if x.get("reading")]
                expect(detail.locator(".draft-reading")).to_have_count(len(copies))
                for j, src in enumerate(copies):
                    link = src["reading"]
                    assert link["usable"] is False
                    assert link["body_seen"] and link["first_knowable"] and link["submitted"]
                    block = detail.locator(".draft-reading").nth(j)
                    expect(block).to_be_visible()
                    expect(block).to_contain_text("本机最早可知")
                    expect(block).to_contain_text("待核事实")
                    expect(block).to_contain_text("原文观点与归属 · 待核")
                    for fact in link["facts"]:
                        expect(block).to_contain_text(fact)
                    for statement in link["opinions"]:
                        expect(block).to_contain_text(statement["speaker"])
                        expect(block).to_contain_text(statement["opinion"])
                    source = detail.locator("a.reference").and_(detail.get_by_role("link")).all()
                    assert any(a.get_attribute("href") == link["reference"]["url"] for a in source)
                    assert panel.evaluate("el=>el.scrollHeight<=el.clientHeight+1")
                    block.locator(".cols p").last.scroll_into_view_if_needed()
                    expect(block.locator(".cols p").last).to_be_in_viewport()
                    claims[src["edition"]] = (len(link["facts"]), len(link["opinions"]))
                    if output and row.get("earlier_topics") and not revisions:
                        item.screenshot(path=output / f"reading-{width}.png")
                for past in row.get("earlier_topics", []):
                    revisions.append((i, past))
                for source in row["support"]:
                    if source.get("edition"):
                        expect(detail).to_contain_text(source["edition"][:12])
                        assert source["received"]
                if row.get("measurement"):
                    m = row["measurement"]
                    expect(item.locator("summary").first).to_contain_text(m["metric"])
                    expect(detail).to_contain_text(f"{m['value']} {m['unit']}")
                    if output and not (output / f"brief-{width}.png").exists():
                        item.screenshot(path=output / f"brief-{width}.png")
            else:
                assert not any(s.get("reading") for s in row["support"])
                expect(detail.locator(".draft-reading")).to_have_count(0)
                assert "待核值" not in detail.inner_text()
                assert "value" not in row.get("measurement", {})
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            item.locator("summary").first.click()
        indices = {item["draft"]: i for i, item in enumerate(rows)}
        for i, past in revisions:
            current = panel.locator(":scope > details").nth(i)
            original = panel.locator(":scope > details").nth(indices[past])
            assert rows[indices[past]]["status"] == "blocked"
            current.locator("summary").first.click()
            current.get_by_text("查看原稿 " + past[:12], exact=True).click()
            expect(original.locator("summary").first).to_be_focused()
            expect(original).to_contain_text("另稿待核")
            current.locator("summary").first.click()
            original.get_by_text("查看待核更正稿 " + rows[i]["packet"][:12], exact=True).click()
            expect(current.locator("summary").first).to_be_focused()
            expect(current.locator(".draft-reading").first).to_be_visible()
            current.locator("summary").first.click()
            original.locator("summary").first.click()
        print(width, "Web readings", list(claims.values()), "linked drafts", len(revisions), flush=True)
        assert count == summary.get("awaiting_review", 0)
        paper_display(page, d["briefs"]["papers"], width, output, "research")
        print(width, summary, [r["packet"][:12] for r in rows if r.get("packet")], flush=True)
    if d["briefs"]["papers"]:
        with page.expect_response(lambda r: "/api/desk?" in r.url) as current:
            page.locator('nav a[href="#log"]').click()
        assert current.value.json()["briefs"]["papers"] == d["briefs"]["papers"]
        paper_display(page, d["briefs"]["papers"], width, output, "log")
    assert not errors and not writes, (errors, writes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8769)
    parser.add_argument("--output", type=Path)
    options = parser.parse_args()
    with sync_playwright() as session:
        browser = session.chromium.launch(channel="chrome", headless=True)
        for width in [1360, 390]:
            page = browser.new_page(viewport=dict(width=width, height=880))
            try:
                check(page, options.port, width, options.output)
            finally:
                page.close()
        browser.close()
