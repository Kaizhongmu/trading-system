"use strict";
const {test} = require("node:test");
const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const {join} = require("node:path");
const vm = require("node:vm");

const scripts = ["live_guard.js", "live.js", "shell.js"].map(filename =>
  new vm.Script(readFileSync(join(__dirname, "../../web", filename), "utf8"), {filename}));
const t = Date.parse("2026-11-27T12:54:00-05:00"), slot = 120000;
const unavailable = {page: "real_time", mode: "unavailable"};
// Opaque stop keys only. No prices, forecasts or other business inputs.
function stops(at, keys) {
  const end = new Date(at).toISOString();
  return {page: "real_time", mode: "degraded", status: {}, notices: [], list_version: "v",
    published_at: end, valid_until: new Date(at + slot).toISOString(),
    rows: keys.map(key => ({instrument_id: key, symbol: key, company_name: key,
      slot_end: end, slot_minutes: 2, kind: "NO_PREDICTION", affected_scope: "INSTRUMENT",
      reason_codes: ["OFFLINE_ONLY"]}))};
}

class Element {
  children = [];
  classList = {toggle() {}};
  style = {setProperty() {}};
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) {
    this.children = items;
    this.selectedIndex = items.length ? 0 : -1;
  }
  get value() { return this.children[this.selectedIndex]?.value ?? ""; }
  set value(key) { this.selectedIndex = this.children.findIndex(option => option.value === key); }
  showModal() { this.open = true; }
  close() { this.open = false; }
}

async function openPage(packets, local = true) {
  const nodes = new Map(), events = new Map(), requests = [], timers = [];
  function get(selector) {
    if (!nodes.has(selector)) nodes.set(selector, new Element());
    return nodes.get(selector);
  }
  function resetRoot() {
    nodes.set("#stock", Object.assign(new Element(), {disabled: true}));
    get("#pause-title").textContent = "当前停发";
    get("#start-time").textContent = "格末 t";
    get("#end-time").textContent = "t + 6 分钟";
  }
  resetRoot();
  get("#root").cloneNode = () => get("#root");
  get("#root").replaceWith = resetRoot;
  const addEventListener = (name, fn) => events.set(name, fn);
  let now = t - 1;
  const schedule = (fn, delay, repeat = false) => timers.push({fn, delay, at: now + delay, repeat});
  // Drain fetch/json promises without sleeping or advancing the simulated clock.
  const drain = () => new Promise(resolve => setImmediate(resolve));
  async function advance(target) {
    for (let count = 0; ; count++) {
      timers.sort((a, b) => a.at - b.at);
      if (!timers.length || timers[0].at > target) break;
      assert.ok(count < 100, "unexpected timer loop");
      const timer = timers.shift();
      now = timer.at;
      timer.fn();
      if (timer.repeat) schedule(timer.fn, timer.delay, true);
      await drain();
    }
    now = target;
  }
  const context = vm.createContext({
    document: {body: {dataset: {page: "real_time"}}, querySelector: get,
      getElementById: id => get("#" + id), createElement: () => new Element(), addEventListener},
    location: local ? {hostname: "127.0.0.1", protocol: "http:"} : {hostname: "", protocol: "file:"},
    Node: Element, Option: class { constructor(text, value) { this.text = text; this.value = value; } },
    Date: class extends Date { static now() { return now; } },
    addEventListener, setTimeout: schedule, setInterval: (fn, delay) => schedule(fn, delay, true),
    AbortSignal: {timeout() {}},
    async fetch(path) {
      requests.push([path, now]);
      const packet = packets.shift() ?? unavailable;
      return {ok: true, json: async () => packet};
    },
  });
  for (const script of scripts) script.runInContext(context);
  await drain();
  return {get, advance, requests, wake() { events.get("pageshow")(); events.get("visibilitychange")(); }};
}

const readAt = at => ["/snapshot/real_time", at];
test("expiry clears the old slot and dialog, then one local recheck restores selection by ID", async () => {
  const {get, advance, requests, wake} = await openPage([
    stops(t - slot, ["a", "b"]), unavailable, stops(t, ["b", "a"]), stops(t + slot, ["a", "b"]),
  ]);
  get("#stock").value = "b";
  get("#stock").onchange();
  assert.equal(get("#pause-title").textContent, "b · 本格停发");
  assert.equal(get("#start-time").textContent, "12:52 ET");
  get("#status").onclick();
  assert.ok(get("#detail").open && get(".detail-body").children.length);
  await advance(t);
  assert.equal(get("#detail").open, false);
  assert.equal(get(".detail-body").children.length, 0);
  assert.equal(get("#detail-title").textContent, "");
  assert.equal(get("#status span").textContent, "快照过期");
  assert.equal(get("#stock").disabled, true);
  assert.equal(get("#pause-title").textContent, "当前停发");
  assert.equal(get("#start-time").textContent, "格末 t");
  assert.equal(get("#end-time").textContent, "t + 6 分钟");
  wake();
  await advance(t + 9999);
  assert.deepEqual(requests, [readAt(t - 1), readAt(t)]);
  await advance(t + 10000);
  assert.deepEqual(requests, [readAt(t - 1), readAt(t), readAt(t + 10000)]);
  assert.equal(get("#stock").value, "b");
  assert.equal(get("#stock").selectedIndex, 0);
  assert.equal(get("#start-time").textContent, "12:54 ET");
  // Move the same ID off the first option again to rule out a default selection.
  await advance(t + slot);
  assert.equal(get("#stock").selectedIndex, 1);
  assert.equal(get("#pause-title").textContent, "b · 本格停发");
  await advance(t + slot + 10000);
  assert.deepEqual(requests, [readAt(t - 1), readAt(t), readAt(t + 10000), readAt(t + slot)]);
});

test("removing a selected instrument requires explicit reselection", async () => {
  const {get, advance} = await openPage([stops(t - slot, ["a", "b"]), stops(t, ["a"])]);
  get("#stock").value = "b";
  get("#stock").onchange();
  await advance(t);
  assert.equal(get("#stock").selectedIndex, -1);
  assert.equal(get("#pause-title").textContent, "请重新选择股票");
  assert.equal(get("#start-time").textContent, "格末 t");
  get("#stock").value = "a";
  get("#stock").onchange();
  assert.equal(get("#pause-title").textContent, "a · 本格停发");
});

test("unavailable recheck cannot start a polling loop", async () => {
  const {get, advance, requests, wake} = await openPage([stops(t - slot, ["a"]), unavailable, unavailable]);
  await advance(t + 10000);
  wake();
  await advance(t + 2 * slot);
  assert.deepEqual(requests, [readAt(t - 1), readAt(t), readAt(t + 10000)]);
  assert.equal(get("#stock").disabled, true);
  assert.equal(get("#start-time").textContent, "格末 t");
});

test("an unconnected first load never polls and opening a file makes no request", async () => {
  for (const local of [true, false]) {
    const {advance, requests, wake} = await openPage([unavailable], local);
    wake();
    await advance(t + 2 * slot);
    assert.deepEqual(requests, local ? [readAt(t - 1)] : []);
  }
});
