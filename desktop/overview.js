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

  function mount(root, layout, data, openCompany, isActive = () => true) {
    const run = data.runtime;
    if (!run) return;
    const nav = node("nav","nav"), view = node("section","view");
    nav.setAttribute("aria-label","本机研究快照");
    const titles = ["研究总览","每日跟踪表","停报记录","公司详情"];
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
