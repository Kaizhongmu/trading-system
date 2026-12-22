/* Offline presentation only. A verified M3 computation must precede formatting.
   No network, rendering, clock, storage, eligibility or publication logic. */
(() => {
  "use strict";
  const text = value => typeof value === "string" && value.trim().length > 0;
  const number = Number.isFinite;

  function check(condition) {
    if (!condition) throw new RangeError("INVALID_METRICS");
  }

  function decimal(value, places = 2) {
    const rounded = value.toFixed(places);
    return value !== 0 && Number(rounded) === 0 ? String(value) : rounded;
  }

  function costs(bps, cost) {
    check(cost && typeof cost === "object" && !Array.isArray(cost));
    if (cost.outcome === "UNKNOWN") {
      check(cost.direction === "NONE" && text(cost.reason) &&
        Object.keys(cost).length === 3);
      return {bps: decimal(bps), cost: "暂无数据", direction: "成本未知，暂无方向提示"};
    }
    const amount = cost.round_trip_cost_bps;
    check(number(amount) && amount >= 0 && text(cost.cost_ref) && Object.keys(cost).length === 4);
    const covered = Math.abs(bps) > amount;
    check(cost.outcome === (covered ? "COVERED" : "BELOW_COST") &&
      cost.direction === (covered ? (bps > 0 ? "UP" : "DOWN") : "NONE"));
    // Keep different magnitudes visibly distinct near the exact cost boundary.
    const distinct = Math.abs(bps) !== amount && decimal(Math.abs(bps)) === decimal(amount);
    return {
      bps: distinct ? String(bps) : decimal(bps),
      cost: (distinct ? String(amount) : decimal(amount)) + " bps",
      direction: covered ? (bps > 0 ? "预计上涨" : "预计下跌") : "预测幅度不够覆盖成本",
    };
  }

  function format(row) {
    check(row?.kind === "PREDICTION" && row.horizon_minutes === 6 &&
      ["TRUE_OFI", "SIGNED_VOLUME_PROXY", "MISSING"].includes(row.ofi_mode));
    const {r_hat_bps: bps, r_hat_percent: percent, drift_bps: drift,
      sigma_6min_bps: sigma, p_up: p, g, contributions} = row;
    check([bps, percent, drift, sigma, p, g].every(number) && sigma > 0 &&
      Math.abs(drift) <= sigma * 0.5 && g >= 0.5 && g <= 2 && p >= 0 && p <= 1);
    // The approved computation verifies the Gaussian CDF. Do not approximate
    // it again in the display layer or reinterpret log bps as simple percent.
    check(bps === 0 ? p === 0.5 : (bps > 0 ? p >= 0.5 : p <= 0.5));
    check(decimal(percent, 4) === decimal(100 * Math.expm1(bps / 10000), 4));
    check(Array.isArray(contributions) && contributions.length > 0);
    const seen = new Set();
    let sum = 0;
    for (const part of contributions) {
      check(text(part?.factor_id) && !seen.has(part.factor_id) && number(part.contribution_bps));
      seen.add(part.factor_id);
      sum += part.contribution_bps;
    }
    check(drift + sum === bps);
    return {
      ...costs(bps, row.cost),
      percent: decimal(percent, 4) + "%",
      probability: decimal(100 * p) + "%",
      sigma: decimal(sigma),
      drift: decimal(drift),
      contributions: [...contributions]
        .sort((a, b) => Math.abs(b.contribution_bps) - Math.abs(a.contribution_bps))
        .map(part => ({factor_id: part.factor_id, bps: decimal(part.contribution_bps)})),
    };
  }

  const api = Object.freeze({format});
  globalThis.LiveMetrics = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})();
