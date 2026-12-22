/* Isolated arithmetic, opaque sort keys and validation probes only. */
const {test} = require("node:test");
const assert = require("node:assert/strict");
const api = require("../../web/rank.js");
const {keys, defaults, preview} = api;
const fields = (...values) => Object.fromEntries(keys.map((key, i) => [key, values[i]]));
const entry = (instrument_id, scores, membership = "regular") =>
  Object.freeze({instrument_id, scores: Object.freeze(scores), membership});

test("browser and Node expose the same read-only D43 mapping", () => {
  assert.equal(globalThis.ResearchRank, api);
  assert.ok([api, keys, defaults].every(Object.isFrozen));
  assert.deepEqual(keys, ["barrier", "growth", "profitability", "maturity", "demand_fit", "rule40"]);
  assert.deepEqual(defaults, fields(25, 15, 15, 15, 20, 10));
  assert.deepEqual(preview([], defaults), {ranked: [], provisional: [], start: []});
});

test("decimal totals use exact arithmetic, no implicit normalization or blanks", () => {
  preview([], fields(0.1, 0.2, 0.3, 0.4, 0, 99));
  preview([], fields(1e-7, 99.9999999, 0, 0, 0, 0));
  for (const n of [0, 14.99, 15.01, 15.000000000000002]) {
    assert.throws(() => preview([], {...defaults, growth: n}), /WEIGHT_TOTAL/);
  }
  for (const n of ["15", null, false, NaN, Infinity, -1, 101]) {
    assert.throws(() => preview([], {...defaults, growth: n}), /WEIGHT_VALUE/);
  }
  assert.throws(() => preview([], {growth: 100}), /WEIGHT_KEYS/);
  assert.throws(() => preview([], {...defaults, extra: 0}), /WEIGHT_KEYS/);
});

test("reset uses verified values without rounding through a second ranking", () => {
  const p = [0.0512345678901234, 0.1987654321098766, 0.25, 0.2, 0.2, 0.1];
  assert.throws(() => preview([], fields(...p.map(x => Number((x*100).toPrecision(15))))));
  assert.deepEqual(p.map(api.percent), [5.12345678901234,19.87654321098766,25,20,20,10]);
  const marker = {rank: 1, total: 1, covered_weight: 1, contributions: {}};
  const [original] = api.effective([marker]).ranked;
  assert.equal(original.rank, marker.rank);
  assert.equal(original.total, marker.total);
  assert.equal(original.contributions, marker.contributions);
});

test("adjusting the weights changes only preview order and contributions", () => {
  const a = entry("a", fields(5, 1, 1, 1, 1, 1));
  const b = entry("b", fields(1, 5, 1, 1, 1, 1));
  const list = Object.freeze([b, a]);
  const first = preview(list, defaults).ranked;
  const second = preview(list, fields(15, 25, 15, 15, 20, 10)).ranked;
  assert.deepEqual(first.map(x => x.instrument_id), ["a", "b"]);
  assert.deepEqual(second.map(x => x.instrument_id), ["b", "a"]);
  assert.equal(first[0].total, 2);
  assert.equal(first[0].interval, null);
  assert.equal(first[0].covered, 100);
  assert.deepEqual(first[0].contributions, fields(1.25, 0.15, 0.15, 0.15, 0.2, 0.1));
  assert.equal(second[0].contributions.growth, 1.25);
  assert.equal(list[0], b);
  assert.equal(list[1], a);
});

test("R11 never turns an unknown into zero, even at zero weight", () => {
  const rows = [entry("a", fields(null, 3, 3, 3, 3, 3)), entry("b", fields(null, null, null, null, null, null))];
  const result = preview(rows, defaults);
  assert.equal(result.ranked.length, 0);
  const [a, b] = result.provisional;
  assert.equal(a.rank, null);
  assert.equal(a.total, null);
  assert.equal(a.covered, 75);
  assert.deepEqual(a.interval, [2.5, 3.5]);
  assert.equal(a.contributions.barrier, null);
  assert.deepEqual(a.missing, ["barrier"]);
  assert.deepEqual(b.interval, [1, 5]);
  assert.equal(b.covered, 0);
  assert.deepEqual(b.missing, keys);
  const z = preview(rows, fields(0, 40, 15, 15, 20, 10)).provisional[0];
  assert.deepEqual(z.interval, [3, 3]);
  assert.equal(z.total, null);
});

test("start takes precedence over complete and incomplete rank sections", () => {
  const inputs = [entry("a", fields(5, 5, 5, 5, 5, 5), "start"),
                  entry("b", fields(null, 5, 5, 5, 5, 5), "start")];
  const result = preview(inputs, defaults);
  assert.equal(result.ranked.length + result.provisional.length, 0);
  assert.deepEqual(result.start.map(row => row.rank), [null, null]);
  assert.equal(result.start[0].total, 5);
  assert.equal(result.start[1].total, null);
});

test("Q09 compares barrier then demand, ID orders but does not split ties", () => {
  const make = (id, barrier, demand) => entry(id, fields(barrier, 1, 1, 1, demand, 1));
  const list = [make("c", 4, 4), make("b", 5, 5), make("a", 5, 5), make("d", 5, 3)];
  const {ranked} = preview(list, fields(0, 100, 0, 0, 0, 0));
  assert.deepEqual(ranked.map(row => [row.instrument_id, row.rank]),
    [["a", 1], ["b", 1], ["d", 3], ["c", 4]]);
});

test("reject duplicate keys, unsupported roles, and invalid scale or missing property", () => {
  const a = entry("a", fields(1, 1, 1, 1, 1, 1));
  assert.throws(() => preview([a, a], defaults), /INSTRUMENT_ID/);
  assert.throws(() => preview([entry(" ", a.scores)], defaults), /INSTRUMENT_ID/);
  assert.throws(() => preview([entry("a", a.scores, "benchmark")], defaults), /MEMBERSHIP/);
  assert.throws(() => preview([entry("a", {})], defaults), /SCORE_KEYS/);
  for (const n of [0, 1.5, 6, undefined, NaN, false, "1"]) {
    assert.throws(() => preview([entry("a", {...a.scores, barrier: n})], defaults), /SCORE_VALUE/);
  }
});
