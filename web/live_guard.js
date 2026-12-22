/* The live page accepts an expiring stop projection only. No prior state or I/O. */
(() => {
  "use strict";
  const page = "real_time";
  const fields = ["page", "mode", "published_at", "valid_until", "list_version", "notices", "rows", "status"];
  const stopFields = ["symbol", "company_name", "instrument_id", "slot_end", "slot_minutes",
    "kind", "affected_scope", "reason_codes"];
  const et = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/New_York", hour: "2-digit", hourCycle: "h23", minute: "2-digit",
    year: "numeric", month: "2-digit", day: "2-digit",
  });

  function check(ok) {
    if (!ok) throw new Error("INVALID_STOP_VIEW");
  }

  function exact(obj, keys) {
    return obj !== null && typeof obj === "object" && !Array.isArray(obj) &&
      Object.keys(obj).length === keys.length &&
      keys.every(k => Object.prototype.hasOwnProperty.call(obj, k));
  }

  function text(value) {
    return typeof value === "string" && value.trim() !== "";
  }

  function code(value) {
    return typeof value === "string" && /^[A-Za-z][A-Za-z0-9_]*$/.test(value);
  }

  function empty(mode = "unavailable") {
    return {page, mode, rows: [], notices: [], status: {},
      published_at: null, valid_until: null, list_version: null};
  }

  // Parse the same UTC or ET syntax as the producer. Keep microseconds when
  // comparing issue and expiry boundaries even though the browser clock is ms.
  function stamp(value) {
    const match = typeof value === "string" &&
      /^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,6}))?(Z|\+00:00|-0[45]:00)$/.exec(value);
    check(match);
    const [, wall, fraction = "", offset] = match;
    const ms = Date.parse(wall + offset);
    check(Number.isFinite(ms) && new Date(wall + "Z").toISOString().slice(0, 19) === wall);
    const local = Object.fromEntries(et.formatToParts(ms).map(p => [p.type, p.value]));
    const day = [local.year, local.month, local.day].join("-");
    if (offset.startsWith("-")) check(day + "T" + local.hour + ":" + local.minute === wall.slice(0, 16));
    return {us: BigInt(ms) * 1000n + BigInt(fraction.padEnd(6, "0")),
      minute: Number(local.hour) * 60 + Number(local.minute), day};
  }

  function statusFor(status) {
    if (exact(status, [])) return {};
    const fields = ["event_days", "h", "g"];
    const hasFactor = exact(status, [...fields, "factor_days"]);
    check(hasFactor || exact(status, fields));
    for (const key of hasFactor ? ["event_days", "factor_days"] : ["event_days"]) {
      check(Number.isSafeInteger(status[key]) && status[key] >= 0);
    }
    check(code(status.h) && code(status.g));
    return {...status};
  }

  function stopRows(input, published, expires) {
    check(Array.isArray(input) && input.length);
    const seen = new Set(), rows = [];
    let first;
    for (const row of input) {
      check(exact(row, stopFields) && row.kind === "NO_PREDICTION");
      const {symbol, company_name, instrument_id, slot_end, slot_minutes, affected_scope, reason_codes} = row;
      check([symbol, company_name, instrument_id].every(text) && !seen.has(instrument_id));
      seen.add(instrument_id);
      check([1, 2, 3, 6].includes(slot_minutes) && ["ALL", "INSTRUMENT"].includes(affected_scope));
      check(Array.isArray(reason_codes) && reason_codes.length &&
        new Set(reason_codes).size === reason_codes.length && reason_codes.every(code));
      check(affected_scope === "ALL" || !reason_codes.some(c => /^(market|sector)_/i.test(c)));
      check(affected_scope === "INSTRUMENT" || !reason_codes.some(c => /^(equity_|HALTED$|WARMING$)/i.test(c)));
      const end = stamp(slot_end);
      const elapsed = end.minute - (9 * 60 + 30);
      // The server verifies the exchange calendar including early closes.
      check(elapsed > 0 && elapsed < 390 && elapsed % slot_minutes === 0 &&
        end.us % 60_000_000n === 0n && end.day === published.day && end.us <= published.us &&
        expires.us <= end.us + BigInt(slot_minutes) * 60_000_000n);
      if (first) {
        check(first.end === end.us && first.minutes === slot_minutes && first.scope === affected_scope);
        if (affected_scope === "ALL") {
          check(first.reasons.size === reason_codes.length && reason_codes.every(code => first.reasons.has(code)));
        }
      } else {
        first = {end: end.us, minutes: slot_minutes, scope: affected_scope, reasons: new Set(reason_codes)};
      }
      rows.push({symbol, company_name, instrument_id, slot_end, slot_minutes, kind: "NO_PREDICTION",
        affected_scope, reason_codes: [...reason_codes]});
    }
    return rows;
  }

  function resolve(view, nowMs) {
    try {
      check(view?.page === page && Number.isSafeInteger(nowMs));
      if (view.mode === "stale") return empty("stale");
      check(exact(view, fields) && view.mode === "degraded" && text(view.list_version));
      const published = stamp(view.published_at), expires = stamp(view.valid_until);
      const now = BigInt(nowMs) * 1000n;
      check(published.us < expires.us && published.us <= now);
      if (now >= expires.us) return empty("stale");
      // The current stop projection never carries arbitrary diagnostic text.
      check(Array.isArray(view.notices) && view.notices.length === 0);
      return {page, mode: "degraded", rows: stopRows(view.rows, published, expires),
        notices: [...view.notices], status: statusFor(view.status), published_at: view.published_at,
        valid_until: view.valid_until, list_version: view.list_version};
    } catch {
      return empty();
    }
  }

  const api = Object.freeze({resolve});
  globalThis.LiveGuard = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})();
