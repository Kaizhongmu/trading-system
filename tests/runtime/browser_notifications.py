"""Exercise the deployed HTTP and console paths on a disposable, disconnected root."""
from contextlib import closing
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from test_lifecycle import Loopback, seed, until
from trading_system.runtime import lifecycle
from trading_system.runtime.book import Book

BROWSER = r"""
const {chromium} = require("playwright");
const assert = require("node:assert/strict");
(async()=>{
  const base = process.argv[1], browser = await chromium.launch({headless:true,channel:"chrome"});
  try {
    const page = await browser.newPage({viewport:{width:1300,height:850},timezoneId:"America/New_York"});
    page.setDefaultTimeout(10000);
    const errors=[], writes=[];
    page.on("pageerror",e=>errors.push(e.message));
    await page.route("**/*",route=>{
      const r=route.request();
      if(!r.url().startsWith(base+"/"))return route.abort();
      if(r.method()!=="GET"){writes.push(r.method());return route.abort();}
      return route.continue();
    });
    const load=page.waitForResponse(r=>r.url().includes("/api/desk?view=current")&&r.status()===200);
    await page.goto(base+"/#log");
    const network=(await (await load).json()).service.network;
    assert(Array.isArray(network)&&network.length>0);
    const settings=page.locator(".network-panel");
    await settings.waitFor();
    assert.equal(await settings.locator(".network-row").count(),network.length);
    const text=await settings.innerText();
    for(const item of network){
      assert(text.includes(item.label));
      if(item.flag)assert(text.includes(item.flag));
    }
    assert.equal(await settings.locator("button,input,select").count(),0);
    const panel=page.locator(".notification-panel");
    await panel.locator(".project-local").first().waitFor();
    const row=panel.locator("tr").filter({hasText:"Training｜等待"});
    await row.locator(".project-detail > summary").click();
    const detail=row.locator(".project-body");
    assert.match(await detail.innerText(),/训练样本 0 条/);
    assert.match(await detail.innerText(),/有效样本不足/);
    assert.match(await panel.innerText(),/#general 自动投递未接通/);
    assert.match(await panel.innerText(),/短信 · 未接入/);
    assert.match(await panel.innerText(),/Agent 3｜完工/);
    assert.match(await panel.innerText(),/日卡准备｜暂停/);
    assert.doesNotMatch(await panel.innerText(),/UNIT|OTHERA|issuer-|https?:/);
    assert.doesNotMatch((await panel.locator(".project-public").allTextContents()).join(""),/训练样本|本人|观察记录|名单确认|缺口/);
    const next=page.waitForResponse(r=>r.url().includes("/api/desk?view=current")&&r.status()===200,{timeout:16000});
    await page.setViewportSize({width:390,height:850});
    await next;
    await detail.waitFor({state:"visible"});
    assert(await panel.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    assert(await settings.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    const first=await panel.locator(".project-report").count();
    await page.reload();
    await panel.locator(".project-local").first().waitFor();
    assert.equal(await panel.locator(".project-report").count(),first);
    assert.deepEqual(errors,[]);
    assert.deepEqual(writes,[]);
    console.log("actual #log: desktop + mobile, reports",first,"private detail, public preview, poll + refresh, writes",writes.length);
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;});
"""


def main():
    with TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        seed(home)
        with Loopback(home).running() as app:
            app.jump("23:59")
            before = until(app.log, lambda v: any(
                r["label"] == "日卡准备" and r["state"] == "paused" for r in v["rows"]
            ))
            assert before["total"] == before["counts"]["unavailable"] and not before["degraded"]
            subprocess.run(["node", "-e", BROWSER, f"http://127.0.0.1:{app.port}"], check=True, timeout=45)
            assert app.log() == before
        with closing(Book(home / "local", "local", readonly=True)) as book:
            book.verify()
            events = [e for _, e, _ in book.rows(lifecycle.TOPIC, app.now.isoformat())]
            assert events[-1]["reason"] == "stopped"
            assert len(events) == before["total"] + 3
            print("isolated notifications", len(events), "with verified service stop, zero network delivery")


if __name__ == "__main__":
    main()
