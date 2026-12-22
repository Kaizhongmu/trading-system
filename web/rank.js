/* Page 1 only. Work on independently checked, read-only score projections. */
(() => {
  "use strict";

  const defaults = Object.freeze({
    barrier: 25, growth: 15, profitability: 15, maturity: 15, demand_fit: 20, rule40: 10,
  });
  const keys = Object.freeze(Object.keys(defaults));

  function check(condition, code) {
    if (!condition) throw new RangeError(code);
  }

  function sixFields(obj) {
    return obj !== null && typeof obj === "object" && !Array.isArray(obj) &&
      Object.keys(obj).length === keys.length &&
      keys.every(key => Object.prototype.hasOwnProperty.call(obj, key));
  }

  // Align the exact decimal percentages before summing or comparing scores.
  // A display rounding rule must never determine rank or repair a bad total.
  function percentages(weights) {
    check(sixFields(weights), "WEIGHT_KEYS");
    const parts = keys.map(key => {
      const value = weights[key];
      check(Number.isFinite(value) && value >= 0 && value <= 100, "WEIGHT_VALUE");
      const [mantissa, exponent = "0"] = String(value).split("e");
      const [whole, fraction = ""] = mantissa.split(".");
      return {digits: BigInt(whole + fraction), places: fraction.length - Number(exponent)};
    });
    const places = Math.max(...parts.map(item => item.places));
    const units = parts.map(item => item.digits * 10n ** BigInt(places - item.places));
    const full = 100n * 10n ** BigInt(places);
    check(units.reduce((sum, n) => sum + n, 0n) === full, "WEIGHT_TOTAL");
    // Percent weights need two additional decimal places for score contributions.
    const score = n => Number(String(n) + "e-" + (places + 2));
    const percent = n => Number(String(n) + "e-" + places);
    return {units, full, score, percent};
  }

  function project(input, scale) {
    const missing = [], contributions = {};
    let unknown = 0n, known = 0n;
    check(sixFields(input.scores), "SCORE_KEYS");
    keys.forEach((key, index) => {
      const value = input.scores[key];
      if (value === null) {
        missing.push(key);
        unknown += scale.units[index];
        contributions[key] = null;
      } else {
        check(Number.isInteger(value) && value >= 1 && value <= 5, "SCORE_VALUE");
        const part = BigInt(value) * scale.units[index];
        known += part;
        contributions[key] = scale.score(part);
      }
    });
    const row = {
      instrument_id: input.instrument_id,
      rank: null,
      total: missing.length ? null : scale.score(known),
      interval: missing.length ? [scale.score(known + unknown), scale.score(known + 5n * unknown)] : null,
      covered: scale.percent(scale.full - unknown),
      missing,
      contributions,
    };
    return {row, known, barrier: input.scores.barrier, demand: input.scores.demand_fit};
  }

  function compare(a, b) {
    if (a.known !== b.known) return a.known > b.known ? -1 : 1;
    return b.barrier - a.barrier || b.demand - a.demand;
  }

  function preview(scores, weights) {
    const scale = percentages(weights);
    check(Array.isArray(scores), "SCORE_LIST");
    const seen = new Set(), complete = [], provisional = [], start = [];
    for (const input of scores) {
      const id = input?.instrument_id;
      check(typeof id === "string" && id.trim() && !seen.has(id), "INSTRUMENT_ID");
      seen.add(id);
      check(input.membership === "regular" || input.membership === "start", "MEMBERSHIP");
      const item = project(input, scale);
      if (input.membership === "start") start.push(item.row);
      else if (item.row.missing.length) provisional.push(item.row);
      else complete.push(item);
    }
    complete.sort((a, b) => compare(a, b) || (a.row.instrument_id < b.row.instrument_id ? -1 :
      a.row.instrument_id > b.row.instrument_id ? 1 : 0));
    const ranked = complete.map((item, i) => {
      // IDs provide a stable display order only. Ties share the same position.
      item.row.rank = i && compare(complete[i - 1], item) === 0 ? complete[i - 1].row.rank : i + 1;
      return item.row;
    });
    return {ranked, provisional, start};
  }

  function percent(value) {
    const [mantissa, exponent = 0] = String(value).split("e");
    return Number(mantissa + "e" + (Number(exponent) + 2));
  }

  // Display already validated effective snapshots without a preview round-trip.
  function effective(scores) {
    const groups = {ranked: [], provisional: [], start: []};
    for (const s of scores) {
      const group = s.membership === "start" ? "start" : s.provisional ? "provisional" : "ranked";
      const bounds = s.provisional_interval;
      groups[group].push({instrument_id:s.instrument_id, rank:s.rank, total:s.total,
        covered:percent(s.covered_weight), contributions:s.contributions, missing:s.missing_fields,
        interval:bounds ? [bounds.lower, bounds.upper] : null});
    }
    return groups;
  }

  // An isolated trial has neither list membership nor a rank.
  function trial(scores, weights) {
    const {total, interval, covered, missing, contributions} = project({scores}, percentages(weights)).row;
    return {total, interval, covered, missing, contributions};
  }

  const api = Object.freeze({keys, defaults, preview, percent, effective, trial});
  globalThis.ResearchRank = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})();
