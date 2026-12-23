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
  const replay = await page.locator('template#replay-data').count() === 1;
  assert.equal(await visible(),false);
  assert.equal(await load(raw),true);
  assert.equal(await page.locator(".company").count(),desk.companies.length);
  await fits();
  const shot = async name => {
    if (process.env.SHOTS) await page.screenshot({path:join(process.env.SHOTS, name+"-"+width+".png")});
  };
  if (desk.runtime) {
    const pages = page.locator(".ov-tab"), total = desk.companies.length;
    assert.equal(await pages.count(),replay ? 5 : 4);
    if (replay) {
      assert.equal(await page.locator("template#replay-data").count(),0);
      await pages.nth(4).click();
      const tracks = await page.locator(".ov-replay-title .ov-toggle").count();
      assert([2,3,4].includes(tracks));
      if (process.argv.includes("--require-depth")) assert.equal(tracks,4);
      if (process.argv.includes("--require-midpoint")) assert.equal(tracks,3);
      for (let i = 0; i < tracks; i++) {
        await page.locator(".ov-replay-title .ov-toggle").nth(i).click();
        const cursor = page.locator(".ov-cursor");
        assert.equal(await cursor.inputValue(),await cursor.getAttribute("max"));
        await fits();
        await shot(["daily-replay","minute-replay","midpoint-replay","depth-replay"][i]);
        if (process.argv.includes("--require-risk")) {
          const risk = page.locator(".ov-risk");
          assert.equal(await risk.count(),i===3 ? 1 : 0);
          if (i===3) {
            const seen = await cursor.evaluate(slider => {
              const result = {count:0, active:null, noScore:0};
              for (let n=0;n<=Number(slider.max);n++) {
                slider.value=String(n);
                slider.dispatchEvent(new Event("input"));
                const card=document.querySelector(".ov-risk");
                if (!card || card.dataset.day!==document.querySelector(".ov-date").textContent ||
                    card.querySelectorAll("[data-gain]").length!==3 ||
                    card.querySelectorAll(".ov-risk-bands td").length!==4) throw Error("Risk date");
                const ready = card.querySelector(".ov-risk-bands small");
                if (ready && /[a-f0-9]{12}/u.test(card.querySelector(".ov-risk-version").textContent))
                  result.active=n;
                if (card.querySelector("[data-gain='gain_old']").textContent.includes("暂无")) result.noScore++;
                result.count++;
              }
              return result;
            });
            assert(seen.count===414 && seen.active!==null && seen.noScore>0);
            await cursor.fill(String(seen.active));
            await risk.scrollIntoViewIfNeeded();
            await fits();
            await shot("risk-replay");
          }
        }
        if (process.argv.includes("--require-filings")) {
          const card = page.locator(".ov-filings");
          assert.equal(await card.count(),i ? 0 : 1);
          if (!i) {
            const states = await cursor.evaluate(slider => {
              const result = {cycles:0,other:0,matched:null};
              for (let n=Number(slider.max);n>=0;n--) {
                slider.value=String(n);
                slider.dispatchEvent(new Event("input"));
                const item=document.querySelector(".ov-filings");
                if (!item) break;
                if (item.dataset.day!==document.querySelector(".ov-date").textContent ||
                    !item.querySelector(".ov-filing-stats")) throw Error("Date mismatch");
                if (item.querySelector(".ov-filing-cycle time[datetime]")) {
                  result.cycles++;
                  if (result.matched===null && /[1-9]\d* 项/u.test(item.querySelector(".ov-filing-cycle").textContent))
                    result.matched=n;
                } else result.other++;
              }
              return result;
            });
            assert(states.cycles && states.other && states.matched !== null);
            assert.equal(await card.count(),0);
            await cursor.fill(String(states.matched));
            assert.equal(await card.count(),1);
            await card.scrollIntoViewIfNeeded();
            await fits();
            await shot("filing-replay");
          }
        }
        await page.locator(".ov-step").first().click();
        assert.equal(await cursor.inputValue(),"0");
        assert.equal(await page.locator(".ov-strip").count(),0);
        await fits();
      }
      await pages.nth(0).click();
    }
    assert.equal(await page.locator(".layout").isVisible(),false);
    assert.equal(await page.locator(".ov-company").count(),total);
    await shot("overview");
    const filter = page.locator(".ov-search");
    await filter.fill("////");
    assert.equal(await page.locator(".ov-company").count(),0);
    await filter.fill("");
    await page.locator(".ov-weights summary").click();
    await page.locator(".ov-weight").first().fill("26");
    assert.equal(await page.locator(".ov-status").getAttribute("data-invalid"),"true");
    await page.locator(".ov-weight").nth(1).fill("14");
    assert.equal(await page.locator(".ov-status").getAttribute("data-invalid"),"false");
    await pages.nth(1).click();
    await fits();
    assert.equal(await page.locator(".ov-daily").count(),total);
    assert.equal(await page.locator(".ov-daily .ov-metric").count(),6*total);
    assert.equal(await page.locator(".ov-daily .ov-total").count(),total);
    for (const item of await page.locator(".ov-daily time").all()) {
      assert.match(await item.innerText(),/ET/u);
      assert.ok(Number.isFinite(Date.parse(await item.getAttribute("title"))));
    }
    await shot("daily");
    await page.locator(".ov-track").first().click();
    assert.equal(await page.locator(".layout").isVisible(),true);
    assert.equal(await page.locator(".switch [aria-pressed=true]").innerText(),"每日跟踪");
    await pages.nth(2).click();
    await fits();
    assert.equal(await page.locator(".ov-stop").count(),total);
    for (const [i,c] of desk.companies.entries()) {
      const row = desk.runtime.companies[c.symbol];
      const reason = await page.locator(".ov-stop").nth(i).textContent();
      assert.ok(reason.includes(c.symbol));
      if (row.forecast) {
        assert.ok(row.forecast.reason_codes.every(code=>reason.includes(code)));
      } else assert.ok(reason.includes("本轮未附"));
    }
    assert.equal(await page.locator(".ov-stop").evaluateAll(rows =>
      rows.every(r=>!r.innerText.includes("NO_PREDICTION"))),true);
    await shot("stops");
    await pages.first().click();
    assert.equal(await page.locator(".ov-weight").first().inputValue(),"25");
    await page.locator(".ov-evidence").first().click();
    assert.equal(await page.locator(".switch [aria-pressed=true]").innerText(),"原件索引");
    await page.locator(".switch button").nth(4).click();
    await page.evaluate(()=>scrollTo(0,0));
  }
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
  assert.equal(await page.locator(".ov-view").count(),0);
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
