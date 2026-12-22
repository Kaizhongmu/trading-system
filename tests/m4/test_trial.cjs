/* Arithmetic controls only. No live or fabricated company identities. */
const {test} = require("node:test");
const assert = require("node:assert/strict");
const {trial, keys, defaults} = require("../../web/rank.js");
const unknown = Object.fromEntries(keys.map(key => [key, null]));
test("no inference or membership when all attributes are absent", () => {
  const v = trial(unknown, defaults);
  assert.equal(v.total, null);
  assert.deepEqual(v.interval,[1,5]);
  assert.equal(v.covered,0);
  assert.deepEqual(v.missing,keys);
  for (const k of ["rank","instrument_id","membership"]) assert.ok(!(k in v));
});
test("weights must be complete with exact total, no proportional rescue", () => {
  for (const bad of [null, NaN, -1, 0, Infinity, 24.999, 26, 101]) {
    assert.throws(() => trial(unknown,{...defaults,barrier:bad}));
  }
  assert.equal(trial(unknown, {...defaults,barrier:24.7,growth:15.3}).covered,0);
  assert.throws(() => trial({...unknown, demand_fit:false}, defaults));
});
