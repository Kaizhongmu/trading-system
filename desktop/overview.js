/* Local shadow projections. review.js validates and owns the packet and its lifetime. */
(() => {
  "use strict";
  const rank = globalThis.ResearchRank;
  const names = ["技术壁垒", "营收增速", "盈利能力", "产品成熟度", "需求契合", "Rule of 40"];
  const fields = {
    volume_ratio:"量比", return_bps:"收益 · bp", gap_bps:"跳空 · bp",
    open_position:"开盘位置", close_position:"收盘位置", after_hours_bps:"盘后 · bp",
    ma_distance_sigma:"距均线 · σ", pattern_text:"形态"
  };

  function node(tag, cls, text) {
    const el = document.createElement(tag);
    if (cls) el.className = "ov-" + cls;
    if (text != null) el.textContent = text;
    return el;
  }

  function action(cls, label, click) {
    const b = node("button", cls, label);
    b.type = "button";
    b.onclick = click;
    return b;
  }

  function company(c, jump, group) {
    const box = node("div","identity");
    box.append(action(group ? "track" : "company", c.symbol, () => jump(c.symbol,group)),
      node("span","name",c.name), node("small","group",c.category));
    return box;
  }

  const clock = new Intl.DateTimeFormat("zh-CN", {
    timeZone:"America/New_York",year:"numeric",month:"2-digit",day:"2-digit",
    hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"
  });

  function timestamp(prefix,raw) {
    // The packet clock was validated at microsecond precision. Truncate for display only.
    const el = node("time","time",prefix + clock.format(new Date(raw.replace(/\.\d+/u,""))) + " ET");
    el.title = el.dateTime = raw;
    return el;
  }

  const scoresFor = c => Object.fromEntries(rank.keys.map((k,i) => [k,c.scores[i].value]));
  function scoreCells(c,values) {
    const result = values ? rank.trial(scoresFor(c),values) : null;
    const metrics = node("div","six");
    c.scores.forEach(({value},i) => {
      const metric = node("div","metric");
      metric.append(node("small","",names[i]), node("b",value === null ? "na" : "value",value ?? "NA"));
      metrics.append(metric);
    });
    const total = node("div","total");
    const range = result?.interval;
    total.append(node("small","",range ? "暂定区间" : "试算分"),
      node("strong","",result ? (range ? range.join(" – ") : result.total) : "—"),
      node("small","",result ? "覆盖 " + result.covered + "%" : "暂停试算"));
    return [metrics,total];
  }

  function research(view, companies, jump, isActive) {
    const controls = node("div","controls"), list = node("div","list");
    const search = node("input","search"), category = node("select","category");
    search.type = "search";
    search.placeholder = "搜索代码或公司";
    search.setAttribute("aria-label","搜索代码或公司");
    category.setAttribute("aria-label","筛选研究类别");
    for (const name of ["", ...new Set(companies.map(c => c.category))]) {
      const option = node("option","",name || "全部类别");
      option.value = name;
      category.append(option);
    }
    const count = node("span","count");
    controls.append(search, category, count);
    const weights = node("details","weights"), summary = node("summary","","调整试算权重");
    const inputs = node("div","six"), status = node("p","status");
    status.setAttribute("role","status");
    const boxes = rank.keys.map((key,i) => {
      const label = node("label","",names[i] + " %"), input = node("input","weight");
      input.type = "number";
      input.min = "0";
      input.max = "100";
      input.step = "any";
      input.oninput = render;
      label.append(input);
      inputs.append(label);
      return input;
    });
    weights.append(summary, inputs, action("reset","恢复默认权重",reset));
    view.append(controls, weights, status, list);

    function reset() {
      boxes.forEach((box,i) => { box.value = String(rank.defaults[rank.keys[i]]); });
      render();
    }

    function render() {
      if (!isActive()) return;
      const needle = search.value.trim().toLowerCase();
      const matches = companies.filter(c => (!category.value || c.category === category.value) &&
        [c.symbol,c.name].some(s => s.toLowerCase().includes(needle)));
      count.textContent = matches.length + " / " + companies.length + " 家";
      const values = Object.fromEntries(rank.keys.map((k,i) => [k,boxes[i].valueAsNumber]));
      const changed = rank.keys.some(k => values[k] !== rank.defaults[k]);
      let valid = true;
      try {
        // Check weights even when the search returns no companies.
        rank.trial(scoresFor(companies[0]),values);
      } catch (error) {
        if (!(error instanceof RangeError)) throw error;
        valid = false;
      }
      status.textContent = valid ?
        (changed ? "自定义预览 · 仅本页有效，离开即恢复默认。" : "默认试算 · 满分 5。") +
        " NA 为缺项，按 1 至 5 分列出区间。覆盖率按权重计算。" :
        "暂停试算。请为每项填写 0 到 100 的权重，合计须为 100%。";
      status.setAttribute("data-invalid",String(!valid));
      list.replaceChildren();
      if (!matches.length) list.append(node("p","empty","没有匹配的公司，请调整搜索或类别。"));
      for (const c of matches) {
        const card = node("article","card"), line = node("div","line");
        line.append(company(c,jump,0), ...scoreCells(c, valid ? values : null));
        const foot = node("div","foot");
        foot.append(node("p","",c.assessment[0]),
          action("detail","评分依据",() => jump(c.symbol,2)),
          action("evidence","原件 " + c.sources.length + " 条 ›",() => jump(c.symbol,3)));
        card.append(line,foot);
        list.append(card);
      }
    }
    search.oninput = category.onchange = render;
    reset();
  }

  function daily(view, companies, run, jump) {
    view.append(node("p","status",run.source + " · 未复权，按原序展示最多两日收盘观察。1 bp 等于 0.01%。— 表示未提供。六项试算采用默认权重，不随总览调权变化。"));
    for (const c of companies) {
      const row = run.companies[c.symbol], card = node("article","daily");
      const info = company(c,jump,4);
      const line = node("div","line");
      line.append(info,...scoreCells(c,rank.defaults));
      info.append(row.observed_at ? timestamp("采集于 ",row.observed_at) : node("small","","缺行情采集时间"),
        action("detail","日线与跟踪 ›",() => jump(c.symbol,4)));
      const table = node("table","obs"), obs = row.observations;
      table.setAttribute("aria-label",c.symbol + " 每日新增列");
      function add(label,values,heading=false) {
        const tr = node("tr"), title = node("th","",label);
        title.scope = "row";
        tr.append(title);
        for (const value of values) tr.append(node(heading ? "th" : "td","",value ?? "—"));
        table.append(tr);
      }
      add("交易日",obs.map(o => o.trading_date),true);
      for (const [key,label] of Object.entries(fields)) {
        add(label,obs.map(o => typeof o[key] === "number" ?
          o[key].toLocaleString("zh-CN",{maximumFractionDigits:4}) : o[key]));
      }
      add("缺项",obs.map(o => o.missing_fields.map(k => Object.hasOwn(fields,k) ? fields[k] : k).join("、") || "—"));
      const notes = node("div","notes");
      notes.append(node("h3","","待核新闻 · " + row.news.length));
      for (const item of row.news) {
        notes.append(node("p","",item.title),timestamp(item.source + " · 采集于 ",item.observed_at));
      }
      notes.append(node("h3","","数据缺口与说明"));
      if (!row.issues.length) notes.append(node("p","","本轮未附说明"));
      for (const issue of row.issues) notes.append(node("p","",issue));
      card.append(line,obs.length ? table : node("p","empty","本轮未附收盘观察"),notes);
      view.append(card);
    }
  }

  const reasons = new Map([
    ["NO_FREE_MINUTE_SOURCE","缺可用的免费分钟行情源"],
    ["NO_REVIEWED_PRIOR","缺已复核的先验数据"],
    ["NO_VALIDATED_SLOT_MODEL","缺已验证的时段模型"],
    ["DAILY_GAP","日线数据有缺口"],
    ["OBSERVED_AFTER_SLA","观察时已超过时段末 10 秒"],
    ["OBSERVED_AFTER_TIMEOUT","观察时已超过时段末 20 秒"]
  ]);

  function stops(view, companies, run) {
    view.append(node("p","status","仅核查所附停报记录，不能据此判断证券是否停牌。"));
    for (const c of companies) {
      const record = run.companies[c.symbol].forecast, card = node("article","stop");
      card.append(node("b","",c.symbol));
      if (record) {
        const info = node("div","reasons"), raw = node("details","codes");
        const labels = record.reason_codes.map(code => reasons.get(code) ?? "未映射原因（见原始码）");
        raw.append(node("summary","","查看原始码"),node("code","",[record.kind,...record.reason_codes].join(" · ")));
        info.append(node("strong","","未生成预测"),node("p","",labels.join("。") || "未附原因"),raw);
        card.append(record.slot_end ? timestamp("时段截止 ",record.slot_end) : node("span","","未附时段截止时间"),info);
      } else card.append(node("span","","本轮未附记录"));
      view.append(card);
    }
  }

  const stages = {warmup:"热身训练",development:"开发回放",embargo:"隔离日",frozen:"冻结验证",missing:"缺少数据"};
  const errorKeys = ["mae","rmse","zero_mae","zero_rmse"];
  const count = n => Number.isSafeInteger(n) && n >= 0;
  const version = v => v === null || (typeof v === "string" && /^[a-f0-9]{12}$/u.test(v));
  const isoDay = day => typeof day === "string" && /^\d{4}-\d{2}-\d{2}$/u.test(day) &&
    new Date(day).toISOString().slice(0,10) === day;

  function validTrack(rows,minute) {
    return Array.isArray(rows) && rows.length > 0 && rows.every((r,i) =>
      isoDay(r.day) && (!i || rows[i-1].day < r.day) && Object.hasOwn(stages,r.phase) &&
      version(r.version) && version(r.updated) &&
      (r.through === null || (isoDay(r.through) && r.through < r.day)) &&
      [r.issued,r.scored,r.unavailable,r.hits,r.votes].every(count) &&
      r.hits <= r.votes && r.votes <= r.scored && r.scored <= r.issued && (minute || r.issued <= 4) &&
      (r.pre === null || (!minute && count(r.pre) && r.pre <= 330)) &&
      [r.high,r.p80,r.p90].every(v => v === null || (count(v) && v <= r.scored)) &&
      (r.scored ? Number.isFinite(r.gain) && errorKeys.every(k => Number.isFinite(r[k]) && r[k] >= 0) :
        r.gain === null && errorKeys.every(k => r[k] === null)));
  }

  function midpointClock(raw) {
    if (typeof raw !== "string" ||
        !/^\d{4}-\d\d-\d\dT(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d{1,6})?(?:Z|\+00:00|-0[45]:00)$/u.test(raw) ||
        !isoDay(raw.slice(0,10))) return false;
    const date = new Date(raw.replace(/\.\d+/u,""));
    if (!Number.isFinite(date.getTime())) return false;
    if (raw.endsWith("Z") || raw.endsWith("+00:00")) return true;
    const parts = Object.fromEntries(clock.formatToParts(date).map(p => [p.type,p.value]));
    return raw.slice(0,19) === parts.year+"-"+parts.month+"-"+parts.day+"T"+
      parts.hour+":"+parts.minute+":"+parts.second;
  }

  function validMidpoint(h) {
    const rows = h.midpoint;
    if (h.midpoint_quality !== "S57" || !midpointClock(h.midpoint_at) ||
        !Array.isArray(rows) || rows.length !== 225 || !validTrack(rows,true)) return false;
    return rows.every((r,i) => {
      const phase = i < 60 ? "warmup" : i === 60 || i === 164 ? "embargo" : i < 164 ? "development" : "frozen";
      if (r.phase !== phase || r.high !== null || r.issued > 177 ||
          (r.scored ? !(count(r.p80) && count(r.p90) && r.p80 <= r.p90) : r.p80 !== null || r.p90 !== null)) return false;
      if ((i <= 60 || i === 164) && r.issued) return false;
      if (r.issued && (!r.version || !r.through || r.through > rows[i-2].day)) return false;
      if (i >= 164 && r.updated !== null) return false;
      return i < 165 || (r.version === rows[165].version && r.through === rows[165].through);
    });
  }

  function validDepth(h) {
    const rows = h.depth;
    if (!midpointClock(h.depth_at) || !Array.isArray(rows) || rows.length !== 414 || !validTrack(rows,true)) return false;
    return rows.every((r,i) => {
      if (![r.intervals,r.train_days,r.base_only].every(count) || r.train_days > Math.min(252,Math.max(0,i-1)) ||
          r.issued + r.base_only + r.unavailable > 177 || r.high !== null || r.intervals > r.scored ||
          typeof r.short !== "boolean" || (r.short && (r.issued || r.base_only))) return false;
      if (r.updated !== null && r.updated !== r.version) return false;
      if (r.scored ? !Number.isFinite(r.depth_gain) : r.depth_gain !== null) return false;
      if (r.intervals ? !(count(r.p80) && count(r.p90) && r.p80 <= r.p90 && r.p90 <= r.intervals)
          : r.p80 !== null || r.p90 !== null) return false;
      return r.version ? r.phase === "development" && r.train_days >= 60 && r.through && r.through <= rows[i-2].day :
        r.phase === "warmup" && r.through === null && !r.issued && !r.base_only;
    });
  }

  const exact = (r,keys) => r && Object.keys(r).length === keys.length && keys.every(k => Object.hasOwn(r,k));

  function validScale(r,day,short) {
    const gains = ["gain_old","gain_zero","gain_same"];
    const bands = ["abs80","abs90","norm80","norm90"];
    const keys = ["day","active","version","issued","n","band_n",...gains,...bands];
    if (!exact(r,keys) || r.day !== day || typeof r.active !== "boolean" || !version(r.version) ||
        r.active !== (r.version !== null) || (short && (r.active || r.issued)) ||
        ![r.issued,r.n,r.band_n].every(count) || r.issued > 177 || r.n > r.issued || r.band_n > r.n ||
        !bands.every(k => count(r[k]) && r[k] <= r.band_n) ||
        r.abs80 > r.abs90 || r.norm80 > r.norm90) return false;
    return r.n ? gains.every(k => Number.isFinite(r[k])) && (r.active || r.gain_old === 0) :
      gains.every(k => r[k] === null);
  }

  function validRisk(h) {
    if (!h.depth || !Array.isArray(h.risk) || h.risk.length !== h.depth.length) return false;
    return h.risk.every((r,i) => {
      const d = h.depth[i];
      return validScale(r,d.day,d.short) && r.issued === d.issued+d.base_only &&
        r.n >= d.scored && r.n <= d.scored+d.base_only;
    });
  }

  function validSchedule(s,r,short) {
    const keys = ["day","meeting","issued","n","gain","advance_n","advance_gain","boundary_n","boundary_gain"];
    if (!exact(s,keys) || s.day !== r.day || typeof s.meeting !== "boolean" || (short && s.meeting) ||
        ![s.issued,s.n,s.advance_n,s.boundary_n].every(count) || s.issued > Math.min(6,r.issued) ||
        s.n > Math.min(s.issued,r.n) || s.issued-s.n > r.issued-r.n ||
        s.advance_n > 4 || s.boundary_n > 2 || s.advance_n+s.boundary_n !== s.n) return false;
    for (const key of ["","advance_","boundary_"]) {
      const gain = s[key+"gain"];
      if (s[key+"n"] ? !Number.isFinite(gain) || (!s.meeting && gain !== 0) : gain !== null) return false;
    }
    const sum = s.advance_n*(s.advance_gain ?? 0) + s.boundary_n*(s.boundary_gain ?? 0);
    return !s.n || Math.abs(sum/s.n-s.gain) <= 1e-10*Math.max(1,Math.abs(s.gain));
  }

  const gaps = {
    SHORT_SESSION_EXCLUDED:"短市单列",NO_ARCHIVE:"无档案",SOURCE_TRUNCATED:"原档截尾",
    SHORT_TAPE:"行情不完整",TIME_DISCONTINUITY:"行情时钟中断",HALT_OR_UNKNOWN:"停报或未知",
    INVALID_MIDPOINT:"报价无效",UNVERIFIED_SPREAD:"价差未核",EXTREME_SPREAD:"价差异常",
    ABRUPT_MIDPOINT:"报价跳变",DEPTH_TRUNCATED:"挂量截断",UNVERIFIED_DEPTH:"挂量未核"
  };

  function validEarly(h) {
    const rows = h.early;
    if (!midpointClock(h.early_at) || !Array.isArray(rows) || rows.length !== 502) return false;
    const keys = ["day","role","model","model_through","refit","train_days","source_gap","paired",
      "risk","schedule","hits","votes","abs_sum","zero_abs_sum","log_score"];
    const seen = new Set();
    return rows.every((r,i) => {
      if (!exact(r,keys) || !isoDay(r.day) || (i && rows[i-1].day >= r.day) ||
          !r.day.startsWith(i<250 ? "2023-" : "2024-") || [0,6].includes(new Date(r.day).getUTCDay()) ||
          r.role !== (i<250 ? "warmup" : "stress") || !version(r.model) || typeof r.refit !== "boolean" ||
          (r.source_gap !== null && !(typeof r.source_gap === "string" && Object.hasOwn(gaps,r.source_gap))) ||
          ![r.train_days,r.paired,r.hits,r.votes].every(count) || r.train_days > Math.min(252,Math.max(0,i-1)) ||
          ![r.abs_sum,r.zero_abs_sum].every(v => Number.isFinite(v) && v >= 0)) return false;
      const short = r.source_gap === "SHORT_SESSION_EXCLUDED", x = r.risk;
      if (!validScale(x,r.day,short) || !validSchedule(r.schedule,x,short) ||
          (r.source_gap === "NO_ARCHIVE" && x.issued) || r.paired > x.n || r.hits > r.votes || r.votes > x.n ||
          (x.n ? !Number.isFinite(r.log_score) : r.log_score !== null || r.abs_sum || r.zero_abs_sum)) return false;
      if (r.model ? r.train_days < 60 || !seen.has(r.model_through) || r.model_through > rows[i-2].day ||
          (!r.refit && (rows[i-1].model !== r.model || rows[i-1].model_through !== r.model_through)) :
          r.train_days >= 60 || r.model_through !== null || r.refit || x.issued || x.active) return false;
      seen.add(r.day);
      return true;
    });
  }

  function validStudy(h,key) {
    const company = key === "issuer", rows = h[key];
    const logs = ["base_log","scale_log","joint_log","match_log","zero_log"];
    const keys = ["day","n","joint_abs","base80","base90","joint80","joint90","band_n",
      "abs_sum","zero_abs","votes","hits","version","through"];
    if (company) {
      logs.push("beta_log","beta_match_log");
      keys.push("native80","native90","native_n","trained","slope");
    } else keys.push("refit","gap","issued");
    keys.push(...logs);
    const checked = h[key+"_at"];
    const first = company ? "2025-01-02" : "2020-01-02", last = company ? "2026-08-27" : "2021-12-31";
    if (!Array.isArray(rows) || !midpointClock(checked) || rows.length !== (company ? 414 : 505) ||
        rows[0].day !== first || rows[rows.length-1].day !== last || checked.slice(0,10) < last) return false;
    function order(a,b,c) { return [a,b,c].every(count) && a <= b && b <= c; }
    return rows.every((r,i) => {
      if (!exact(r,keys) || !isoDay(r.day) || (i && r.day <= rows[i-1].day) ||
          r.through !== (i < 2 ? null : rows[i-2].day) || !version(r.version) || (r.n && !r.version) ||
          !order(r.hits,r.votes,r.n) || !order(r.base80,r.base90,r.band_n) ||
          !order(r.joint80,r.joint90,r.band_n) || r.band_n > r.n ||
          ![r.abs_sum,r.joint_abs,r.zero_abs].every(v => Number.isFinite(v) && v >= 0 && (r.n || !v)) ||
          !logs.every(k => r.n ? Number.isFinite(r[k]) : r[k] === null)) return false;
      if (!company) {
        return count(r.issued) && r.n <= r.issued && r.issued <= 192 && (!r.issued || r.version) &&
          [null,"SHORT_SESSION_EXCLUDED","NO_ARCHIVE","SOURCE_TRUNCATED","HALT_OR_UNKNOWN"].includes(r.gap) &&
          (!(r.gap === "SHORT_SESSION_EXCLUDED" || r.gap === "NO_ARCHIVE") || !r.issued) &&
          typeof r.refit === "boolean" && (!r.refit || !!r.version) &&
          (i !== 252 || r.day === "2020-12-31") && (i !== 253 || r.day === "2021-01-04");
      }
      const d = h.daily[i];
      return d.day === r.day && ["warmup","development"].includes(d.phase) &&
        d.scored === r.n && r.n === (i < 23 ? 0 : 4) && d.version === r.version &&
        r.hits === d.hits && r.votes === d.votes &&
        order(r.native80,r.native90,r.native_n) && r.native_n <= r.n &&
        r.native80 === (d.p80 ?? 0) && r.native90 === (d.p90 ?? 0) &&
        typeof r.trained === "boolean" && (r.n ? r.through === d.through &&
          Math.abs(r.abs_sum/r.n-d.mae) < 1e-8 && Math.abs(r.zero_abs/r.n-d.zero_mae) < 1e-8 &&
          Number.isFinite(r.slope) && r.slope > 0 && r.slope <= 1 && (r.trained || r.slope === 1) :
          !r.trained && r.slope === null);
    });
  }

  const poolInputs = ["matched","matched_beta","joint","drift"];
  const poolLogs = {matched:"match_log",matched_beta:"beta_match_log",joint:"joint_log",
    zero:"zero_log",beta:"beta_log",base:"base_log"};
  function validPool(h) {
    if (!h.issuer || !Array.isArray(h.pool) || h.pool.length !== h.issuer.length ||
        !midpointClock(h.pool_at) || !/\.\d{6}-0[45]:00$/u.test(h.pool_at) ||
        Date.parse(h.pool_at.replace(/\.\d+/u,"")) < Date.parse("2026-08-27T16:00:00-04:00")) return false;
    const fields = ["log_sum","abs_sum","square_sum","votes","hits"];
    const equal = (a,b) => fields.every(k => a[k] === b[k]);
    const finite = v => Number.isFinite(v) && Number.isFinite(v*414);
    return h.pool.every((r,i) => {
      const d = h.issuer[i], p = r.params, s = r.side, b = r.bands;
      if (!exact(r,["day","through","version","trained","n","params","side","bands"]) ||
          r.day !== d.day || r.n !== d.n || r.through !== d.through || !r.version || !version(r.version) ||
          (i === 249 && r.day !== "2025-12-31") || (i === 250 && r.day !== "2026-01-02") ||
          !exact(p,["n","active","drift","weights"]) || p.n !== Math.min(120,Math.max(0,i-24)) ||
          p.active !== (p.n >= 30) || p.active !== r.trained || !finite(p.drift) || Math.abs(p.drift) > .1 ||
          !exact(p.weights,poolInputs) || !poolInputs.every(k => finite(p.weights[k]) &&
            p.weights[k] >= .00025 && p.weights[k] <= 1) ||
          Math.abs(totalOf(poolInputs,k => p.weights[k])-1)>1e-12 ||
          (!p.n && (p.drift || poolInputs.some(k => p.weights[k] !== .25))) ||
          !exact(s,["mix","drift","fixed",...Object.keys(poolLogs)]) || !exact(b,["mix","joint"])) return false;
      for (const a of Object.values(s)) {
        if (!exact(a,fields) || !fields.every(k => finite(a[k]) && (r.n || !a[k])) ||
            !count(a.votes) || !count(a.hits) || a.hits > a.votes || a.votes > r.n ||
            a.abs_sum < 0 || a.square_sum < 0 || a.abs_sum**2 > r.n*a.square_sum*(1+1e-12) ||
            a.square_sum > a.abs_sum**2*(1+1e-12)) return false;
      }
      for (const a of [b.mix,b.joint]) {
        if (!exact(a,["n","h80","h90"]) || a.n !== d.band_n || !count(a.h80) || !count(a.h90) ||
            a.h80 > a.h90 || a.h90 > a.n) return false;
      }
      return b.joint.h80 === d.joint80 && b.joint.h90 === d.joint90 &&
        (!r.n || Object.entries(poolLogs).every(([k,v]) => near(s[k].log_sum/r.n,d[v]))) &&
        s.base.hits === d.hits && s.base.votes === d.votes && s.joint.hits === d.hits && s.joint.votes === d.votes &&
        near(s.base.abs_sum,d.abs_sum) && near(s.zero.abs_sum,d.zero_abs) && near(s.joint.abs_sum,d.joint_abs) &&
        !s.zero.votes && ["matched","matched_beta"].every((k,j) => {
          const ref = j ? s.beta : s.zero;
          return fields.slice(1).every(f => s[k][f] === ref[f]);
        }) && (r.trained || equal(s.mix,s.joint));
    });
  }

  function validTuning(h) {
    if (!h.early || !midpointClock(h.tuned_at) || !Array.isArray(h.tuning) ||
        h.tuning.length !== h.early.length) return false;
    const logs = ["base_log","scale_log","joint_log","match_log"];
    const keys = ["day","n",...logs,"joint_abs","base80","base90","joint80","joint90","band_n"];
    return h.tuning.every((r,i) => {
      const original = h.early[i], x = original.risk;
      if (!exact(r,keys) || r.day !== original.day || r.n !== x.n || r.band_n !== x.band_n ||
          r.base80 !== x.norm80 || r.base90 !== x.norm90 || !count(r.joint80) || !count(r.joint90) ||
          r.joint80 > r.joint90 || r.joint90 > r.band_n ||
          !Number.isFinite(r.joint_abs) || r.joint_abs < 0) return false;
      return r.n ? logs.every(k => Number.isFinite(r[k])) && Math.abs(r.base_log-original.log_score) <= 1e-9 :
        logs.every(k => r[k] === null) && r.joint_abs === 0;
    });
  }

  function riskCard(r,d) {
    const card = node("section","risk"), head = node("div","stage-note");
    card.setAttribute("aria-label","六分钟波动率校准");
    card.setAttribute("data-day",r.day);
    head.append(node("h3","","六分钟波动率校准"),node("span","badge","仅研究 · 不晋级"));
    const state = r.active ? "时段拟合版本 "+r.version : d.short ? "短市 · 不启用" :
      !d.version ? "热身期 · 未拟合" : "缺少完整窗口或回退 · 沿用原尺度";
    const meta = node("div","risk-meta");
    meta.append(node("b","",r.day+" · 预测 "+r.issued+" 格 · 已核 "+r.n+" 格"),
      node("span","risk-version",state));
    const gains = node("div","risk-gains");
    function compare(title,key,better,worse) {
      const value = r[key], item = node("div","measure");
      const label = value === null ? "暂无可核结果" : value === 0 ? "持平" : value > 0 ? better : worse;
      const number = value && Math.abs(value) < 0.000001 ?
        (value > 0 ? "+" : "")+value.toExponential(2) : signed(value,6);
      item.setAttribute("data-gain",key);
      item.append(node("small","",title),node("strong","",number),node("small","",label));
      gains.append(item);
    }
    compare("只换波动率 · 对原尺度","gain_old","新尺度较好","原尺度较好");
    compare("只看均值 · 同尺度对零","gain_same","预测均值较好","零均值较好");
    compare("整体 · 对原尺度零预测","gain_zero","本日模型较好","原零预测较好");
    const bands = node("table","risk-bands");
    bands.setAttribute("aria-label","六分钟 ACI 实际覆盖率");
    const line = node("tr");
    line.append(node("th","","ACI 共同已核 "+r.band_n+" 格"),node("th","","80% 区间"),node("th","","90% 区间"));
    bands.append(line);
    for (const [name,key] of [["绝对误差","abs"],["标准化误差","norm"]]) {
      const row = node("tr"), title = node("th","",name);
      title.scope = "row";
      row.append(title);
      for (const level of [80,90]) {
        const hit = r[key+level], cell = node("td","",ratio(hit,r.band_n));
        if (r.band_n) cell.append(node("small","",hit+" / "+r.band_n));
        row.append(cell);
      }
      bands.append(row);
    }
    card.append(head,meta,node("p","risk-scope",
      "按四项价格特征模型的全部预测核算，含仅有价格对照的格。下列为当日平均对数分差（nat），单独核算，不计入挂量增量。"),
      gains,bands);
    return card;
  }

  function validFilings(h) {
    const rows = h.filings;
    if (!h.depth || !Array.isArray(rows) || !rows.length || rows.length > h.daily.length) return false;
    const offset = h.daily.length-rows.length;
    const keys = ["day","checks","with_evidence","new_facts","total_facts","cycle_at","components"];
    return rows.every((r,i) => {
      if (!r || Object.keys(r).length !== keys.length || !keys.every(k => Object.hasOwn(r,k)) ||
          r.day !== h.daily[offset+i].day || ![r.checks,r.with_evidence,r.new_facts,r.total_facts].every(count) ||
          !r.checks || r.with_evidence > r.checks ||
          r.total_facts-(i ? rows[i-1].total_facts : 0) !== r.new_facts) return false;
      if (r.cycle_at === null) return r.components === null;
      // Only the publisher of this projection has the matching company roster.
      return count(r.components) && typeof r.cycle_at === "string" && /-0[45]:00$/u.test(r.cycle_at) &&
        midpointClock(r.cycle_at) && r.cycle_at.slice(0,10) < r.day;
    });
  }

  function filingCard(r) {
    const card = node("section","filings"), head = node("div","stage-note");
    card.setAttribute("aria-label","发行人档案回放 · 独立研究");
    card.setAttribute("data-day",r.day);
    head.append(node("h3","","发行人档案回放 · 独立研究"),node("span","","目标日 "+r.day));
    const stats = node("div","filing-stats");
    for (const [label,value] of [["当日整理检查",r.checks+" 次"],["可交叉核对时点",r.with_evidence+" 个"],
      ["当日首次匹配事项",r.new_facts+" 项"],["累计唯一事项",r.total_facts+" 项"]]) {
      const item = node("div","measure");
      item.append(node("small","",label),node("strong","",value));
      stats.append(item);
    }
    const cycle = node("div","filing-cycle");
    if (r.cycle_at === null) {
      cycle.append(node("span","","未到三周更新周期，今天不重算 Rule of 40。"));
    } else {
      const at = node("time","","三周更新日 "+r.cycle_at.slice(0,10)+" ET");
      at.dateTime = at.title = r.cycle_at;
      cycle.append(at,node("b","","当期可核的 Rule of 40 分项 · "+r.components+" 项"));
    }
    card.append(head,node("p","quality","第三方归档时间近似，未进模型与真实影子"),stats,cycle);
    return card;
  }

  const pairedGaps = {
    SHORT_SESSION_EXCLUDED:"短市排除",PREVIOUS_CLOSE_GAP:"缺相邻交易日完整前收",OPENING_GAP:"缺早段报价",
    BASE_WARMUP:"底模预热",FACTOR_WARMUP:"候选预热",INTERRUPTED:"资料中断，保留此前格",
    FLOW_OR_HISTORY_GAP:"成交方向或历史不足"
  };
  const pairedModes = [["base","全日底模"],["all","候选同格"],["six","每六分钟"]];
  const pairedFields = ["n","log","control","matched","zero","absolute","square",
    "votes","hits","g80","g90","intervals","h80","h90"];
  function validSums(s) {
    if (!exact(s,pairedFields) || !count(s.n)) return false;
    if (!s.n) return pairedFields.every(k => s[k] === 0);
    return ["log","control","matched","zero","absolute","square"].every(k =>
      Number.isFinite(s[k]) && Math.abs(s[k]) < Number.MAX_VALUE/1024) &&
      s.absolute >= 0 && s.square >= 0 &&
      [s.votes,s.hits,s.g80,s.g90,s.intervals,s.h80,s.h90].every(count) &&
      s.hits <= s.votes && s.votes <= s.n && s.g80 <= s.g90 && s.g90 <= s.n &&
      s.h80 <= s.h90 && s.h90 <= s.intervals && s.intervals <= s.n;
  }

  const bandGaps = {...gaps,BASE_WARMUP:"底模预热",SCALE_WARMUP:"分组预热",INTERRUPTED:"时序中断"};

  function validBands(r,previous) {
    const active = r.train_days >= 30, scales = r.multipliers;
    if (r.slope !== null || r.train_days > 60 || !!r.version !== active ||
        !Array.isArray(r.groups) || r.groups.length !== 3 || !r.groups.every(count) ||
        r.groups.reduce((a,b) => a+b,0) !== r.issued ||
        (r.reason === "NO_ARCHIVE" && r.base_issued) ||
        (r.reason === "BASE_WARMUP" && (r.base_version || r.base_issued)) ||
        (r.reason === "SCALE_WARMUP" && (active || !r.base_version)) ||
        (r.reason === null && (!active || r.base.n !== 177))) return false;
    if (!active) return scales === null && !r.refit && !r.change && !r.issued;
    if (!Array.isArray(scales) || scales.length !== 3 ||
        !scales.every(v => Number.isFinite(v) && v >= .75 && v <= 1.5) ||
        r.issued !== r.base_issued || r.all.n !== r.base.n) return false;
    const changed = !!previous?.version && scales.some((v,i) => v !== previous.multipliers[i]);
    if (r.change !== changed || (!r.refit && (changed || r.version !== previous?.version))) return false;
    // Same mean and labels, different risk. ACI and the matched zero are recomputed.
    return r.all.votes === r.base.votes && r.all.hits === r.base.hits &&
      ["absolute","square"].every(k => near(r.all[k],r.base[k]));
  }

  const near = (a,b) => Math.abs(a-b) <= 1e-10*Math.max(1,Math.abs(a),Math.abs(b));

  function validPaired(h,key) {
    const rows = h[key], checked = h[key+"_at"], late = key === "late";
    const bands = key === "bands", reasons = bands ? bandGaps : pairedGaps;
    const years = bands ? [251,251,252,253,252,251,250,252,250,164] :
      late ? [253,252,251,250,252] : [251,251,252];
    const first = late ? "2020-01-02" : "2017-01-03", last = bands ? "2026-08-27" : late ? "2024-12-31" : "2019-12-31";
    const keys = ["day","cutoff","regular","reason","base_version","version","train_days","slope",
      "base_refit","refit","change","base_issued","issued","missing","base","all","six"];
    if (bands) keys.push("multipliers","groups");
    if (!Array.isArray(rows) || rows.length !== years.reduce((a,b) => a+b,0) ||
        rows[0].day !== first || rows[rows.length-1].day !== last ||
        !midpointClock(checked) || Date.parse(checked.replace(/\.\d+/u,"")) < Date.parse(last+(bands ? "T16:00:00-04:00" : "T16:00:00-05:00"))) return false;
    const firstYear = late ? 2020 : 2017;
    let year = firstYear, end = years[0];
    return rows.every((r,i) => {
      if (i === end) {
        year += 1;
        end += years[year-firstYear];
      }
      if (!exact(r,keys) || !isoDay(r.day) || !r.day.startsWith(year+"-") ||
          (i && r.day <= rows[i-1].day) || [0,6].includes(new Date(r.day).getUTCDay()) ||
          r.cutoff !== (i < 2 ? null : rows[i-2].day) || !version(r.version) || !version(r.base_version) ||
          ![r.regular,r.base_refit,r.refit,r.change].every(v => typeof v === "boolean") ||
          (r.reason !== null && !(typeof r.reason === "string" && Object.hasOwn(reasons,r.reason))) ||
          r.regular === (r.reason === "SHORT_SESSION_EXCLUDED") ||
          ![r.train_days,r.base_issued,r.issued,r.missing].every(count) ||
          r.train_days > Math.min(252,Math.max(0,i-1)) ||
          (r.base_version ? i < 61 : r.base_refit || r.base_issued) ||
          (bands ? !validBands(r,rows[i-1]) :
            (r.version ? r.train_days < 60 || !Number.isFinite(r.slope) || r.slope < 0 || r.slope > .2 :
              r.slope !== null || r.refit || r.issued) ||
            (r.change && (!r.refit || !rows[i-1]?.version || r.slope === rows[i-1].slope)))) return false;
      const {base,all,six} = r;
      if (![base,all,six].every(validSums) || r.base_issued > (r.regular ? 177 : 0) ||
          base.n > r.base_issued || r.base_issued-base.n > 3 ||
          r.issued > (late ? Math.max(0,r.base_issued-164) : r.base_issued) ||
          r.missing > r.base_issued-base.n || all.n !== r.issued-r.missing || all.n > base.n ||
          six.n > Math.min(all.n,late ? 5 : 59) || six.votes > all.votes || six.hits > all.hits ||
          six.intervals > all.intervals || six.h80 > all.h80 || six.h90 > all.h90 ||
          six.g80 > all.g80 || six.g90 > all.g90) return false;
      // The sensitivity grid stays anchored even when the first flow observation is absent.
      const available = late ? Math.max(0,base.n-164) : base.n;
      const fixed = Math.ceil(available/3);
      if (r.base_issued < 177 && base.n !== Math.max(0,r.base_issued-3)) return false;
      if (all.n > available || six.n > fixed || all.n-six.n > available-fixed ||
          (late && r.issued && (r.issued !== r.base_issued-164 || all.n !== available))) return false;
      // The price book uses incremental sums, the candidate archive uses compensated sums.
      if (all.n === base.n && (!near(all.control,base.log) || !near(all.zero,base.zero) ||
          (!bands && !near(all.matched,base.matched)))) return false;
      return r.slope !== 0 || (all.log === all.control && six.log === six.control);
    });
  }

  const policyNames = {scheduled:"预定日",ordinary:"同钟普通日",quarantine:"隔离日"};
  function validPolicy(h) {
    const rows = h.policy;
    if (!h.bands || !Array.isArray(rows) || rows.length !== h.bands.length ||
        !midpointClock(h.policy_at) || !/\.\d{6}-0[45]:00$/u.test(h.policy_at) ||
        Date.parse(h.policy_at.replace(/\.\d+/u,"")) < Date.parse(h.bands_at.replace(/\.\d+/u,""))) return false;
    const keys = ["day","status","issued","scored","complete","n","history","active","scale",
      "control","fixed","adaptive","interval"];
    const finite = v => Number.isFinite(v) && Number.isFinite(v*10000);
    function side(a,n) {
      return exact(a,["h80","h90","w80","w90","s80","s90"]) &&
        count(a.h80) && count(a.h90) && a.h80 <= a.h90 && a.h90 <= n &&
        [a.w80,a.w90,a.s80,a.s90].every(finite) && a.w80 >= 0 && a.w80 <= a.w90 &&
        [80,90].every(q => a["s"+q] >= a["w"+q] && (a["h"+q] !== n || near(a["s"+q],a["w"+q])));
    }
    // The parent grid begins at 10:02. Slot 118 ends at 13:56 ET.
    const overlap = n => Math.min(3,Math.max(0,n-117));
    let history = 0, scheduled = 0;
    for (const [i,r] of rows.entries()) {
      const parent = h.bands[i], old = rows[i-2];
      if (old?.status === "scheduled" && old.complete) history++;
      if (!exact(r,keys) || r.day !== parent.day || typeof r.status !== "string" ||
          !Object.hasOwn(policyNames,r.status) || (r.status === "quarantine") !== (r.day === "2020-03-18") ||
          (!parent.regular && r.status !== "ordinary") || r.complete !== (parent.reason === null) ||
          r.issued !== overlap(parent.issued) || r.scored !== overlap(parent.all.n) ||
          r.history !== history || r.n !== Math.min(60,history) || r.active !== (r.n >= 15) ||
          !finite(r.scale) || r.scale < 1 || r.scale > 3 || (!r.active && r.scale !== 1.5) ||
          ![r.control,r.fixed,r.adaptive].every(v => r.scored ? finite(v) : v === null)) return false;
      if (r.status === "scheduled") {
        scheduled++;
        if (!r.active && r.fixed !== r.adaptive) return false;
      } else if (r.fixed !== r.control || r.adaptive !== r.control) return false;
      const x = r.interval;
      if ((x !== null) !== (r.status === "scheduled" && history >= 40 && r.scored > 0)) return false;
      if (x !== null && (!exact(x,["n","baseline","candidate"]) ||
          x.n !== r.scored || !side(x.baseline,x.n) || !side(x.candidate,x.n))) return false;
    }
    return scheduled === 76;
  }

  // Compact payload per grid: count, absolute error of zero, slope, drift, center, clock.
  // Old and matched-zero scores belong to the already validated, equal-risk parent.
  function validCenter(h) {
    if (!h.bands || !Array.isArray(h.center) || h.center.length !== h.bands.length ||
        !midpointClock(h.center_at) || !/\.\d{6}-0[45]:00$/u.test(h.center_at) ||
        Date.parse(h.center_at.replace(/\.\d+/u,"")) < Date.parse((h.policy ? h.policy_at : h.bands_at).replace(/\.\d+/u,""))) return false;
    const finite = n => Number.isFinite(n) && Number.isFinite(n*4096);
    function grid(g,source,active) {
      if (!active || !source.n) return g === null;
      if (!Array.isArray(g) || g.length !== 6 || g[0] !== source.n || !finite(g[1]) || g[1] < 0) return false;
      const n = source.n;
      for (let i=2;i<6;i++) {
        const v = g[i];
        if (!Array.isArray(v) || v.length !== (i<4 ? 4 : 10) ||
            !finite(v[0]) || !finite(v[1]) || v[1] < 0 || !v.slice(2).every(count)) return false;
        const [,,hits,votes,both,old,current,bands,h80,h90] = v;
        if (hits > votes || votes > n) return false;
        if (i < 4) continue;
        if (both > Math.min(votes,source.votes) || both < votes+source.votes-n ||
            old > Math.min(both,source.hits) || source.hits-old > source.votes-both ||
            current > Math.min(both,hits) || hits-current > votes-both ||
            bands > n || h80 > h90 || h90 > bands || bands !== g[4][7]) return false;
      }
      return true;
    }
    let mature = 0;
    return h.center.every((r,i) => {
      const ref = h.bands[i];
      // Include T−2 but keep the window at 252 market days even when observations are absent.
      if (h.bands[i-2]?.reason === null) mature++;
      if (h.bands[i-254]?.reason === null) mature--;
      if (!exact(r,["day","n","version","all","six"]) || r.day !== ref.day || r.n !== mature ||
          !version(r.version) || !!r.version !== (mature >= 60) ||
          !grid(r.all,ref.all,r.version) || !grid(r.six,ref.six,r.version)) return false;
      // The anchored six-minute observations are a subset, not a second sample.
      if (!r.six) return true;
      return r.six[1] <= r.all[1] && r.six.slice(2).every((v,j) =>
        v.slice(1).every((x,k) => x <= r.all[j+2][k+1]));
    });
  }

  const stockLabels = {primary:"主方案",base:"原预测",matched_zero:"同尺度零",matched_beta:"同尺度市场 β",
    fast:"快调整",slow:"慢调整",base_zero:"原尺度零",base_beta:"原尺度市场 β",zero_native:"原零基准"};
  const stockMeasures = ["log_score","mae","mse","rmse","coverage80","coverage90","width80","width90","score80","score90"];

  function stockGrid(g,limit) {
    if (g === null) return true;
    if (!exact(g,["n","active_n","side"]) || !count(g.n) || !g.n || g.n > limit ||
        !count(g.active_n) || g.active_n > g.n || !exact(g.side,Object.keys(stockLabels))) return false;
    const s = g.side, fields = [...stockMeasures,"hits","votes","hit_rate"];
    const same = (a,b,keys) => keys.every(k => near(a[k],b[k]));
    for (const v of Object.values(s)) {
      if (!exact(v,fields) || !stockMeasures.every(k => Number.isFinite(v[k]) && Number.isFinite(v[k]*65536)) ||
          !count(v.votes) || !count(v.hits) || v.votes > g.n || v.hits > v.votes ||
          (v.votes ? !Number.isFinite(v.hit_rate) || !near(v.hit_rate,v.hits/v.votes) : v.hit_rate !== null) ||
          v.mae < 0 || v.mse < 0 || v.rmse < 0 || !near(v.rmse,Math.sqrt(v.mse)) ||
          (v.mae > v.rmse && !near(v.mae,v.rmse)) ||
          v.coverage80 < 0 || v.coverage80 > v.coverage90 || v.coverage90 > 1 ||
          v.width80 <= 0 || v.width90 < v.width80 || v.score80 < v.width80 || v.score90 < v.width90) return false;
      for (const q of [80,90]) {
        const hits = v["coverage"+q]*g.n;
        if (!near(hits,Math.round(hits)) || (hits === g.n && !near(v["score"+q],v["width"+q]))) return false;
      }
    }
    const err = ["mae","mse","rmse","hits","votes"], width = ["width80","width90"];
    for (const key of ["primary","fast","slow"]) {
      const x = s[key];
      if (!same(x,s.base,err) || (!g.active_n && !same(x,s.base,stockMeasures)) ||
          width.some(k => x[k] < s.base[k]*(.5-1e-12) || x[k] > s.base[k]*(2+1e-12))) return false;
    }
    return !s.matched_zero.votes && same(s.base_zero,s.matched_zero,err) && same(s.zero_native,s.matched_zero,err) &&
      same(s.matched_beta,s.base_beta,err) && same(s.primary,s.matched_zero,width) && same(s.primary,s.matched_beta,width) &&
      same(s.base,s.base_zero,width) && same(s.base,s.base_beta,width) &&
      (g.active_n || (same(s.matched_zero,s.base_zero,stockMeasures) && same(s.matched_beta,s.base_beta,stockMeasures)));
  }

  function validStock(h) {
    if (!h.center || !Array.isArray(h.stock) || h.stock.length !== 39 || h.minute.length !== 127 ||
        !midpointClock(h.stock_at) || !/\.\d{6}-0[45]:00$/u.test(h.stock_at)) return false;
    const micros = stamp => Date.parse(stamp.replace(/\.\d+/u,""))*1000+Number(stamp.slice(20,26));
    if (micros(h.stock_at) <= micros(h.center_at)) return false;
    return h.stock.every((r,i) => {
      const m = h.minute[i+61];
      if (!exact(r,["day","through","version","all","fixed6"]) || m.phase !== "development" ||
          !m.version || m.day !== r.day || r.through !== h.minute[i+59].day || !r.version || !version(r.version) ||
          !stockGrid(r.all,Math.min(534,m.scored)) || !stockGrid(r.fixed6,180)) return false;
      const a = r.all, b = r.fixed6;
      if (!b) return !a || a.n <= 354;
      if (!a || b.n > a.n || a.n-b.n > 354 || b.active_n > a.active_n || a.active_n-b.active_n > a.n-b.n) return false;
      // Additive quantities only. Daily averages are not subset counts.
      for (const [key,v] of Object.entries(b.side)) {
        const u = a.side[key];
        if (v.hits > u.hits || v.votes > u.votes || u.hits-v.hits > u.votes-v.votes ||
            u.votes-v.votes > a.n-b.n || (a.n === b.n && !near(v.log_score,u.log_score))) return false;
        for (const k of ["mae","mse","coverage80","coverage90","width80","width90","score80","score90"]) {
          const x = u[k]*a.n, y = v[k]*b.n;
          if ((y>x && !near(x,y)) || (a.n===b.n && !near(x,y)) ||
              (k.startsWith("coverage") && Math.round(x-y)>a.n-b.n)) return false;
        }
      }
      return true;
    });
  }


  // [n, primary log, zero log, zero MAE, primary Gaussian hits & widths,
  //  old widths, ACI n, hits & widths]. All widths are per eligible interval.
  function validPhase(h) {
    const micros = s => Date.parse(s.replace(/\.\d+/u,""))*1000+Number(s.slice(20,26));
    if (!h.stock || !Array.isArray(h.phase) || h.phase.length !== h.bands.length ||
        !midpointClock(h.phase_at) || !/\.\d{6}-0[45]:00$/u.test(h.phase_at) ||
        micros(h.phase_at) <= micros(h.stock_at)) return false;
    const finite = x => Number.isFinite(x) && Number.isFinite(x*1e6);
    function grid(v,b,active) {
      if (!active || !b.n) return v === null;
      if (!Array.isArray(v) || v.length !== 15 || v[0] !== b.n || !v.slice(1,10).every(finite) ||
          v[3] < 0 || ![v[4],v[5],v[10],v[11],v[12]].every(count)) return false;
      const [n,,,,h,j,w,x,y,z,m,a,c,d,e] = v;
      return h <= j && j <= n && w > 0 && x >= w && y > 0 && z >= y &&
        [w/y,x/z].every(t => t >= .8-1e-10 && t <= 1.25+1e-10) &&
        a <= c && c <= m && m <= n &&
        (m ? finite(d) && finite(e) && d >= 0 && e >= d : d === null && e === null);
    }
    const full = [], usable = [];
    return h.phase.every((r,i) => {
      const b = h.bands[i], end = Math.max(0,i-1);
      const ref = full.slice(Math.max(0,end-20),end).filter(Boolean).length >= 10;
      const n = usable.slice(Math.max(0,end-120),end).filter(Boolean).length;
      const active = ref && n >= 60;
      full.push(b.reason === null && b.issued === 177);
      usable.push(ref && full[i]);
      if (!exact(r,["day","n","version","update","all","six"]) || r.day !== b.day || r.n !== n ||
          !version(r.version) || !!r.version !== active || typeof r.update !== "boolean" ||
          (r.update && (!active || !h.phase[i-1]?.version || h.phase[i-1].version === r.version)) ||
          !grid(r.all,b.all,active) || !grid(r.six,b.six,active)) return false;
      const a = r.all, s = r.six;
      if (!s) return true;
      if (!a || s[0] > a[0] || s[10] > a[10] || a[10]-s[10] > a[0]-s[0]) return false;
      if (a[0] === s[0]) return a.every((v,k) => v === s[k]);
      return [4,5,11,12].every(k => s[k] <= a[k] && a[k]-s[k] <= (k < 10 ? a[0]-s[0] : a[10]-s[10])) &&
        [3,6,7,8,9,13,14].every(k => {
          const d = k < 13 ? 0 : 10, x = s[k]*s[d], y = a[k]*a[d];
          return x <= y || near(x,y);
        });
    });
  }

  // Count, daily log, absolute error sum, hits/votes, Gaussian and ACI counts,
  // then exact comparison logs and zero coverage. The parent supplies the original direction.
  function validAmplitude(h) {
    const micros = s => Date.parse(s.replace(/\.\d+/u,""))*1000+Number(s.slice(20,26));
    if (!h.phase || !Array.isArray(h.amplitude) || h.amplitude.length !== h.phase.length ||
        !midpointClock(h.amplitude_at) || !/\.\d{6}-0[45]:00$/u.test(h.amplitude_at) ||
        micros(h.amplitude_at) <= micros(h.phase_at)) return false;
    function grid(g,p,b,w) {
      if (w === null || !p) return g === null;
      if (!Array.isArray(g) || g.length !== 14 || !g.every(x => Number.isFinite(x*1e6) && Number.isFinite(x)) ||
          ![0,3,4,5,6,7,8,9,12,13].every(k => count(g[k]))) return false;
      const [n,log,abs,hits,votes,h,j,m,a,c,old,zero,u,v] = g;
      if (n !== p[0] || abs < 0 || hits > votes || votes > n || h > j || j > n || a > c || c > m || m > n ||
          u > v || v > n || !near(old,p[1]) || !near(zero,p[2])) return false;
      return w === 0 ? votes === 0 && log === zero && near(abs,p[3]*n) && h === u && j === v :
        hits === b.hits && votes === b.votes;
    }
    const full = [];
    let n = 0;
    return h.amplitude.every((r,i) => {
      const p = h.phase[i], b = h.bands[i];
      if (full[i-2]) n++;
      if (full[i-254]) n--;
      full.push(!!p.version && b.reason === null && b.issued === 177);
      if (!exact(r,["day","n","weight","version","alarm","all","six"]) || r.day !== p.day ||
          r.n !== n || !version(r.version) || !!r.version !== (n >= 60) ||
          (r.version ? !Number.isFinite(r.weight) || r.weight < 0 || r.weight > n/(n+60) : r.weight !== null) ||
          !exact(r.alarm,["old","zero"]) || !Object.values(r.alarm).every(x => typeof x === "boolean" && (!x || r.all)) ||
          !grid(r.all,p.all,b.all,r.weight) || !grid(r.six,p.six,b.six,r.weight)) return false;
      const a = r.all, s = r.six;
      if (!s) return true;
      if (!a || s[0] > a[0] || s[2] > a[2] || s[7] > a[7] || a[7]-s[7] > a[0]-s[0]) return false;
      if (s[0] === a[0]) return a.every((x,k) => x === s[k]);
      return [3,4,5,6,8,9,12,13].every(k => s[k] <= a[k] && a[k]-s[k] <=
        (k === 8 || k === 9 ? a[7]-s[7] : a[0]-s[0]));
    });
  }

  function readReplay() {
    const template = document.querySelector?.("template#replay-data");
    if (!template) return null;
    template.remove();
    try {
      const h = JSON.parse(template.content.textContent);
      if (h.schema === "HIST-03" && h.eligible === false && h.day_credit === 0 &&
          typeof h.run_at === "string" && /T.*(?:Z|[+-]\d\d:\d\d)$/u.test(h.run_at) &&
          Number.isFinite(Date.parse(h.run_at)) && validTrack(h.daily,false) &&
          validTrack(h.minute,true)) {
        // A damaged optional track must not withdraw either independent archive.
        try {
          if (!validMidpoint(h)) delete h.midpoint;
        } catch { delete h.midpoint; }
        try {
          if (!validDepth(h)) delete h.depth;
        } catch { delete h.depth; }
        try {
          if (!validRisk(h)) delete h.risk;
        } catch { delete h.risk; }
        try {
          if (!h.risk || !Array.isArray(h.schedule) || h.schedule.length !== h.depth.length ||
              !h.schedule.every((s,i) => validSchedule(s,h.risk[i],h.depth[i].short))) delete h.schedule;
        } catch { delete h.schedule; }
        try {
          if (!validEarly(h)) delete h.early;
        } catch { delete h.early; }
        try {
          if (!validTuning(h)) delete h.tuning;
        } catch { delete h.tuning; }
        for (const key of ["transfer","issuer"]) {
          try { if (!validStudy(h,key)) delete h[key]; }
          catch { delete h[key]; }
        }
        try {
          if (!validPool(h)) delete h.pool;
        } catch { delete h.pool; }
        for (const key of ["flow","late","bands"]) {
          try { if (!validPaired(h,key)) delete h[key]; }
          catch { delete h[key]; }
        }
        try {
          if (!validPolicy(h)) delete h.policy;
        } catch { delete h.policy; }
        try {
          if (!validCenter(h)) delete h.center;
        } catch { delete h.center; }
        try {
          if (!validStock(h)) delete h.stock;
        } catch { delete h.stock; }
        try {
          if (!validPhase(h)) delete h.phase;
        } catch { delete h.phase; }
        try {
          if (!validAmplitude(h)) delete h.amplitude;
        } catch { delete h.amplitude; }
        try {
          if (!validFilings(h)) delete h.filings;
        } catch { delete h.filings; }
        return h;
      }
    } catch { /* A malformed optional supplement must not break the company pages. */ }
    return null;
  }

  const num = (n,digits=2) => Number.isFinite(n) ? n.toFixed(digits) : "—";
  const signed = (n,digits) => Number.isFinite(n) && n > 0 ? "+"+num(n,digits) : num(n,digits);
  const ratio = (a,b) => a == null || !b ? "—" : num(100*a/b,1)+"%";
  function cumulative(rows) {
    const total = key => rows.reduce((n,r) => n+r[key],0);
    const scored = total("scored"), days = rows.filter(r => r.scored).length;
    const result = {scored,days,issued:total("issued"),hits:total("hits"),votes:total("votes"),
      gain:days ? rows.reduce((n,r) => n+(r.gain ?? 0),0)/days : null};
    for (const k of errorKeys) {
      const square = k.endsWith("rmse");
      const sum = rows.reduce((n,r) => r.scored ? n+r.scored*(square ? r[k]**2 : r[k]) : n,0);
      result[k] = scored ? (square ? Math.sqrt(sum/scored) : sum/scored) : null;
    }
    return result;
  }

  function measures(title,r,midpoint=false) {
    const strip = node("div","strip");
    function item(label,value,note) {
      const box = node("div","measure");
      box.append(node("small","",label),node("strong","",value),node("small","",note));
      strip.append(box);
    }
    const heading = node("div","strip-title");
    heading.append(node("b","",title),node("small","",midpoint ? "预测 "+r.issued+" · 已核 "+r.scored : r.scored+" 条已核"));
    strip.append(heading);
    item("方向命中",ratio(r.hits,r.votes),r.votes ? r.hits+" / "+r.votes : "无非零结果");
    for (const k of ["mae","rmse"]) {
      const zero = r["zero_"+k];
      const digits = midpoint ? 4 : 2;
      item(k.toUpperCase()+" · bp",num(r[k],digits),r.scored ? "零基准 "+num(zero,digits)+" · 差 "+signed(r[k]-zero,digits) : "无可核结果");
    }
    item("日均对数分差",signed(r.gain,midpoint ? 6 : 4),"相对零预测 · nat");
    return strip;
  }

  function trend(rows,key) {
    const box = node("div","plot");
    const values = rows.map(r => key === "hits" ? (r.votes ? 100*r.hits/r.votes : null) : r[key]);
    const observed = values.filter(Number.isFinite);
    if (!observed.length) {
      box.append(node("p","status","截至当天，本阶段暂无可绘制的结果。"));
      return box;
    }
    const gain = key === "gain";
    const max = key === "hits" ? 100 : Math.max(...observed.map(Math.abs)) || 1;
    const bottom = gain ? -max : 0;
    const label = n => key === "hits" ? num(n,0)+"%" : num(n,gain ? 4 : 2);
    function svg(tag,attrs) {
      const el = document.createElementNS("http://www.w3.org/2000/svg",tag);
      for (const [k,v] of Object.entries(attrs)) el.setAttribute(k,String(v));
      return el;
    }
    const chart = svg("svg",{viewBox:"0 0 600 128",preserveAspectRatio:"none",role:"img",
      "aria-label":"逐日趋势，最低 "+label(Math.min(...observed))+"，最高 "+label(Math.max(...observed))});
    const y = value => 4+120*(max-value)/(max-bottom);
    const step = 600/rows.length, width = Math.min(28,step*0.78);
    for (const level of [max,(max+bottom)/2,bottom]) {
      chart.append(svg("line",{x1:0,x2:600,y1:y(level),y2:y(level),class:level ? "guide" : "axis"}));
    }
    values.forEach((v,i) => {
      if (v == null) return;
      const rect = svg("rect",{x:step*(i+.5)-width/2,y:Math.min(y(v),y(0)),width,
        height:Math.max(1,Math.abs(y(v)-y(0))),rx:Math.min(2,width/4),class:v<0 ? "below" : "above"});
      const title = svg("title",{});
      title.textContent = rows[i].day+" · "+label(v);
      rect.append(title);
      chart.append(rect);
    });
    const scale = node("div","scale"), axis = node("div","axis-dates");
    for (const v of [max,(max+bottom)/2,bottom]) scale.append(node("span","",label(v)));
    axis.append(node("span","",rows[0].day));
    if (rows.length > 1) axis.append(node("span","",rows[rows.length-1].day));
    box.append(scale,chart,axis);
    return box;
  }

  const totalOf = (rows,f) => rows.reduce((sum,r) => sum+f(r),0);
  const meanOf = (rows,f) => rows.length ? totalOf(rows,r => f(r)/rows.length) : null;

  function scheduleCard(s,span) {
    const card = node("section","schedule"), head = node("div","stage-note");
    card.setAttribute("aria-label","预告时点对照");
    card.setAttribute("data-day",s.day);
    head.append(node("h3","","预告时点对照"),node("span","badge","仅研究 · 不晋级"));
    card.append(head,node("p","risk-scope","纽约时间 14:00 和 14:30，各取提前 4 分钟、2 分钟和整点。预定日只将波动率放大至 1.5 倍，普通日同钟对照。仅看事前安排，不推断实际发布时间。"));
    const grid = node("table","risk-bands");
    const header = node("tr");
    for (const label of ["对数分差 · nat","合计","严格提前","整点"]) header.append(node("th","",label));
    grid.append(header);
    function line(name,rows,daily) {
      const tr = node("tr"), th = node("th","",name);
      th.append(node("small","",daily ? "已核 "+s.n+" / 发出 "+s.issued+" 格" : "共 "+rows.length+" 日"));
      tr.append(th);
      for (const key of ["","advance_","boundary_"]) {
        const subset = rows.filter(r => r[key+"n"]);
        const cell = node("td","",signed(meanOf(subset,r => r[key+"gain"]),6));
        cell.append(node("small","",daily ? s[key+"n"]+" 格" : subset.length+" 个已核日"));
        tr.append(cell);
      }
      grid.append(tr);
    }
    line(s.meeting ? "今日 · 预定日" : "今日 · 同钟普通日",[s],true);
    if (span) {
      const meetings = span.filter(r => r.meeting);
      line("年内 · 预定日",meetings,false);
      line("年内 · 同钟普通日",span.filter(r => !r.meeting),false);
    }
    card.append(grid,node("p","risk-scope","分差为候选减原尺度，正值表示波动率调整改善评分。重叠格不当作独立日期。"+
      (span ? "年内各列按有结果的交易日等权，预定日不足 10 个已核日，仅作描述。" : "仅列当日，不计真实影子日。")));
    return card;
  }

  function earlyStrip(title,rows) {
    const strip = node("div","strip"), heading = node("div","strip-title");
    const scored = rows.filter(r => r.risk.n), n = totalOf(rows,r => r.risk.n);
    const votes = totalOf(rows,r => r.votes), hits = totalOf(rows,r => r.hits);
    heading.append(node("b","",title),node("small","","已核 "+n+" 格"));
    strip.append(heading);
    function item(label,value,note) {
      const cell = node("div","measure");
      cell.append(node("small","",label),node("strong","",value),node("small","",note));
      strip.append(cell);
    }
    item("方向命中",ratio(hits,votes),votes ? hits+" / "+votes : "无非零结果");
    item("MAE · bp",num(n ? totalOf(rows,r => r.abs_sum)/n : null,4),
      "零基准 "+num(n ? totalOf(rows,r => r.zero_abs_sum)/n : null,4));
    item("对数分 · nat",num(meanOf(scored,r => r.log_score),5),"对零 "+signed(meanOf(scored,r => r.risk.gain_zero),6));
    item("同尺度对零",signed(meanOf(scored,r => r.risk.gain_same),6),
      "只换尺度 "+signed(meanOf(scored,r => r.risk.gain_old),6));
    return strip;
  }

  function tuningPanel(label,rows,originals,daily,kind) {
    const unit = kind === "issuer" ? " 项" : " 格";
    const panel = node("div",daily ? "tune-day" : "tune-year");
    const scored = rows.filter(r => r.n), improved = scored.filter(r => r.joint_log > r.base_log).length;
    const n = totalOf(rows,r => r.n), bands = totalOf(rows,r => r.band_n);
    const gain = (a,b) => meanOf(scored,r => r[a]-r[b]);
    const display = value => value && Math.abs(value)<5e-7 ?
      (value>0 ? "+" : "")+value.toExponential(2) : signed(value,6);
    const delta = gain("joint_log","base_log");
    const heading = node("div","tune-head"), change = node("strong","",display(delta));
    if (delta) change.setAttribute("data-sign",delta > 0 ? "up" : "down");
    heading.append(node("b","",label),node("span","","组合较原方案"),change);
    panel.append(heading,node("p","risk-scope","已核 "+n+unit+" · ACI "+bands+unit+
      (daily ? "" : scored.length ? " · 改善 "+improved+" / "+scored.length+" 个已核日" : " · 暂无已核日")));
    const table = node("table","tune-table");
    table.setAttribute("aria-label",label+"调参对照");
    function line(a,b,c,header=false) {
      const tr = node("tr"), tag = header ? "th" : "td";
      tr.append(node("th","",a),node(tag,"",b),node(tag,"",c));
      table.append(tr);
    }
    line("方案","对数分","较原方案",true);
    const lines = [["原方案","base_log"],["仅调波动","scale_log"],["组合","joint_log"],["同尺度零","match_log"]];
    if (kind) lines.push(["原尺度零","zero_log"]);
    if (kind === "issuer") lines.push(["原尺度 β","beta_log"],["同尺度 β","beta_match_log"]);
    for (const [title,key] of lines) {
      line(title,num(meanOf(scored,r => r[key]),6),key === "base_log" ? "基准" : display(gain(key,"base_log")));
    }
    line("同格核对","原方案","组合",true);
    line("MAE · bp",num(n ? totalOf(originals,r => r.abs_sum)/n : null,4),
      num(n ? totalOf(rows,r => r.joint_abs)/n : null,4));
    for (const q of [80,90]) {
      line("ACI "+q+"%",ratio(totalOf(rows,r => r["base"+q]),bands),ratio(totalOf(rows,r => r["joint"+q]),bands));
    }
    panel.append(table,node("p","risk-scope","组合对仅调波动 "+display(gain("joint_log","scale_log"))+
      " · 对同尺度零 "+display(gain("joint_log","match_log"))));
    return panel;
  }

  function tuningCard(rows,originals,at,kind) {
    const card = node("section","tuning"), head = node("div","stage-note"), grid = node("div","tune-grid");
    const day = rows[rows.length-1].day;
    card.setAttribute("aria-label","调参前后对照");
    card.setAttribute("data-day",day);
    head.append(node("h3","","调参前后对照"),node("span","badge","方向未变 · 仅研究 · 未晋级"));
    grid.append(tuningPanel("当日",rows.slice(-1),originals.slice(-1),true,kind),
      tuningPanel(day.slice(0,4)+" 年内累计",rows,originals,false,kind));
    card.append(head,grid,node("p","explain","对数分和分差按已核日等权，单位为 nat。组合分数高于原方案才算改善日。MAE 按已核结果计算，越低越好。ACI 采用各自预测尺度，破折号表示无分母。"),
      timestamp("对照时间 ",at));
    return card;
  }

  function earlyView(body,span,metric,choose,tuning) {
    const day = span[span.length-1], year = day.day.slice(0,4);
    const score = node("section","scorecard"), head = node("div","stage-note");
    score.setAttribute("aria-label","早期市场回放");
    score.setAttribute("data-day",day.day);
    head.append(node("b","",year+" 年 · "+span.filter(r => r.risk.n).length+" 个已核交易日"),
      node("span","badge","仅研究 · 未晋级 · 不计真实影子日"));
    score.append(head,earlyStrip("当日",[day]),earlyStrip("年内累计",span),
      node("p","explain","日均对数分和分差按有结果的交易日等权，分差为模型减对照。方向排除实际或预测为零的格，MAE 按全部已核格计算。"),
      node("p","quality",day.role === "warmup" ? "2023 年从空状态起步，达到条件后逐日拟合、核分并反馈。预热结果单列。" :
        "2024 年沿用预热期训练状态，统计从本年重新起算。方法选择已参考较晚时期，只作压力复算。"));
    const panels = node("div","panels"), graph = node("section","graph"), info = node("section","coverage");
    const heading = node("div","graph-head"), toggles = node("div","tracks");
    heading.append(node("h3","",year+" 年 · 逐日趋势"),toggles);
    for (const [key,label] of [["gain_zero","对零"],["gain_same","同尺度对零"],["hits","命中率"],["mae","MAE"]]) {
      const button = action("toggle",label,() => choose(key));
      button.setAttribute("aria-pressed",String(metric === key));
      toggles.append(button);
    }
    const points = span.map(r => ({day:r.day,votes:r.votes,hits:r.hits,gain:r.risk[metric],
      mae:r.risk.n ? r.abs_sum/r.risk.n : null}));
    graph.append(heading,trend(points,metric.startsWith("gain") ? "gain" : metric),
      node("p","explain","对零比较整体预测，同尺度对零只看收益均值。柱图留白表示无可核结果。"));
    info.append(node("h3","","当日行情与年内进度"));
    function pair(label,value) {
      const line = node("div","pair");
      line.append(node("span","",label),node("b","",value));
      info.append(line);
    }
    pair("行情",day.source_gap ? gaps[day.source_gap] : "完整");
    pair("当日发出 / 缺结果 / 已核配对",day.risk.issued+" / "+(day.risk.issued-day.risk.n)+" / "+day.paired);
    pair("年内完整 / 短市 / 缺档或中断",[span.filter(r => !r.source_gap).length,
      span.filter(r => r.source_gap === "SHORT_SESSION_EXCLUDED").length,
      span.filter(r => r.source_gap && r.source_gap !== "SHORT_SESSION_EXCLUDED").length].join(" / "));
    pair("年内拟合次数 / 模型版本数",span.filter(r => r.refit).length+" / "+new Set(span.map(r => r.model).filter(Boolean)).size);
    pair("年内有配对的日数 / 配对格数",span.filter(r => r.paired).length+" / "+totalOf(span,r => r.paired));
    pair("年内时段尺度启用日数",span.filter(r => r.risk.active).length);
    panels.append(graph,info);
    const versions = node("div","versions");
    for (const [title,value] of [["当日模型",day.model],["训练截至",day.model_through],
      ["训练可用日数",day.train_days],["当日拟合",day.refit ? "是" : day.model ? "沿用" : "尚未拟合"]]) {
      const box = node("div","version");
      box.append(node("small","",title),node("b","",value ?? "—"));
      versions.append(box);
    }
    const calibration = riskCard(day.risk,{version:day.model,short:day.source_gap === "SHORT_SESSION_EXCLUDED"});
    const bands = node("table","risk-bands"), h = node("tr"), denom = totalOf(span,r => r.risk.band_n);
    h.append(node("th","","年内共同已核 "+denom+" 格"),node("th","","80% 区间"),node("th","","90% 区间"));
    bands.append(h);
    for (const [label,key] of [["绝对误差","abs"],["标准化误差","norm"]]) {
      const tr = node("tr");
      tr.append(node("th","",label));
      for (const q of [80,90]) tr.append(node("td","",ratio(totalOf(span,r => r.risk[key+q]),denom)));
      bands.append(tr);
    }
    calibration.append(bands);
    body.append(score);
    if (tuning) body.append(tuning);
    body.append(panels,versions,scheduleCard(day.schedule,span.map(r => r.schedule)),calibration);
  }

  function poolPanel(title,rows,daily) {
    const panel = node("div",daily ? "tune-day" : "tune-year"), head = node("div","tune-head");
    const scored = rows.filter(r => r.n), n = totalOf(rows,r => r.n), bands = totalOf(rows,r => r.bands.mix.n);
    const avg = k => meanOf(scored,r => r.side[k].log_sum/r.n);
    const delta = k => meanOf(scored,r => (r.side.mix.log_sum-r.side[k].log_sum)/r.n);
    const display = n => n && Math.abs(n)<5e-7 ? (n>0?"+":"")+n.toExponential(2) : signed(n,6);
    const diff = delta("matched"), change = node("strong","",display(diff));
    if (diff) change.setAttribute("data-sign",diff > 0 ? "up" : "down");
    head.append(node("b","",title),node("span","","较同尺度零"),change);
    panel.append(head,node("p","risk-scope",n ? "已核 "+scored.length+" 日 · "+n+" 项 · ACI "+bands+" 项" :
      "预热积累中 · 暂无已核结果"));
    const table = node("table","tune-table");
    table.setAttribute("aria-label",title+"日频组合对照");
    function line(label,a,b,header=false) {
      const row = node("tr"), tag = header ? "th" : "td";
      row.append(node("th","",label),node(tag,"",a),node(tag,"",b));
      table.append(row);
    }
    line("方案","对数分","组合减对照",true);
    for (const [key,label] of [["mix","日频组合"],["matched","同尺度零"],["matched_beta","同尺度 β"],
        ["joint","原联合"],["fixed","四路等权"],["drift","历史漂移"]]) {
      line(label,num(avg(key),6),key === "mix" ? "—" : display(delta(key)));
    }
    line("同日核对","日频组合","原联合",true);
    function compare(label,f) { line(label,f("mix"),f("joint")); }
    compare("MAE · bp",k => num(n ? totalOf(rows,r => r.side[k].abs_sum)/n : null,3));
    compare("方向命中",k => ratio(totalOf(rows,r => r.side[k].hits),totalOf(rows,r => r.side[k].votes)));
    compare("命中 / 有效",k => {
      const votes = totalOf(rows,r => r.side[k].votes);
      return votes ? totalOf(rows,r => r.side[k].hits)+" / "+votes : "—";
    });
    for (const q of [80,90]) compare("ACI "+q+"%",k => ratio(totalOf(rows,r => r.bands[k]["h"+q]),bands));
    panel.append(table);
    if (n && !totalOf(rows,r => r.side.mix.votes)) panel.append(node("p","explain","组合暂无可判断方向的非零配对。"));
    return panel;
  }

  function poolView(body,prefix,metric,choose) {
    const day = prefix[prefix.length-1], year = day.day.slice(0,4), rows = prefix.filter(r => r.day.startsWith(year));
    const card = node("section","tuning"), head = node("div","stage-note"), grid = node("div","tune-grid");
    card.setAttribute("data-pool","true");
    card.setAttribute("data-day",day.day);
    head.append(node("h3","","日频组合 · 同风险对照"),node("span","badge",
      !day.n ? "预热 · 未预测" : day.trained ? "组合生效" : "未满 30 个成熟日 · 沿用原联合"));
    grid.append(poolPanel("当日",[day],true),poolPanel(year+" 年内累计",rows,false));
    card.append(head,grid,node("p","explain","六种方案共用原联合波动率。对数分及分差按已核日等权，单位为 nat，正差表示组合分数较高。MAE 按已核项计算，方向排除实际或预测为零的项，ACI 仅按已发区间计算。无分母显示破折号。"));
    const panels = node("div","panels"), graph = node("section","graph"), info = node("section","coverage");
    const heading = node("div","graph-head"), toggles = node("div","tracks");
    heading.append(node("h3","",year+" 年 · 逐日趋势"),toggles);
    const options = [["matched","对零"],["matched_beta","对 β"],["joint","对联合"],["mix","对数分"],
      ["hits","方向"],["mae","MAE"],["h80","ACI 80%"],["h90","ACI 90%"]];
    for (const [key,label] of options) {
      const button = action("toggle",label,() => choose(key));
      button.setAttribute("aria-pressed",String(key === metric));
      toggles.append(button);
    }
    const logs = Object.hasOwn(day.side,metric), aci = metric === "h80" || metric === "h90";
    const points = rows.map(r => {
      const m = r.side.mix, b = r.bands.mix;
      return {day:r.day,votes:aci ? b.n : m.votes,hits:aci ? b[metric] : m.hits,
        gain:r.n && logs ? (m.log_sum-(metric === "mix" ? 0 : r.side[metric].log_sum))/r.n : null,
        mae:r.n ? m.abs_sum/r.n : null};
    });
    const note = logs ? (metric === "mix" ? "组合当日对数分，单位为 nat。" : "组合减同风险对照的日均对数分，单位为 nat。") :
      aci ? "组合当日区间覆盖率。" : metric === "mae" ? "组合平均绝对误差，单位为 bp，越低越好。" : "组合当日方向命中率。";
    graph.append(heading,trend(points,logs ? "gain" : metric === "mae" ? "mae" : "hits"),
      node("p","explain",note+"空白表示没有可核结果。"));
    const weights = node("div","pool-weights");
    for (const [k,label] of [["matched","零"],["matched_beta","市场 β"],["joint","原联合"],["drift","历史漂移"]]) {
      const box = node("div","version");
      box.append(node("small","",label),node("b","",day.trained ? num(day.params.weights[k]*100,2)+"%" : "—"));
      weights.append(box);
    }
    graph.append(node("h3","","当日生效权重"),weights,
      node("p","explain","按最近 120 个交易日的分差分配权重，半衰期 60 日。满 30 个成熟日启用，之前沿用原联合。"));
    info.append(node("h3","","参数与更新"));
    function pair(label,value) {
      const line = node("div","pair");
      line.append(node("span","",label),node("b","",value));
      info.append(line);
    }
    const changed = prefix.filter((r,i) => r.day.startsWith(year) && r.trained && prefix[i-1]?.trained &&
      prefix[i-1].version !== r.version);
    pair("参数版本",day.version);
    pair("反馈截至",day.through ?? "—");
    pair("窗口内成熟日",day.params.n+" / 120");
    pair("启用的漂移 · σ 倍数",day.trained ? signed(day.params.drift,5) : "—");
    pair("年内生效 / 版本变化",rows.filter(r => r.trained).length+" 日 / "+changed.length+" 次");
    pair("年内最近变化",changed[changed.length-1]?.day ?? "—");
    info.append(node("p","explain","生效后逐日更新。仅当相邻两个生效日的参数版本不同才计一次变化，跨年延续训练。"));
    panels.append(graph,info);
    body.append(card,panels);
  }

  function studyView(body,prefix,kind,at,metric,choose) {
    const issuer = kind === "issuer", day = prefix[prefix.length-1], year = day.day.slice(0,4);
    const rows = prefix.filter(r => r.day.startsWith(year));
    const panels = node("div","panels"), graph = node("section","graph"), info = node("section","coverage");
    const head = node("div","graph-head"), pick = node("div","tracks");
    const options = [["gain","较原版"],["same","同尺度零"],["hits","命中率"],["mae","MAE"],["aci","90% 覆盖"]];
    if (issuer) options.push(["beta","同尺度 β"]);
    head.append(node("h3","",year+" 年 · 逐日对照"),pick);
    for (const [id,name] of options) {
      const button = action("toggle",name,() => choose(id));
      button.setAttribute("aria-pressed",String(id === metric));
      pick.append(button);
    }
    const denom = totalOf(rows,r => r.votes), countHits = totalOf(rows,r => r.hits);
    const key = {same:"match_log",gain:"base_log",beta:"beta_match_log"}[metric];
    const points = rows.map(r => ({day:r.day,votes:metric === "aci" ? r.band_n : r.votes,
      hits:metric === "aci" ? r.joint90 : r.hits,gain:key && r.n ? r.joint_log-r[key] : null,
      mae:r.n ? r.joint_abs/r.n : null}));
    graph.append(head,trend(points,key ? "gain" : metric === "mae" ? "mae" : "hits"),
      node("p","explain", key ? "组合减选定对照的日均对数分。高于零代表改善。空白日没有可核标签。" :
        metric === "mae" ? "组合的平均绝对误差，单位为基点，越低越好。" :
        metric === "aci" ? "已发布的组合 90% 区间中覆盖实际收益的比例。没有区间留空。" :
        "预测和实际同号的比例，排除任一为零的记录。调参保留原预测符号。"));
    info.append(node("h3","",issuer ? "个股日频 · 参数与检验" : "市场报价 · 跨期检验"));
    function pair(label,value) {
      const line = node("div","pair");
      line.append(node("span","",label),node("b","",value));
      info.append(line);
    }
    pair("预测版本",day.version ?? "尚未拟合");
    pair("反馈截至",day.through ?? "—");
    if (issuer) {
      pair("均值保留比例",day.trained ? ratio(day.slope,1) : day.n ? "沿用原值" : "预热");
      pair("累计校准",prefix.filter(r => r.trained).length+" 日");
      pair("年内原生 90% 覆盖",ratio(totalOf(rows,r => r.native90),totalOf(rows,r => r.native_n)));
    } else {
      pair("报价状态",day.gap ? gaps[day.gap] : "完整");
      pair("发出 / 缺结果",day.issued+" / "+(day.issued-day.n));
      pair("累计重新拟合",prefix.filter(r => r.refit).length+" 次");
    }
    pair("年内方向命中",ratio(countHits,denom)+" · "+countHits+" / "+denom);
    const n = totalOf(rows,r => r.n);
    pair("年内零预测 MAE",n ? num(totalOf(rows,r => r.zero_abs)/n,4)+" bp" : "—");
    panels.append(graph,info);
    body.append(panels,tuningCard(rows,rows,at,kind));
  }

  function pairedPhase(day,key) {
    const year = day.slice(0,4);
    if (key === "bands") return year === "2026" ? "主检验 · 已阅开发期至 8 月" : "历史诊断";
    if (year === "2017") return "预热与滚动";
    if (year === "2018") return "开发";
    if (year === "2019" || year === "2022") return "主检验";
    return year < "2022" ? "已阅复算" : "历史延伸";
  }

  function pairedPanel(title,rows,mode,daily,bands) {
    const data = rows.map(r => r[mode]), valid = data.filter(x => x.n);
    const total = k => totalOf(data,x => x[k]);
    const n = total("n"), votes = total("votes"), intervals = total("intervals");
    const avg = k => meanOf(valid,x => x[k]/x.n);
    const delta = k => meanOf(valid,x => (x.log-x[k])/x.n);
    const gain = delta("control"), better = valid.filter(x => x.log > x.control).length;
    const change = v => v && Math.abs(v) < 5e-7 ? (v>0 ? "+" : "")+v.toExponential(2) : signed(v,6);
    const panel = node("div",daily ? "tune-day" : "tune-year");
    const top = node("div","tune-head"), value = node("strong","",change(gain));
    if (gain) value.setAttribute("data-sign",gain > 0 ? "up" : "down");
    const [test,control] = mode === "base" ? ["价格组合","原价格方案"] :
      bands ? ["分组校准","原价格组合"] : ["加入候选","去掉候选"];
    top.append(node("b","",title),node("span","",test+" − "+control),value);
    const counts = ["已核 "+n+" 格","ACI "+intervals+" 格"];
    if (mode !== "six") counts.unshift("发出 "+totalOf(rows,r => mode === "base" ? r.base_issued : r.issued)+" 格");
    if (!daily) counts.push(valid.length ? (bands ? "对数分提高 " : "改善 ")+better+" / "+valid.length+" 个已核日" : "暂无已核日");
    panel.append(top,node("p","risk-scope",counts.join(" · ")));
    const table = node("table","tune-table");
    table.setAttribute("aria-label",title+" · "+test+"的对照");
    function line(a,b,c,header=false) {
      const tr = node("tr"), cell = header ? "th" : "td";
      tr.append(node("th","",a),node(cell,"",b),node(cell,"",c));
      table.append(tr);
    }
    line("方案","日均对数分",test+"减本行",true);
    line(test,num(avg("log"),6),"—");
    for (const [k,label] of [["control",control],["matched","同尺度零"],["zero","原尺度零"]])
      line(label,num(avg(k),6),change(delta(k)));
    line("方向命中",ratio(total("hits"),votes),votes ? total("hits")+" / "+votes : "—");
    line("误差 · bp","MAE "+num(n ? total("absolute")/n : null,3),
      "RMSE "+num(n ? Math.sqrt(total("square")/n) : null,3));
    line("实际覆盖","80% 区间","90% 区间",true);
    line("高斯",ratio(total("g80"),n),ratio(total("g90"),n));
    line("ACI",ratio(total("h80"),intervals),ratio(total("h90"),intervals));
    panel.append(table);
    return panel;
  }

  function scaleGroups(rows) {
    const day = rows[rows.length-1], strip = node("div","band-strip");
    const labels = ["低组 · 低于 0.80","中组 · 0.80 至 1.25","高组 · 高于 1.25"];
    labels.forEach((label,i) => {
      const item = node("div","band-group"), scale = day.multipliers?.[i];
      item.append(node("span","",label),node("b","",scale == null ? "未启用" : "× "+num(scale,5)),
        node("small","","当日 "+day.groups[i]+" 格 · 年内 "+totalOf(rows,r => r.groups[i])+" 格"));
      strip.append(item);
    });
    return strip;
  }

  function bandCoverage(rows,mode) {
    const block = node("div","band-coverage"), first = rows[0].day, last = rows[rows.length-1].day;
    block.append(node("h3","","年内逐日 ACI 覆盖 · "+(mode === "base" ? "价格组合" : "分组校准")));
    if (!rows.some(r => r[mode].intervals)) {
      block.append(node("p","explain","截至当日，年内尚无可核区间。"));
      return block;
    }
    const legend = node("div","band-legend");
    const svg = (tag,attrs) => {
      const el = document.createElementNS("http://www.w3.org/2000/svg",tag);
      for (const [k,v] of Object.entries(attrs)) el.setAttribute(k,String(v));
      return el;
    };
    const chart = svg("svg",{role:"img",viewBox:"0 0 560 128",
      "aria-label":first+" 至 "+last+" 的 80% 和 90% 区间实际覆盖率"});
    const y = v => 118-v*109;
    for (const level of [0, .5, 1]) {
      const text = svg("text",{x:40,y:y(level)+4,"text-anchor":"end"});
      text.textContent = level*100+"%";
      chart.append(text,svg("path",{d:"M46 "+y(level)+"H554",stroke:"#dce6f0"}));
    }
    for (const q of [80,90]) {
      const color = q === 80 ? "#2462ae" : "#a15a21";
      legend.append(node("span","","● "+q+"% 区间"));
      chart.append(svg("path",{d:"M46 "+y(q/100)+"H554",stroke:color,"stroke-dasharray":"4 4",opacity:.6}));
      let path = "", connect = false;
      rows.forEach((r,i) => {
        const a = r[mode];
        if (!a.intervals) { connect = false; return; }
        const x = 46+508*i/Math.max(1,rows.length-1), top = y(a["h"+q]/a.intervals);
        path += (connect ? "L" : "M")+x+","+top;
        connect = true;
        const dot = svg("circle",{cx:x,cy:top,r:rows.length>100 ? 1.6 : 2.6,fill:color});
        const title = svg("title",{});
        title.textContent = r.day+" · "+q+"% 区间覆盖 "+ratio(a["h"+q],a.intervals)+" · "+a.intervals+" 格";
        dot.append(title);
        chart.append(dot);
      });
      chart.append(svg("path",{d:path,stroke:color,fill:"none","stroke-width":1.5,"pointer-events":"none"}));
    }
    const axis = node("div","axis-dates");
    axis.append(node("span","",first));
    if (last !== first) axis.append(node("span","",last));
    block.append(legend,chart,axis,node("p","explain","虚线为目标覆盖率。没有可核区间的日期留空。"));
    return block;
  }

  function yearPicker(year,jumpYear) {
    const label = node("label","band-year","跳至年内末日 "), select = node("select","band-picker");
    select.setAttribute("aria-label","跳至所选年份的最后一个回放日");
    for (let y=2017;y<=2026;y++) {
      const option = node("option","",y === 2026 ? "2026 · 至 8 月" : String(y));
      option.value = String(y);
      select.append(option);
    }
    select.value = year;
    select.onchange = () => jumpYear(select.value);
    label.append(select);
    return label;
  }

  function pairedView(body,rows,key,mode,choose,jumpYear) {
    const day = rows[rows.length-1], year = day.day.slice(0,4), late = key === "late";
    const bands = key === "bands", base = mode === "base", spacing = mode === "six" ? 6 : 2;
    const card = node("section","tuning"), head = node("div","stage-note"), pick = node("div","paired-modes");
    card.setAttribute("data-paired",key);
    card.setAttribute("data-day",day.day);
    card.setAttribute("data-mode",mode);
    for (const [id,label] of pairedModes) {
      const button = action("toggle",label,() => choose(id));
      button.setAttribute("aria-pressed",String(id === mode));
      pick.append(button);
    }
    head.append(node("h3","",base ? "全日价格模型" : bands ? "风险校准 · 同格比较" :
      late ? "尾盘 · 同格比较" : "成交方向 · 同格比较"));
    if (bands) head.append(yearPicker(year,jumpYear));
    head.append(pick);
    const span = !base && late ? "15:30–15:54 ET" : mode === "six" ? "10:02–15:50 ET" : "10:02–15:54 ET";
    const note = base ? "只比较全日价格方案，不含候选因子。" :
      (bands ? "相对原价格组合只改变波动率 σ，同尺度零使用校准后的 σ。" : "加入与去掉候选使用相同波动率。")+
      (mode === "six" ? "固定起点、互不重叠，仅作敏感性核对。" : "相邻预测窗口重叠。");
    const grid = node("div","tune-grid");
    grid.append(pairedPanel("当日",[day],mode,true,bands),pairedPanel(year+" 年内累计",rows,mode,false,bands));
    card.append(head,node("p","explain",span+" · 每 "+spacing+" 分钟估计随后 6 分钟收益。"+note));
    if (bands && !base) card.append(scaleGroups(rows),node("p","explain",
      "按原价格组合与基础波动率之比分组。倍率应用于原组合波动率，1 表示保持原值。组内格数按两分钟步长的全部发出记录统计。"));
    card.append(grid,node("p","explain","对数分与分差按已核日等权，单位为 nat。"+
      (bands ? "正差表示对数分更高。" : "正差表示改善。")+
      "误差和高斯覆盖按已核格，方向排除任一为零，ACI 只计有区间的已核格。无分母显示破折号。"));
    const panels = node("div","panels"), graph = node("section","graph"), info = node("section","coverage");
    const points = rows.map(r => ({day:r.day,gain:r[mode].n ? (r[mode].log-r[mode].control)/r[mode].n : null}));
    const contrast = base ? "价格组合减原价格方案" : bands ? "分组校准减原价格组合" : "加入候选与去掉候选之差";
    graph.append(node("h3","",year+" 年逐日分差 · "+contrast),trend(points,"gain"),node("p","explain",bands && !base ?
      "分差反映风险尺度的变化。均值相同，方向、MAE 和 RMSE 不随校准改变。与同尺度零的分差单独衡量均值贡献。" :
      "零线上方表示改善，下方表示下降。空白日没有可核结果。"));
    info.append(node("h3","","训练与缺口 · "+day.day));
    function pair(label,text) {
      const line = node("div","pair");
      line.append(node("span","",label),node("b","",text));
      info.append(line);
    }
    pair(bands ? "校准状态" : "候选状态",day.reason ? (bands ? bandGaps : pairedGaps)[day.reason] : "无登记缺口");
    pair("底模 / 候选缺结果",(day.base_issued-day.base.n)+" / "+day.missing+" 格");
    pair("训练数据截止上限",day.cutoff ?? "—");
    if (bands) pair("回看 60 日内完整配对",day.train_days+" 日 · 至少 30 日");
    else pair("候选完整配对",day.train_days+" 日 · 至少 60 日");
    pair("底模版本",day.base_version ?? "尚未拟合");
    pair(bands ? "校准版本" : "候选版本",day.version ?? "尚未拟合");
    if (!bands) pair("候选权重",day.slope === null ? "未启用" : day.slope === 0 ? "0 · 点预测不变" :
      day.slope < .0000005 ? day.slope.toExponential(2) : num(day.slope,6));
    const times = k => rows.filter(r => r[k]).length+" 次";
    if (bands) {
      pair("当日校准更新",day.change ? "重估并改变倍率" : day.refit ? "已重估" : "未重估");
      pair("年内底模 / 校准重估",times("base_refit")+" / "+times("refit"));
      pair("年内倍率变化",times("change"));
      info.append(node("p","explain","仅用前两个交易日及更早的完整反馈。跨年延续训练，重估后倍率可能不变。"));
      graph.append(bandCoverage(rows,mode));
    } else {
      pair("当日候选更新",day.change ? "重估并改变系数" : day.refit ? "已重估" : "未重估");
      pair("年内底模 / 候选重估",times("base_refit")+" / "+times("refit"));
      pair("年内候选系数变化",times("change"));
      const zero = rows.filter(r => r.slope === 0).length;
      graph.append(node("p","explain","年内 "+zero+" 日候选权重为零。零权重沿用底模点预测，命中或覆盖不能归功于候选。重估不一定改变系数。"));
    }
    panels.append(graph,info);
    body.append(card,panels);
  }

  function policyPanel(title,rows,daily) {
    const panel = node("div",daily ? "tune-day" : "tune-year");
    const graded = rows.filter(r => r.scored && r.status !== "quarantine");
    const paired = graded.filter(r => r.interval), n = totalOf(paired,r => r.interval.n);
    const head = node("div","tune-head");
    const score = meanOf(graded,r => r.fixed-r.control);
    const value = node("strong","",signed(score,5));
    if (score) value.setAttribute("data-sign",score > 0 ? "up" : "down");
    head.append(node("b","",title),node("span","","固定减原风险"),value);
    panel.append(head,node("p","risk-scope","对数分 "+graded.length+" 日 / "+totalOf(graded,r => r.scored)+
      " 格 · 区间配对 "+paired.length+" 日 / "+n+" 格"));
    const table = node("table","tune-table");
    table.setAttribute("aria-label",title+"政策窗口");
    function line(label,a,b,header=false) {
      const tr = node("tr"), tag = header ? "th" : "td";
      tr.append(node("th","",label),node(tag,"",a),node(tag,"",b));
      table.append(tr);
    }
    const ordinary = daily && rows[0].status === "ordinary";
    line("方案","对数分","减原风险",true);
    for (const [key,label] of [["control","原风险"],["fixed","固定 1.5×"],["adaptive","学习方案"]]) {
      line(ordinary && key !== "control" ? (key === "fixed" ? "固定未用" : "学习未用") : label,
        num(meanOf(graded,r => r[key]),5),
        key === "control" ? "基准" : signed(meanOf(graded,r => r[key]-r.control),5));
    }
    line("区间配对","普通 ACI","条件 ACI",true);
    function compare(label,f) { line(label,f("baseline"),f("candidate")); }
    for (const q of [90,80]) {
      compare(q+"% 覆盖",k => ratio(totalOf(paired,r => r.interval[k]["h"+q]),n));
      compare(q+"% 宽度",k => num(n ? totalOf(paired,r => r.interval.n*r.interval[k]["w"+q])/n : null,3));
      compare(q+"% 区间分",k => num(meanOf(paired,r => r.interval[k]["s"+q]),3));
    }
    const gain = meanOf(paired,r => r.interval.baseline.s90-r.interval.candidate.s90);
    panel.append(table,node("p","risk-scope","90% 区间分 · 普通减条件 "+signed(gain,4)+" bp"));
    return panel;
  }

  function policyView(body,prefix,source,only,choose) {
    const day = prefix[prefix.length-1], events = prefix.filter(r => r.status === "scheduled");
    const graded = events.filter(r => r.scored), enabled = graded.filter(r => r.active);
    const paired = graded.filter(r => r.interval), scheduled = day.status === "scheduled";
    const card = node("section","tuning"), head = node("div","stage-note"), modes = node("div","policy-modes");
    card.setAttribute("data-policy","true");
    card.setAttribute("data-day",day.day);
    head.append(node("h3","","14:00 预定声明 · 六分钟窗口"),modes);
    for (const [key,label] of [[true,"仅预定日"],[false,"全部交易日"]]) {
      const button = action("toggle",label,() => choose(key));
      button.setAttribute("aria-pressed",String(key === only));
      modes.append(button);
    }
    const status = day.status === "quarantine" ? "日程证据冲突 · 已隔离，不纳入对照" :
      !day.issued ? "未预测 · "+(bandGaps[source.reason] ?? "缺少窗口") :
      !day.scored ? "已发出，缺少结果" : !scheduled ? "同钟普通日 · 两方案均沿用原风险" :
      day.complete ? "完整可学习 · 最早隔一交易日纳入" : "仅核可用格 · 不纳入学习";
    const multiplier = !scheduled || !day.issued ? "未应用" :
      day.active ? num(day.scale,4)+"×" : "回退 1.5×";
    const interval = !scheduled ? "不适用" : day.history < 40 ? "还需 "+(40-day.history)+" 次" :
      day.interval ? "已配对 "+day.interval.n+" 格" : "暂无配对";
    const summary = node("div","policy-facts");
    for (const [label,detail] of [["发出 / 可评分",day.issued+" / "+day.scored+" 格"],
        ["签发前成熟预定日",day.history+" 次"],["学习方案倍率",multiplier],["条件区间",interval]]) {
      const item = node("div","version");
      item.append(node("small","",label),node("b","",detail));
      summary.append(item);
    }
    const gate = (n,label) => label+" "+n+" / 60 日"+(n < 60 ? "，还差 "+(60-n)+" 日" : "，仅满足日数");
    const progress = node("p","policy-gates",gate(enabled.length,"学习已启用且可核")+"　·　"+
      gate(paired.length,"条件区间可配对"));
    const grid = node("div","tune-grid");
    const learned = meanOf(enabled,r => r.adaptive-r.fixed);
    grid.append(policyPanel("当日",[day],true),policyPanel("预定日累计",events,false));
    card.append(head,node("p","risk-scope",status),summary,progress,
      node("p","explain","截至当日核分后，预定 "+events.length+" 日，完整可学习 "+
        events.filter(r => r.complete).length+" 日。前 15 次完整反馈到齐前回退，"+
        (graded.length-enabled.length)+" 个回退配对日只进入全期对照。学习启用后减固定的日均分差为 "+
        signed(learned,5)+" nat。满 40 次后按预定日单独校准条件区间。"),
      grid,node("p","explain","对数分按日等权，单位为 nat。普通 ACI 用学习方案波动率，条件 ACI 用原风险波动率。"+
        "覆盖和宽度按同格配对统计。区间分为宽度加越界距离的 20 倍（90%）或 10 倍（80%），按日等权，宽度与区间分单位为 bp。两项分差为正均表示改善。无分母显示破折号。"));
    const plots = node("div","panels");
    plots.setAttribute("data-policy","true");
    for (const [name,extract] of [["固定减原风险 · 对数分差（nat）",r => r.scored ? r.fixed-r.control : null],
      ["普通减条件 · 90% 区间分差（bp）",r => r.interval ? r.interval.baseline.s90-r.interval.candidate.s90 : null]]) {
      const graph = node("section","graph");
      graph.append(node("h3","",name),trend(events.map(r => ({day:r.day,gain:extract(r)})),"gain"));
      plots.append(graph);
    }
    body.append(card,plots);
  }

  // Expand only the visible year's prefix. Scores are daily means; MAE uses every paired slot.
  function centerPoint(r,ref,mode) {
    const g = r[mode], old = ref[mode];
    if (!g) return {day:r.day,n:0};
    const [n,absolute,slope,drift,center,clock] = g;
    return {day:r.day,n,center,clock,slope,drift,zero:[old.matched,absolute,0,0],
      old:[old.log,old.absolute,old.hits,old.votes]};
  }

  function centerPanel(title,series,daily) {
    const panel = node("div",daily ? "tune-day" : "tune-year"), head = node("div","tune-head");
    const rows = series.filter(r => r.n), n = totalOf(rows,r => r.n);
    const difference = (a,b) => meanOf(rows,r => (r[a][0]-r[b][0])/r.n);
    function delta(a,b) {
      const x = difference(a,b);
      return x && Math.abs(x)<5e-7 ? (x>0?"+":"")+x.toExponential(2) : signed(x,6);
    }
    const gain = difference("center","zero"), result = node("strong","",delta("center","zero"));
    if (gain) result.setAttribute("data-sign",gain>0 ? "up" : "down");
    head.append(node("b","",title),node("span","","主方案减零"),result);
    panel.append(head,node("p","risk-scope",n ? "已核 "+rows.length+" 日 / "+n+" 格 · 主方案减原预测 "+
      delta("center","old")+" · 时段增量 "+delta("clock","center") : "尚无已核配对"));
    const scores = node("table","tune-table"), detail = node("table","tune-table");
    scores.setAttribute("aria-label",title+"六种均值");
    detail.setAttribute("aria-label",title+"共同方向与区间");
    function line(table,label,values,header=false) {
      const tr = node("tr");
      tr.append(node("th","",label),...values.map(v => node(header ? "th" : "td","",v)));
      table.append(tr);
    }
    const sum = (key,i) => totalOf(rows,r => r[key][i]);
    line(scores,"方案",["对数分","MAE","方向命中"],true);
    for (const [k,name] of [["center","主方案"],["zero","同尺度零"],["old","原预测"],["slope","仅斜率"],
        ["drift","仅漂移"],["clock","加时段"]]) {
      const votes = sum(k,3);
      const direction = votes ? ratio(sum(k,2),votes)+" ("+votes+")" : "—";
      line(scores,name,[num(meanOf(rows,r => r[k][0]/r.n),5),num(n ? sum(k,1)/n : null,4),direction]);
    }
    line(detail,"同格对照",["主方案","加时段"],true);
    function pair(name,f) { line(detail,name,["center","clock"].map(f)); }
    pair("共同非零格",k => sum(k,4));
    pair("原预测命中",k => ratio(sum(k,5),sum(k,4)));
    pair("本方案命中",k => ratio(sum(k,6),sum(k,4)));
    pair("ACI 有效格",k => sum(k,7));
    pair("80% 覆盖",k => ratio(sum(k,8),sum(k,7)));
    pair("90% 覆盖",k => ratio(sum(k,9),sum(k,7)));
    panel.append(scores,detail);
    return panel;
  }

  function centerView(body,prefix,bands,mode,metric,choose,jump) {
    const last = prefix.length-1, r = prefix[last], source = bands[last], year = r.day.slice(0,4);
    const start = prefix.findIndex(x => x.day.startsWith(year));
    const scope = prefix.slice(start), data = scope.map((x,i) => centerPoint(x,bands[start+i],mode));
    const card = node("section","tuning"), head = node("div","stage-note"), modes = node("div","policy-modes");
    card.setAttribute("data-center",mode);
    card.setAttribute("data-day",r.day);
    function toggles(group,options,current,onClick) {
      for (const [key,title] of options) {
        const button = action("toggle",title,() => onClick(key));
        button.setAttribute("aria-pressed",String(key === current));
        group.append(button);
      }
    }
    toggles(modes,[["all","两分钟步长"],["six","六分钟非重叠"]],mode,key => choose(key,metric));
    head.append(node("h3","","均值校准 · 同风险比较"),yearPicker(year,jump),modes);
    const grid = node("div","tune-grid");
    grid.append(centerPanel("当日",data.slice(-1),true),centerPanel(year+" 年内累计",data,false));
    const status = !r.version ? "成熟日不足 60，尚未启用，不用原预测补分。" :
      !source.issued ? "没有可用原预测。" : source.reason ? "只核有效格，非完整日不用于学习。" : "当日行情完整。";
    card.append(head,node("p","risk-scope",status+" 主方案用收缩斜率和截距校准原预测，加时段方案再按半小时调整。"+
      (mode === "six" ? "从 10:02 固定取每第三格。" : "相邻窗口重叠。")),grid,
      node("p","explain","对数分及分差按已核日等权（nat），正差有利于前者。MAE 为每格平均绝对误差（bp）。方向括号内为实际与预测均非零的格数。共同非零格还要求原预测非零。ACI 仅按已核区间计算，无分母显示破折号。"));
    const panels = node("div","panels"), graph = node("section","graph"), info = node("section","coverage");
    const heading = node("div","graph-head"), options = node("div","tracks");
    toggles(options,[["zero","主方案减零"],["old","主方案减原预测"],["clock","时段增量"]],metric,
      key => choose(mode,key));
    heading.append(node("h3","",year+" 年逐日分差"),options);
    const [a,b] = metric === "clock" ? ["clock","center"] : ["center",metric];
    graph.append(heading,trend(data.map(x => ({day:x.day,gain:x.n ? (x[a][0]-x[b][0])/x.n : null})),"gain"),
      node("p","explain","时段增量为加时段方案减主方案。空白表示没有配对结果。"));
    function pair(label,text) {
      const line = node("div","pair");
      line.append(node("span","",label),node("b","",text));
      info.append(line);
    }
    const changes = scope.filter((x,i) => x.version && prefix[start+i-1]?.version &&
      x.version !== prefix[start+i-1].version).length;
    const issued = r.version ? mode === "six" ? Math.ceil(source.issued/3) : source.issued : 0;
    info.append(node("h3","","滚动训练与缺口"));
    pair("当日行情",bandGaps[source.reason] ?? "完整");
    pair("发出 / 缺标签",issued+" / "+(issued-data[data.length-1].n)+" 格");
    pair("反馈截至",source.cutoff ?? "—");
    pair("近 252 日内成熟日",r.n);
    pair("参数版本",r.version ?? "未启用");
    pair("年内启用 / 版本变化",scope.filter(x => x.version).length+" 日 / "+changes+" 次");
    panels.append(graph,info);
    body.append(card,panels);
  }

  function stockPanel(title,series,mode,daily) {
    const panel = node("div",daily ? "tune-day" : "tune-year");
    const rows = series.map(r => r[mode]).filter(Boolean), n = totalOf(rows,r => r.n);
    const adjusted = totalOf(rows,r => r.active_n);
    const avg = (arm,k) => meanOf(rows,r => r.side[arm][k]);
    const delta = arm => meanOf(rows,r => r.side.primary.log_score-r.side[arm].log_score);
    function diff(v) {
      return v && Math.abs(v)<5e-7 ? (v>0 ? "+" : "")+v.toExponential(2) : signed(v,6);
    }
    const head = node("div","tune-head"), gain = delta("base"), change = node("strong","",diff(gain));
    if (gain) change.setAttribute("data-sign",gain > 0 ? "up" : "down");
    head.append(node("b","",title),node("span","","主方案减原预测"),change);
    panel.append(head,node("p","risk-scope",n ? "已核 "+rows.length+" 日 / "+n+" 格 · 启用 "+adjusted+
      " 格 · 回退 "+(n-adjusted)+" 格" : "没有可核配对"));
    const table = node("table","tune-table");
    table.setAttribute("aria-label",title+"个股波动对照");
    function line(label,a,b,header=false) {
      const tr = node("tr"), tag = header ? "th" : "td";
      tr.append(node("th","",label),node(tag,"",a),node(tag,"",b));
      table.append(tr);
    }
    line("方案","对数分","主减对照",true);
    for (const [k,name] of Object.entries(stockLabels)) {
      line(name,num(avg(k,"log_score"),6),k === "primary" ? "—" : diff(delta(k)));
    }
    line("高斯区间","主方案","原预测",true);
    for (const q of [80,90]) {
      const pair = (label,f) => line(q+"% "+label,f("primary"),f("base"));
      pair("覆盖",k => n ? ratio(avg(k,"coverage"+q),1) : "—");
      pair("宽度",k => num(avg(k,"width"+q),3));
      pair("区间分",k => num(avg(k,"score"+q),3));
    }
    line("均值","MAE","方向命中",true);
    for (const [k,label] of [["primary","主方案与原预测"],["matched_beta","市场 β"],["matched_zero","零预测"]]) {
      const votes = totalOf(rows,r => r.side[k].votes), hits = totalOf(rows,r => r.side[k].hits);
      line(label,num(avg(k,"mae"),4),votes ? ratio(hits,votes)+" ("+votes+")" : "—");
    }
    panel.append(table);
    return panel;
  }

  function stockView(body,prefix,mode,metric,choose) {
    const day = prefix[prefix.length-1], card = node("section","tuning");
    card.setAttribute("data-stock",mode);
    card.setAttribute("data-day",day.day);
    const head = node("div","stage-note"), modes = node("div","policy-modes");
    for (const [k,label] of [["all","全格"],["fixed6","六分钟非重叠"]]) {
      const button = action("toggle",label,() => choose(k,metric));
      button.setAttribute("aria-pressed",String(mode === k));
      modes.append(button);
    }
    head.append(node("h3","","个股波动 · 六分钟收益"),modes);
    const grid = node("div","tune-grid");
    grid.append(stockPanel("当日",[day],mode,true),stockPanel("截至当日累计",prefix,mode,false));
    card.append(head,node("p","risk-scope",(mode === "all" ? "10:00 至 15:54 ET，每两分钟一格，预测窗口重叠。" :
      "10:00 ET 起每六分钟取一格，缺格不顺延。")+"只改波动率，均值与方向未变。原零基准使用其自身波动率。"),
      grid,node("p","explain","对数分及分差按有结果日等权，单位为 nat，正差表示主方案较好。覆盖、宽度、区间分和 MAE 也按日等权。"+
        "宽度、区间分和 MAE 单位为 bp，区间分越低越好。方向按累计命中数除以有效格数，括号中为排除实际或预测为零后的分母。无分母显示破折号。"));
    const panels = node("div","panels"), graph = node("section","graph"), info = node("section","coverage");
    const heading = node("div","graph-head"), picks = node("div","tracks");
    for (const key of ["base","matched_zero","matched_beta","zero_native"]) {
      const button = action("toggle",stockLabels[key],() => choose(mode,key));
      button.setAttribute("aria-pressed",String(metric === key));
      picks.append(button);
    }
    heading.append(node("h3","","逐日分差 · 主方案减"+stockLabels[metric]),picks);
    graph.append(heading,trend(prefix.map(r => ({day:r.day,gain:r[mode] ?
      r[mode].side.primary.log_score-r[mode].side[metric].log_score : null})),"gain"),
      node("p","explain","与原预测比较衡量波动率调整。同尺度零与同尺度市场 β 使用主方案波动率，比较均值。"));
    const valid = prefix.filter(r => r[mode]);
    info.append(node("h3","","版本与样本"));
    for (const [label,value] of [["当日版本",day.version],["训练截至",day.through],
      ["可核日 / 无配对日",valid.length+" / "+(prefix.length-valid.length)],
      ["至少一格启用的可核日",valid.filter(r => r[mode].active_n).length]]) {
      const line = node("div","pair");
      line.append(node("span","",label),node("b","",value));
      info.append(line);
    }
    info.append(node("p","explain","最近 20 个交易日中，个股完整历史不足 10 日时沿用原波动率。样本不足 60 日检验与 120 日 ACI 要求。"));
    panels.append(graph,info);
    body.append(card,panels);
  }


  function phasePanel(title,data,daily) {
    const panel = node("div",daily ? "tune-day" : "tune-year"), head = node("div","tune-head");
    const rows = data.filter(r => r.g), sum = f => totalOf(rows,f);
    const n = sum(r => r.g[0]), m = sum(r => r.g[10]), votes = sum(r => r.old.votes);
    const gain = meanOf(rows,r => r.g[1]-r.old.log/r.g[0]);
    const delta = x => x && Math.abs(x)<5e-7 ? (x>0 ? "+" : "")+x.toExponential(2) : signed(x,6);
    const result = node("strong","",delta(gain));
    if (gain) result.setAttribute("data-sign",gain > 0 ? "up" : "down");
    head.append(node("b","",title),node("span","","主方案减原风险"),result);
    panel.append(head,node("p","risk-scope",n ? "已核 "+rows.length+" 日 / "+n+" 格 · 主方案减同尺度零 "+
      delta(meanOf(rows,r => r.g[1]-r.g[2])) : "尚无已核配对"));
    const table = node("table","tune-table");
    table.setAttribute("aria-label",title+"分时风险与对照");
    function line(label,values,header=false) {
      const tr = node("tr");
      tr.append(node("th","",label),...values.map(x => node(header ? "th" : "td","",x)));
      table.append(tr);
    }
    line("方案",["对数分","MAE","方向命中"],true);
    const direction = votes ? ratio(sum(r => r.old.hits),votes)+" ("+votes+")" : "—";
    const mae = num(n ? sum(r => r.old.absolute)/n : null,3);
    line("原风险",[num(meanOf(rows,r => r.old.log/r.g[0]),5),mae,direction]);
    line("同尺度零",[num(meanOf(rows,r => r.g[2]),5),num(n ? sum(r => r.g[3]*r.g[0])/n : null,3),"—"]);
    line("主方案",[num(meanOf(rows,r => r.g[1]),5),mae,direction]);
    line("区间",["主方案","原风险","主 ACI"],true);
    line("有效格",[n,n,m]);
    for (const j of [0,1]) {
      const q = j ? "90" : "80";
      line(q+"% 覆盖",[ratio(sum(r => r.g[4+j]),n),ratio(sum(r => r.old["g"+q]),n),ratio(sum(r => r.g[11+j]),m)]);
      line(q+"% 全宽",[6,8,13].map(k => {
        const d = k === 13 ? 10 : 0, size = d ? m : n;
        return num(size ? sum(r => r.g[k+j]*r.g[d])/size : null,3);
      }));
    }
    panel.append(table);
    return panel;
  }

  function phaseView(body,prefix,bands,mode,metric,choose,jump) {
    const last = prefix.length-1, r = prefix[last], b = bands[last], year = r.day.slice(0,4);
    const start = prefix.findIndex(x => x.day.startsWith(year));
    const scope = prefix.slice(start), data = scope.map((x,i) => ({day:x.day,g:x[mode],old:bands[start+i][mode]}));
    const card = node("section","tuning"), head = node("div","stage-note"), modes = node("div","policy-modes");
    card.setAttribute("data-phase",mode);
    card.setAttribute("data-day",r.day);
    const toggle = (group,key,title,selected,callback) => {
      const button = action("toggle",title,callback);
      button.setAttribute("aria-pressed",String(key === selected));
      group.append(button);
    };
    for (const [k,title] of [["all","两分钟步长"],["six","六分钟非重叠"]])
      toggle(modes,k,title,mode,() => choose(k,metric));
    head.append(node("h3","","分时风险 · 时段与风险等级"),yearPicker(year,jump),modes);
    const grid = node("div","tune-grid");
    grid.append(phasePanel("当日",data.slice(-1),true),phasePanel(year+" 年内累计",data,false));
    const status = !r.version ? (r.n < 60 ? "成熟日不足 60" : "同钟参考不足")+"，不借用原预测补分。" :
      !b.issued ? "未取得原预测。" : b.reason ? "只核有效格，非完整日不用于学习。" : "当日行情完整。";
    card.append(head,node("p","risk-scope",status+" 只调波动率，预测均值和方向不变。"+
      (mode === "six" ? "从 10:02 固定取每第三格，缺格不顺延。" : "每两分钟估计随后六分钟收益，窗口重叠。")),grid,
      node("p","explain","对数分按已核日等权（nat），正差有利于主方案。MAE 和区间全宽按格平均（bp）。"+
        "方向括号内为实际与预测均非零的格数。前两列为高斯区间，主方案 ACI 仅按已核区间计算。无分母显示破折号。"));
    const panels = node("div","panels"), graph = node("section","graph"), info = node("section","coverage");
    const heading = node("div","graph-head"), options = node("div","tracks");
    for (const [k,title] of [["base","减原风险"],["zero","减同尺度零"]])
      toggle(options,k,title,metric,() => choose(mode,k));
    heading.append(node("h3","",year+" 年逐日分差"),options);
    graph.append(heading,trend(data.map(({day,g,old}) => ({day,gain:g ? g[1]-(metric === "base" ? old.log/g[0] : g[2]) : null})),"gain"),
      node("p","explain","减原风险衡量波动率调整。减同尺度零衡量在新波动率下保留均值的作用。"));
    const changes = scope.filter((x,i) => x.version && prefix[start+i-1]?.version &&
      x.version !== prefix[start+i-1].version).length;
    const issued = r.version ? mode === "six" ? Math.ceil(b.issued/3) : b.issued : 0;
    info.append(node("h3","","滚动训练与缺口"));
    for (const [label,value] of [["原轨行情",bandGaps[b.reason] ?? "完整"],
      ["发出 / 缺标签",issued+" / "+(issued-(r[mode]?.[0] ?? 0))+" 格"],["反馈截至",b.cutoff ?? "—"],
      ["近 120 日内成熟日",r.n],["联合版本",r.version ?? "未启用"],
      ["年内启用",scope.filter(x => x.version).length+" 日"],["年内联合版本变化",changes+" 次"],
      ["年内倍率表变化",scope.filter(x => x.update).length+" 次"]]) {
      const line = node("div","pair");
      line.append(node("span","",label),node("b","",value));
      info.append(line);
    }
    info.append(node("p","explain","联合版本包含倍率表和近 20 日同钟参考。版本变化不一定改变倍率表。"));
    panels.append(graph,info);
    body.append(card,panels);
  }

  function amplitudePanel(title,data,daily) {
    const panel = node("div",daily ? "tune-day" : "tune-year"), head = node("div","tune-head");
    const rows = data.filter(r => r.g), sum = f => totalOf(rows,f), countAt = i => sum(r => r.g[i]);
    const n = countAt(0), m = countAt(7), log = i => meanOf(rows,r => r.g[i]);
    const gain = i => meanOf(rows,r => r.g[1]-r.g[i]);
    const delta = x => x && Math.abs(x)<5e-7 ? (x>0 ? "+" : "")+x.toExponential(2) : signed(x,6);
    const change = gain(11), result = node("strong","",delta(change));
    if (change) result.setAttribute("data-sign",change > 0 ? "up" : "down");
    head.append(node("b","",title),node("span","","主方案减同尺度零"),result);
    panel.append(head,node("p","risk-scope",n ? "已核 "+rows.length+" 日 / "+n+" 格 · 主方案减原预测 "+
      delta(gain(10)) : "尚无已核配对"));
    const table = node("table","tune-table");
    table.setAttribute("aria-label",title+"幅度校准与同风险对照");
    function line(label,values,header=false) {
      const tr = node("tr");
      tr.append(node("th","",label),...values.map(v => node(header ? "th" : "td","",v)));
      table.append(tr);
    }
    const direction = (hits,votes) => votes ? ratio(hits,votes)+" ("+votes+")" : "—";
    const mae = x => num(n ? x/n : null,3);
    line("方案",["对数分","MAE","方向命中"],true);
    line("同尺度零",[num(log(11),6),mae(sum(r => r.p[3]*r.g[0])),"—"]);
    line("原预测",[num(log(10),6),mae(sum(r => r.b.absolute)),direction(sum(r => r.b.hits),sum(r => r.b.votes))]);
    line("主方案",[num(log(1),6),mae(countAt(2)),direction(countAt(3),countAt(4))]);
    line("高斯覆盖",["同尺度零","原预测","主方案"],true);
    for (const j of [0,1]) line(j ? "90%" : "80%",[ratio(countAt(12+j),n),ratio(sum(r => r.p[4+j]),n),ratio(countAt(5+j),n)]);
    line("主方案 ACI",["有效格","80% 覆盖","90% 覆盖"],true);
    line("校准区间",[m,ratio(countAt(8),m),ratio(countAt(9),m)]);
    panel.append(table);
    return panel;
  }

  function amplitudeView(body,prefix,history,mode,metric,choose,jump) {
    const last = prefix.length-1, r = prefix[last], b = history.bands[last], year = r.day.slice(0,4);
    const start = prefix.findIndex(x => x.day.startsWith(year)), scope = prefix.slice(start);
    const data = scope.map((x,i) => ({day:x.day,g:x[mode],p:history.phase[start+i][mode],b:history.bands[start+i][mode]}));
    const card = node("section","tuning"), head = node("div","stage-note"), modes = node("div","policy-modes");
    card.setAttribute("data-amplitude",mode);
    card.setAttribute("data-day",r.day);
    function options(group,pairs,chosen,select) {
      for (const [k,title] of pairs) {
        const button = action("toggle",title,() => select(k));
        button.setAttribute("aria-pressed",String(chosen === k));
        group.append(button);
      }
    }
    options(modes,[["all","两分钟步长"],["six","六分钟非重叠"]],mode,k => choose(k,metric));
    head.append(node("h3","","幅度校准 · 同一风险尺度"),yearPicker(year,jump),modes);
    const grid = node("div","tune-grid");
    grid.append(amplitudePanel("当日",data.slice(-1),true),amplitudePanel(year+" 年内累计",data,false));
    const status = !r.version ? "未满 60 个成熟日，不补分。" : !r[mode] ? "当前步长没有可核标签。" :
      r.weight === 0 ? "零倍率，方向弃权。仍按零预测核分。" : "只缩小原预测幅度，不反转方向。";
    card.append(head,node("p","risk-scope",status+(mode === "six" ? " 从 10:02 固定取每第三格。" : " 相邻窗口重叠。")),grid,
      node("p","explain","对数分按已核日等权（nat），正差有利于主方案。MAE 按格计算（bp）。方向括号为实际与预测均非零的格数。"+
        "弃权会减少分母，命中率变化不能直接说明方向更准。ACI 仅统计已核区间。无分母显示破折号。"));
    const panels = node("div","panels"), graph = node("section","graph"), info = node("section","coverage");
    const heading = node("div","graph-head"), picks = node("div","tracks");
    options(picks,[["zero","减同尺度零"],["old","减原预测"]],metric,k => choose(mode,k));
    heading.append(node("h3","",year+" 年逐日分差"),picks);
    graph.append(heading,trend(data.map(({day,g}) => ({day,gain:g ? g[1]-g[metric==="zero" ? 11 : 10] : null})),"gain"),
      node("p","explain","对零比较检验保留均值的作用，对原预测比较检验缩小幅度的作用。"));
    const changed = scope.filter((x,i) => x.version && prefix[start+i-1]?.version &&
      x.version !== prefix[start+i-1].version).length;
    const issued = r.version && history.phase[last].version ? mode === "six" ? Math.ceil(b.issued/3) : b.issued : 0;
    info.append(node("h3","","训练进度与全格报警"));
    const alarms = key => (r.all ? r.alarm[key] ? "触发" : "未触发" : "无配对")+" / 年内 "+scope.filter(x => x.alarm[key]).length+" 次";
    const factor = r.weight && r.weight < .00005 ? r.weight.toExponential(3) : num(r.weight,4);
    for (const [k,v] of [["主方案倍率",factor],["参数版本",r.version ?? "未启用"],["反馈截至",b.cutoff ?? "—"],
      ["近 252 日内成熟日",r.n],["年内启用 / 版本变化",scope.filter(x => x.version).length+" 日 / "+changed+" 次"],
      ["年内零倍率",scope.filter(x => x.weight === 0).length+" 日"],["原轨行情",bandGaps[b.reason] ?? "完整"],
      ["发出 / 缺标签",issued+" / "+(issued-(r[mode]?.[0] ?? 0))+" 格"],["对零报警",alarms("zero")],["对原报警",alarms("old")]]) {
      const line = node("div","pair");
      line.append(node("span","",k),node("b","",v));
      info.append(line);
    }
    info.append(node("p","explain","报警只用最近 10 个有配对的全格日，切换步长不重算。只作历史诊断。"));
    panels.append(graph,info);
    body.append(card,panels);
  }

  function replay(view,history,active,when) {
    let track = 0, cursor = history.daily.length-1, metric = "gain";
    const switches = node("div","tracks"), title = node("div","replay-title");
    const intro = node("span","scope");
    const labels = ["日线","分钟"];
    if (history.midpoint) {
      labels.push("市场中间价");
      switches.setAttribute("data-midpoint","true");
    }
    const tracks = [history.daily,history.minute];
    if (history.midpoint) tracks.push(history.midpoint);
    if (history.depth) {
      labels.push("挂量校准");
      tracks.push(history.depth);
      switches.setAttribute("data-depth","true");
    }
    let earlyMetric = "gain_zero";
    if (history.early) {
      labels.push("早期市场");
      tracks.push(history.early);
      switches.setAttribute("data-early","true");
    }
    const researchMetric = {transfer:"gain",issuer:"gain"};
    for (const [name,label] of [["transfer","跨期复验"],["issuer","日频调参"]]) {
      if (!history[name]) continue;
      labels.push(label);
      tracks.push(history[name]);
      switches.setAttribute("data-calibration","true");
    }
    const pairedMode = {flow:"all",late:"all",bands:"all"};
    for (const [key,label] of [["flow","成交方向"],["late","尾盘增量"],["bands","风险校准"]]) {
      if (!history[key]) continue;
      labels.push(label);
      tracks.push(history[key]);
      switches.setAttribute("data-calibration","true");
      switches.setAttribute("data-paired","true");
    }
    let poolMetric = "matched";
    if (history.pool) {
      labels.push("日频组合");
      tracks.push(history.pool);
      switches.setAttribute("data-pool","true");
    }
    let onlyEvents = true;
    const events = history.policy?.filter(r => r.status === "scheduled");
    if (history.policy) {
      labels.push("政策窗口");
      tracks.push(history.policy);
    }
    let centerMode = "all", centerMetric = "zero";
    if (history.center) {
      labels.push("均值校准");
      tracks.push(history.center);
    }
    let stockMode = "all", stockMetric = "base";
    if (history.stock) {
      labels.push("个股波动");
      tracks.push(history.stock);
    }
    let phaseMode = "all", phaseMetric = "base";
    if (history.phase) {
      labels.push("分时风险");
      tracks.push(history.phase);
    }
    let ampMode = "all", ampMetric = "zero";
    if (history.amplitude) {
      labels.push("幅度校准");
      tracks.push(history.amplitude);
    }
    const trackButtons = labels.map((label,i) => action("toggle",label,() => {
      if (!active() || track === i) return;
      track = i;
      onlyEvents = true;
      cursor = rows().length-1;
      if (rows() === events) {
        const last = events.filter(r => r.interval).pop() || events.filter(r => r.scored).pop();
        if (last) cursor = events.indexOf(last);
      }
      render();
    }));
    switches.append(...trackButtons);
    title.append(switches,intro);
    const rail = node("div","rail"), slider = node("input","cursor");
    const progress = node("div","progress"), date = node("strong","date");
    const phase = node("span","phase"), counts = node("span","counts");
    progress.setAttribute("aria-live","polite");
    progress.append(date,phase,counts);
    const start = action("step","首日",() => move(0));
    const prev = action("step","前一天",() => move(cursor-1));
    const next = action("step","后一天",() => move(cursor+1));
    const end = action("step","末日",() => move(rows().length-1));
    slider.type = "range";
    slider.min = "0";
    slider.step = "1";
    slider.setAttribute("aria-label","回放截至交易日");
    slider.oninput = () => move(slider.valueAsNumber);
    rail.append(start,prev,slider,next,end);
    const timeline = node("div","timeline"), body = node("div","replay-body");
    timeline.append(title,progress,rail);
    const disclaimer = node("p","status");
    view.append(timeline,body,disclaimer);
    function rows() { return onlyEvents && tracks[track] === history.policy ? events : tracks[track]; }
    function move(i) {
      if (!active() || !Number.isInteger(i) || i < 0 || i >= rows().length) return;
      cursor = i;
      render();
    }
    function render() {
      const minute = track === 1, midpoint = rows() === history.midpoint, depth = rows() === history.depth;
      const early = rows() === history.early, policy = tracks[track] === history.policy;
      const amp = rows() === history.amplitude;
      const center = rows() === history.center, stock = rows() === history.stock, isPhase = rows() === history.phase;
      const study = rows() === history.pool ? "pool" : rows() === history.transfer ? "transfer" : rows() === history.issuer ? "issuer" : "";
      const paired = rows() === history.bands ? "bands" :
        rows() === history.flow ? "flow" : rows() === history.late ? "late" : "";
      const stageName = key => policy ? policyNames[key] : (amp || isPhase || stock || center || paired) ? key : study ? (key === "warmup" ? "预热与开发" : study === "transfer" ? "跨期复算" : "开发后段") :
        early ? (key === "warmup" ? "预热反馈" : "压力复算") : midpoint && key === "frozen" ? "冻结复核" : stages[key];
      const series = rows(), prefix = series.slice(0,cursor+1), day = series[cursor];
      const past = prefix.filter(r => r.phase === "development" || r.phase === "frozen");
      const stage = past.length ? past[past.length-1].phase : null;
      const span = past.filter(r => r.phase === stage), sum = cumulative(span);
      const warm = prefix.filter(r => r.phase === "warmup").length;
      const updated = prefix.filter(r => r.updated).length;
      trackButtons.forEach((b,i) => b.setAttribute("aria-pressed",String(i === track)));
      const time = amp ? timestamp("重载核对 ",history.amplitude_at) : isPhase || stock || center || policy ? timestamp("重载核对 ",isPhase ? history.phase_at : stock ? history.stock_at : center ? history.center_at : history.policy_at) : paired ? timestamp("重载核对 ",history[paired+"_at"]) : study ? timestamp("重载核对 ",history[study+"_at"]) : early ? timestamp("早期方案登记于 ",history.early_at) : depth ? timestamp("挂量方案封存于 ",history.depth_at) : midpoint ? timestamp("中间价方案封存于 ",history.midpoint_at) : timestamp("回放资料截止 ",history.run_at);
      when.title = when.dateTime = time.dateTime;
      when.textContent = time.textContent;
      disclaimer.textContent = midpoint ?
        "单独核算市场报价中间价。市场与自身比较不适用 β 对照。缺少当时的实收版本，不能据此确认实时可用性。" :
        "两个样本的时期和名单不同，分开核算。均用原价，缺少当时的实收版本和有时间凭据的新闻。冻结验证沿用已看过的历史样本，只能检查时间顺序，不能充当新的独立验证。";
      intro.textContent = midpoint ? "研究用报价中间价 · 与实际成交价有别 · 每 2 分钟估计未来 6 分钟收益" : minute ? "历史样件 · 每 2 分钟估计未来 6 分钟合计收益" : "日线样本 · 按交易日核对原价收益";
      if (depth) {
        disclaimer.textContent = "同一市场 ETF 的隔离研究。二值挂量只用格末五秒的时权比较，不能当作真实订单流。历史观察不计真实影子日。";
        intro.textContent = "每两分钟预测随后六分钟 · 固定四项价格特征，比较加入挂量前后";
      }
      if (early) {
        intro.textContent = "研究用市场中间报价 · 每两分钟估计随后六分钟收益";
        disclaimer.textContent = "缺少可核的同期新闻和真实收件时钟，Agent 1、2、3 不作方向判断，h、g 未更新。市场自身不作 β 对照，中间报价不能代替成交。无独立验证或晋级，不计真实影子日。";
      }
      const current = amp ? (day.version ? "开发复算" : "幅度预热") : isPhase ? (day.version ? "开发复算" : "分时预热") : stock ? "异期开发" : center ? (day.version ? "开发回放" : "预热积累") : policy ? day.status : paired ? pairedPhase(day.day,paired) : study ? (day.day.slice(0,4) === series[0].day.slice(0,4) ? "warmup" : "development") :
        early ? day.role : day.phase;
      slider.max = String(series.length-1);
      slider.value = String(cursor);
      slider.setAttribute("aria-valuetext",day.day+" "+stageName(current));
      start.disabled = prev.disabled = !cursor;
      next.disabled = end.disabled = cursor === series.length-1;
      date.textContent = day.day;
      phase.textContent = stageName(current);
      phase.setAttribute("data-stage",current);
      counts.textContent = "回放 "+(cursor+1)+" / "+series.length+" 个交易日　·　已热身 "+warm+" 日";
      body.replaceChildren();
      if (policy) {
        counts.textContent = (onlyEvents ? "预定日 " : "交易日 ")+(cursor+1)+" / "+series.length;
        intro.textContent = "13:56、13:58、14:00 ET · 只用事前日程，不确认实际发布时间，不含 14:30 记者会";
        disclaimer.textContent = "已阅市场中间报价历史，缺同期实收凭据与成交。无个股、独立 β 或真实 OFI，不调整 h、g。仅研究，不作独立盲测或前瞻验证，不晋级，不计真实影子日。";
        policyView(body,prefix,history.bands[history.policy.indexOf(day)],onlyEvents,mode => {
          if (!active() || rows() !== series || mode === onlyEvents) return;
          onlyEvents = mode;
          const dates = rows();
          const next = dates.findIndex(r => r.day > day.day);
          move(next < 0 ? dates.length-1 : Math.max(0,next-1));
        });
        return;
      }
      function jumpYear(selected) {
        if (!active() || rows() !== series || !/^20(?:1[7-9]|2[0-6])$/u.test(selected)) return;
        const end = series.findIndex(r => r.day.slice(0,4) > selected);
        move(end < 0 ? series.length-1 : end-1);
      }
      if (amp) {
        counts.textContent = "回放 "+(cursor+1)+" / "+series.length+" 日 · 本年已核 "+
          prefix.filter(r => r.day.startsWith(day.day.slice(0,4)) && r[ampMode]).length+" 日";
        intro.textContent = "市场中间价 · 六分钟收益 · 分时风险保持不变";
        disclaimer.textContent = "已阅开发历史，非独立验证。训练按交易日跨年延续，成绩按年重算。缺实时收件和成交验证，无净收益证据。不晋级，不计真实影子日。";
        amplitudeView(body,prefix,history,ampMode,ampMetric,(mode,metric) => {
          if (!active() || rows() !== series || (ampMode === mode && ampMetric === metric)) return;
          ampMode = mode;
          ampMetric = metric;
          render();
        },jumpYear);
        return;
      }
      if (isPhase) {
        counts.textContent = "回放 "+(cursor+1)+" / "+series.length+" 日 · 本年已核 "+
          prefix.filter(r => r.day.startsWith(day.day.slice(0,4)) && r[phaseMode]).length+" 日";
        intro.textContent = "市场中间价 · 分时风险校准 · 仅比较同格预测";
        disclaimer.textContent = "已阅开发历史，2026 年至 8 月为其中子集，非独立验证。统计按年重算，训练跨年延续。缺真实收件和成交验证，无净收益证据。不晋级，不计真实影子日。";
        phaseView(body,prefix,history.bands,phaseMode,phaseMetric,(mode,metric) => {
          if (!active() || rows() !== series || (phaseMode === mode && phaseMetric === metric)) return;
          phaseMode = mode;
          phaseMetric = metric;
          render();
        },jumpYear);
        return;
      }
      if (stock) {
        counts.textContent = "回放 "+(cursor+1)+" / "+series.length+" 日 · 已核 "+prefix.filter(r => r[stockMode]).length+" 日";
        intro.textContent = "异期开发样本 · 仅个股配对 · 高斯区间，无 ACI";
        disclaimer.textContent = "已阅开发期，非独立验证。原价事件时钟缺实时收件证据，无成交或净收益结论。方向未变，不晋级，真实影子计日为 0。";
        stockView(body,prefix,stockMode,stockMetric,(mode,metric) => {
          if (!active() || rows() !== series || (stockMode === mode && stockMetric === metric)) return;
          stockMode = mode;
          stockMetric = metric;
          render();
        });
        return;
      }
      if (center) {
        counts.textContent = "回放 "+(cursor+1)+" / "+series.length+" 日 · 本年已核 "+
          prefix.filter(r => r.day.startsWith(day.day.slice(0,4)) && r[centerMode]).length+" 日";
        intro.textContent = "市场中间报价 · 六种均值共用原波动率 · 估计随后六分钟收益";
        disclaimer.textContent = "已阅开发历史，2026 年至 8 月为其中子集。训练跨年延续，统计按年重算。缺同期实收凭据、真实 OFI 和成交验证。无独立市场 β，不调整 h、g。无净收益证据，不晋级，不计真实影子日。";
        centerView(body,prefix,history.bands,centerMode,centerMetric,(mode,metric) => {
          if (!active() || rows() !== series || (centerMode === mode && centerMetric === metric)) return;
          centerMode = mode;
          centerMetric = metric;
          render();
        },jumpYear);
        return;
      }
      if (paired) {
        const year = day.day.slice(0,4);
        const scope = prefix.filter(r => r.day.startsWith(year));
        counts.textContent = "回放 "+(cursor+1)+" / "+series.length+" 日　·　本年 "+scope.length+" 个交易日";
        intro.textContent = paired === "bands" ? "市场中间报价 · 分三组调整波动率，收益均值与方向不变" :
          paired === "late" ? "前收至早盘变化 · 检查尾盘最后半小时的预测增量" :
          "成交方向 · 检查加入方向信息后，六分钟预测有无改善";
        disclaimer.textContent = "历史研究 · 按年重计展示，跨年延续训练。中间报价并非可执行成交，缺同期新闻与实收凭据。"+
          "市场自身无独立 β 对照。已阅样本不作独立盲测，不晋级，不计真实影子日。";
        pairedView(body,scope,paired,pairedMode[paired],key => {
          if (!active() || rows() !== series || pairedMode[paired] === key) return;
          pairedMode[paired] = key;
          render();
        },jumpYear);
        return;
      }
      if (study === "pool") {
        const year = day.day.slice(0,4);
        counts.textContent = "回放 "+(cursor+1)+" / "+series.length+" 日　·　本年已核 "+
          prefix.filter(r => r.day.startsWith(year) && r.n).length+" 日";
        intro.textContent = "个股原价 · 四路均值组合 · 仅研究，不晋级，不计真实影子日";
        disclaimer.textContent = "已阅开发历史，原价未完整复权。缺同期完整事件和实收凭据，h 不估、g 固定为 1。无成交验证，未计费用，不作独立检验或交易信号。";
        poolView(body,prefix,poolMetric,key => {
          if (!active() || rows() !== series || key === poolMetric) return;
          poolMetric = key;
          render();
        });
        return;
      }
      if (study) {
        const company = study === "issuer";
        counts.textContent = "回放 "+(cursor+1)+" / "+series.length+" 个交易日　·　已核 "+prefix.filter(r => r.n).length+" 日";
        intro.textContent = company ? "个股原价 · 开发期逐日再估 · 不含后续留出" : "从空状态训练 · 每两分钟预测随后六分钟的市场中间报价收益";
        disclaimer.textContent = (company ? "已阅开发期，原价未完整复权，未做成交验证。" :
          "市场自身没有独立市场 β，报价不能代替成交。本轮采用较晚时期形成的方法。")+
          "年内统计跨年归零，模型更新延续。缺同期授权的完整事件与公司版本，未更新 h 与 g，不作独立验证，不晋级，不计真实影子日。";
        studyView(body,prefix,study,history[study+"_at"],researchMetric[study],key => {
          if (!active() || rows() !== series || key === researchMetric[study]) return;
          researchMetric[study] = key;
          render();
        });
        return;
      }
      if (early) {
        const year = prefix.filter(r => r.role === current);
        counts.textContent = "回放 "+(cursor+1)+" / "+series.length+" 个交易日　·　本年 "+year.length+" 日";
        const tuning = history.tuning && tuningCard(history.tuning.slice(prefix.length-year.length,prefix.length),
          year,history.tuned_at);
        earlyView(body,year,earlyMetric,key => {
          if (!active() || rows() !== series || earlyMetric === key) return;
          earlyMetric = key;
          render();
        },tuning);
        return;
      }
      const note = {missing:"当天缺数据，保留缺口。",warmup:"积累训练样本，尚不考核预测。",
        embargo:day.updated ? "本日不评分，收盘更新须再隔一个交易日才可用。" : "隔离相邻交易日，防止训练和考核重叠。",frozen:"固定模型，只核分，不再更新。",
        development:"先固定预测，再用收盘结果核分。"}[day.phase];
      const score = node("div","scorecard");
      const line = node("div","stage-note");
      line.append(node("b","",depth && day.short ? "短市单列，不参与常规时段拟合。" : depth && day.version && !day.issued ? "当日缺配对输入，保留缺口。" : note));
      if (stage) line.append(node("span","",stageName(stage)+"累计 · "+sum.days+" 个已核交易日 · 截至 "+span[span.length-1].day));
      score.append(line);
      if (midpoint) score.append(node("p","quality",
        "S57 · 样本已查看，隔离异常后重跑。冻结期只复核固定模型，不能作为独立验证。"));
      if (depth) score.append(node("p","quality",
        "区间按时点单独校准，需满 120 个已成熟误差。配对只统计有挂量和去掉挂量都可评估的时点。"));
      if (stage || day.issued) {
        score.append(measures("当日",day,midpoint || depth));
        if (stage) score.append(measures(stageName(stage)+"累计",sum,midpoint || depth));
        score.append(node("p","explain","命中只看实际非零结果。MAE 为平均绝对误差，RMSE 为均方根误差。差值均为模型减零预测，误差差为负、对数分差为正时模型较好。"));
      }
      body.append(score);
      const panels = node("div","panels"), graph = node("section","graph"), info = node("section","coverage");
      const heading = node("div","graph-head"), metrics = node("div","tracks");
      heading.append(node("h3","",stage ? stageName(stage)+" · 逐日趋势" : "逐日趋势"),metrics);
      graph.append(heading);
      const chart = node("div","chart");
      const choices = {gain:"对数分差",hits:"方向命中",mae:"MAE",rmse:"RMSE"};
      function draw() {
        Array.from(metrics.children).forEach((button,i) =>
          button.setAttribute("aria-pressed",String(Object.keys(choices)[i] === metric)));
        chart.replaceChildren(trend(span,metric));
      }
      for (const [k,label] of Object.entries(choices)) {
        metrics.append(action("toggle",label,() => {
          if (!active()) return;
          metric = k;
          draw();
        }));
      }
      draw();
      graph.append(chart,node("p","explain","误差单位为 bp，1 bp 等于 0.01%。RMSE 合并全部已核误差后开方。对数分差按有结果的交易日等权。"));
      info.append(node("h3","","当天覆盖与缺口"));
      function pair(label,value) {
        const row = node("div","pair");
        row.append(node("span","",label),node("b","",value));
        info.append(row);
      }
      pair(depth ? "配对 / 已核 / 缺结果" : midpoint ? "预测 / 已核 / 缺结果" : "已发 / 已核 / 缺结果",day.issued+" / "+day.scored+" / "+(day.issued-day.scored));
      pair(minute || midpoint || depth ? "缺档停算格数" : "缺数据标的数",day.unavailable);
      if (depth) {
        pair("训练日 / 仅对照预测格",day.train_days+" / "+day.base_only);
        pair("当日加入挂量的对数分差",signed(day.depth_gain,6));
        const delta = sum.days ? span.reduce((n,r) => n+(r.depth_gain ?? 0),0)/sum.days : null;
        pair("累计加入挂量的对数分差",signed(delta,6));
        const intervals = span.reduce((n,r) => n+r.intervals,0);
        const coverage = k => ratio(span.reduce((n,r) => n+(r[k] ?? 0),0),intervals);
        pair("已校准格 · 当日 / 累计",day.intervals+" / "+intervals);
        pair("当日 80% / 90% 覆盖率",ratio(day.p80,day.intervals)+" · "+ratio(day.p90,day.intervals));
        pair("累计 80% / 90% 覆盖率",coverage("p80")+" · "+coverage("p90"));
        info.append(node("small","","挂量分差以四项价格模型为对照。校准覆盖只用已有区间的配对格。末次训练截止到前两个交易日或更早。"));
      } else if (midpoint) {
        const fractions = ["p80","p90"].map(k => day.scored ? day[k]+" / "+day.scored : "—");
        pair("当天 80% / 90% 区间命中",fractions.join("　·　"));
        if (stage) {
          const coverage = k => ratio(span.reduce((n,r) => n+(r[k] ?? 0),0),sum.scored);
          pair(stageName(stage)+" 80% / 90% 覆盖率",coverage("p80")+"　·　"+coverage("p90"));
        }
        info.append(node("small","","按已核格统计高斯区间覆盖，未使用 ACI 校准。开盘无中间价，最早从美东 10:02 开始预测。"));
      } else if (minute) {
        info.append(node("small","","缺档格不含开盘后窗口不足。无同期可核的盘前数据。"));
      } else {
        const part = v => v == null || !day.scored ? "—" : v+" / "+day.scored;
        pair("高波动标的",part(day.high));
        pair("80% / 90% 区间覆盖",part(day.p80)+"　·　"+part(day.p90));
        pair("市场 ETF 盘前覆盖",day.pre === null ? "—" : day.pre+" / 330 分钟");
        const audit = prefix.filter(r => r.pre !== null);
        if (audit.length) {
          pair("累计盘前覆盖",audit.reduce((sum,r) => sum+r.pre,0)+" / "+330*audit.length+" 分钟");
        }
        info.append(node("small","","盘前为单独的拆股调整样本，仅核对覆盖，不进入个股预测。"));
        const intervals = span.filter(r => r.p90 !== null);
        if (intervals.length) {
          const coverage = k => ratio(intervals.reduce((n,r) => n+r[k],0),intervals.reduce((n,r) => n+r.scored,0));
          pair("本阶段 80% / 90% 实际覆盖",coverage("p80")+"　·　"+coverage("p90"));
        }
      }
      panels.append(graph,info);
      const versions = node("div","versions");
      for (const [label,value] of [["当日预测版本",day.version],["训练数据截至",day.through],
        [depth ? "新启用版本" : "收盘训练版本",day.updated],[depth ? "累计配对拟合" : "累计收盘拟合",updated+" 次"]]) {
        const box = node("div","version");
        box.append(node("small","",label),node("b","",value ?? "—"));
        versions.append(box);
      }
      body.append(panels,versions);
      if (depth && history.risk) body.append(riskCard(history.risk[cursor],day));
      if (depth && history.schedule) body.append(scheduleCard(history.schedule[cursor]));
      if (series === history.daily && history.filings) {
        const entry = history.filings[cursor-(series.length-history.filings.length)];
        if (entry) body.append(filingCard(entry));
      }
    }
    render();
  }

  function mount(root, layout, data, openCompany, isActive = () => true) {
    const run = data.runtime;
    if (!run) return;
    const nav = node("nav","nav"), view = node("section","view");
    nav.setAttribute("aria-label","本机研究快照");
    const titles = ["研究总览","每日跟踪表","停报记录","公司详情"];
    const history = readReplay();
    if (history) {
      titles.push("历史回放");
      nav.setAttribute("data-replay","true");
    }
    const tabs = titles.map((title,i) => action("tab",title,() => select(i)));
    nav.append(...tabs);
    root.insertBefore(nav,layout);
    root.insertBefore(view,layout);

    function jump(symbol,group) {
      if (!isActive()) return;
      select(3);
      if (isActive()) openCompany(symbol,group);
    }

    let current;
    function select(index) {
      if (!isActive()) return;
      if (current === index) return;
      current = index;
      tabs.forEach((tab,i) => tab.setAttribute("aria-pressed",String(index === i)));
      layout.hidden = index !== 3;
      view.hidden = index === 3;
      view.replaceChildren();
      if (index === 3) return;
      const header = node("div","header");
      header.append(node("h2","",titles[index]));
      if (index === 4) {
        const when = timestamp("回放资料截止 ",history.run_at);
        header.append(node("span","badge","只供研究 · 不晋级 · 不计真实影子日"),when);
        view.append(header);
        replay(view,history,() => current === 4 && isActive(),when);
        return;
      }
      if (index !== 2) {
        header.append(node("span","badge","研究试算 · 暂不排名"),
          node("span","sessions","有效日 " + run.effective_sessions + " / " + run.required_sessions +
            (run.effective_sessions < run.required_sessions ? " · 样本不足" : "")));
      }
      header.append(timestamp("影子快照封存于 ",run.as_of));
      view.append(header);
      if (index === 0) research(view,data.companies,jump,isActive);
      if (index === 1) daily(view,data.companies,run,jump);
      if (index === 2) stops(view,data.companies,run);
    }
    select(0);
  }
  globalThis.ResearchOverview = Object.freeze({mount});
})();
