/* Boundary probes with opaque keys for the stop variant only. No market inputs. */
"use strict";
const {test} = require("node:test");
const assert = require("node:assert/strict");
const api = require("../../web/live_guard.js");
const {resolve} = api;
const at = "2026-11-27T12:54:00-05:00";
const t = Date.parse(at);
const stop = (key, changes = {}) => ({
  symbol: key, instrument_id: key, company_name: key, slot_end: at, slot_minutes: 2,
  kind: "NO_PREDICTION", affected_scope: "INSTRUMENT", reason_codes: ["OFFLINE_ONLY"],
  ...changes,
});
const projection = (changes = {}) => ({
  page: "real_time", mode: "degraded", status: {}, notices: [], rows: [stop("a")],
  published_at: at, valid_until: "2026-11-27T12:56:00-05:00", list_version: "v",
  ...changes,
});
function cleared(view, now = t, mode = "unavailable") {
  assert.deepEqual(resolve(view, now), {page: "real_time", mode, rows: [], notices: [],
    status: {}, list_version: null, published_at: null, valid_until: null});
}

test("missing, misrouted, unavailable or stale input has no residual fields", () => {
  assert.equal(api, globalThis.LiveGuard);
  for (const packet of [null, undefined, {}, [], projection({page: "page_2"}),
    projection({mode: "ready"}), projection({mode: "unavailable"}), projection({rows: []}),
    projection({list_version: " "}), projection({notices: [{}]}), projection({notices: ["x"]})]) cleared(packet);
  cleared(projection(), NaN);
  cleared(projection({mode: "stale"}), t, "stale");
});

test("stop report uses independent arrays and exact publication and expiry clocks", () => {
  const snapshot = projection();
  cleared(snapshot, t - 1);
  const result = resolve(snapshot, t);
  assert.deepEqual(result, snapshot);
  snapshot.rows[0].reason_codes.push("LATENCY");
  assert.deepEqual(result.rows[0].reason_codes, ["OFFLINE_ONLY"]);
  assert.equal(resolve(snapshot, t + 119999).mode, "degraded");
  cleared(snapshot, t + 120000, "stale");
  cleared(projection({published_at: "2026-11-27T17:54:00.000001Z"}));
  cleared(projection({published_at: "2026-11-27T17:53:59.999999Z"}));
  cleared(projection({valid_until: "2026-11-27T17:56:00.000001Z"}));
  // A late stop is a safety notice. It cannot be turned into a late forecast.
  const delayed = projection({published_at: "2026-11-27T17:54:10.000001Z"});
  assert.equal(resolve(delayed, t + 10001).mode, "degraded");
});

test("reject unknown offsets, daylight-saving mismatches and non-existent dates", () => {
  for (const invalid of [null, t, "2026-11-27T17:54:00", "2026-11-27T17:54:00-00:00",
    "2026-11-27T13:54:00-04:00", "2026-02-31T00:00:00Z"]) {
    cleared(projection({published_at: invalid}));
  }
});

test("reject any numeric prediction path and unknown fields, even inside a stop", () => {
  for (const key of ["r_hat_bps", "sigma_6min_bps", "p_up", "contributions",
    "prior_card_id", "cost", "diagnostic", "forecast_ref"]) {
    cleared(projection({rows: [stop("a", {[key]: 0})]}));
    cleared(projection({[key]: 0}));
  }
  for (const bad of [{kind: "PREDICTION"}, {slot_minutes: 5}, {slot_end: "2026-11-27T17:53:59Z"},
    {affected_scope: "OTHER"}, {reason_codes: []}, {reason_codes: [1]}, {reason_codes: ["0.2"]},
    {reason_codes: ["A", "A"]}, {company_name: null}]) cleared(projection({rows: [stop("a", bad)]}));
});

test("duplicate or mixed rows cannot hide a global stop", () => {
  const all = {affected_scope: "ALL", reason_codes: ["CIRCUIT_OPEN", "sector_STALE"]};
  const rows = [stop("a", all), stop("b", all)];
  assert.deepEqual(resolve(projection({rows}), t).rows, rows);
  for (const code of ["equity_STALE", "EQUITY_UNAVAILABLE", "WARMING", "HALTED"]) {
    cleared(projection({rows: [stop("a", {affected_scope:"ALL", reason_codes:[code]})]}));
  }
  for (const code of ["market_STALE", "SECTOR_INVALID"]) {
    cleared(projection({rows: [stop("a", {reason_codes: [code]})]}));
  }
  for (const pair of [[stop("a"), stop("a")], [rows[0], stop("b")],
    [stop("a"), rows[1]], [rows[0], stop("b", {affected_scope: "ALL"})],
    [stop("a"), stop("b", {slot_minutes: 3})]]) cleared(projection({rows: pair}));
});

test("only evidenced cold-start components may pass, unknown levels do not", () => {
  const status = {event_days: 0, h: "UNKNOWN", g: "UNKNOWN"};
  assert.deepEqual(resolve(projection({status}), t).status, status);
  const counted = {...status, factor_days: 0};
  assert.deepEqual(resolve(projection({status: counted}), t).status, counted);
  for (const bad of [{event_days: -1}, {h: null}, {g: "2.00"}, {factor_days: -1},
    {level: "L3"}, {p_up: 0}]) cleared(projection({status: {...status, ...bad}}));
});
