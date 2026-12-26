"""Open pending public Web evidence on both layouts. Only GETs against a local research copy."""
import argparse
from pathlib import Path
from playwright.sync_api import sync_playwright, expect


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
                assert "待核值" not in detail.inner_text()
                assert "value" not in row.get("measurement", {})
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            item.locator("summary").first.click()
        assert count == summary.get("awaiting_review", 0)
        print(width, summary, [r["packet"][:12] for r in rows if r.get("packet")], flush=True)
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
