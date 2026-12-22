(() => {
  "use strict";
  const $ = selector => document.querySelector(selector);
  const page = document.body.dataset.page;
  const clock = new Intl.DateTimeFormat("zh-CN", {timeZone:"America/New_York", month:"2-digit",
    day:"2-digit", hour:"2-digit", minute:"2-digit", hourCycle:"h23"});
  const format = v => v ? clock.format(new Date(v)) + " ET" : "时间待核";
  function node(tag, text, css) {
    const el = document.createElement(tag);
    if (text != null) el.textContent = text;
    if (css) el.className = css;
    return el;
  }
  const dialog = $("#detail"), body = $(".detail-body");
  function detail(title, rows) {
    $("#detail-title").textContent = title;
    body.replaceChildren();
    for (const [name, content] of rows) {
      body.append(node("h3", name));
      for (const item of Array.isArray(content) ? content : [content]) {
        body.append(item instanceof Node ? item : node("p", item ?? "暂无资料"));
      }
      if (Array.isArray(content) && !content.length) body.append(node("p","暂无资料"));
    }
    if (!dialog.open) dialog.showModal();
    dialog.scrollTop = 0;
  }
  $(".close").onclick = () => dialog.close();
  function tick() { $(".clock").textContent = format(Date.now()); }
  tick();
  setInterval(tick, 30000);
  const empty = () => ({page, mode:"unavailable", notices:[], articles:[], companies:[],
    trends:[], scores:[], observations:[], published_at:null, list_version:null});
  async function load() {
    if (!["127.0.0.1", "localhost"].includes(location.hostname)) return empty();
    try {
      const response = await fetch("/snapshot/" + page, {cache:"no-store", redirect:"error",
        credentials:"omit", signal:AbortSignal.timeout(5000)});
      if (!response.ok) return empty();
      const data = await response.json();
      if (data.page !== page) return empty();
      if (["ready","degraded"].includes(data.mode)) return data;
      if (data.mode === "stale") return {...empty(), mode:"stale"};
    } catch { /* Read failure never falls back to a previous result. */ }
    return empty();
  }
  const selection = {id:null};
  function display(view) {
    const active = ["ready","degraded"].includes(view.mode);
    const status = {ready:"已核快照", degraded:page === "real_time" ? "停发" : "部分缺失",
      stale:"快照过期", unavailable:"等待接入"}[view.mode];
    $("#status span").textContent = status;
    $("#status").classList.toggle("good", view.mode === "ready");
    $("#snapshot").textContent = active ? "更新于 " + format(view.published_at) :
      view.mode === "stale" ? "已清除过期数据" : "尚未接入快照";
    $("#notice").hidden = !["stale", "degraded"].includes(view.mode);
    $("#notice").textContent = view.mode === "stale" ? "快照已过期，旧值已隐藏。" :
      page === "real_time" ? "当前没有可发布的预测。请查看所选股票的停发原因。" :
      "当前快照有缺口，点顶部状态查看详情。";
    $("#status").onclick = () => detail("数据状态", [
      ["当前页面", $("h1").textContent + " · " + status],
      ["名单版本", view.list_version || "未接入"],
      ["数据说明", view.notices.length ? view.notices : active ? "没有额外声明" :
        "尚无可用的已核快照。空白不代表没有新闻、事件或风险。"],
      ["查看范围", "仅读取本页获准的字段。调整预览不会改动正式评分或模型。"]
    ]);
    if (page === "page_1") renderResearch(view, {node, detail, format});
    if (page === "page_2") renderDaily(view, $("#root"));
    if (page === "real_time") renderLive(view, {detail, selection});
  }
  // A long-lived tab must clear all values when its earliest dependency expires.
  const template = $("#root").cloneNode(true);
  let expires = Infinity;
  function expire() {
    if (Date.now() < expires) return;
    const due = expires;
    expires = Infinity;
    dialog.close();
    body.replaceChildren();
    $("#detail-title").textContent = "";
    $("#root").replaceWith(template.cloneNode(true));
    display({...empty(), mode:"stale"});
    if (page === "real_time" && location.protocol === "http:") refresh(due);
  }
  function watch() {
    expire();
    if (Number.isFinite(expires)) setTimeout(watch, Math.min(2147483647, expires - Date.now()));
  }
  addEventListener("pageshow", expire);
  document.addEventListener("visibilitychange", expire);
  async function refresh(expiredAt = null, rechecked = false) {
    const loaded = await load();
    const view = page === "real_time" ? LiveGuard.resolve(loaded, Date.now()) : loaded;
    // One additional local view read at the end of the normal publication window.
    // This cannot rerun the slot, source collection or forecast.
    if (expiredAt !== null && view.mode !== "degraded") {
      const wait = expiredAt + 10000 - Date.now();
      if (!rechecked && wait > 0) setTimeout(() => refresh(expiredAt, true), wait);
      return;
    }
    if (view.valid_until) {
      expires = Date.parse(view.valid_until);
      if (!Number.isFinite(expires) || expires <= Date.now()) {
        expires = Infinity;
        return display({...empty(), mode:"stale"});
      }
    }
    display(view);
    watch();
  }
  refresh();
})();
