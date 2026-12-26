"use strict";
// The dated archive is a separate read model. Source references can be
// followed without changing the live selection or passing old facts to Agent 3.
function reportItem(a){
  const header=a.article_ref?a.article_ref+" · ":"";
  const info=box("block",p([a.publisher,a.channel,tr(a.coverage),a.method].filter(Boolean).join(" · "),"note"),
    p("首次可知 "+local(a.first_knowable_at)+" ET　·　登记 "+local(a.registered_at)+" ET","note"));
  if(a.facts?.length)info.append(node("h4","可核对的报道事实"),view(a.facts));
  if(a.attributed_opinions?.length)info.append(node("h4","原文观点与归属"),
    ...a.attributed_opinions.map(o=>typeof o==="string"?p(o):p(o.speaker+"　"+o.opinion)));
  if(!a.facts?.length&&!a.attributed_opinions?.length)info.append(p("仅供核对原登记，未提供可引用的正文依据。","note"));
  const link=referenceLink(a.reference);
  if(link)info.append(link);
  info.append(details("时间、版本与使用范围",view({首发:a.published_at,首见:a.first_seen_at||a.observed_at,
    本机收件:a.transport_at,原始记录:a.ref,原文版本:a.revision,限制:a.limitations,状态:a.status})));
  return details(header+a.title,info,a.publisher+" · "+local(a.first_knowable_at||a.observed_at));
}
function trendHistory(r){
  const h=r.history;
  if(!h||mode)return box("");
  if(!h.directions.length&&!h.items.length)return h.gaps.length?gaps(h.gaps):box("");
  const source=new Map(h.items.map(a=>[a.ref,a]));
  const out=panel("历史方向与报道依据",p("来自已登记的历史研究，保留当时的判断和窗口。未纳入本期事件、评分或预测。","note"));
  const controls=box("row"),body=box("block");
  const render=id=>{
    const t=h.directions.find(x=>x.ref===id);
    if(!t)return;
    const refs=t.source_refs.map(key=>source.get(key)).filter(Boolean);
    body.replaceChildren(box("row",node("h4",t.category),pill(t.selected?"当时选定":"当时候选")),
      p("观察期 "+t.window_start+" 至 "+t.window_end+"　·　首次可知 "+local(t.first_knowable_at)+" ET","note"),
      p(t.logic),p(t.impact),p("后续窗口　"+t.expected_window,"callout"),
      box("cols",box("",node("h4","判断依据"),view(t.drivers)),box("",node("h4","失效条件"),view(t.falsifiers))),
      p("原判断概率 "+pct(t.probability)+"，置信度 "+pct(t.confidence)+"。两者均未经事后校准。","note"),
      node("h4","核对这项判断引用的报道"),...refs.map(reportItem),
      details("原分析版本",view({分析截至:t.analysis_as_of,方向:t.ref,选择:t.selection_ref,登记:t.message_id,引用:t.article_refs})));
  };
  if(h.directions.length){
    const initial=h.directions.find(t=>t.selected)||h.directions[0];
    controls.append(stampedSelector("历史研究方向",h.directions.map(t=>[t.ref,t.category]),initial.ref,render));
    render(initial.ref);
    out.append(controls,body);
  }
  const available=h.items.filter(a=>a.facts?.length||a.attributed_opinions?.length);
  out.append(details("全部历史记录 · "+h.items.length+" 条，其中 "+available.length+" 条有事实或署名观点",
      box("",...h.items.map(reportItem))));
  if(h.gaps.length)out.append(gaps(h.gaps));
  return out;
}
function companyEvidence(c){
  const detail=c.detail;
  const rows=weightKeys.map((key,i)=>{
    const z=detail.score_evidence[key];
    return [dims[i],c.scores[key],pct(c.weights[key]/100,0),num(c.contributions[key]),c.reasons[key],
      z.source_ids.join(" · "),local(z.checked_at)];
  });
  const out=box("block",p("研究登记 "+local(detail.available_at)+" ET　·　原稿发布时点未独立核定。","note"),
     table(["分项","评分","权重","贡献","依据","原件","原件核对 ET"],rows),
     p("Rule of 40　"+detail.rule40_inputs.formula+"　·　"+num(detail.rule40_pct)+" 个百分点"),
     details("核对四个财季",view(detail.rule40_inputs)));
  for(const [k,name] of [["facts","可核事实"],["management","管理层观点"],["assessment","研究判断"],["risks","主要风险"],["watch","后续核对"]]){
    const list=detail[k]||[];
    if(list.length)out.append(details(name+" · "+list.length+" 项",box("",...list.map((item,i)=>
      box("block",p(item),p("原件 "+detail.claim_refs[k][i].source_ids.join(" · ")+"　·　核对 "+local(detail.claim_refs[k][i].checked_at)+" ET","note"))))));
  }
  out.append(node("h4","原件定位"));
  for(const a of detail.sources){
    let link=null;
    try{link=referenceLink({url:a.url,host:new URL(a.url).host})}catch{}
    const record=box("",p(a.publisher+"　·　"+a.date),p(a.locator),p("实际读取 "+local(a.seen_at)+" ET　·　核对 "+local(a.checked_at)+" ET","note"));
    if(link)record.append(link);
    out.append(details(a.id+" · "+a.title,record));
  }
  if(c.gaps.length)out.append(gaps(c.gaps));
  return out;
}
function dailyEvidence(r,selection){
  const d=r.daily_news;
  const out=box("");
  if(d){
    const current=panel(d.symbol+" · 每日新增信息",p(local(d.start)+" 至 "+local(d.at)+" ET　·　研究版本 "+short(d.version),"note"));
    const total=d.items.length+d.pending.length+d.late.length;
    if(!total)current.append(p(d.gaps.includes("RESEARCH_NOT_AVAILABLE")?"尚无可查的研究窗口。":
      "这个窗口没有收到与该股票关联的新内容。仅统计已登记的来源。","note"));
    else{
      current.append(p("已核正文 "+d.items.length+"　·　待核 "+d.pending.length+"　·　以前窗口的迟到登记 "+d.late.length));
      current.append(...d.items.map(reportItem));
      if(d.pending.length)current.append(details("待核线索 · "+d.pending.length+" 条",box("",...d.pending.map(reportItem))));
      if(d.late.length)current.append(details("迟到登记 · "+d.late.length+" 条",box("",...d.late.map(reportItem))));
    }
    if(d.events.length)current.append(details("本股获准事件与修订",view(d.events)));
    else current.append(p("本期没有新增获准事件。","note"));
    if(d.gaps.length)current.append(details("本股输入缺项",gaps(d.gaps)));
    out.append(current);
  }
  const prior=(r.old_changes||[]).filter(x=>Date.parse(x.valid_until)>Date.now());
  if(!mode&&prior.length){
    const first=prior.find(a=>a.symbol===selection.symbol)||prior[0];
    const group=panel("历史公司更新",p("按原工作台实际可见日期列出。试阅和待核线索不计入今天的事件。","note"));
    const body=box("block");
    const show=symbol=>{
      const item=prior.find(c=>c.symbol===symbol);
      body.replaceChildren();
      if(!item||Date.parse(item.valid_until)<=Date.now())return;
      for(const x of item.changes){
        if(x.kind==="company_preview"){
          body.append(node("h4",x.symbol+"　"+x.category+"　·　公司试阅"),p("可见 "+local(x.available_at)+" ET","note"),
              box("cols",box("",node("h4","原件事实"),view(x.facts)),box("",node("h4","管理层观点"),view(x.management))));
        }else{
          body.append(node("h4",x.publisher+" · 另收观察，待核"),p(x.title),
            p("首见 "+local(x.observed_at)+" ET　·　实际收件 "+local(x.transport_at)+" ET　·　页面可见 "+local(x.available_at)+" ET","note"),
            p("原始首发时间未核，不作为已核事件。","note"));
          const link=referenceLink(x.reference);
          if(link)body.append(link);
        }
      }
      if(item.gaps.length)body.append(gaps(item.gaps));
    };
    group.append(stampedSelector("历史更新记录",prior.map(x=>[x.symbol,x.symbol+" · "+x.day]),first.symbol,show),body);
    show(first.symbol);out.append(group);
  }
  return out;
}
