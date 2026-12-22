/* Run against the offline pages or the empty loopback preview. Never inject records. */
"use strict";
const assert = require("node:assert/strict");
const path = require("node:path");
const {pathToFileURL} = require("node:url");
const {mkdir, readFile} = require("node:fs/promises");
const {chromium} = require("playwright");

const web = pathToFileURL(path.resolve(__dirname, "../../web") + path.sep);
const {PREVIEW_URL, CHROME_PATH, SHOTS} = process.env;

function target() {
  if (!PREVIEW_URL) return new URL("index.html", web);
  const url = new URL(PREVIEW_URL);
  assert.ok(url.protocol === "http:" && url.hostname === "127.0.0.1" &&
    !url.username && !url.password && !url.search && !url.hash &&
    ["/", "/index.html"].includes(url.pathname), "Loopback preview required");
  return url;
}

async function noOverflow(page) {
  assert.equal(await page.evaluate(() =>
    document.documentElement.scrollWidth > document.documentElement.clientWidth), false,
  "Viewport has horizontal overflow");
}

async function pageReady(page, name, size) {
  await page.locator('nav a[href="' + name + '.html"][aria-current="page"]').waitFor();
  await page.locator({index:"#w-barrier",daily:".daily [role=tab]",live:"#pause-title"}[name]).first().waitFor();
  assert.equal(await page.locator("#status span").innerText(), "等待接入",
    "Smoke tests require a preview without business data");
  await noOverflow(page);
  if (SHOTS) {
    await page.screenshot({path: path.join(SHOTS, name + "-" + size + ".png"),
      fullPage: true, animations: "disabled"});
  }
  await page.locator("#status").click();
  await page.locator("#detail[open]").waitFor();
  assert.equal(await page.locator("#detail-title").innerText(), "数据状态");
  assert.equal(await page.locator("#detail .detail-body").getByText("名单版本").count(), 1);
  await noOverflow(page);
  await page.locator("#detail .close").click();
  await page.locator("#detail").waitFor({state: "hidden"});
}

async function search(page, selector, result) {
  const input = page.locator(selector);
  const label = result && page.locator(result + " .empty strong");
  const initial = label && await label.innerText();
  await input.fill("检索");
  assert.equal(await input.inputValue(), "检索");
  if (label) assert.notEqual(await label.innerText(), initial, "Filter must update results");
  await input.clear();
  assert.equal(await input.inputValue(), "");
  if (label) assert.equal(await label.innerText(), initial);
}

async function groups(page, selector, minimum) {
  const buttons = page.locator(selector + " button");
  await buttons.first().waitFor();
  const n = await buttons.count();
  assert.ok(n >= minimum, "Missing tabs");
  for (let i = 1; i <= n; i++) {
    const button = buttons.nth(i % n);
    await button.click();
    const selected = page.locator(selector + ' button:is([aria-pressed=true],[aria-selected=true])');
    await selected.waitFor();
    assert.equal(await selected.count(), 1);
    assert.equal(await selected.innerText(), await button.innerText());
    await noOverflow(page);
  }
}

async function weights(page) {
  const barrier = page.locator('#w-barrier[type="number"]');
  const growth = page.locator('#w-growth[type="number"]');
  const invalid = page.locator(".weights.invalid");
  const total = page.locator("#total");
  assert.equal(await page.locator('#controls input[type="number"]').count(), 6);
  assert.equal(Number(await barrier.inputValue()), 25);
  assert.equal(Number(await growth.inputValue()), 15);
  await barrier.fill("30");
  await invalid.waitFor();
  assert.equal(await total.innerText(), "105%");
  await noOverflow(page);
  await growth.fill("10");
  await invalid.waitFor({state: "detached"});
  assert.equal(await total.innerText(), "100%");
  assert.equal(Number(await barrier.inputValue()), 30);
  assert.equal(await page.locator("#ranking-mode").innerText(), "权重预览");
  await growth.fill("15");
  await invalid.waitFor();
  await page.locator("#reset").click();
  await invalid.waitFor({state: "detached"});
  assert.equal(await total.innerText(), "100%");
  assert.equal(Number(await barrier.inputValue()), 25);
  assert.equal(Number(await growth.inputValue()), 15);
  assert.equal(await page.locator("#ranking-mode").innerText(), "");
}

