"use strict";
// Use only the projection from the same /api/desk response. No writes or second polling loop.
window.AgentFlow = (() => {
  const root = document.getElementById("agentFlow");
  const roles = [
    ["研究", ["agent1", "agent2", "agent3", "check"]],
    ["计算", ["part1", "market", "part2", "evaluation"]],
    ["学习", ["learning", "training", "review"]],
    ["调度", ["controller", "communicate"]]
  ];
  const clock = new Intl.DateTimeFormat("zh-CN", {timeZone:"America/New_York", hourCycle:"h23",
    month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit", second:"2-digit"});
  const time = t => Number.isFinite(Date.parse(t)) ? clock.format(new Date(t)) : "未观察";
  const key = f => JSON.stringify([f.mode, f.run, f.symbol, f.selection_revision, f.day, f.current]);
  const states = new Set(["unobserved","waiting","queued","running","review","delivered","blocked","closed","scheduled","unwired"]);
  const known = (t, at) => t == null || Date.parse(t) <= at;
  function bound(d, current) {
    const f = d.agent_flow, at = Date.parse(d.as_of);
    if (!f || f.version !== "agent-flow/1" || !Number.isFinite(at)
        || f.mode !== d.mode || f.symbol !== (d.selection?.symbol ?? null)
        || f.day !== d.day || f.as_of !== d.as_of || f.run !== (d.study_key ?? null)
        || f.selection_revision !== (d.selection_revision ?? null) || current !== f.current
        || (d.mode === "replay" && (current || !f.run)) || !known(f.updated_at, at)
        || !Array.isArray(f.nodes) || !Array.isArray(f.events) || !Array.isArray(f.edges)) return false;
    const ids = new Set(f.nodes.map(n => n.id));
    const scoped = n => (n.scope === "全局" || n.scope === f.symbol) && known(n.at, at);
    return ids.size === f.nodes.length && ids.size > 0
      && f.nodes.every(n => scoped(n) && states.has(n.state)
         && known(n.started_at, at) && known(n.ended_at, at)
         && (n.state !== "running" || (current && n.started_at && !n.ended_at
            && Date.parse(f.expires_at) > at)))
      && f.events.every(e => ids.has(e.node) && e.at && scoped(e))
      && f.edges.every(e => ids.has(e.from) && ids.has(e.to) && known(e.at, at)
         && (e.state !== "delivered" || (e.at && e.version)));
  }

  let frame = null, identity = "", picked = "", folded = false, expanded = false;
  let expiry = null, received = 0, leaseMs = 0, stamp = "", workspace = "", prior = "";
  function el(parent, tag, text, cls) {
    const x = document.createElement(tag);
    if (text != null) x.textContent = text;
    if (cls) x.className = cls;
    parent.append(x);
    return x;
  }
  function action(parent, label, id, onClick, cls) {
    const b = el(parent, "button", label, cls);
    b.type = "button"; b.dataset.flowAction = id; b.onclick = onClick;
    return b;
  }
  function select(id) {
    picked = id; expanded = true; folded = false;
    render();
  }
  function facts(parent, values) {
    const dl = el(parent, "dl");
    for (const [name, value] of values) {
      el(dl, "dt", name);
      el(dl, "dd", value ?? "未观察");
    }
  }
  function inspect(parent, f) {
    const nodes = new Map(f.nodes.map(n => [n.id, n]));
    const edges = new Map(f.edges.map(e => [e.from + ">" + e.to, e]));
    if (!nodes.has(picked) && !edges.has(picked)) picked = f.events[0]?.node || "agent3";
    const layout = el(parent, "div", null, "af-detail");
    const map = el(layout, "div", null, "af-map");
    for (const [label, group] of roles) {
      const lane = el(map, "div", null, "af-lane");
      el(lane, "strong", label);
      for (const id of group) {
        const n = nodes.get(id);
        if (!n) continue;
        const b = action(lane, null, "node-" + id, () => select(id), "af-node");
        b.dataset.node = id; b.dataset.state = n.state;
        b.setAttribute("aria-pressed", String(id === picked));
        el(b, "b", n.label); el(b, "span", n.state_label);
      }
    }
    const detail = el(layout, "div", null, "af-receipt");
    const n = nodes.get(picked), e = edges.get(picked);
    if (n) {
      el(detail, "strong", n.label + " · " + n.state_label);
      facts(detail, [
        ["范围", n.scope], ["职责", n.role], ["Skill", n.skill ?? "未指定"],
        ["上游版本", n.input], ["输出标识", n.output], ["回执时间", time(n.at)],
        ["开始 / 结束", time(n.started_at) + " / " + time(n.ended_at)],
        ["耗时", Number.isFinite(n.duration_ms) ? n.duration_ms + " ms" : null],
        ["下一步", n.waiting], ["阻塞原因", n.reason ?? "未记录"]
      ]);
    } else if (e) {
      el(detail, "strong", "交接 · " + e.state_label);
      facts(detail, [["生产者", nodes.get(e.from).label], ["消费者", nodes.get(e.to).label],
        ["交接版本", e.version], ["回执时间", time(e.at)], ["审核结果", e.review]]);
    }
    const link = el(detail, "a", "查看此环境的运行记录 →");
    link.href = "#log";
    const routes = el(map, "div", null, "af-routes");
    el(routes, "strong", "交接记录");
    for (const [id, edge] of edges) {
      const label = nodes.get(edge.from).label + " → " + nodes.get(edge.to).label;
      const b = action(routes, label, "edge-" + id, () => select(id), "af-edge");
      b.dataset.edge = id; b.dataset.state = edge.state;
      b.setAttribute("aria-pressed", String(id === picked));
      el(b, "span", edge.state_label);
    }
  }

  function render() {
    const f = frame;
    if (!f) return;
    const focus = document.activeElement?.dataset.flowAction;
    const panel = document.createDocumentFragment();
    const bar = el(panel, "div", null, "af-bar");
    el(bar, "strong", "Agent 实况", "af-title");
    el(bar, "span", (f.symbol || "全局") + " · " + f.mode_label, "af-mode");
    const latest = f.events[0];
    const summary = folded && latest ? latest.text + (latest.scope === "全局" ? " · 全局" : "") : f.headline;
    const headline = el(bar, "span", summary, "af-headline");
    headline.setAttribute("role","status");
    el(bar, "span", f.updated_at ? "更新 " + time(f.updated_at) + " ET" : "尚无回执", "af-time");
    const toggle = action(bar, expanded ? "关闭详情" : "流程详情", "details", () => {
      expanded = !expanded; folded = false; render();
    }, "af-toggle");
    toggle.setAttribute("aria-expanded", String(expanded));
    const fold = action(bar, folded ? "展开" : "收起", "fold", () => {
      folded = !folded; expanded = false; render();
    }, "af-fold");
    fold.setAttribute("aria-expanded", String(!folded));
    if (!folded) {
      if (latest) {
        const events = el(panel, "ol", null, "af-events");
        for (const [i, event] of f.events.slice(0, expanded ? 5 : 3).entries()) {
          const item = el(events, "li");
          const b = action(item, null, "event-" + i, () => select(event.node));
          b.dataset.event = event.node; b.dataset.state = event.state;
          const at = time(event.at);
          el(b, "time", at.slice(-8)).dateTime = event.at;
          el(b, "span", event.text + (event.scope === "全局" ? " · 全局" : ""));
          b.title = at + " ET · " + (event.version || "版本未记录");
        }
      }
      if (f.hint) el(panel, "div", f.hint, "af-hint");
      if (expanded) inspect(panel, f);
    }
    root.replaceChildren(panel);
    root.hidden = false;
    root.dataset.symbol = f.symbol || ""; root.dataset.mode = f.mode; root.dataset.day = f.day;
    root.dataset.status = f.current ? "current" : "history";
    if (focus) {
      const target = [...root.querySelectorAll("button")].find(b => b.dataset.flowAction === focus);
      target?.focus({preventScroll:true});
    }
  }

  function clear() {
    clearTimeout(expiry);
    root.hidden = true;
    root.replaceChildren();
    frame = null; prior = "";
    for (const k of ["symbol","day","mode","status"]) delete root.dataset[k];
  }
  function unavailable(reason = "连接中断") {
    clear();
    root.hidden = false; root.dataset.status = "offline";
    const bar = el(root, "div", null, "af-bar");
    el(bar, "strong", "Agent 实况", "af-title");
    el(bar, "span", reason, "af-headline").setAttribute("role", "status");
    if (stamp) el(bar, "span", "最后确认 " + stamp, "af-time");
  }
  function begin(reset = false) {
    if (reset) { stamp = ""; identity = ""; picked = ""; }
    clear();
  }
  function show(d, current) {
    if (navigator.onLine === false) return unavailable();
    try {
      if (!bound(d, current)) {
        stamp = "";
        unavailable(d.agent_flow ? "实况范围未核实" : "实况未接线");
        return;
      }
      const f = d.agent_flow, scope = key(f);
      if (scope !== identity || workspace !== d.token) {
        picked = ""; stamp = ""; prior = "";
        identity = scope; workspace = d.token;
      }
      const now = Date.now(), at = Date.parse(f.as_of);
      const age = d.mode === "local" ? now - at : 0;
      const limit = f.expires_at ? Math.min(Date.parse(f.expires_at) - at, 45000) : 45000;
      if (current && !(age >= 0 && age < limit)) return unavailable("状态已过期");
      clearTimeout(expiry);
      received = now; leaseMs = limit - age;
      if (current) expiry = setTimeout(() => unavailable("状态已过期"), limit - age);
      stamp = (f.symbol || "全局") + " · " + f.mode_label + " · " + time(f.as_of) + " ET";
      const fingerprint = JSON.stringify({...f, as_of:undefined});
      frame = f;
      if (prior !== fingerprint) render();
      prior = fingerprint;
    } catch {
      stamp = "";
      unavailable("实况无法核实");
    }
  }
  window.addEventListener("offline", () => { if (frame?.current) unavailable(); });
  window.addEventListener("pagehide", () => begin(true));
  document.addEventListener("visibilitychange", () => {
    if (frame?.current && (Date.now() < received || Date.now() - received >= leaseMs))
      unavailable("状态已过期");
  });
  return {show, begin, unavailable};
})();
