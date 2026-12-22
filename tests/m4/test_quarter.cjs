/* Isolated dates, display labels and scalar boundary checks only. */
"use strict";
const {test} = require("node:test");
const assert = require("node:assert/strict");
const {day, stamp, alias, currency, amount, percent, quarter, evidence} = require("../../web/research.js");

test("a fiscal date stays on its calendar day while instants convert to Eastern time", () => {
  assert.equal(day("2024-01-01"), "2024-01-01");
  assert.equal(day("2024-02-29"), "2024-02-29");
  assert.equal(stamp("2024-01-01T04:59:59.000001Z"), "2023-12-31 23:59:59.000001 ET (GMT-5)");
  assert.equal(stamp("2024-07-01T04:00:00+00:00"), "2024-07-01 00:00:00 ET (GMT-4)");
});

test("the two folds stay distinct and nonexistent Eastern wall times stay unknown", () => {
  const first = stamp("2024-11-03T01:30:00-04:00");
  const second = stamp("2024-11-03T01:30:00-05:00");
  assert.notEqual(first, second);
  assert.equal(first, stamp("2024-11-03T05:30:00Z"));
  assert.equal(second, stamp("2024-11-03T06:30:00Z"));
  for (const offset of ["-04:00","-05:00"]) {
    assert.equal(stamp("2024-03-10T02:30:00" + offset), "时间待核");
  }
});

test("imprecise or malformed time metadata cannot become timestamps", () => {
  for (const value of [null, 0, false, "", "2023-02-29", "2024-01-01T00:00:00",
    "2024-02-30T00:00:00Z", "2024-01-01T24:00:00Z", "2024-02-29T00:00:00-00:00"]) {
    assert.equal(day(value), "日期待核");
    assert.equal(stamp(value), "时间待核");
  }
  assert.equal(stamp("2024-02-29"), "时间待核");
});

test("only assigned source-number syntax and display currencies appear", () => {
  assert.equal(alias("资料 12"), "资料 12");
  assert.equal(currency("USD"), "USD");
  for (const value of [null, false, [], {}, 0, "unresolved", "资料", "资料 0", "资料 01",
    "资料 1/x", "资料 1\n", "资料 1 <tag>", " 资料 1", ["资料 1"], "USD "]) {
    assert.equal(alias(value), "资料待核");
    assert.equal(currency(value), "币种待核");
  }
});

test("do not convert reported percentages or scale amounts or infer missing values", () => {
  for (const unit of ["元","千","万","百万","亿","十亿"]) {
    assert.equal(amount(0,unit), "0 " + unit);
    assert.equal(amount(-1,unit), "-1 " + unit);
  }
  for (const unit of ["", null, undefined, ["元"], "unresolved"]) {
    assert.equal(amount(1,unit), "1（单位未核）");
  }
  assert.equal(percent(0), "0%");
  assert.equal(percent(-0.1), "-0.1%");
  for (const value of [NaN, Infinity, undefined, false, null, "0"]) {
    assert.equal(amount(value,"元"), "缺失");
    assert.equal(percent(value), "缺失");
  }
});

test("the same alias links fiscal end and disclosure to source day and availability", () => {
  const source_ref = "资料 2";
  const [title, [origin, income, cash]] = quarter(Object.freeze({
    period_end:"2024-02-29", currency:"USD", disclosed_at:"2024-03-11T03:05:06Z", source_ref
  }));
  assert.equal(title, "财季截至 2024-02-29 · USD");
  assert.equal(origin, "资料 2 · 披露于 2024-03-10 23:05:06 ET (GMT-4)");
  assert.equal((income+cash).match(/缺失/g).length,8);
  for (const [kind,label] of [["fact","事实"],["issuer","公司说法"],["third_party","第三方评价"]]) {
    assert.equal(evidence({source_ref,kind,field:"字段",source_date:"2024-03-10",
      available_at:"2024-03-11T04:00:00Z"}),
      "资料 2 · "+label+" · 字段 · 来源日期 2024-03-10 · 可用时刻 2024-03-11 00:00:00 ET (GMT-4)");
  }
});

test("each monetary cell uses only its own unit and hides unknown unit tokens", () => {
  for (const [key,label] of [["revenue","营收"],["debt","负债"],["cash","现金"],["free_cash_flow","自由现金流"]]) {
    const line = unit_labels => quarter({[key]:0,unit_labels})[1].slice(1).join(" · ");
    assert.ok(line({[key]:"百万"}).split(" · ").includes(label+" 0 百万"));
    for (const units of [{[key]:"unresolved"},{other:"元"},null]) {
      assert.ok(line(units).split(" · ").includes(label+" 0（单位未核）"));
      assert.ok(!line(units).includes("unresolved"));
    }
  }
});
