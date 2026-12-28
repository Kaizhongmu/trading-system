"""Automatic direction handoff and explicit company choice on the actual desk. Needs Node Playwright and Chrome, no account."""
from contextlib import closing
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread

from test_owner_flow import lab, seed
from trading_system.core import instant
from trading_system.runtime import desk


BROWSER = r"""
const {chromium} = require("playwright");
const assert = require("node:assert/strict");
(async () => {
  const base=process.argv[1], browser=await chromium.launch({headless:true,channel:"chrome"});
  try {
    const page=await browser.newPage({viewport:{width:1300,height:900},timezoneId:"America/New_York"});
    const errors=[], posts=[];
    page.on("pageerror",e=>errors.push(e.message));
    await page.route("**/*",route=>{
      const req=route.request();
      if(!req.url().startsWith(base+"/"))return route.abort();
      if(req.method()==="POST"){
        if(req.url()!==base+"/api/owner-choice")return route.abort();
        posts.push(req.postDataJSON());
      }
      return route.continue();
    });
    page.setDefaultTimeout(7500);
    await page.goto(base+"/#research");
    const panel=page.locator(".owner-panel"), checks=panel.locator(".owner-options input");
    await panel.locator(".owner-handoff").waitFor();
    assert.match(await panel.locator(".owner-handoff").innerText(),/已自动交接全部 2 个合格方向/);
    assert.equal(await panel.locator(".owner-direction").count(),2);
    assert.equal(await panel.locator(".owner-group").count(),2);
    assert.equal(await panel.getByRole("button",{name:/确认方向/}).count(),0);
    assert.equal(posts.length,0);
    const save=panel.getByRole("button",{name:/确认公司/});
    await save.waitFor();
    assert.equal(await checks.count(),6);
    assert.equal(await panel.locator("input:checked").count(),0);
    for(const s of ["UNIT","OTHERA"]){
      await panel.locator(".owner-options label").filter({hasText:s}).locator("input").check();
      assert(await save.isDisabled());
      const select=panel.locator('select[data-profile="'+s+'"]');
      assert.equal(await select.inputValue(),"");
      const label=(await select.locator("option").allTextContents()).find(l=>l.startsWith("test ·"));
      assert(label);
      await select.selectOption({label});
    }
    await page.reload();
    await save.waitFor();
    assert(await save.isEnabled());
    await save.click();
    await panel.getByText("Agent 3 按冻结名单跟踪",{exact:true}).first().waitFor();
    await page.reload();
    await panel.waitFor();
    assert((await panel.innerText()).includes("OTHERA"));
    assert.equal(posts.length,1);
    assert.deepEqual(Object.keys(posts[0]).sort(),["census","profiles","symbols"]);
    assert.deepEqual(Object.keys(posts[0].profiles).sort(),["OTHERA","UNIT"]);
    await page.setViewportSize({width:396,height:810});
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth),0);
    assert.deepEqual(errors,[]);
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exit(1)});
"""


def main():
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        engine = seed(root)
        with closing(engine.b) as book:
            http = desk.server(
                root, 0, mode="fixture", archive=None, clock=lambda: instant(lab.clock("23:51")),
                stopped=Event(), notify=Event(), runtime={},
            )
            thread = Thread(target=http.serve_forever, daemon=True)
            thread.start()
            try:
                subprocess.run(["node", "-e", BROWSER, f"http://127.0.0.1:{http.server_port}"], check=True)
            finally:
                http.shutdown()
                http.server_close()
                thread.join()
            for task in engine.tasks(lab.DAY, lab.SETTINGS):
                if task.when.hour == 23 and task.name in ("prepare", "agent3"):
                    assert engine.execute(task)
                    assert not engine.execute(task)
            night, used = (book.latest(k, lab.clock("23:59")) for k in ("roster_night", "roster_consumed"))
            assert night["delivered"] and night["events"] == 1
            assert used["eligible"] and night["roster"] == used["roster"]
            assert book.read("prior", used["card"])
            book.verify()
            print("fixture: 2 directions, 2/6 companies, 1 event, Part 1", used["revision"])


if __name__ == "__main__":
    main()
