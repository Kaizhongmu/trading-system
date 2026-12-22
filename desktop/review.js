/* One local review document. No data fetch, storage, write-back, model or message bridge. */
(() => {
  "use strict";
  const root = document.querySelector("#workspace");
  const empty = document.querySelector("#empty");
  const rank = globalThis.ResearchRank;
  const groups = ["研究摘要", "财务与经营", "评分试算", "原件索引"];
  const labels = ["技术壁垒", "营收增速", "盈利能力", "产品成熟度", "需求契合", "Rule of 40"];
  const clock = new Intl.DateTimeFormat("zh-CN", {timeZone:"America/New_York",
    year:"numeric", month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit", hourCycle:"h23"});
  const time = raw => clock.format(new Date(raw)) + " ET";
  const text = value => typeof value === "string" && Boolean(value.trim());
  const list = items => Array.isArray(items) && items.every(text);
  const keys = (obj, names) => obj && typeof obj === "object" && !Array.isArray(obj) &&
    Object.keys(obj).length === names.length && names.every(k => Object.hasOwn(obj, k));
  function check(ok) { if (!ok) throw new Error("LOCAL_REVIEW"); }
  function entry(tag, css, value) {
    const el = document.createElement(tag);
    if (css) el.className = css;
    if (value != null) el.textContent = value;
    return el;
  }
  function button(css, value, action) {
    const el = entry("button", css, value);
    el.type = "button";
    el.onclick = action;
    return el;
  }
  const columns = {
    volume_ratio:"量比", return_bps:"收益 · bp", gap_bps:"跳空 · bp",
    open_position:"开盘位置", close_position:"收盘位置", after_hours_bps:"盘后 · bp",
    ma_distance_sigma:"距均线 · σ", pattern_text:"形态"
  };
  const modelFields = {
    effective_sessions:"模型样本日", weight:"个股权重", mean_bps:"收缩均值 · bp",
    sigma_bps:"波动 · bp", beta_market:"市场 β", beta_sector:"板块 β"
  };
  const nullable = value => value === null || Number.isFinite(value);
  const unit = value => value === null || (value >= 0 && value <= 1);
  // Runtime cutoffs retain microseconds. Only Intl display and ET calendar lookup use milliseconds.
  function stamp(value) {
    check(text(value));
    const match = /^(\d{4}-\d{2}-\d{2})T([01]\d|2[0-3]):([0-5]\d):([0-5]\d)(?:\.(\d{1,6}))?(Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/u.exec(value);
    check(match);
    const [,day,h,m,s,fraction="",zone] = match;
    const midnight = new Date(day+"T00:00:00Z");
    check(!day.startsWith("0000") && midnight.toISOString().slice(0,10) === day);
    const offset = zone === "Z" ? 0 : (zone[0] === "-" ? -1 : 1) *
      (Number(zone.slice(1,3))*60 + Number(zone.slice(4)));
    const seconds = midnight.getTime()/1000 + (Number(h)*60 + Number(m) - offset)*60 + Number(s);
    const us = Number(fraction.padEnd(6,"0"));
    return {micros:BigInt(seconds)*1000000n + BigInt(us), millis:seconds*1000 + Math.floor(us/1000)};
  }
  const runTime = raw => clock.format(stamp(raw).millis) + " ET";
  function chronological(rows, field, seen) {
    if (!rows.length) return;
    const parts = Object.fromEntries(clock.formatToParts(seen.millis).map(p=>[p.type,p.value]));
    const today = [parts.year.padStart(4,"0"),parts.month,parts.day].join("-");
    // feed.md conservatively waits until 16:00 New York even on early closes.
    let last = "";
    for (const row of rows) {
      const day = row[field];
      check(text(day) && !day.startsWith("0000") && /^\d{4}-\d{2}-\d{2}$/u.test(day) && new Date(day).toISOString().slice(0,10) === day &&
        last < day && (day < today || (day === today && Number(parts.hour) >= 16)));
      last = day;
    }
  }
  function validateRun(run, symbols) {
    check(keys(run,["run_id","as_of","version","mode","effective_sessions","required_sessions",
      "source","notices","companies"]) && [run.run_id,run.version,run.source].every(text) &&
      run.mode === "shadow" && Number.isSafeInteger(run.effective_sessions) && run.effective_sessions >= 0 &&
      Number.isSafeInteger(run.required_sessions) && run.required_sessions >= 10 && list(run.notices) &&
      keys(run.companies,[...symbols]));
    const limit = stamp(run.as_of).micros;
    check(limit <= BigInt(Date.now())*1000n);
    for (const row of Object.values(run.companies)) {
      check(keys(row,["daily","adjusted","observed_at","observations","model","forecast","issues","news"]) &&
        row.adjusted === false && list(row.issues) && Array.isArray(row.daily) && Array.isArray(row.news) &&
        Array.isArray(row.observations) && row.observations.length <= 2);
      const seen = row.observed_at === null ? null : stamp(row.observed_at);
      check(seen ? seen.micros <= limit : (!row.daily.length && !row.observations.length && !row.model));
      chronological(row.daily,"date",seen);
      for (const d of row.daily) {
        check(keys(d,["date","open","high","low","close","volume"]) &&
          [d.open,d.high,d.low,d.close].every(v => nullable(v) && (v === null || v > 0)) &&
          (d.volume === null || (Number.isSafeInteger(d.volume) && d.volume >= 0)));
        for (const price of [d.open,d.close,d.low,d.high]) {
          if (price !== null) check((d.low === null || d.low <= price) && (d.high === null || price <= d.high));
        }
      }
      chronological(row.observations,"trading_date",seen);
      for (const o of row.observations) {
        check(keys(o,["trading_date",...Object.keys(columns),"snapshot_ref","missing_fields"]) &&
          text(o.snapshot_ref) && list(o.missing_fields) && (o.pattern_text === null || text(o.pattern_text)) &&
          Object.keys(columns).every(k => k === "pattern_text" || nullable(o[k])) &&
          unit(o.open_position) && unit(o.close_position) && (o.volume_ratio === null || o.volume_ratio >= 0));
      }
      const {model:m,forecast:f} = row;
      if (m !== null) check(keys(m,[...Object.keys(modelFields),"status","reason","warnings"]) &&
        Object.keys(modelFields).every(k => nullable(m[k])) && unit(m.weight) &&
        (m.sigma_bps === null || m.sigma_bps >= 0) && (m.effective_sessions === null ||
          (Number.isSafeInteger(m.effective_sessions) && m.effective_sessions >= 0)) &&
        text(m.status) && (m.reason === null || text(m.reason)) && list(m.warnings));
      if (f !== null) check(keys(f,["kind","slot_end","reason_codes"]) && f.kind === "NO_PREDICTION" &&
        (f.slot_end === null || stamp(f.slot_end).micros <= limit) && list(f.reason_codes));
      for (const n of row.news) {
        check(keys(n,["title","url","source","observed_at"]) && text(n.title) && text(n.source) &&
          stamp(n.observed_at).micros <= limit && text(n.url) && n.url.startsWith("https://"));
        const url = new URL(n.url);
        check(!url.username && !url.password);
      }
    }
  }

  const format = (v, digits=3) => Number.isFinite(v) ?
    v.toLocaleString("zh-CN",{maximumFractionDigits:digits}) : "—";
  function section(title, caution=false) {
    const part = entry("section",caution ? "block caution" : "block");
    part.append(entry("h3","",title));
    return part;
  }
  function prices(days) {
    const part = section("日线收盘 · 未复权");
    if (!days.length) {
      part.append(entry("p","muted","暂无日线记录"));
      return part;
    }
    const last = days.length - 1, readout = entry("div","quote");
    part.append(readout);
    function quote(i) {
      const d = days[i];
      readout.replaceChildren(entry("b","",d.date),...Object.entries({
        开:d.open,高:d.high,低:d.low,收:d.close,量:d.volume
      }).map(([label,v])=>entry("span","",label+" "+format(v,6))));
    }
    quote(last);
    if (last < 1 || days.some(d => d.close === null)) {
      part.append(entry("p","muted","连续收盘价不足，未绘图"));
      return part;
    }
    const svg = (name, attrs) => {
      const el = document.createElementNS("http://www.w3.org/2000/svg",name);
      for (const [key,value] of Object.entries(attrs)) el.setAttribute(key,value);
      return el;
    };
    const graph = svg("svg",{viewBox:"0 0 800 180",preserveAspectRatio:"none",tabindex:0,
      role:"img","aria-label":"历史收盘价，悬停或按左右键查看逐日行情"});
    const closes = days.map(d=>d.close), lo = Math.min(...closes), hi = Math.max(...closes);
    const x = i => i / last * 800;
    const y = i => hi === lo ? 90 : 12 + (hi - closes[i]) / (hi - lo) * 156;
    const guide = svg("line",{y1:0,y2:180,stroke:"#7a95bc","stroke-dasharray":"4 4"});
    for (const level of [12,90,168]) graph.append(svg("line",{x2:800,y1:level,y2:level,stroke:"#e3ebf7"}));
    graph.append(svg("polyline",{points:days.map((_,i)=>x(i)+","+y(i)).join(" "),
      fill:"none",stroke:"#1764cd","stroke-width":2.3,"vector-effect":"non-scaling-stroke"}),guide);
    let index;
    function select(i) {
      index = Math.max(0,Math.min(i,last));
      quote(index);
      guide.setAttribute("x1",x(index));
      guide.setAttribute("x2",x(index));
    }
    select(last);
    graph.onpointermove = graph.onpointerdown = e => {
      const box = graph.getBoundingClientRect();
      select(Math.round((e.clientX-box.left)/box.width*last));
    };
    graph.onpointerleave = () => select(last);
    graph.onkeydown = e => {
      if (["ArrowLeft","ArrowRight"].includes(e.key)) {
        e.preventDefault();
        select(index+(e.key === "ArrowLeft" ? -1 : 1));
      }
    };
    const chart = entry("div","day-chart"), scale = entry("div","scale"), axis = entry("div","spread muted");
    scale.append(entry("span","",format(hi,4)),entry("span","",format(lo,4)));
    chart.append(graph,scale);
    axis.append(entry("span","",days[0].date),entry("span","",days.length+" 条日线"),entry("span","",days[last].date));
    part.append(chart,axis);
    return part;
  }
  function tracking(content, row, run) {
    content.append(prices(row.daily),entry("p","reason",run.source+" · "+
      (row.observed_at ? "采集于 "+runTime(row.observed_at) : "未取得行情时间")+" · 未复权收益仅供核查"));
    const obs = section("每日新增列");
    if (!row.observations.length) obs.append(entry("p","muted","暂无观测记录"));
    else {
      const table = entry("table","observations");
      function line(label,values,head=false) {
        const tr = entry("tr");
        tr.append(entry("th","",label),...values.map(v=>entry(head?"th":"td","",v)));
        table.append(tr);
      }
      line("交易日",row.observations.map(o=>o.trading_date),true);
      for (const [k,label] of Object.entries(columns)) {
        line(label,row.observations.map(o=>k==="pattern_text" ? o[k] ?? "—" : format(o[k])));
      }
      line("缺项",row.observations.map(o=>o.missing_fields.map(k=>Object.hasOwn(columns,k)?columns[k]:k).join("、") || "—"));
      obs.append(table,entry("p","reason","— 表示未提供。1 bp 等于 0.01%。"));
    }
    const news = section("新闻线索");
    if (!row.news.length) news.append(entry("p","muted","本次未附新闻"));
    for (const n of row.news) {
      news.append(entry("p","",n.title),entry("small","",n.source+" · 采集于 "+runTime(n.observed_at)),
        entry("code","news-url",n.url));
    }
    content.append(obs,news);
  }
  function logs(content,row,run) {
    const {model:m,forecast:f} = row;
    const log = section("影子运行 · "+(f ? "未生成预测" : "本轮未附停报记录"),true);
    log.append(entry("p","",runTime(run.as_of)+" · "+run.version+" · "+run.run_id));
    if (f) log.append(entry("p","",(f.slot_end ? "时段截止 "+runTime(f.slot_end)+" · " : "")+
      f.kind+" "+f.reason_codes.join(" · ")));
    for (const issue of row.issues) log.append(entry("p","",issue));
    const diagnosis = section("分层诊断 · 历史收盘收益");
    if (!m) diagnosis.append(entry("p","muted","暂无模型记录"));
    else {
      const fields = entry("div","diagnostics");
      for (const [k,label] of Object.entries(modelFields)) fields.append(metric(label,format(m[k],4)));
      const status = m.status==="degraded" ? "降级" : m.status==="ok" ? "正常" : m.status;
      diagnosis.append(entry("p","",[status,...new Set([m.reason,...m.warnings].filter(Boolean))].join(" · ")),
        fields,entry("p","reason","样本日仅用于估计，不计入影子有效日。未复权数据仅供研究核查。"));
    }
    content.append(log,diagnosis);
    if (run.notices.length) {
      const notes = section("本轮说明");
      for (const msg of run.notices) notes.append(entry("p","",msg));
      content.append(notes);
    }
  }

  function validate(data) {
    const withRun = Object.hasOwn(data,"runtime");
    check(keys(data, ["schema","purpose","batch","topic","as_of","valid_until","companies",...(withRun ? ["runtime"] : [])]));
    check(data.schema === 1 && data.purpose === "candidate_review" && text(data.batch) &&
      text(data.topic) && Array.isArray(data.companies) && data.companies.length);
    const start = Date.parse(data.as_of), stop = Date.parse(data.valid_until);
    check(start <= Date.now() && Date.now() < stop);
    const symbols = new Set();
    for (const c of data.companies) {
      const blocks = ["facts","management","assessment","risks","watch","gaps"];
      check(keys(c, ["symbol","name","category","observation_at","scores","sources",...blocks]));
      check([c.symbol,c.name,c.category].every(text) && !symbols.has(c.symbol) &&
        blocks.every(k => list(c[k])) && c.facts.length && c.assessment.length);
      symbols.add(c.symbol);
      const observed = Date.parse(c.observation_at);
      check(observed <= start && Array.isArray(c.scores) && c.scores.length === labels.length);
      check(c.scores.every(s => keys(s, ["value","reason"]) && text(s.reason) &&
        (s.value === null || (Number.isInteger(s.value) && s.value >= 1 && s.value <= 5))));
      const names = ["id","publisher","title","url","date","seen_at","locator"];
      check(Array.isArray(c.sources) && c.sources.length);
      const used = new Set();
      for (const doc of c.sources) {
        check(keys(doc, [...names,"accepted_at","checked_at","index_url"]) && names.every(n => text(doc[n])) &&
          Date.parse(doc.seen_at) <= Date.parse(doc.checked_at) && Date.parse(doc.checked_at) <= start &&
          Date.parse(doc.seen_at) <= observed &&
          (doc.accepted_at === null ? doc.index_url === null : (text(doc.index_url) &&
            doc.index_url.startsWith("https://") && Date.parse(doc.accepted_at) <= Date.parse(doc.seen_at))) &&
          !used.has(doc.id) && doc.url.startsWith("https://"));
        used.add(doc.id);
      }
    }
    if (withRun) {
      validateRun(data.runtime,symbols);
      check(stamp(data.runtime.as_of).micros >= stamp(data.as_of).micros);
    }
    return stop;
  }

  let timer, until = 0, generation = 0;
  function clear() {
    ++generation;
    clearTimeout(timer);
    until = 0;
    root.hidden = true;
    root.replaceChildren();
    document.querySelector("#topic").textContent = "候选材料";
    document.querySelector("#cutoff").textContent = "等待核对本机版本";
    empty.hidden = false;
  }
  function expire() {
    clearTimeout(timer);
    if (until && Date.now() < until) {
      timer = setTimeout(expire, Math.min(2147483647, until - Date.now()));
    } else clear();
  }
  window.addEventListener("pagehide", clear);
  window.addEventListener("pageshow", expire);
  document.addEventListener("visibilitychange", expire);

  function note(value) {
    const p = entry("p");
    const split = /^\[([^\]]+)\]\s*/u.exec(value);
    if (split) {
      const ref = button("origin",split[1],() => p.dispatchEvent(new CustomEvent(
        "show-source",{bubbles:true,detail:split[1]})));
      ref.title = "在本公司原件索引中定位出处";
      p.append(ref);
    }
    p.append(document.createTextNode(value.slice(split ? split[0].length : 0)));
    return p;
  }
  function block(title, notes, danger) {
    const part = entry("section", danger ? "block caution" : "block");
    part.append(entry("h3","",title));
    if (!notes.length) part.append(entry("p","muted","未取得可核资料"));
    notes.forEach(line => part.append(note(line)));
    return part;
  }
  function metric(name, value) {
    const part = entry("div","metric");
    part.append(entry("span","",name),entry("strong","",value));
    return part;
  }
  function mount(data) {
    const version = generation;
    function isActive() {
      if (version !== generation) return false;
      if (Date.now() < until) return true;
      expire();
      return false;
    }
    const layout = entry("div","layout"), sidebar = entry("aside","panel");
    const header = entry("div","spread"), filter = entry("div","searchbox");
    const search = entry("input","search"), entries = entry("div","entries");
    search.type = "search";
    search.setAttribute("aria-label","查找候选公司");
    search.placeholder = "搜索代码、公司或分组";
    filter.append(search);
    sidebar.append(header,filter,entries);
    const article = entry("article","panel detail-card");
    layout.append(sidebar,article);
    root.append(layout);
    const run = data.runtime;
    const pages = run ? [...groups,"每日跟踪","运行日志"] : groups;
    let current = data.companies[0], group = run ? 4 : 0;
    let weights = {...rank.defaults};
    function showMenu() {
      const needle = search.value.trim().toLowerCase();
      const found = data.companies.filter(c => [c.symbol,c.name,c.category]
        .some(v => v.toLowerCase().includes(needle)));
      header.replaceChildren(entry("h2","","公司候选"),entry("span","muted",found.length + " 家"));
      entries.replaceChildren();
      if (!found.includes(current)) current = found[0];
      for (const category of new Set(found.map(c => c.category))) {
        entries.append(entry("p","bucket",category));
        for (const c of found.filter(c => c.category === category)) {
          const btn = button("company",null,() => {
            current = c;
            showMenu();
            draw();
          });
          const copy = entry("span");
          copy.append(entry("b","",c.symbol),entry("small","",c.name));
          btn.append(copy,entry("span","chev","›"));
          btn.setAttribute("aria-pressed",String(c === current));
          entries.append(btn);
        }
      }
    }
    let listener;
    function draw() {
      listener?.abort();
      listener = new AbortController();
      article.replaceChildren();
      if (!current) {
        article.append(entry("p","placeholder","没有匹配的候选。试试公司代码或清空搜索。"));
        return;
      }
      let jumpBack = null;
      const c = current, top = entry("div","headline");
      const name = entry("h2","name",c.symbol);
      name.append(entry("small","",c.name));
      top.append(name,entry("span","tag",run ? "评分暂定 · 不排名" : "待确认 · 不排名"));
      const intro = entry("div","context");
      intro.append(note(c.assessment[0]));
      const stats = entry("div","metrics-line");
      const tabs = entry("div","switch"), content = entry("section","content");
      article.append(top,intro,stats,tabs,content);
      pages.forEach((label,i) => {
        const tab = button("",label,() => { group = i; jumpBack = null; switchTo(); });
        tabs.append(tab);
      });
      article.addEventListener("show-source", event => {
        const label = event.detail.match(/[A-Za-z]+\d+/u)?.[0];
        const index = c.sources.findIndex(s => s.id === label);
        jumpBack = {group,top:window.scrollY};
        group = 3;
        switchTo();
        const row = content.querySelectorAll(".source")[index];
        (row || content).scrollIntoView({block:"center"});
        if (row) row.classList.add("selected");
      },{signal:listener.signal});
      const scores = Object.fromEntries(rank.keys.map((k,i) => [k,c.scores[i].value]));
      function figures() {
        let r;
        try { r = rank.trial(scores,weights); } catch { r = null; }
        const range = r ? (r.interval ? r.interval.map(x=>x.toFixed(2)).join(" – ") :
          r.total.toFixed(2)) : "—";
        stats.replaceChildren(metric(r && r.interval ? "暂定区间 · 满分 5" : "候选试算 · 满分 5",range),
          metric("已覆盖权重",r ? r.covered.toFixed(1) + "%" : "—"),
          metric("原件索引",c.sources.length + " 条"));
        return r;
      }
      function trial() {
        content.append(entry("p","callout","每项 1–5 分。缺项保留 NA，并以该项最低与最高分给出区间。权重须合计 100%，调整仅对本页候选试算有效。"));
        const controls = entry("div","spread wbar");
        const sum = entry("b");
        sum.setAttribute("aria-live","polite");
        controls.append(sum,button("link","重置权重",() => {
          weights = {...rank.defaults};
          switchTo();
        }));
        content.append(controls);
        const added = [];
        function recalc() {
          const result = figures(), total = Object.values(weights).reduce((a,b)=>a+b,0);
          sum.textContent = result ? "合计 100%" : (Number.isFinite(total) ?
            "当前合计 " + Number(total.toFixed(5)) + "%，请调至 100%" : "请填全六项权重");
          sum.className = result ? "" : "bad";
          added.forEach((el,i) => {
            const v = result?.contributions[rank.keys[i]];
            el.textContent = "贡献 " + (v == null ? "—" : v.toFixed(2));
          });
        }
        rank.keys.forEach((k,i) => {
          const s = c.scores[i], section = entry("div","weight-entry"), row = entry("div","weight-line");
          const cells = entry("div","flex"), a = entry("span","added");
          const label = entry("label","","权重"), box = entry("input");
          box.type = "number";
          box.min = "0"; box.max = "100"; box.step = "any";
          box.value = Number.isFinite(weights[k]) ? String(weights[k]) : "";
          box.setAttribute("aria-label",labels[i]+"权重");
          box.oninput = () => { weights[k] = box.valueAsNumber; recalc(); };
          label.append(box,document.createTextNode("%"));
          added.push(a);
          cells.append(entry("strong","score",s.value == null ? "NA" : s.value+" 分"),label,a);
          row.append(entry("h3","",labels[i]),cells);
          const reason = note(s.reason);
          reason.className = "reason";
          section.append(row,reason);
          content.append(section);
        });
        content.append(entry("p","callout","按设计权重起步。增速和盈利能力需至少五家同类可比公司。壁垒、成熟度、需求契合按证据强度试分，重复使用不能单独证明客户一定无法迁移。Rule of 40 按 T01 试算。四季同比增速加同期经营利润率，以 0、20、40、60 个百分点为上界依次标 1 至 4 分，超过 60 标 5 分。缺项不计总分，试算不影响模型。"));
        recalc();
      }
      function switchTo() {
        intro.hidden = group >= 4;
        if (group < 4) figures();
        Array.from(tabs.children).forEach((tab,i)=>tab.setAttribute("aria-pressed",String(group===i)));
        content.replaceChildren();
        if (group >= 4) {
          const row = run.companies[c.symbol], end = row.daily.at(-1);
          stats.replaceChildren(metric(end ? end.date+" 收盘" : "收盘",format(end?.close,6)),
            metric("影子有效日",run.effective_sessions+" / "+run.required_sessions),
            metric("预测状态",row.forecast ? "未生成" : "无记录"));
          if (group === 4) tracking(content,row,run);
          else logs(content,row,run);
        } else if (group === 0) {
          if (c.assessment.length > 1) content.append(block("研究判断",c.assessment.slice(1)));
          content.append(block("主要风险",c.risks,true),block("未来两季核查",c.watch),
            block("证据缺口",c.gaps,true));
        } else if (group === 1) {
          content.append(block("披露事实与复算",c.facts),block("公司说法",c.management));
        } else if (group === 2) {
          trial();
        } else {
          content.append(entry("p","callout","以下按本次材料的出处编号列示。披露日、申报受理时间与新闻首发分开核对。点选网址后可复制。本页不请求外部网站。"));
          for (const doc of c.sources) {
            const section = entry("div","source");
            section.append(entry("h3","",doc.id + " · " + doc.title),
              entry("p","",doc.publisher + " · " + doc.date),
              entry("p","",doc.locator),entry("p","muted",doc.accepted_at ?
                "申报受理 " + time(doc.accepted_at) + " · 新闻首发时刻未核" : "仅见日期 · 线索，不计入试分"),
              entry("p","muted","查阅 " + time(doc.seen_at) + " · 复核 " + time(doc.checked_at)),
              entry("code","",doc.url));
            if (doc.index_url) section.append(entry("p","muted","受理索引"),entry("code","",doc.index_url));
            content.append(section);
            if (jumpBack) section.append(button("link back","返回引用位置",() => {
              const saved = jumpBack;
              if (!saved) return;
              jumpBack = null;
              group = saved.group;
              switchTo();
              window.scrollTo(0,saved.top);
            }));
          }
        }
      }
      switchTo();
    }
    search.oninput = () => { if (isActive()) { showMenu(); draw(); } };
    showMenu();
    draw();
    if (run && globalThis.ResearchOverview) globalThis.ResearchOverview.mount(root,layout,data,(symbol,i) => {
      if (!isActive()) return;
      search.value = "";
      current = data.companies.find(c => c.symbol === symbol);
      group = i;
      showMenu();
      draw();
      article.scrollIntoView({block:"start"});
    },isActive);
  }

  function accept(raw) {
    clear();
    try {
      const data = JSON.parse(raw);
      until = validate(data);
      document.querySelector("#topic").textContent = data.topic;
      document.querySelector("#cutoff").textContent = "研究封存 " + time(data.as_of) +
        (data.runtime ? "\n运行快照 " + runTime(data.runtime.as_of) : "") +
        "\n试阅截止 " + time(data.valid_until) + " · 交易资格待核";
      mount(data);
      empty.hidden = true;
      root.hidden = false;
      expire();
      return !root.hidden;
    } catch { clear(); return false; }
  }
  globalThis.CandidateDesk = Object.freeze({accept, clear});
})();
