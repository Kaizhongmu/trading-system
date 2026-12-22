/* Page 2 reads a projected view only. The original ranking is immutable here. */
(() => {
  "use strict";

  const groups = [
    ["ranked", "正式排名", "等待已核准的公司名单与评分。"],
    ["provisional", "暂定评分", "有缺项的公司单列区间、缺项和已覆盖权重。"],
    ["start", "关联附表 · start", "名单外强相关公司单独跟踪，不参与正式排名。"]
  ];
  const scoreLabels = {
    barrier: "技术壁垒", growth: "增速", profitability: "盈利能力",
    maturity: "成熟度", demand_fit: "需求契合", rule40: "Rule of 40"
  };
  const credibility = {
    official: "公告 / SEC", media: "主流媒体",
    first_party_social: "本人账号", secondary: "二手转述"
  };
  const fields = [
    ["volume_ratio", "量比", "×"], ["return_bps", "涨跌", " bps"],
    ["gap_bps", "跳空", " bps"], ["open_position", "开盘位置", ""],
    ["close_position", "收盘位置", ""], ["after_hours_bps", "盘后", " bps"],
    ["ma_distance_sigma", "均线距离", "σ"], ["pattern_text", "K 线形态", ""]
  ];
  const names = new Map([...Object.entries(scoreLabels), ...fields.map(([k, v]) => [k, v])]);
  const clock = new Intl.DateTimeFormat("zh-CN", {
    year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
    hourCycle: "h23", timeZone: "America/New_York"
  });

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = String(text);
    return node;
  }

  function time(value) {
    const epoch = Date.parse(value);
    return Number.isFinite(epoch) ? clock.format(epoch) + " ET" : "时间待核";
  }

  function sourceLink(value) {
    if (!value) return null;
    let url;
    try { url = new URL(value); } catch { return null; }
    if (url.protocol !== "https:" || url.username || url.password || url.port) return null;
    const link = el("a", "", "查看来源");
    link.href = url.href;
    link.target = "_blank";
    link.rel = "noreferrer noopener";
    return link;
  }

  function metric(value, unit = "") {
    return Number.isFinite(value) ? value + unit : "—";
  }

  function missing(box, keys) {
    if (keys?.length) {
      box.append(el("p", "daily-gap", "缺项　" + keys.map(key => names.get(key) || key).join("、")));
    }
  }

  function section(title) {
    const box = el("section", "daily-section");
    box.append(el("h3", "", title));
    return box;
  }

  function grid(labels, title) {
    const wrap = el("div", "table-wrap");
    const table = el("table", "data-table");
    table.setAttribute("aria-label", title);
    const head = table.createTHead().insertRow();
    for (const label of labels) {
      const th = el("th", "", label);
      th.scope = "col";
      head.append(th);
    }
    wrap.append(table);
    return [wrap, table.createTBody()];
  }

  function scoreValue(score) {
    if (!score) return "待核";
    const range = score.provisional_interval;
    return score.provisional
      ? (range ? metric(range.lower) + " – " + metric(range.upper) : "暂定")
      : metric(score.total);
  }

  function originalScore(score) {
    const box = section("原始评分");
    if (!score) {
      box.append(el("p", "muted", "未取得已生效的评分。"));
      return box;
    }
    const labels = Object.keys(scoreLabels);
    const [wrap, body] = grid(["项目", ...Object.values(scoreLabels)], "评分与正式权重");
    const percent = new Intl.NumberFormat("zh-CN", {style: "percent", maximumFractionDigits: 6});
    for (const [key, name] of [["scores", "分值"], ["weights", "权重"], ["contributions", "贡献"]]) {
      const tr = body.insertRow();
      tr.append(el("th", "", name));
      for (const field of labels) {
        const value = score[key][field];
        tr.append(el("td", "", key === "weights" ? percent.format(value) : metric(value)));
      }
    }
    box.append(wrap, el("p", "muted", [
      score.provisional ? "暂定区间 " + scoreValue(score) : "总分 " + scoreValue(score),
      "权重覆盖 " + percent.format(score.covered_weight), "生效日 " + score.effective_session,
      "评分版本 " + score.score_version, "权重版本 " + score.weight_version
    ].join(" · ")));
    missing(box, score.missing_fields);
    return box;
  }

  function newsBox(update, sources) {
    const box = section("新闻依据与影响方向");
    if (!update.news.length) box.append(el("p", "muted", "本次记录没有列出新闻。"));
    for (const entry of update.news) {
      const article = sources.get(entry.article_ref);
      const item = el("article", "daily-item");
      item.append(el("strong", "", article?.translated_title || article?.title || "待核来源"));
      if (article) {
        const published = article.time_precision === "exact" && article.published_at
          ? "发布于 " + time(article.published_at) : "发布时间待核 · 首次观察 " + time(article.first_seen_at);
        const meta = el("p", "muted", [credibility[entry.credibility], article.publisher,
          article.channel, published].join(" · "));
        const link = sourceLink(article.source_url);
        if (link) meta.append(" · ", link);
        item.append(meta);
      }
      if (article?.incomplete !== false || article.coverage !== "complete" || article.missing_fields?.length !== 0) {
        item.append(el("p", "daily-gap", "资料不完整 · 仅作线索 · 未判方向"));
      } else if (article.admission === "evidence" && article.evidence_level === "body" &&
          article.time_precision === "exact" && article.published_at && Number.isFinite(entry.direction)) {
        item.append(el("p", "", "方向分 " + entry.direction + "　" + entry.reason));
      } else {
        item.append(el("p", "muted", "未判方向"));
      }
      box.append(item);
    }
    return box;
  }

  function observationBox(days) {
    const box = section("近两个交易日的观测事实");
    const [wrap, body] = grid(["交易日", ...fields.map(([, label]) => label)], "每日交易观测");
    for (const day of days) {
      const tr = body.insertRow();
      tr.append(el("th", "", day.trading_date));
      for (const [key, , unit] of fields) {
        tr.append(el("td", "", key === "pattern_text" ? day[key] ?? "—" : metric(day[key], unit)));
      }
    }
    box.append(wrap);
    if (days.length < 2) box.append(el("p", "daily-gap", "未取得完整的两日观测。"));
    for (const day of days) {
      if (!day.missing_fields.length) continue;
      const gap = el("div", "daily-item", day.trading_date);
      missing(gap, day.missing_fields);
      box.append(gap);
    }
    return box;
  }

  function inferences(title, entries) {
    const box = section(title);
    if (!entries.length) box.append(el("p", "muted", "暂无可用判断。"));
    for (const {explanation, confidence} of entries) {
      box.append(el("p", "", explanation), el("p", "muted", "置信度 " + metric(confidence)));
    }
    return box;
  }

  function historyBox(history) {
    const box = section("历史契合");
    const n = history.sample_count;
    box.append(el("p", "muted", "历史样本 " + n + " 个"));
    if (n === 0 || history.mode === "none") {
      box.append(el("p", "", "未作推断"));
    } else if (n < 3) {
      box.append(el("p", "daily-gap", "仅作弱参考"));
      if (history.summary) box.append(el("p", "", history.summary));
    } else {
      box.append(el("p", "", history.summary), el("p", "muted", "置信度 " + metric(history.confidence)));
    }
    return box;
  }

  function alerts(checks) {
    const box = section("论点失效检查");
    const states = {clear: "未触发", triggered: "已触发 · 申请重评", unknown: "待核"};
    if (!checks.length) box.append(el("p", "muted", "暂无核查记录。"));
    for (const check of checks) {
      const fired = check.state === "triggered";
      box.append(el("p", fired ? "daily-gap" : "", check.condition_ref + " · " + states[check.state]));
      if (fired) {
        box.append(el("p", "muted", "报警" + (check.alert_ref ?? "待核") + " · 重评" + (check.reassessment_request_ref ?? "待核")));
      }
    }
    return box;
  }

  function details(row, sources) {
    const {score, update, days} = row;
    const box = el("div", "daily-details");
    box.append(originalScore(score));
    if (!update) {
      box.append(el("p", "daily-gap", "尚未收到对应的跟踪记录。"));
      return box;
    }
    box.append(el("p", "muted", "信息截止 " + time(update.as_of)), newsBox(update, sources));
    if (update.upcoming_refs?.length) {
      box.append(el("p", "", "待关注　" + update.upcoming_refs.join("、")));
    }
    box.append(observationBox(days));
    const split = el("div", "daily-analysis");
    split.append(inferences("新闻与市场结构", update.market_structure ? [update.market_structure] : []),
      inferences("基于观测的推断", update.observed_inferences), historyBox(update.historical_match));
    box.append(split, alerts(update.invalidation_checks));
    missing(box, update.missing_fields);
    return box;
  }

  function grouped(view) {
    const rows = {ranked: [], provisional: [], start: []};
    const scores = new Map(view.scores.map(row => [row.instrument_id, row]));
    const updates = new Map(view.observations.map(row => [row.instrument_id, row]));
    for (const company of view.companies) {
      if (!["regular", "start"].includes(company.membership)) continue;
      const id = company.instrument_id;
      const score = scores.get(id);
      const group = company.membership === "start" ? "start" :
        (score && !score.provisional && Number.isInteger(score.rank) ? "ranked" : "provisional");
      const update = updates.get(id);
      const days = [...(update?.observations || [])].sort((a, b) => b.trading_date.localeCompare(a.trading_date));
      rows[group].push({company, score, update, days});
    }
    rows.ranked.sort((a, b) => a.score.rank - b.score.rank ||
      (a.company.instrument_id < b.company.instrument_id ? -1 :
        a.company.instrument_id > b.company.instrument_id ? 1 : 0));
    return rows;
  }

  function appendRow(body, row, group, sources) {
    const {company, score, update, days} = row;
    const line = body.insertRow();
    line.className = "daily-line";
    line.append(el("td", "", group === "ranked" ? score.rank : "—"));
    const name = line.insertCell();
    const toggle = el("button", "daily-toggle", company.symbol);
    toggle.type = "button";
    toggle.setAttribute("aria-expanded", "false");
    name.append(toggle, el("div", "muted", company.company_name));
    if (company.trading_status === "halted") name.append(el("span", "pill", "停牌"));
    const checks = update?.invalidation_checks || [];
    const status = checks.some(c => c.state === "triggered") ? "申请重评" :
      (checks.length && checks.every(c => c.state === "clear") ? "未触发" : "待核");
    line.append(el("td", "", company.primary_category_id), el("td", "", scoreValue(score)),
      el("td", "", metric(update?.news.length, " 条")), el("td", "", days[0]?.trading_date ?? "—"),
      el("td", "", metric(days[0]?.return_bps, " bps")), el("td", "", metric(days[0]?.volume_ratio, "×")),
      el("td", "", metric(update?.historical_match.sample_count, " 个")),
      el("td", status === "申请重评" ? "daily-gap" : "", status));
    let expanded;
    line.addEventListener("click", () => {
      if (!expanded) {
        expanded = el("tr", "daily-more");
        const cell = expanded.insertCell();
        cell.colSpan = line.cells.length;
        cell.append(details(row, sources));
        line.after(expanded);
      } else {
        expanded.remove();
        expanded = null;
      }
      toggle.setAttribute("aria-expanded", String(Boolean(expanded)));
    });
  }

  globalThis.renderDaily = function renderDaily(view, root) {
    root.replaceChildren();
    const active = view?.page === "page_2" && ["ready", "degraded"].includes(view.mode);
    const rows = active ? grouped(view) : null;
    const sources = new Map(active ? view.articles.map(article => [article.ref, article]) : []);
    const panel = el("section", "panel daily");
    const header = el("div", "panel-head");
    const tabs = el("div", "tabs");
    tabs.setAttribute("role", "tablist");
    tabs.setAttribute("aria-label", "名单分组");
    const search = el("input", "search");
    search.type = "search";
    search.placeholder = "搜索公司或股票代码";
    search.setAttribute("aria-label", search.placeholder);
    const [wrap, body] = grid(["排名", "公司", "主分类", "原评分", "新闻", "观测日",
      "涨跌", "量比", "历史样本", "论点检查"], "公司每日跟踪");
    const content = el("div", "daily-content");
    content.setAttribute("role", "tabpanel");
    const empty = el("div", "empty");
    empty.setAttribute("role", "status");
    const hint = el("p", "muted daily-hint");
    header.append(tabs, search);
    panel.append(header, content);
    root.append(panel);
    let selected = 0;

    function refresh() {
      const [group, label, note] = groups[selected];
      const query = search.value.trim().toLowerCase();
      const matches = (rows?.[group] || []).filter(({company}) =>
        [company.symbol, company.company_name].some(text => text?.toLowerCase().includes(query)));
      content.setAttribute("aria-label", label);
      body.replaceChildren();
      for (const record of matches) appendRow(body, record, group, sources);
      for (let i = 0; i < groups.length; i++) {
        tabs.children[i].setAttribute("aria-selected", String(i === selected));
        tabs.children[i].tabIndex = i === selected ? 0 : -1;
      }
      content.replaceChildren(wrap);
      if (!matches.length) {
        const title = !active ? (view?.mode === "stale" ? "跟踪记录已过期" : "等待每日跟踪数据")
          : (query ? "本组没有匹配的公司" : "本组暂无记录");
        const message = active && query ? "请检查名称或代码，或切换名单分组。" :
          (active && selected === 0 ? "当前快照没有正式排名。" : note);
        empty.replaceChildren(el("strong", "", title), el("p", "", message));
        content.append(empty);
      } else {
        hint.textContent = "共 " + matches.length + " 家 · 点击公司行查看新闻、两日观测与推断。";
        content.append(hint);
      }
    }

    for (const [i, [group, label]] of groups.entries()) {
      const button = el("button", "tab", label + (active ? " " + rows[group].length : ""));
      button.type = "button";
      button.setAttribute("role", "tab");
      button.addEventListener("click", () => { selected = i; refresh(); });
      button.addEventListener("keydown", event => {
        const last = groups.length - 1;
        const move = {ArrowLeft: i ? i - 1 : last, ArrowRight: i < last ? i + 1 : 0, Home: 0, End: last};
        if (!Object.hasOwn(move, event.key)) return;
        event.preventDefault();
        tabs.children[move[event.key]].focus();
        tabs.children[move[event.key]].click();
      });
      tabs.append(button);
    }
    search.addEventListener("input", refresh);
    refresh();
  };
})();
