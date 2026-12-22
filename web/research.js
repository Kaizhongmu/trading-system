"use strict";
// Page 1 receives display aliases and units only. Never dereference a filing.
const researchPeriods = (() => {
  const et = new Intl.DateTimeFormat("en-US", {timeZone:"America/New_York", year:"numeric",
    month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit", second:"2-digit",
    hourCycle:"h23", timeZoneName:"shortOffset"});
  const units = new Set(["元","千","万","百万","亿","十亿"]);
  const kinds = new Map([["fact","事实"],["issuer","公司说法"],["third_party","第三方评价"]]);
  const alias = ref => typeof ref === "string" && /^资料 [1-9][0-9]*$/.test(ref) ? ref : "资料待核";
  const currency = code => typeof code === "string" && /^[A-Z]{3}$/.test(code) ? code : "币种待核";
  const percent = n => Number.isFinite(n) ? n + "%" : "缺失";

  function day(value) {
    // Fiscal ends and source dates are calendar dates, not UTC midnights.
    if (typeof value === "string" && /^\d{4}-\d\d-\d\d$/.test(value)) {
      const ms = Date.parse(value);
      if (Number.isFinite(ms) && new Date(ms).toISOString().slice(0,10) === value) return value;
    }
    return "日期待核";
  }
  function stamp(value) {
    const match = typeof value === "string" &&
      /^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d{1,6})?(Z|\+00:00|-0[45]:00)$/.exec(value);
    if (!match) return "时间待核";
    const [, wall, fraction = "", offset] = match;
    const ms = Date.parse(wall + offset);
    if (!Number.isFinite(ms) || new Date(wall+"Z").toISOString().slice(0,19) !== wall) return "时间待核";
    const p = Object.fromEntries(et.formatToParts(ms).map(({type,value}) => [type,value]));
    const date = [p.year,p.month,p.day].join("-");
    const time = [p.hour,p.minute,p.second].join(":");
    if (offset.startsWith("-") && date+"T"+time !== wall) return "时间待核";
    // Include the offset to distinguish the two occurrences of 01:xx in autumn.
    return date+" "+time+fraction+" ET ("+p.timeZoneName+")";
  }
  function amount(n, unit) {
    if (!Number.isFinite(n)) return "缺失";
    return n + (units.has(unit) ? " " + unit : "（单位未核）");
  }
  function quarter(q) {
    const money = field => amount(q[field], q.unit_labels?.[field]);
    return ["财季截至 " + day(q.period_end) + " · " + currency(q.currency), [
      alias(q.source_ref) + " · 披露于 " + stamp(q.disclosed_at),
      ["营收 " + money("revenue"),"增速 " + percent(q.growth_pct),
        "毛利率 " + percent(q.gross_margin_pct),"经营利润率 " + percent(q.operating_margin_pct)].join(" · "),
      ["自由现金流 " + money("free_cash_flow"),"负债 " + money("debt"),"现金 " + money("cash"),
        "股权激励占营收 " + percent(q.sbc_pct)].join(" · ")
    ]];
  }
  function evidence(e) {
    return [alias(e.source_ref), kinds.get(e.kind) ?? "类别待核", e.field,
      "来源日期 " + day(e.source_date), "可用时刻 " + stamp(e.available_at)].join(" · ");
  }
  return Object.freeze({quarter, evidence, alias, stamp, day, currency, amount, percent});
})();
if (typeof module !== "undefined" && module.exports) module.exports = researchPeriods;

