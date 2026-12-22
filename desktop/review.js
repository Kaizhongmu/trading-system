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
  function validate(data) {
    check(keys(data, ["schema","purpose","batch","topic","as_of","valid_until","companies"]));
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
    return stop;
  }

  let timer, until = 0;
  function clear() {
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
    let current = data.companies[0], group = 0;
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
      top.append(name,entry("span","tag","待确认 · 不排名"));
      const intro = entry("div","context");
      intro.append(note(c.assessment[0]));
      const stats = entry("div","metrics-line");
      const tabs = entry("div","switch"), content = entry("section","content");
      article.append(top,intro,stats,tabs,content);
      groups.forEach((label,i) => {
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
        content.append(entry("p","callout","按设计权重起步。增速和盈利能力需至少五家同类可比公司。壁垒、成熟度、需求契合按证据强度试分，重复使用不能单独证明客户一定无法迁移。Rule of 40 按待批 T01 试算。四季同比增速加同期经营利润率，以 0、20、40、60 个百分点为上界依次标 1 至 4 分，超过 60 标 5 分。所有分项仍待确认。"));
        recalc();
      }
      function switchTo() {
        figures();
        Array.from(tabs.children).forEach((tab,i)=>tab.setAttribute("aria-pressed",String(group===i)));
        content.replaceChildren();
        if (group === 0) {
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
    search.oninput = () => { showMenu(); draw(); };
    showMenu();
    draw();
  }

  function accept(raw) {
    clear();
    try {
      const data = JSON.parse(raw);
      until = validate(data);
      document.querySelector("#topic").textContent = data.topic;
      document.querySelector("#cutoff").textContent = "材料封存 " + time(data.as_of) +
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
