"use strict";
/* Offline reviewer utility only. No screen mutation, subscriptions or publication. */
function reviewPanel(template, row) {
  const values = globalThis.LiveMetrics.format(row);
  const copy = template.cloneNode(true);
  const set = (id, value) => { copy.querySelector("#" + id).textContent = value; };
  copy.querySelector(".paused").remove();
  copy.querySelector(".effects .empty").remove();
  copy.querySelector(".readiness").remove();
  copy.querySelector(".timeline").remove();
  copy.querySelector(".focus .panel-head").textContent = "离线核验 · 未发布";
  set("return", values.bps);
  set("percent", "bps · " + values.percent);
  set("sigma", values.sigma);
  set("probability", values.probability);
  set("cost", values.cost);
  set("direction", values.direction);
  const source = {TRUE_OFI:"真实 OFI", SIGNED_VOLUME_PROXY:"有符号成交量代理", MISSING:"缺失"};
  set("flow", "单位 bps · 订单流 " + source[row.ofi_mode]);
  const table = copy.querySelector("#factors");
  table.replaceChildren();
  function append(name, value, kind) {
    const tr = table.insertRow();
    for (const text of [name, value, kind]) tr.insertCell().textContent = text;
  }
  append("日内剩余漂移", values.drift, "漂移");
  for (const item of values.contributions) append(item.factor_id, item.bps, "因子");
  return copy;
}
