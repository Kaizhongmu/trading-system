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

  function validRisk(h) {
    if (!h.depth || !Array.isArray(h.risk) || h.risk.length !== h.depth.length) return false;
    const gains = ["gain_old","gain_zero","gain_same"];
    const bands = ["abs80","abs90","norm80","norm90"];
    const keys = ["day","active","version","issued","n","band_n",...gains,...bands];
    return h.risk.every((r,i) => {
      const d = h.depth[i];
      if (!r || Object.keys(r).length !== keys.length || !keys.every(k => Object.hasOwn(r,k)) ||
          r.day !== d.day || typeof r.active !== "boolean" || !version(r.version) ||
          r.active !== (r.version !== null) || (r.active && d.short) ||
          ![r.issued,r.n,r.band_n].every(count) || r.issued !== d.issued+d.base_only ||
          r.n < d.scored || r.n > d.scored+d.base_only || r.band_n > r.n ||
          !bands.every(k => count(r[k]) && r[k] <= r.band_n) ||
          r.abs80 > r.abs90 || r.norm80 > r.norm90) return false;
      return r.n ? gains.every(k => Number.isFinite(r[k])) && (r.active || r.gain_old === 0) :
        gains.every(k => r[k] === null);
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
    const trackButtons = labels.map((label,i) => action("toggle",label,() => {
      if (!active() || track === i) return;
      track = i;
      cursor = rows().length-1;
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
    function rows() { return tracks[track]; }
    function move(i) {
      if (!active() || !Number.isInteger(i) || i < 0 || i >= rows().length) return;
      cursor = i;
      render();
    }
    function render() {
      const minute = track === 1, midpoint = rows() === history.midpoint, depth = rows() === history.depth;
      const stageName = key => midpoint && key === "frozen" ? "冻结复核" : stages[key];
      const series = rows(), prefix = series.slice(0,cursor+1), day = series[cursor];
      const past = prefix.filter(r => r.phase === "development" || r.phase === "frozen");
      const stage = past.length ? past[past.length-1].phase : null;
      const span = past.filter(r => r.phase === stage), sum = cumulative(span);
      const warm = prefix.filter(r => r.phase === "warmup").length;
      const updated = prefix.filter(r => r.updated).length;
      trackButtons.forEach((b,i) => b.setAttribute("aria-pressed",String(i === track)));
      const time = depth ? timestamp("挂量方案封存于 ",history.depth_at) : midpoint ? timestamp("中间价方案封存于 ",history.midpoint_at) : timestamp("回放资料截止 ",history.run_at);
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
      slider.max = String(series.length-1);
      slider.value = String(cursor);
      slider.setAttribute("aria-valuetext",day.day+" "+stageName(day.phase));
      start.disabled = prev.disabled = !cursor;
      next.disabled = end.disabled = cursor === series.length-1;
      date.textContent = day.day;
      phase.textContent = stageName(day.phase);
      phase.setAttribute("data-stage",day.phase);
      counts.textContent = "回放 "+(cursor+1)+" / "+series.length+" 个交易日　·　已热身 "+warm+" 日";
      body.replaceChildren();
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
