"""Run against a private replica using only its saved symbols and actual archived inputs."""
import argparse
from pathlib import Path
from math import log, isclose
from playwright.sync_api import sync_playwright


def exercise(client, port, width, peer, output, *, listed=False, from_company=False):
    page = client.new_page(
        viewport={"width": width, "height": 844 if width == 390 else 920}, locale="zh-CN"
    )
    page.set_default_timeout(30000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    with page.expect_response(lambda r: "/api/desk?" in r.url) as load:
        page.goto(f"http://127.0.0.1:{port}/#research")
    page.locator("#openReplay").click()
    page.locator("#runReplay:enabled").wait_for()
    first = page.locator("#replaySymbol").input_value()
    pick = page.locator("#replaySymbol")
    if listed:
        choices = pick.locator("option").evaluate_all(
            """rows=>rows.filter(o=>o.textContent.includes('名单日线')).map(o=>o.value)"""
        )
        assert choices
        pick.select_option(value=choices[-1 if peer else 0])
        assert "不使用试阅评分" in page.locator("#replayScope").inner_text()
    elif peer:
        pick.select_option(index=1)
        assert first in page.locator("#replayScope").inner_text()
    selected = pick.input_value()
    if from_company:
        page.locator("#closeReplay").click()
        firms = load.value.json()["research"]["archive"]["companies"]
        firm = next(x for x in firms if x["symbol"] == selected)
        section = page.locator("summary").filter(has_text=selected + " · " + firm["detail"]["name"]).last
        section.click()
        section.locator("..").get_by_role("button", name="按 " + selected + " 回放", exact=True).click()
        page.locator("#runReplay:enabled").wait_for()
        assert pick.input_value() == selected
        if listed:
            assert "不使用试阅评分" in page.locator("#replayScope").inner_text()
    end = page.locator("#replayEnd").input_value()
    assert page.evaluate(
        "document.querySelector('#replayDialog').scrollWidth<=document.querySelector('#replayDialog').clientWidth"
    )
    if output:
        page.screenshot(path=str(output / f"choose-study{width}.png"))
    with page.expect_response(
        lambda r: r.url.endswith("/api/replay") and r.request.method == "POST"
    ) as reply:
        page.locator("#runReplay").click()
    job = reply.value.json()
    assert reply.value.status == 202 and job["last"] == end and job["symbol"] == selected, job
    print(width, first, "→", selected, job["run"], flush=True)
    page.locator("#closeReplay").click()
    page.reload()
    page.locator("#openReplay").click()
    page.wait_for_function("()=>document.querySelector('#replayActions button')", timeout=200000)
    note = page.locator("#replayProgress").inner_text()
    print(width, note, flush=True)
    assert selected in note and "已结算" in note
    reads = []
    page.on(
        "request",
        lambda q: reads.append(q.url) if "/api/desk?" in q.url and job["run"] in q.url else None,
    )
    page.get_by_role("button", name="查看当日日卡").click()
    page.get_by_role("button", name="查看事后结果与后续模型").wait_for()
    assert page.locator("#environment").input_value() == job["run"]
    assert page.locator("#day").input_value() == end
    with page.expect_response(lambda r: "/api/result?" in r.url) as reply:
        page.get_by_role("button", name="查看事后结果与后续模型").click()
    row = reply.value.json()
    assert len(reads) == 1, reads
    assert row["symbol"] == selected and row["day"] == end and row["status"] == "mature"
    result = page.locator(".outcome").first
    result.wait_for()
    view = result.inner_text()
    assert row["card_version"][:12] in view
    if listed:
        assert not row["minute_scheduled"] and "本次未安排盘中预测" in view
        assert "停报 0 格" not in view
    p = next(x for x in row["points"] if x["target"] == "intraday")
    bar = row["prices"]["session"]
    error = 10000 * log(bar["close"] / bar["open"]) - p["model"]["mean_bps"]
    assert isclose(error, p["model"]["error_bps"], abs_tol=1e-8)
    assert f"{error:.2f} bp" in view
    print(width, row["card_version"][:12], p["model"]["mean_bps"], p["actual_bps"], error, flush=True)
    result.scroll_into_view_if_needed()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    if output:
        page.screenshot(path=str(output / f"result-study{width}.png"))
    page.locator('nav a[href="#report"]').click()
    page.locator('[aria-label="评估目标"]').wait_for()
    assert job["run"] == page.locator("#environment").input_value()
    if listed:
        assert "仅日线研究" in page.locator("#body").inner_text()
        assert not page.locator('[aria-label="评估目标"] option[value="six_minutes"]').count()
        page.locator('nav a[href="#live"]').click()
        page.get_by_text("本次未运行盘中预测", exact=False).first.wait_for()
    page.locator('nav a[href="#day"]').click()
    if listed:
        page.locator("#day").select_option(job["first"])
        page.get_by_text("制卡时研究名单尚未核验", exact=False).first.wait_for()
        assert not page.get_by_role("button", name="查看事后结果与后续模型").count()
    page.locator("#environment").select_option("")
    page.wait_for_function("s=>state?.mode==='local'&&state?.selection.symbol===s", arg=first)
    assert not errors, errors
    page.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--from-company", action="store_true")
    parser.add_argument(
        "--listed",
        action="store_true",
        help="select a separate dated daily list whose first study day predates verification",
    )
    parser.add_argument("--width", type=int, choices=[1360, 390])
    args = parser.parse_args()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        for width in [args.width] if args.width else [1360, 390]:
            exercise(
                browser,
                args.port,
                width,
                width == 1360,
                args.output,
                listed=args.listed,
                from_company=args.from_company,
            )
        browser.close()
