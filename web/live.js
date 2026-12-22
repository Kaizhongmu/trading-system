"use strict";
// The live tab consumes only the stop projection. It never reads research or diagnostics.
globalThis.renderLive = function renderLive(view, {detail, selection}) {
  const $ = id => document.getElementById(id);
  const why = {
    equity_INVALID:"个股数据异常", market_INVALID:"市场指数异常", sector_INVALID:"板块指数异常",
    STOP:"超过就绪时限", UNKNOWN:"尚未核实",
    CIRCUIT_OPEN:"熔断未解除", LATENCY:"超过十秒时限", CANCEL:"本格处理已取消",
    INCOMPLETE_HORIZON:"距收盘不足六分钟", HALTED:"交易暂停", WARMING:"已闭分钟不足",
    R02_UNRESOLVED:"标准化窗口待确认", OFFLINE_ONLY:"当前仅限离线验证",
    INVALID_OR_INCOMPLETE_SNAPSHOT:"快照未通过核对", NO_VARIANCE:"方差不可用",
    market_STALE:"市场指数过期", sector_STALE:"板块指数过期", equity_STALE:"个股数据过期",
    market_UNAVAILABLE:"市场指数中断", sector_UNAVAILABLE:"板块指数中断", equity_UNAVAILABLE:"个股数据中断"
  };
  const dropdown = $("stock");
  const rows = view.rows || [], status = view.status || {};
  const scope = rows.some(row => row.affected_scope === "ALL");
  const days = value => Number.isInteger(value) && value >= 0 ? value + " 个交易日" : "待核";
  $("days").textContent = days(status.event_days);
  $("response").textContent = status.h ?? "待核";
  $("gate").textContent = status.g ?? "待核";
  $("shadow").textContent = days(status.factor_days);
  const labels = {UNKNOWN:"待核", FITTED:"已估计", POOLED:"合并曲线", DECAY:"衰减回退",
    LOOKUP:"已验证查表", FALLBACK:"常数回退", UNAVAILABLE:"不可用", COLD:"冷启动"};
  for (const id of ["response","gate"]) {
    const el = $(id);
    if (Object.hasOwn(labels,el.textContent)) el.textContent = labels[el.textContent];
  }
  function select() {
    const row = rows[dropdown.selectedIndex];
    if (!row) {
      $("pause-title").textContent = scope ? "全部股票停发" : "请重新选择股票";
      $("pause-detail").textContent = "之前选择的股票不在当前名单中。";
      return;
    }
    selection.id = row.instrument_id;
    $("pause-title").textContent = scope ? "全部股票停发" : row.symbol + " · 本格停发";
    $("pause-detail").textContent = row.reason_codes.map(code =>
      Object.hasOwn(why,code) ? why[code] : code).join(" · ");
    $("slot-label").textContent = row.slot_minutes + " 分钟一格";
    document.querySelector(".future").style.setProperty("--slots", 6 / row.slot_minutes);
    const time = new Intl.DateTimeFormat("zh-CN", {timeZone:"America/New_York", hourCycle:"h23",
      hour:"2-digit",minute:"2-digit"});
    $("start-time").textContent = time.format(Date.parse(row.slot_end)) + " ET";
    $("end-time").textContent = row.reason_codes.includes("INCOMPLETE_HORIZON") ?
      "收盘前不足 6 分钟" : time.format(Date.parse(row.slot_end) + 360000) + " ET";
  }
  if (rows.length) {
    dropdown.replaceChildren(...rows.map(row => new Option(row.symbol + " · " + row.company_name, row.instrument_id)));
    dropdown.disabled = false;
    if (selection.id !== null) dropdown.value = selection.id;
    dropdown.onchange = select;
    select();
  } else if (view.mode === "stale") {
    $("pause-detail").textContent = "本格快照已到期，等待新一格的核验结果。";
  }
  $("explain").onclick = () => detail("停发与恢复", [
    ["数据条件","缺少有效先验、已闭行情或必要因子时不出预测。停牌后须从复牌时重新积累行情。"],
    ["时限与范围","从格末起最多 10 秒。个股数据故障只停该股，市场或板块指数断源时全部停发。"],
    ["交易日边界","距实际收盘不足 6 分钟时不再发出完整窗口预测。半日市按实际收盘时间处理。"],
    ["恢复条件","触发熔断后，须先核实故障恢复，再由 Mu 确认。新行情到达不会自动解除。"],
    ["方向与成本","缺少可靠滑点，或预计幅度小于等于往返成本时，不给方向。系统不下单。"]
  ]);
};
