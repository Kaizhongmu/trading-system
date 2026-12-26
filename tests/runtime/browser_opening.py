"""Verify which scheduled version the first real controller slot consumed in a private fixture."""
import argparse
from contextlib import ExitStack
from datetime import datetime
import json
from pathlib import Path
import subprocess
from threading import Event, Thread


def browse(records, output):
    from playwright.sync_api import sync_playwright, expect

    with sync_playwright() as engine:
        browser = engine.chromium.launch(channel="chrome", headless=True)
        for width in (1360, 390):
            seen = {}
            for stage, port, at in records:
                page = browser.new_page(viewport=dict(width=width, height=870), locale="zh-CN")
                failed = []
                page.on("pageerror", lambda e: failed.append(str(e)))
                page.on("response", lambda r: failed.append(r.status) if not r.ok else None)
                page.set_default_timeout(14000)
                page.clock.set_fixed_time(datetime.fromisoformat(at))
                view = "live" if stage.startswith("issued") else "day"
                with page.expect_response(lambda r: "/api/desk?" in r.url) as desk:
                    page.goto("http://127.0.0.1:" + str(port) + "/#" + view)
                current = desk.value.json()
                root = page.locator("#body")

                def locked():
                    focus = root.locator(".locked-gap")
                    expect(focus).to_be_visible()
                    expect(focus).to_contain_text("AAA · 当日未启用先验卡")
                    expect(focus).to_contain_text("当日锁定 AAA · 市场 BBB · 板块 CCC")
                    expect(focus).to_contain_text("缺少 2026-12-22 BBB 的合格日线")
                    if stage == "stop-switch":
                        expect(focus).to_contain_text("当前选择 EEE")
                    else:
                        expect(root).to_contain_text("日线已到 4 / 4")

                if stage.startswith("stop-"):
                    assert current["provisional"] is None and current["prepared"] is None
                    locked()
                    expect(root.locator("h2").first).to_contain_text("AAA")
                elif stage in ("missing", "filled"):
                    expect(root).to_contain_text("缺少 2026-12-22 BBB 的合格日线")
                    expect(root).to_contain_text("日线已到 4 / 4")
                    if stage == "missing":
                        assert current["provisional_missing"] == current["prepared"]["missing"]
                        expect(root).to_contain_text("先验卡暂未启用")
                        root.locator("summary").filter(has_text="非定时试算也未制卡").click()
                        expect(page.locator(".opening-missing").last).to_be_visible()
                    else:
                        expect(root).to_contain_text("当前仅为非定时试算")
                        expect(root).to_contain_text(current["provisional"]["version"][:12])
                elif stage == "changed":
                    assert current["card"]["symbol"] == "AAA" and not current["provisional"]
                    expect(root).to_contain_text("DDD · 非定时试算 · 暂停")
                    expect(root).to_contain_text("日频停报")
                    expect(root).to_contain_text("当日先验仍绑定 AAA")
                elif view == "day":
                    info = current["prepared"]
                    plan = info["opening"]
                    chosen = info.get("fallback", info)["card"]
                    seen[stage] = chosen
                    assert plan["picked"] == chosen["version"]
                    holder = root.locator(".opening-history").first
                    expect(holder).to_be_visible()
                    expect(holder.locator("tbody tr")).to_have_count(3)
                    expect(holder).to_contain_text("拟用 " + ("原版 v1" if stage == "late" else "盘前 v2"))
                    expect(holder).to_contain_text(chosen["version"][:12])
                    for row in plan["rows"]:
                        expect(holder).to_contain_text(f"{row['id']:.4f} bp")
                    expect(page.locator(".day-origin").first).to_contain_text(
                        chosen["research_version"][:12]
                    )
                    if stage == "late":
                        expect(holder).to_contain_text("缺板块盘前价")
                        root.get_by_text("盘前 v2 未采用 · 查看候选版依据", exact=True).click()
                        expect(root.locator(".day-origin").last).to_be_visible()
                    else:
                        expect(holder).to_contain_text("盘前资料已齐")
                    if output:
                        holder.screenshot(path=str(output / f"opening-{stage}-{width}.png"))
                else:
                    line = page.get_by_label("本机研究时格时间", exact=True)
                    line.wait_for()
                    with page.expect_response(
                        lambda r: "/api/result?" in r.url and "slot=0" in r.url
                    ) as receipt:
                        line.select_option("0")
                    r = receipt.value.json()
                    picked = seen[stage.split("-")[-1]]
                    assert r["card_version"] == current["card"]["version"] == picked["version"]
                    assert r["status"] == "mature" and r["opening"]["picked"] == picked["version"]
                    result = page.locator(".outcome")
                    expect(result).to_contain_text("09:32:00")
                    expect(result).to_contain_text(f"{r['points'][0]['actual_bps']:.2f} bp")
                    result.get_by_text("盘前各版与实际启用记录", exact=True).click()
                    holder = result.locator(".opening-history")
                    expect(holder).to_be_visible()
                    expect(holder).to_contain_text("已启用")
                    expect(holder).to_contain_text(picked["version"][:12])
                    assert holder.locator(".scroll").evaluate("e=>e.scrollWidth<=e.clientWidth+1")
                    print(
                        width,
                        stage,
                        r["revision"],
                        picked["version"][:12],
                        picked["mu_id"],
                        r["points"][0]["model"]["mean_bps"],
                        r["points"][0]["actual_bps"],
                        flush=True,
                    )
                if view == "day":
                    with page.expect_response(lambda r: "/api/desk?view=current" in r.url) as again:
                        page.locator('nav a[href="#research"]').click()
                    front = again.value.json()
                    expect(page.locator("nav [aria-current=page]")).to_contain_text("方向与公司")
                    if stage.startswith("stop-"):
                        locked()
                    elif stage in ("missing", "filled"):
                        expect(root).to_contain_text("缺少 2026-12-22 BBB 的合格日线")
                    elif stage == "changed":
                        expect(root).to_contain_text("DDD · 日频停报")
                    else:
                        expect(root).to_contain_text(
                            "盘前 v2 未采用，拟沿用 v1" if stage == "late" else "盘前修订候选 v2"
                        )
                        assert front["prepared"]["opening"] == plan
                        assert "evidence" not in front["prepared"]
                assert not failed, failed
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                print(width, stage, "OK", flush=True)
                page.close()
        browser.close()


