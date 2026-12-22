/* Run only against an authorized, independently pinned, owner-only local review. */
"use strict";
const {chromium} = require("playwright");
const {createHash} = require("node:crypto");
const {pathToFileURL} = require("node:url");
const {resolve,join} = require("node:path");
const {readFile, lstat} = require("node:fs/promises");
const assert = require("node:assert/strict");

async function exercise(browser, raw, width, file) {
  const desk = JSON.parse(raw);
  const context = await browser.newContext({viewport:{width,height:960},serviceWorkers:"block"});
  let outside = 0, errors = 0;
  const page = await context.newPage();
  await context.route("**/*",route => {
    if (route.request().url().startsWith("file:")) return route.continue();
    outside++;
    return route.abort();
  });
  page.on("pageerror", () => { errors++; });
  await page.goto(file.href);
  const visible = async () => page.locator("#workspace").isVisible();
  const load = s => page.evaluate(data => window.CandidateDesk.accept(data),s);
  const fits = async () => assert.equal(await page.evaluate(() =>
    document.documentElement.scrollWidth <= document.documentElement.clientWidth), true);
  assert.equal(await visible(),false);
  assert.equal(await load(raw),true);
  assert.equal(await page.locator(".company").count(),desk.companies.length);
  await fits();
  const shot = async name => {
    if (process.env.SHOTS) await page.screenshot({path:join(process.env.SHOTS, name+"-"+width+".png")});
  };
  await shot("review");
  const tab = label => page.getByRole("button",{name:label,exact:true});
  assert.equal(await page.locator(".switch [aria-pressed=true]").innerText(),desk.runtime?"每日跟踪":"研究摘要");
  for (let i = 0; i < desk.companies.length; i++) {
    const source = desk.companies[i];
    await page.locator(".company").nth(i).click();
    assert.equal(await page.locator(".name").evaluate((el,v)=>el.textContent.startsWith(v),source.symbol),true);
    if (desk.runtime) {
      const r = desk.runtime.companies[source.symbol];
      await tab("每日跟踪").click();
      await fits();
      assert.equal(await page.locator(".observations").count(),Number(r.observations.length>0));
      assert.equal(await page.locator(".news-url").count(),r.news.length);
      assert.equal(await page.locator(".content a").count(),0);
      const graph = page.locator(".day-chart svg");
      const plotted = r.daily.length>1 && r.daily.every(d=>d.close!==null);
      assert.equal(await graph.count(),Number(plotted));
      if (plotted) {
        await graph.hover({position:{x:0,y:10}});
        assert.ok(await page.locator(".quote b").evaluate((el,v)=>el.textContent===v,r.daily[0].date));
        await graph.press("ArrowRight");
        assert.ok(await page.locator(".quote b").evaluate((el,v)=>el.textContent===v,r.daily[1].date));
      }
      await tab("运行日志").click();
      await fits();
      assert.equal(await graph.count(),0);
      assert.equal(await page.locator(".diagnostics").count(),Number(Boolean(r.model)));
      if (!i) await shot("log");
      await tab("研究摘要").click();
    }
    const first = page.locator(".context .origin").first();
    if (await first.count()) {
      const id = (await first.innerText()).match(/[A-Za-z]+\d+/u)?.[0];
      if (source.sources.some(s=>s.id===id)) {
        await first.click();
        assert.equal(await page.locator(".source.selected h3").evaluate((e,v) =>
          e.textContent.startsWith(v+" · "),id),true);
        await page.locator(".source.selected .back").click();
        assert.equal(await page.locator(".source.selected").count(),0);
      }
    }
    for (let n = 0; n < 4; n++) {
      await page.locator(".switch button").nth(n).click();
      await fits();
      if (n === 1) {
        assert.equal(await page.locator(".content .block").first().locator("p").count(),source.facts.length);
      }
      if (n === 2) {
        assert.equal(await page.locator(".weight-entry").count(),6);
        const baseline = await page.locator(".metrics-line").innerText();
        if (!i) await shot("scores");
        const inputs = page.locator(".weight-line input");
        await inputs.first().fill("26");
        assert.equal(await page.locator(".wbar .bad").count(),1);
        assert.equal(await page.locator(".metric strong").first().innerText(),"—");
        await inputs.nth(1).fill("14");
        assert.equal(await page.locator(".wbar .bad").count(),0);
        await page.locator(".wbar button").click();
        assert.equal(await page.locator(".metrics-line").innerText() === baseline,true);
      }
      if (n === 3) {
        assert.equal(await page.locator(".source").count(),source.sources.length);
        assert.equal(await page.locator(".source a").count(),0);
      }
    }
  }
  await page.locator("input[type=search]").fill("////");
  assert.equal(await page.locator(".company").count(),0);
  await page.locator("input[type=search]").fill(desk.companies[0].symbol);
  assert.ok(await page.locator(".company").count());
  // In-memory rendering only. No document, approval, evidence or file is changed.
  const control = JSON.parse(raw);
  control.topic = "<img src=x onerror=alert(0)>";
  assert.equal(await load(JSON.stringify(control)),true);
  assert.equal(await page.locator("#topic img").count(),0);
  assert.equal(await page.locator("#topic").textContent(),control.topic);
  control.valid_until = control.as_of;
  assert.equal(await load(JSON.stringify(control)),false);
  assert.equal(await visible(),false);
  assert.equal(await page.locator(".company").count(),0);
  assert.equal(await load(raw),true);
  await page.locator(".top-end a").click();
  await page.locator("#w-barrier").waitFor();
  assert.equal(await page.locator("#status span").innerText(),"等待接入");
  assert.equal(await page.evaluate(()=>("CandidateDesk" in window)),false);
  assert.equal(await page.locator(".company").count(),0);
  assert.equal(errors + outside,0);
  await context.close();
  console.log(width,"passed");
}

(async () => {
  const [folder, web] = process.argv.slice(2);
  const rawPath = join(folder, "review.json");
  const file = pathToFileURL(resolve(web,"review.html"));
  const dir = await lstat(folder), item = await lstat(rawPath);
  assert.ok(dir.isDirectory() && item.isFile() && item.nlink === 1);
  for (const meta of [dir,item]) assert.ok(meta.uid === process.getuid() && !(meta.mode & 0o077));
  const data = await readFile(rawPath);
  const pins = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
  assert.equal(createHash("sha256").update(data).digest("hex") === pins.sha256,true);
  assert.equal(JSON.parse(data).batch === pins.batch,true);
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH});
  try {
    for (const width of [1280,390]) await exercise(browser,data.toString("utf8"),width,file);
  } finally { await browser.close(); }
})().catch(() => { console.error("LOCAL_DESK_CHECK_FAILED"); process.exitCode=1; });