// Exercise arithmetic on a detached copy only. No records or live API mode.
async function checkDetached(page) {
  const read = file => readFile(new URL(file, web), "utf8");
  const probe = await page.evaluate(`(() => {
    ${await read("live_metrics.js")}
    ${await read("live_panel.js")}
    const template = document.getElementById("root");
    const equal = reviewPanel(template, {
      kind:"PREDICTION", horizon_minutes:6, ofi_mode:"MISSING", drift_bps:0, g:1,
      r_hat_bps:0, r_hat_percent:0, p_up:0.5, sigma_6min_bps:1,
      contributions:[{factor_id:"<b>",contribution_bps:0}],
      cost:{outcome:"BELOW_COST",direction:"NONE",round_trip_cost_bps:0,cost_ref:"x"}
    });
    return [equal.isConnected, equal.querySelector("#direction").textContent,
      equal.querySelector("#probability").textContent, equal.querySelector("#factors b") === null,
      equal.querySelectorAll("#factors tr").length, template.querySelector("#return").textContent];
  })()`);
  assert.deepEqual(probe, [false, "预测幅度不够覆盖成本", "50.00%", true, 2, "—"]);
}

async function smoke(browser, start, size, viewport) {
  const context = await browser.newContext({viewport, serviceWorkers: "block"});
  const allowed = url => start.protocol === "file:" ? url.href.startsWith(web.href) :
    url.origin === start.origin && url.protocol === "http:";
  let blocked = 0, errors = 0;
  try {
    // Observe attempts and block disallowed requests before transmission.
    await context.route("**/*", route => {
      const req = route.request();
      if (req.method() === "GET" && allowed(new URL(req.url()))) return route.continue();
      blocked++;
      return route.abort();
    });
    if (context.routeWebSocket) {
      await context.routeWebSocket("**/*", socket => { blocked++; return socket.close(); });
    }
    const page = await context.newPage();
    page.on("pageerror", () => errors++);
    page.on("request", req => { if (!allowed(new URL(req.url()))) blocked++; });
    await page.goto(start.href);
    await pageReady(page, "index", size);
    await weights(page);
    await search(page, "#news-search", "#articles");
    await groups(page, "#news-tabs", 4);
    await page.locator("#duration").selectOption("structural");
    assert.equal(await page.locator("#duration").inputValue(), "structural");
    await search(page, "#company-search", "#company-list");
    await groups(page, "#company-tabs", 3);
    await page.locator('nav a[href="daily.html"]').click();
    await pageReady(page, "daily", size);
    await search(page, ".daily input[type=search]");
    await groups(page, ".daily .tabs", 3);
    await page.locator('nav a[href="live.html"]').click();
    await pageReady(page, "live", size);
    assert.ok(await page.locator("#stock").isDisabled());
    assert.equal(await page.locator("#pause-title").innerText(), "当前停发");
    for (const id of ["return","sigma","probability"]) {
      assert.equal(await page.locator("#" + id).innerText(), "—");
    }
    assert.equal(await page.locator("#direction").innerText(), "无方向提示");
    assert.equal(await page.locator("#factors tr").count(), 0);
    assert.match(await page.locator(".future").innerText(), /6 分钟/);
    await page.locator("#explain").click();
    await page.locator("#detail[open]").waitFor();
    assert.equal(await page.locator("#detail-title").innerText(), "停发与恢复");
    await noOverflow(page);
    await page.keyboard.press("Escape");
    await checkDetached(page);
    await page.locator("#detail").waitFor({state:"hidden"});
    await page.locator('nav a[href="index.html"]').click();
    await page.locator("#w-barrier").waitFor();
    await noOverflow(page);
    assert.equal(errors, 0, "Uncaught page error");
    assert.equal(blocked, 0, "Non-local or unexpected request");
    console.log(size + " passed");
  } finally {
    await context.close();
  }
}

async function run() {
  const start = target();
  if (SHOTS) await mkdir(SHOTS, {recursive: true});
  const browser = await chromium.launch({headless: true, executablePath: CHROME_PATH || undefined});
  try {
    await smoke(browser, start, "desktop", {width: 1366, height: 920});
    await smoke(browser, start, "narrow", {width: 390, height: 844});
  } finally {
    await browser.close();
  }
}

run().catch(error => {
  console.error(error.name, error.message.split("\n")[0]);
  process.exitCode = 1;
});