def prove(driver, output):
    from test_opening import Session, MON, CFG, et
    from trading_system.runtime import desk

    with ExitStack() as stack:
        records = []

        def publish(case, stage):
            stamp = case.now
            server = desk.server(
                case.home,
                0,
                mode="local",
                clock=lambda: stamp,
                archive=case.home,
                stopped=Event(),
                notify=Event(),
                runtime=dict(status="ready", refreshed_at=stamp.isoformat()),
            )
            stack.callback(server.server_close)
            stack.callback(server.shutdown)
            Thread(target=server.serve_forever, daemon=True).start()
            records.append([stage, server.server_port, stamp.isoformat()])

        broken = Session(missing=True)
        stack.callback(broken.close)
        broken.preview()
        publish(broken, "missing")
        broken.supply()
        publish(broken, "filled")
        blocked = Session(missing=True)
        stack.callback(blocked.close)
        blocked.prepare(late=True)
        blocked.run(MON, "activate")
        publish(blocked, "stop-early")
        blocked.now = et(MON, "09:45")
        publish(blocked, "stop-session")
        blocked.now = et(MON, "09:46")
        blocked.b.select(blocked.now.isoformat(), **dict(CFG, symbol="EEE", market="FFF", sector="GGG"))
        publish(blocked, "stop-switch")
        for late, stage in ((True, "late"), (False, "complete")):
            s = Session()
            stack.callback(s.close)
            s.prepare(late=late)
            publish(s, stage)
            s.issue()
            publish(s, "issued-" + stage)
            if not late:
                s.hold_other()
                publish(s, "changed")
        cmd = [driver, "-B", str(Path(__file__).resolve()), "--screens", json.dumps(records)]
        if output:
            cmd.extend(("--output", str(output)))
        subprocess.run(cmd, check=True, timeout=180)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--driver")
    cli.add_argument("--output", type=Path)
    cli.add_argument("--screens")
    args = cli.parse_args()
    if args.screens:
        browse(json.loads(args.screens), args.output)
    else:
        prove(args.driver, args.output)
