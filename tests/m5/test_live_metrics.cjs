/* Scalar identities at z = -1, 0 and 1. No instruments, sessions or market records. */
"use strict";
const {test} = require("node:test");
const assert = require("node:assert/strict");
const api = require("../../web/live_metrics.js");
const {format} = api;

const unit = (sign, cost = {outcome: "UNKNOWN", reason: "UNVERIFIED_COST", direction: "NONE"}) => ({
  kind: "PREDICTION", horizon_minutes: 6, ofi_mode: "MISSING", cost,
  drift_bps: 0, g: 1, sigma_6min_bps: 1, r_hat_bps: sign,
  r_hat_percent: 100 * Math.expm1(sign / 10000),
  p_up: sign === 0 ? 0.5 : (sign > 0 ? 0.8413447460685429 : 0.15865525393145707),
  contributions: [{factor_id: "x", contribution_bps: sign}],
});
const boundary = (amount, outcome, direction) =>
  ({round_trip_cost_bps: amount, cost_ref: "c", outcome, direction});
const rejects = row => assert.throws(() => format(row), /INVALID_METRICS/);

test("zero log return displays no direction when cost is unknown", () => {
  assert.equal(api, globalThis.LiveMetrics);
  assert.deepEqual(format(unit(0)), {
    bps: "0.00", percent: "0.0000%", probability: "50.00%", sigma: "1.00",
    cost: "暂无数据", direction: "成本未知，暂无方向提示", drift: "0.00",
    contributions: [{factor_id: "x", bps: "0.00"}],
  });
});

test("log percent is not linear and contributions are sorted without mutation", () => {
  const parts = Object.freeze([{factor_id: "x", contribution_bps: -20},
    {factor_id: "y", contribution_bps: 110}]);
  const result = format({...unit(1), r_hat_bps: 100, r_hat_percent: 100 * Math.expm1(0.01),
    drift_bps: 10, sigma_6min_bps: 100, contributions: parts});
  assert.equal(result.percent, "1.0050%");
  assert.equal(result.probability, "84.13%");
  assert.equal(result.drift, "10.00");
  assert.equal(result.sigma, "100.00");
  assert.deepEqual(result.contributions.map(p => p.bps), ["110.00", "-20.00"]);
  assert.equal(parts[0].factor_id, "x");
});

test("cost gate includes equality in both directions and uses unrounded inputs", () => {
  for (const sign of [-1, 1]) {
    const side = sign === 1 ? "UP" : "DOWN";
    for (const amount of [1, 1.001]) {
      const out = format(unit(sign, boundary(amount, "BELOW_COST", "NONE")));
      assert.equal(out.direction, "预测幅度不够覆盖成本");
      rejects(unit(sign, boundary(amount, "COVERED", side)));
    }
    const covered = format(unit(sign, boundary(0.999, "COVERED", side)));
    assert.equal(covered.cost, "0.999 bps");
    assert.equal(covered.direction, sign > 0 ? "预计上涨" : "预计下跌");
    rejects(unit(sign, boundary(0.999, "COVERED", "NONE")));
  }
  rejects(unit(1, {outcome: "UNKNOWN", reason: "x", direction: "UP"}));
  rejects(unit(-1, boundary(-1, "COVERED", "DOWN")));
});

test("refuse missing, stopped, non-finite or inconsistent metrics", () => {
  rejects(null);
  const base = unit(1);
  for (const patch of [{kind: "NO_PREDICTION"}, {horizon_minutes: 2}, {g: 0},
    {sigma_6min_bps: 0}, {sigma_6min_bps: Infinity}, {r_hat_percent: 1}, {r_hat_bps: NaN},
    {p_up: -1}, {p_up: 0.2}, {p_up: 2}, {cost: null}, {drift_bps: 1}, {contributions: []},
    {contributions: [null]}, {contributions: [...base.contributions, ...base.contributions]},
    {contributions: [{factor_id: "x", contribution_bps: 0}]}]) rejects({...base, ...patch});
});