globalThis.renderResearch = function renderResearch(view, {node, detail, format}) {
  const $ = s => document.querySelector(s);
  const {keys, preview, defaults} = ResearchRank;
  const names = ["技术壁垒","营收增速","盈利能力","产品成熟度","需求契合","Rule of 40"];
  const palette = ["#275fda","#38a6f7","#17ae92","#e7a331","#8263d8","#df6c79"];
  const articles = new Map(view.articles.map(a => [a.ref,a]));
  const company = new Map(view.companies.map(c => [c.instrument_id,c]));
  const scores = new Map(view.scores.map(s => [s.instrument_id,s]));
  const available = ["ready","degraded"].includes(view.mode);
  const pct = x => Number((x * 100).toFixed(6)) + "%";
  const val = n => n == null ? "缺失" : String(n);
  const hits = (input,...parts) => parts.join(" ").toLowerCase().includes($(input).value.trim().toLowerCase());
  const empty = (id, title, subtitle, icon) => {
    const box = node("div",null,"empty");
    if (icon) box.append($(icon).cloneNode(true));
    box.append(node("strong",title),node("p",subtitle));
    $(id).append(box);
  };
  function tabs(id, labels, refresh) {
    const root = $(id);
    for (const [key,label] of Object.entries(labels)) {
      const button = node("button",label,"tab");
      button.setAttribute("aria-pressed",String(root.childElementCount === 0));
      button.onclick = () => {
        for (const item of root.children) item.setAttribute("aria-pressed", String(item === button));
        refresh(key);
      };
      root.append(button);
    }
  }
  const complete = a => a?.incomplete === false && a.coverage === "complete" && a.missing_fields?.length === 0;
  const verified = a => complete(a) && a.admission === "evidence" && a.evidence_level === "body" &&
    a.time_precision === "exact" && Boolean(a.published_at);
  const status = a => !complete(a) ? "资料不完整 · 仅作线索" :
    verified(a) ? "已核" : a.admission === "lead" ? "线索" : "待核";
  const showArticle = a => {
    let url;
    try { url = new URL(a.source_url); } catch { url = null; }
    const link = node("a",a.publisher + " · 查看原文 ↗");
    if (url?.protocol === "https:" && !url.username && !url.password && !url.port) {
      link.href = url.href; link.rel = "noreferrer noopener"; link.target = "_blank";
    }
    detail(a.translated_title || a.title, [
      ["来源", [a.title,link.href ? link : a.publisher, a.channel]],
      ["发布时间", a.time_precision === "exact" ? format(a.published_at) : "发布时间待核"],
      ["首次观察",format(a.first_seen_at)],["领域",a.domains.join(" · ")],
      ["材料状态",status(a)],
      ...(verified(a) ? [["摘要",a.summary],["事实",a.facts],
        ["原文观点",a.attributed_opinions.map(o => o.speaker + " · " + o.opinion)]] : [])
    ]);
  };
  let filter = "all", group = "ranked";
  const labels = {fact:"事实", opinion:"观点", mixed:"事实与观点", unverified:"待核"};
  for (const d of new Set(view.articles.flatMap(a => a.domains))) $("#domain").add(new Option(d,d));
  function news() {
    $("#articles").replaceChildren();
    const domain = $("#domain").value;
    const data = view.articles.filter(a =>
      (!domain || a.domains.includes(domain)) &&
      (filter === "all" || (filter === "pending" ? !verified(a) :
        verified(a) && [filter,"mixed"].includes(a.claim_type))) &&
      hits("#news-search", a.title, a.translated_title, a.publisher));
    for (const a of data) {
      const item = node("button", null, "story");
      item.append(node("span", a.publisher + " · " + (a.published_at ? format(a.published_at) : "发布时间待核")),
        node("strong", a.translated_title || a.title),
        node("span", [status(a),...(verified(a) ? [labels[a.claim_type]] : []),...a.domains].join(" · ")));
      item.onclick = () => showArticle(a);
      $("#articles").append(item);
    }
    if (!data.length) {
      const filtering = domain || filter !== "all" || $("#news-search").value;
      empty("#articles", filtering ? "没有匹配的条目" : available ? "快照内暂无新闻" : "等待新闻快照",
        filtering ? "试试其他关键词或分类。" : "接入后可按领域筛选，分开查看事实和原文观点。","#news svg");
    }
  }
  const period = {short_term:"短期热度",structural:"长期需求"};
  function trends() {
    $("#trend-list").replaceChildren();
    const key = $("#duration").value;
    const data = view.trends.filter(t => !key || t.duration === key).sort((a,b) => a.rank - b.rank);
    for (const t of data) {
      const title = t.sector + " · " + t.subsector;
      const item = node("button",null,"story");
      item.append(node("span",period[t.duration] + " · " + t.expected_window),
        node("strong",title),node("span",t.logic));
      item.onclick = () => detail(title, [
        ["研判依据",t.logic],["驱动因素",t.drivers],["影响与需求",[t.impact,t.demand_scale]],
        ["时间窗口",[t.window_start + " — " + t.window_end,t.expected_window]],
        ["发生概率 / 置信度", pct(t.probability) + " / " + pct(t.confidence)],
        ["证伪条件",t.falsifiers],["引用新闻",t.article_refs.map(ref => {
          const a = articles.get(ref);
          if (!verified(a)) return "依据未核";
          const b = node("button", a.translated_title || a.title, "link");
          b.onclick = () => showArticle(a);
          return b;
        })]
      ]);
      $("#trend-list").append(item);
    }
    if (!data.length) empty("#trend-list", key ? "该周期暂无研判" : "尚无可展示的研判",
      "每项结论会列出新闻依据、时间窗口和证伪条件。","#trends svg");
  }
  tabs("#news-tabs",{all:"全部",fact:"事实",opinion:"观点",pending:"待核"},k=>{filter=k;news();});
  $("#domain").onchange = news;
  $("#news-search").oninput = news;
  $("#duration").onchange = trends;
  news(); trends();

  let result, changed = false;
  const weightSource = view.scores[0]?.weights;
  const original = keys.map(k => weightSource ? ResearchRank.percent(weightSource[k]) : defaults[k]);
  const controls = keys.map((key,i) => {
    const row = node("div",null,"weight-row"), label = node("label",names[i]);
    row.style.setProperty("--tone",palette[i]);
    const slider = node("input"), number = node("input"), box = node("div",null,"num");
    slider.type = "range"; number.type = "number"; number.id = "w-" + key;
    label.htmlFor = number.id;
    for (const el of [slider,number]) {
      el.setAttribute("aria-label", names[i]+"权重百分比");
      el.min = "0"; el.max = "100"; el.value = original[i];
    }
    slider.step = "1"; number.step = "any";
    box.append(number,node("span","%"));
    row.append(label,slider,box);
    $("#controls").append(row);
    slider.oninput = () => {number.value = slider.value; adjust();};
    number.oninput = adjust;
    return {row,slider,number};
  });
  function adjust() {
    const weights = {}, stops = [];
    let total = 0, bad = false;
    controls.forEach(({row, slider, number},i) => {
      const n = number.valueAsNumber;
      const valid = Number.isFinite(n) && n >= 0 && n <= 100;
      if (!valid) bad = true;
      const size = valid ? n : 0;
      slider.value = size;
      row.style.setProperty("--portion", size + "%");
      stops.push(palette[i] + " " + total + "% " + (total+size) + "%");
      weights[keys[i]] = n;
      total += size;
    });
    const modified = keys.some((k,i) => weights[k] !== original[i]);
    let error = false;
    try {
      result = modified ? preview(view.scores, weights) : ResearchRank.effective(view.scores);
      changed = modified;
    } catch { error = true; }
    $(".weights").classList.toggle("invalid", error);
    $(".ring").style.background = error ? "#f5deba" : "conic-gradient("+stops.join(",")+")";
    const rounded = Number(total.toFixed(4));
    $("#total").textContent = bad || (error && rounded === 100) ? "待核" : rounded + "%";
    $("#state").textContent = error ? "预览暂停" : changed ? "本地预览" : weightSource ? "正式权重" : "设计起点";
    $("#message").textContent = error ? (bad ? "请填写 0 到 100 之间的百分比。" : "合计须为 100%，下表保留上次有效结果。") :
      changed ? "仅重排完整评分，原始分数不变。" : "调整仅用于预览，不改变正式排名。";
    companies();
  }
  $("#reset").onclick = () => { controls.forEach((c,i) => c.number.value = original[i]); adjust(); };
  function companyDetail(c,score,row) {
    const {quarter, evidence, stamp, day, alias, currency} = researchPeriods;
    const v = c.valuation;
    const a = c.analyst_snapshot;
    const t = c.transmission;
    const links = {supply_chain:"供应链",customer:"客户",competitor:"竞品",
      regulation:"监管",technology_bottleneck:"技术瓶颈"};
    const data = [
      ["研究截止",stamp(c.research_as_of)],
      ["研究结论",c.conclusion],["产品与壁垒",[val(c.product_route),val(c.barriers)]],
      ...(t ? [["传导关系",[links[t.link],t.mechanism,...t.evidence_refs.map(alias)]]] : []),
      ["竞品对照",[val(c.incumbent_comparison),val(c.native_comparison)]],
      [changed ? "预览贡献与评分依据" : "贡献与评分依据",keys.map((k,i) =>
        names[i] + "　" + val(score.scores[k]) + " / 5　贡献 " + val(row.contributions[k]) +
        "　" + score.rationales[k])],
      ["权重覆盖",row.covered + "%　" + row.missing.map(k => names[keys.indexOf(k)]).join("、")],
      ...(c.quarters.length ? c.quarters.map(quarter) : [["季度数据","暂无已核季度资料"]]),
      ["估值 · " + v.as_of,["PS " + val(v.ps) + "　PE " + val(v.pe) + "　PEG " + val(v.peg) +
        "　Rule of 40 (%) " + val(v.rule40_pct),val(v.peer_comparison)]],
      ["分析师",a ? [day(a.as_of),val(a.mean_target) + " " + currency(a.currency),alias(a.rating_distribution_ref)] : null],
      ["指引与实际偏差历史",alias(c.guidance_history_ref)],
      ["机构持仓变动",["13F 是季末快照，申报期限为季末后 45 天。实际披露日见下方，持仓可能已变。",
        ...c.institutional_holdings.map(h => day(h.quarter_end) + " · 披露于 " + stamp(h.disclosed_at) + " · " + alias(h.change_ref))]],
      ["高管交易",c.insider_transaction_refs.map(i => ({"10b5-1":"计划内","outside":"计划外","unknown":"未核"}[i.plan]) + " · " + alias(i.source_ref))],
      ["看多依据",c.bull_case_refs.map(alias)],["看空依据",c.bear_case_refs.map(alias)],
      ["风险与验证",c.risks.map(r => [r.risk,r.check_metric,r.threshold,"未来 "+r.horizon_quarters+" 季度",r.invalidation].join(" · "))],
      ["失效条件",c.failure_conditions],
      ["资料出处",c.evidence.map(evidence)]
    ];
    if (c.missing_fields.length) data.push(["资料缺口",c.missing_fields]);
    detail(c.company_name,data);
  }
  function companies() {
    $("#ranking-mode").textContent = changed ? "权重预览" : "";
    $("#ranking-mode").className = changed ? "pill" : "";
    const root = $("#company-list"), wrap = node("div",null,"table-wrap");
    const table = node("table",null,"data-table");
    table.setAttribute("aria-label","公司评分");
    const head = table.createTHead().insertRow();
    for (const field of [changed?"预览名次":"排名","公司","主分类",...names,"加权分"])
      head.append(node("th",field));
    const rows = table.createTBody();
    let data = result?.[group] || [];
    if (!changed && group === "ranked") data = [...data].sort((a,b) =>
      a.rank - b.rank || (a.instrument_id < b.instrument_id ? -1 : a.instrument_id > b.instrument_id ? 1 : 0));
    for (const row of data) {
      const c = company.get(row.instrument_id), score = scores.get(row.instrument_id);
      if (!c || !hits("#company-search", c.company_name,c.symbol)) continue;
      const tr = rows.insertRow(), rank = changed ? row.rank : score.rank;
      tr.insertCell().textContent = rank == null ? "—" : rank;
      const link = node("button",[c.symbol,c.company_name,c.trading_status === "halted" ? "停牌" : ""].join(" "), "link");
      link.onclick = () => companyDetail(c,score,row);
      tr.insertCell().append(link);
      tr.insertCell().textContent = c.primary_category_id;
      for (const k of keys) tr.insertCell().textContent = score.scores[k] ?? "NA";
      tr.insertCell().textContent = row.interval ? row.interval.map(v=>v.toFixed(2)).join(" – ") : row.total.toFixed(2);
    }
    wrap.append(table); root.replaceChildren(wrap);
    if (!rows.rows.length) empty("#company-list", $("#company-search").value ? "未找到匹配的公司" :
      ({ranked:available ? "暂无完整评分" : "等待正式名单与评分",provisional:"暂无暂定评分",start:"暂无关联公司"})[group],
      ({ranked:"完整评分参与排序。点击公司可查看各项贡献与依据。",provisional:"缺项时仅显示可能区间，不参与正式排名。",start:"关联公司单列展示，不计入正式排名。"})[group]);
  }
  tabs("#company-tabs",{ranked:"正式名单",provisional:"暂定",start:"关联 · start"},k=>{group=k;companies();});
  $("#company-search").oninput = companies;
  adjust();
};
