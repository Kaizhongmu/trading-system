"use strict";
// The dated archive is a separate read model. Source references can be
// followed without changing the live selection or passing old facts to Agent 3.
function reportItem(a){
  const header=a.article_ref?a.article_ref+" · ":"";
  const info=box("block",p([a.publisher,a.channel,tr(a.coverage),a.method].filter(Boolean).join(" · "),"note"),
    p("首次可知 "+local(a.first_knowable_at)+" ET　·　登记 "+local(a.registered_at)+" ET","note"));
  if(a.updated_at)info.append(p("原文更新 "+local(a.updated_at)+" ET","note"));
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
function currentTrends(r,weeks){
  const rows=r.trends||[],sources=new Map((r.news||[]).map(a=>[a.ref,a]));
  const out=panel("方向与需求",p("每 "+weeks+" 周复核，重大事件可提前触发。"+
    (r.next_assessment_at?"下次周期复核 "+local(r.next_assessment_at)+" ET。":""),"note"));
  if(!rows.length)out.append(empty("暂无交叉验证充分的趋势。"));
  for(const t of rows){
    const body=box("direction-reading",p(t.logic),p("需求规模 "+t.demand_scale+" · 预期窗口 "+t.expected_window),
      p("材料可用 "+local(t.available_at)+" ET · 评估 "+local(t.assessed_at||r.assessment_at)+" ET","note"),
      box("cols",box("",node("h4","判断依据"),view(t.drivers)),box("",node("h4","失效条件"),view(t.falsifiers))),
      p("影响 "+num(t.impact)+" · "+(t.method?"历史上升频率":"主观概率")+" "+pct(t.probability)+" · 置信度 "+pct(t.confidence),"note"));
    if(t.method)body.append(p(t.method+" · "+t.observations+" 次观测","note"));
    body.append(node("h4","原件与首次可知时间"));
    for(const key of t.article_refs||[]){
      const article=sources.get(key);
      body.append(article?reportItem(article):p("本快照缺少原件 "+short(key),"warn"));
    }
    body.append(details("方向版本与引用",view(t)));
    out.append(details(t.rank+" · "+t.category+" · "+t.subsector,body,
      (t.duration==="structural"?"结构性":"短期")+" · "+t.expected_window));
  }
  out.append(details("尚待验证的方向（"+(r.trend_leads?.length||0)+"）",view(r.trend_leads||[])));
  return out;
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
function rateLabel(v){
  return Number.isFinite(v)?num(v)+"%":"—";
}
function versionMatched(c){
  return Boolean(c.score_source&&c.source_version===c.score_source&&c.score_version);
}
function fiscalPanel(c){
  const detail=c.detail,trial=detail.rule40_inputs;
  const list=trial?.periods||detail.quarters||[];
  if(!list.length)return box("");
  const unit=trial?.unit||list[0].unit;
  const out=box("company-fiscal",p((unit==="USD million"?"金额单位为百万美元":"金额单位为 "+unit)+"。同比按可核对的上年同季计算，横线表示资料不足或分母不可用。","note"));
  const rows=list.map(x=>[x.quarter,x.revenue,rateLabel(x.growth_pct),x.operating_income,rateLabel(x.operating_margin_pct),
    ...(trial?[x.prior_revenue]:[rateLabel(x.gross_margin_pct),x.free_cash_flow,x.cash,x.debt,rateLabel(x.sbc_pct)])]);
  if(trial?.total){
    out.classList.add("has-totals");
    const t=trial.total;
    rows.push(["四季合计",t.revenue,rateLabel(t.growth_pct),t.operating_income,rateLabel(t.operating_margin_pct),t.prior_revenue]);
  }
  out.append(eventTable(["财季","营收","营收同比","营业利润","营业利润率",
    ...(trial?["上年营收"]:["毛利率","自由现金流","现金","债务","股权激励占营收"])],rows));
  if(trial?.prior_detail==="total_only")out.append(p("上年仅有四季营收合计，未拆成单季。","note"));
  const growth=trial?.total?.growth_pct??detail.financials?.growth;
  const margin=trial?.total?.operating_margin_pct??detail.financials?.profitability;
  const total=detail.rule40_pct??detail.financials?.rule40;
  const applied=trial||versionMatched(c);
  if(!applied)out.append(p("本次财季更新还未用于评分。以下数值仅说明最新披露。","warn"));
  if([growth,margin,total].every(Number.isFinite)){
    out.append(p("四季营收同比 "+rateLabel(growth)+"，营业利润率 "+rateLabel(margin)+"。Rule of 40 合计 "+num(total)+" 个百分点。","callout"));
    if(applied&&c.scores?.rule40!=null)out.append(p("此项 "+c.scores.rule40+" 分，权重 "+pct(c.weights.rule40/100,2)+"，贡献 "+num(c.contributions.rule40,4)+" 分。"));
    if(applied)out.append(p("用四季合计金额计算，分档前保留原精度。分界为 0、20、40、60 个百分点，等于分界值时归入较低档。","note"));
  }
  if(trial){
    out.append(p("四季合计依据　"+trial.source_ids.join(" · ")+"。增速和盈利单独打分还需足够的可比同业。","note"));
  }else{
    const linked=list.filter(x=>x.financial_clock);
    if(linked.length){
      out.append(p("SEC 快照 "+short(detail.financial_version)+" · 收件 "+short(detail.financial_receipt),"note"));
      out.append(details("申报和财务数据到齐时间 · 美东",box("filing-clocks",
        p("两份结构化文件收齐和申报正文登记均完成后才可联合核验。公司资料还须等待独立复核与交付。","note"),
        eventTable(["财季","受理","正文发布","正文登记","两件收齐","联合可知"],linked.map(q=>{
          const t=q.financial_clock;return [q.quarter,...[t.accepted_at,t.published_at,t.original_at,t.received_at,t.basis_at].map(local)];
        })),
        eventTable(["财季","上年营收","经营现金流","资本开支","结构化依据"],linked.map(q=>[q.quarter,q.prior_revenue,q.cash_from_operations,q.capex,short(q.financial_origin)])))));
    }
    out.append(details("财季来源与披露时间",box("filing-clocks",eventTable(["财季","期末","披露 ET","原件"],list.map(x=>[x.quarter,x.period_end,local(x.disclosed_at),x.source_ref])))));
  }
  return out;
}
function peerPanel(c,comparisons,trial){
  const out=box("company-peers block",node("h4","同业对照 · "+c.category));
  out.append(p(trial?"试阅按相同财季标签和金额单位对照，期末日期未单独核齐。仅作描述，不补分、不排名。":
    "按这份快照中同方向、在列的核心公司对照。财季与期末须相同，估值倍数须为正，观察日和口径须相同。对照不改变已核评分。","note"));
  const label={rule40:"Rule of 40",pe:"P/E",ps:"P/S",peg:"PEG"};
  if(!comparisons?.length)out.append(p("这份资料中没有同口径的可比公司。","note"));
  for(const x of comparisons||[]){
    const fiscal=x.metric==="rule40",unit=fiscal?" 个百分点":" 倍";
    const scope=(fiscal?x.period.join("、"):x.period)+" · "+x.basis;
    const line=box("peer-comparison",p(label[x.metric]+"　"+num(x.value)+unit+" · 同业中位数 "+num(x.median)+
      " · 相差 "+(x.difference>0?"+":"")+num(x.difference)+unit),
      p(scope,"note"),p("可比 "+x.peers.length+" 家　·　低于本股 "+x.below+" 家　·　相同 "+x.equal+" 家　·　高于本股 "+x.above+" 家","note"));
    line.append(details("核对 "+label[x.metric]+" 的数值与原件",table(["代码","原值","来源编号"],
      [{symbol:c.symbol,...x},...x.peers].map(v=>[v.symbol,num(v.value,4),v.sources.map(s=>trial?s:short(s)).join(" · ")]))));
    out.append(line);
  }
  return out;
}
function claimDetails(card,field,v,news){
  if(v.note)card.append(p(v.note,"note"));
  if(field==="guidance"&&v.unit)card.append(p("指引 "+(v.expected??"—")+" · 实际 "+(v.actual??"—")+" · 偏差 "+num(v.deviation)+" · "+v.unit));
  if(v.plan)card.append(p({"10b5-1":"10b5-1 计划内",outside_plan:"计划外",unknown:"计划未核实"}[v.plan]));
  if(v.quarter_end)card.append(p("持仓截至 "+v.quarter_end));
  if(field==="analyst"||field==="valuation"){
    card.classList.add("claim-"+field);
    card.append(p((v.as_of?"观察日 "+v.as_of:"观察日期未披露")+(v.source_updated_at?" · 原件更新 "+local(v.source_updated_at)+" ET":""),"note"));
  }
  if(field==="analyst"){
    const entries=Object.entries(v.distribution||{}),total=entries.reduce((n,[,k])=>n+k,0);
    const single=v.single_rating||(total===1&&entries.find(([,n])=>n===1)?.[0]);
    if(single)card.append(p("单条评级 "+single+"，不能代表整体分布。"));
    if(total>1)card.append(table(["评级","数量","占比"],entries.map(([key,n])=>[key,n,pct(n/total,1)])));
    else card.append(p("缺同口径评级分布","note"));
    card.append(p(single||v.average_target==null?"缺平均目标价":"平均目标价 "+String(v.average_target)+" "+(v.unit||"（币种未核）")));
  }
  if(field==="valuation"){
    card.append(table(["P/S","P/E","PEG"],[[v.ps,v.pe,v.peg]]));
    card.append(p(v.valuation_basis?"估值口径 "+v.valuation_basis:"估值口径未明确","note"));
    if(!v.as_of||!v.valuation_basis)card.append(p("缺观察日或口径，不作估值横比。","note"));
    else if(v.comparable_basis&&!v.comparable_basis.pe)card.append(p("期间或口径不明确，仅列原值。","note"));
    else if(v.comparable_basis&&v.peg!=null&&!v.comparable_basis.peg)card.append(p("缺每股收益增长率期间，PEG 仅列原值。","note"));
  }
  for(const [key,source] of [[v.source_ref,"核对引用原件"],[v.estimate_ref,"核对事前预期"]]){
    if(!key)continue;
    const original=news.find(x=>x.ref===key);
    if(original)card.append(details(source+" · "+short(key),reportItem(original)));
    else card.append(p("快照中缺少原件 "+short(key),"note"));
  }
}
function reviewedCompany(c,assessedAt,news=[],comparisons=[]){
  const a=c.detail||{};
  const main=box("block");
  if(c.status_at){
    const origin=news.find(x=>x.ref===c.status_ref);
    const line=box("listing-state",p("交易状态 · "+tr(c.status)+" · 核定 "+local(c.status_at)+" ET"));
    if(c.status_declared_at)line.append(p("声明形成 "+local(c.status_declared_at)+" ET。核定前不生效。","note"));
    if(c.awaiting_resumption)line.append(p("原停牌或退市依据已换版或失去连续性，尚无合格的恢复交易确认。","warn"));
    if(c.awaiting_resumption&&!origin)line.append(p("原始记录 "+short(c.status_ref)+" · 当前版本不完整，保留已生效的交易限制。","note"));
    if(origin)line.append(p("状态原件发布 "+local(origin.updated_at||origin.published_at)+" ET · "+short(c.status_ref),"note"),
      details("核对交易状态来源",reportItem(origin)));
    if(c.status!=="active")line.append(p("当前不参与有效排名。恢复交易或资格更新须由独立复核的有效原件确认。","note"));
    main.append(line);
  }
  if(a.name){
    main.append(p("资料截至 "+local(c.as_of)+" ET　·　资料版 "+short(c.source_version),"note"));
    if(c.score_source){
      if(c.first_scored_at&&c.first_scored_at!==c.score_at)
        main.append(p("首次分项 "+local(c.first_scored_at)+" ET · 同业补齐 "+local(c.score_at)+" ET，已核原分不变。","note"));
      assessedAt=c.score_at||assessedAt;
      main.append(p((assessedAt?"评估截止 "+local(assessedAt)+" ET　·　":"")+"评分版 "+short(c.score_version)+"　·　依据 "+short(c.score_source),"note"));
      if(!versionMatched(c)){
        main.append(p("本期评分沿用原依据。新资料待下一次评估，尚未用于分项或排名。","warn"));
        if(Number.isFinite(c.reasons?.rule40?.pct)&&c.scores?.rule40!=null)main.append(
          p("原评分依据　Rule of 40 为 "+num(c.reasons.rule40.pct)+" 个百分点，冻结为 "+c.scores.rule40+
          " 分。当前权重 "+pct(c.weights.rule40/100,2)+"，贡献 "+num(c.contributions.rule40,4)+" 分。"));
      }
    }else main.append(p("这份资料尚无对应的已评估版本。","note"));
    const rows=weightKeys.map((key,i)=>{
      const v=c.reasons?.[key];
      const why=v?.reason||v?.method;
      const peers=v?.peers!=null?" · 同业 "+v.peers+" 家 · 含自身的平均顺位 "+num(v.mean_rank):"";
      return [dims[i],c.scores[key],pct(c.weights[key]/100,2),num(c.contributions[key],4),
        why?why+peers+(v.pct!=null?" · "+num(v.pct)+" 个百分点":""):"缺少可核分项"];
    });
    main.append(table(["分项","评分","权重","贡献","依据"],rows));
    if(a.quarters?.length)main.append(details((versionMatched(c)?"核对公司财季":"最新财季 · 尚未重评")+" · "+a.quarters.length+" 季",fiscalPanel(c)));
    if(a.financials?.rule40!=null||a.claims?.valuation?.length)main.append(peerPanel(c,comparisons,false));
    const fields={conclusion:"结论",product_route:"产品与技术路线",barriers:"技术壁垒",incumbent_comparison:"存量市场比较",native_comparison:"新技术竞争力",
      failure_conditions:"失效条件",guidance:"指引与实绩",valuation:"估值",analyst:"分析师观点",holdings_13f:"机构持仓",bull_case:"看多理由",bear_case:"看空理由",insiders:"内部人交易",risks:"风险"};
    for(const [kind,label] of [["fact","可核事实"],["issuer","公司说法"],["third_party","第三方观点"]]){
      const lines=[];
      for(const [field,title] of Object.entries(fields))for(const v of a.claims?.[field]||[]){
        if(v.kind!==kind)continue;
        const card=box("block",node("h4",title+(v.impact_rank?" · "+v.impact_rank:"")),p(v.text),
          p("原件 "+short(v.source_ref)+" · "+local(v.source_date)+" ET","note"));
        claimDetails(card,field,v,news);
        lines.push(card);
      }
      if(lines.length)main.append(details(label+" · "+lines.length+" 项",box("",...lines)));
    }
    if(a.invalidations?.length)main.append(details("后续验证与失效条件",table(["条件","阈值","验证期","原件"],
      a.invalidations.map(rule=>[rule.condition,ruleName(rule),rule.horizon+" 个季度",short(rule.source_ref)]))));
  }
  main.append(gaps(c.gaps),details("完整分项与来源",view({本期资料:c.source_version,评分依据:c.score_source,评分版本:c.score_version,detail:c.detail,reasons:c.reasons,加权贡献:c.contributions})));
  return main;
}
function companyEvidence(c,comparisons=[]){
  const detail=c.detail;
  const rows=weightKeys.map((key,i)=>{
    const z=detail.score_evidence[key];
    return [dims[i],c.scores[key],pct(c.weights[key]/100,2),num(c.contributions[key],4),c.reasons[key],
      z.source_ids.join(" · "),local(z.checked_at)];
  });
  const out=box("block",p("研究登记 "+local(detail.available_at)+" ET　·　原稿发布时点未独立核定。","note"),
     table(["分项","评分","权重","贡献","依据","原件","原件核对 ET"],rows),
     p("Rule of 40　"+detail.rule40_inputs.formula+"　·　"+num(detail.rule40_pct)+" 个百分点"),
     details("核对四个财季",detail.rule40_inputs.periods?fiscalPanel(c):view(detail.rule40_inputs)),peerPanel(c,comparisons,true));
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
function disclosureEvidence(proof){
  const kind=x=>x.release_kind==="issuer"?"公司公告":"附件 "+x.exhibit_number;
  return box("disclosure-evidence block",node("h4","SEC 8-K · Item 2.02"),
    p("申报 "+proof.accession+" · SEC 受理 "+(proof.accepted_at?local(proof.accepted_at):"时间未知")+" · 主文收件 "+local(proof.filing_received_at)+" ET","note"),
    table(["公告来源","首发 ET","原件收件 ET","证据版本"],
      proof.releases.map(x=>[kind(x),local(x.published_at),local(x.release_received_at),short(x.article_ref)])),
    p("材料齐备 "+local(proof.ready_at)+" ET。"+(proof.releases.length>1?"同次公告合并计入一次。":"")+"复核完成后才可用于日卡。","note"));
}
function eventProgress(r,coverage,section){
  if(!coverage||coverage.version!==r.version||coverage.symbol!==r.symbol)return;
  const c=coverage,routeNames={source:"缺正文",review:"正文待核",symbol:"没有关联到本股的已核正文",failure:"有读取失败记录"};
  if(c.state==="no_known")section.append(p("本股无已知事件 · 仅限本窗已核材料。","note"));
  else if(c.state==="uncovered")section.append(p("本股来源覆盖不足，暂时无法判断有无新事件。","warn"));
  else if(c.state==="unresolved")section.append(p("本股材料尚未核清，事件结论待定。","warn"));
  else if(c.routes.length)section.append(p("已登记本股事件，其他来源仍有缺口。","note"));
  const paths=c.routes.filter(x=>x.stage!=="failure").map(x=>x.channel+" "+
    (x.stage==="source"&&x.missing?"缺 "+x.missing+(x.channel==="Apple News"?" 家刊物正文":" 个主题正文"):routeNames[x.stage]));
  if(paths.length)section.append(p(paths.join(" · "),"note"));
  const failures=new Set((r.quality?.failures||[]).map(f=>f.reason));
  if(failures.has("SOURCE_CONFIG_INVALID")||failures.has("SEC_CONTACT_REQUIRED")||failures.has("FINANCIAL_CONFIG"))
    section.append(p("本窗公告索引收件受阻，请核对获准的公司、SEC 联系标识和来源配置。","warn"));
  else if(failures.has("SEC_TLS"))
    section.append(p("SEC 证书未通过系统校验。本次未收件，不能据此断定没有公告。","warn"));
  else if(c.routes.some(x=>x.stage==="failure"))
    section.append(p("本窗有来源读取失败，请在研究交接中核对收件记录。","note"));
  if(!c.reviewed&&c.state!=="no_known")section.append(p("本窗没有已核正文关联到本股。","note"));
  const stages={pending:"等待组包",awaiting_source:"等待原件",awaiting_review:"等待初审",awaiting_blind_votes:"等待独立盲评",
    final_review:"等待终审",blocked:"待补件或重新复核",rejected:"未通过复核",refresh:"已交付，等待下一版研究快照"};
  for(const row of c.work){
    const label=(row.disclosure?"SEC 财报或指引":"本股事件")+" · "+(stages[row.stage]||"待核")+" "+row.count+" 件";
    const reason=row.reason==="SOURCE_MATERIAL_REQUIRED"?(row.disclosure?"尚未收到公告原件":"缺少原件"):
      row.reason?tr(row.reason):"";
    section.append(p([label,reason,"队列更新 "+local(row.at)+" ET"].filter(Boolean).join(" · "),"note"));
  }
}
function eventLedger(r){
  const ledger=r.event_status;
  const section=panel("事件库与本轮变更");
  section.classList.add("event-ledger");
  if(!ledger||ledger.gap||ledger.version!==r.version){
    if(ledger?.gap) section.append(p("事件状态暂时无法核对。请核对研究版本和事件来源。","warn"));
    else if(!r.at)section.append(p("当前没有可用的研究快照。"));
    else section.append(p("当前快照只提供变更，无法确定全部事件的状态。","note"));
  }else{
    const list=ledger.rows,changed=list.filter(e=>e.changed).length;
    const types={earnings:"财报",guidance:"指引",rating:"评级",product:"产品",macro:"宏观",personnel:"人事",other:"其他"};
    const why={
      intensity:"强度极差超过 0.3，需复核三份独立评估",direction:"方向极差超过 0.6，需复核三份独立评估",
      same_tier_conflict:"同级来源存在冲突，等待独立复核",direct_transmission_conflict:"直接影响与间接传导有争议，等待核定",
      origin_clock_conflict:"首发时钟有争议，等待核对原件",inactive_or_start:"标的资格或建档状态不符合要求",
      superseded:"原有支持已失效，需核对新版本",backfill:"事后补录，仅保留历史",expired_or_unavailable:"已过影响期或尚未到首个影响日",
      late_initial_event:"首次入库时已超出准入窗口",reprint_conflict:"相同正文的评估不一致，等待复核"
    };
    const sources=new Map((r.news||[]).map(a=>[a.ref,a]));
    if(list.length)section.append(p(local(ledger.at)+" ET · 共 "+list.length+" 项，本轮新增或修订 "+changed+
      " 项，可供研究使用 "+list.filter(e=>e.status==="eligible").length+" 项。","note"));
    else section.append(p(ledger.coverage?.state==="no_known"?"本窗已核材料中没有本股已知事件。":
      "本窗尚无已登记事件，来源与复核进度见每日新增信息。","note"));
    for(const e of list){
      const x=e.receipt,m=x?.effect;
      const state=e.status==="review_blocked"?"研究停报":e.status!=="eligible"?"未采用":
        !x?"研究可用":m?.mode==="NO_COLD_AMPLITUDE"?"已关联日卡 · 缺获准幅度":
        m?.mode==="DECAY_EXPIRED"?"已关联日卡 · 衰减期已结束":m?"日卡已计算增量":"已关联日卡 · 无单列增量";
      const row=box("event-entry block",p(e.reason),p(tr(e.relation)+" · 首个影响日 "+e.first_day+" · 第 "+e.revision+" 版","note"),
        p("首发 "+local(e.first_published_at)+" ET · 首次可知 "+local(e.first_known_at)+" ET · 核定版本 "+local(e.available_at)+" ET","note"));
      if(e.disclosure)row.append(disclosureEvidence(e.disclosure));
      if(e.status==="review_blocked")row.append(p("研究复核未通过。请在本页查看复核工作单。","warn"));
      for(const reason of e.exclusions)row.append(p(why[reason]||tr(reason),"warn"));
      row.append(table(["三份独立评估","中位数","极差"],[
        ["方向分",num(e.direction,3),num(e.direction_spread,3)],["强度",num(e.intensity,3),num(e.intensity_spread,3)]]));
      if(x){
        row.append(p(x.day+" 已启用日卡 "+short(x.card)+" · 事件输入 "+short(x.input),"note"));
        if(!m)row.append(p(x.direction_group==="neutral"?"方向中性，保留跟踪，不计方向增量。":"该事件没有单列收益项。"));
        else if(m.mode==="NO_COLD_AMPLITUDE")row.append(p("缺少可用响应曲线和获准的初始幅度，收益增量留空。"));
        else row.append(p("D+"+m.k+" 隔夜增量 "+bp(m.on)+" · 日内增量 "+bp(m.id)));
      }
      for(const key of e.article_refs){
        const a=sources.get(key);
        if(a)row.append(reportItem(a));
        else row.append(p("本快照缺少对应原件 "+short(key),"warn"));
      }
      if(e.reprints?.length)row.append(details("相同正文 · 已排除重复计入 "+e.reprints.length+" 项",
        table(["复核收件 ET","来源","处理"],e.reprints.map(v=>[local(v.available_at),
          v.article_refs.map(k=>sources.get(k)?.publisher||short(k)).join("、"),
          v.resolved_at?"原分歧已于 "+local(v.resolved_at)+" ET 随更正复核":
          v.conflict?why[v.conflict]||tr(v.conflict):"保留来源，不延长事件窗口"]))));
      row.append(details("事件编号与版本",view({事件:e.event_id,版本:e.version,研究:ledger.version,关联日卡:x?.card,
        日卡输入:x?.input,影响:x?.effect,引用:e.article_refs})));
      section.append(details(e.symbols.join("、")+" · "+(types[e.type]||e.type)+" · "+short(e.event_id),row,
        (e.changed?"本轮变更 · ":"")+state));
    }
  }
  if(r.event_delta?.length)section.append(details("本轮变更原记录",view(r.event_delta)));
  section.append(details("复核工作单",view(r.review?.tasks||[])));
  return section;
}
function dailyEvidence(r,selection){
  const d=r.daily_news;
  const out=box("");
  if(d){
    const current=panel(d.symbol+" · 每日新增信息",p(local(d.start)+" 至 "+local(d.at)+" ET　·　研究版本 "+short(d.version),"note"));
    const total=d.items.length+d.pending.length+d.late.length;
    const coverage=r.event_status?.coverage;
    if(coverage)eventProgress(r,coverage,current);
    if(d.gaps.includes("DAILY_EVIDENCE_GAP"))
      current.append(p("本股当日依据未通过核验，暂时无法判断有无新增消息或事件。核对原件、收件时间和引用后重新计算。","warn"));
    else if(!total&&!coverage)current.append(p(d.gaps.includes("RESEARCH_NOT_AVAILABLE")?"尚无可查的研究窗口。":
      "这个窗口没有收到与该股票关联的新内容。仅统计已登记的来源。","note"));
    else if(total){
      current.append(p("已核正文 "+d.items.length+"　·　待核 "+d.pending.length+"　·　以前窗口的迟到登记 "+d.late.length));
      current.append(...d.items.map(reportItem));
      if(d.pending.length)current.append(details("待核线索 · "+d.pending.length+" 条",box("",...d.pending.map(reportItem))));
      if(d.late.length)current.append(details("迟到登记 · "+d.late.length+" 条",box("",...d.late.map(reportItem))));
    }
    if(d.events.length)current.append(p("本股事件变更 "+d.events.length+" 项。是否采用及原因见下方事件库。"));
    else if((!coverage||coverage.state==="recorded")&&!d.gaps.includes("DAILY_EVIDENCE_GAP")&&!d.gaps.includes("RESEARCH_NOT_AVAILABLE"))
      current.append(p("本轮未登记本股事件变更。","note"));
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

function candleText(text){
  const names={doji_body_ratio:"小实体十字形",long_legged_doji:"长脚十字",spinning_top:"纺锤线",
    marubozu:"光头光脚线",long_body:"长实体",harami:"孕线",three_white_soldiers:"红三兵",
    three_black_crows:"三只乌鸦",bullish_engulfing:"看涨吞没",bearish_engulfing:"看跌吞没",
    hammer:"锤头线",hanging_man:"上吊线",inverted_hammer:"倒锤头线",shooting_star:"流星线",
    dragonfly_doji:"蜻蜓十字",gravestone_doji:"墓碑十字",morning_star:"启明星",evening_star:"黄昏星"};
  return text?.split("、").map(k=>names[k]||k).join("、");
}
function postPrice(symbol,day,bar,extra,asOf){
  const reason={POST_SCOPE:"盘后原件与日线的来源、交易场所或复权口径不匹配，需同版行情。",
    POST_CONFLICT:"盘后收件有冲突，等待同一来源的明确修订。",
    POST_INTERRUPTED:"盘后窗口内有交易中断，本段不计涨跌。"};
  if(extra?.reason)return p(day+" · "+(reason[extra.reason]||"无法核实盘后原件。"),"warn");
  const x=extra?.evidence;
  const ready=Date.parse(extra?.available_at);
  const stamps=x?[x.start,x.end,x.received_at,x.available_at,x.upstream_at,x.transport_at].map(Date.parse):[];
  if(!x||extra.symbol!==symbol||extra.day!==day||x.symbol!==symbol||x.day!==day||
      x.edition!==bar.edition||x.source!==bar.source||!x.venue_scope||x.currency!=="USD"||
      extra.regular_close!==bar.close||extra.regular_at!==bar.available_at||
      ![bar.close,x.close].every(v=>Number.isFinite(v)&&v>0)||!Number.isFinite(extra.bps)||
      Math.abs(10000*(Math.log(x.close)-Math.log(bar.close))-extra.bps)>1e-8||
      !/^[a-f0-9]{64}$/.test(x.sha256)||!(stamps[0]<stamps[1]&&stamps.slice(1).every((v,i)=>stamps[i]<=v))||
      !(ready===Math.max(stamps.at(-1),Date.parse(bar.available_at))&&ready<=Date.parse(asOf))){
    return p("盘后原件与收盘价、版本或时间不符，暂不展示。","warn");
  }
  return box("post-observation",node("h4",day+"　盘后观测　"+hm(x.start)+" – "+hm(x.end)+" ET"),
    p("收盘 "+money(bar.close)+" → 盘后 "+money(x.close)+"　·　"+ret(extra.bps)+"　("+num(extra.bps,4)+" bp)"),
    p("可用 "+local(extra.available_at)+" ET　·　"+x.source+"　·　"+x.venue_scope+"　·　复权版 "+x.edition,"note"),
    details("核对盘后收件与原件",view({
      标的:x.symbol,交易日:x.day,盘后开始:x.start,盘后截止:x.end,盘后价:x.close,币种:x.currency,
      来源:x.source,交易场所范围:x.venue_scope,复权版:x.edition,来源接收时间:x.received_at,
      来源可用时间:x.available_at,上游交付时间:x.upstream_at,本机可用时间:x.transport_at,
      正盘价可用时间:extra.regular_at,收件编号:x.sha256
    })));
}
function marketFacts(row,linked,asOf){
  const pair=row.days.map(x=>({x,y:linked[x.day]?.snapshot_ref===x.snapshot_ref?linked[x.day]:null}));
  const label=d=>d.x.day;
  const columns=["交易观测",...pair.map(label)];
  const metric=(name,get)=>[name,...pair.map(({x,y})=>get(x,y))];
  const observed=[
    metric("收盘",(x,y)=>money(y?.close)),metric("成交量",(x,y)=>count(y?.volume)),
    metric("当日涨跌",x=>changeNode(x.return_bps)),metric("跳空",x=>changeNode(x.gap_bps)),
    metric("量比",x=>num(x.volume_ratio)),metric("开盘位置",x=>pct(x.open_position)),
    metric("收盘位置",x=>pct(x.close_position)),metric("盘后涨跌",x=>ret(x.after_hours_bps)),
    metric("距均线 σ",x=>num(x.ma_distance_sigma)),metric("形态",x=>candleText(x.pattern_text))
  ];
  const basis=box("observation-prices",table(columns,observed));
  const source=box("observation-prices",table(["计算输入",...pair.map(label)],[
    metric("收盘类型",(x,y)=>tr(y?.session)),metric("前收",(x,y)=>money(y?.previous_close)),
    ...[["开盘","open"],["最高","high"],["最低","low"]].map(([k,v])=>metric(k,(x,y)=>money(y?.[v]))),
    metric("20 日均价",(x,y)=>num(y?.ma20,5)),metric("日收益 σ",(x,y)=>pct(y?.sigma,5)),
    metric("σ 样本",(x,y)=>y?y.sigma_observations+" / "+y.sigma_days:"—"),
    metric("同类日量",(x,y)=>y?y.volume_count+" / 20":"—"),metric("20 日均量",(x,y)=>num(y?.volume_mean)),
    metric("涨跌 bp",x=>num(x.return_bps,4)),metric("跳空 bp",x=>num(x.gap_bps,4))
  ]));
  for(const {x,y} of pair){
    if(!y){
      basis.append(p(x.day+(x.snapshot_ref?" · 观测原件未匹配，保留原登记值。":" · 缺当日合格行情。"),"warn"));
      continue;
    }
    if(y.different_basis.length)basis.append(p(x.day+" · "+y.different_basis.length+" 日来源或价格口径不同，影响相应跨日计算。","warn"));
    if(x.volume_ratio==null){
      const other=y.other_session_days.length;
      const why=y.volume_count<20?"此前 20 日仅 "+y.volume_count+" 日有同口径、同时长的成交量"+(other?"，其中 "+other+" 日时长不同":""):"此前 20 日均量为零";
      basis.append(p(x.day+" · "+why+"，量比留空。","note"));
    }
    if(y.action_days?.length)basis.append(p(x.day+" · "+y.action_days.join("、")+" 有公司行动，跨越该日的原价指标留空。","warn"));
    if(y.edition_missing)basis.append(p(x.day+" · 复权版本未核，无法跨日比较。","warn"));
    const basisName=y.edition_missing?"复权版本未核":({raw:"原价",adjusted:"复权价"})[y.adjustment]||"复权未核";
    source.append(node("h4",x.day+" · "+basisName+" · "+y.source),
      p("该日行情可用 "+local(y.available_at)+" ET"+(y.edition?"，价格版本 "+y.edition:"")+"。","note"),
      p(y.previous_day?"前收来自 "+y.previous_day+"，可用 "+local(y.previous_at)+" ET。":"缺可比前收，涨跌与跳空不计算。","note"),
      p("观测快照 "+short(x.snapshot_ref)+"。"+(y.post_at?"盘后行情可用 "+local(y.post_at)+" ET。":"未收到可用的盘后行情。"),"note"));
    if(y.post||y.post_gap){
      const extra={reason:y.post_gap,symbol:row.symbol,day:x.day,regular_close:y.close,regular_at:y.available_at,
        available_at:y.field_at?.after_hours_bps,bps:x.after_hours_bps,evidence:y.post};
      source.append(postPrice(row.symbol,x.day,y,extra,asOf));
    }
    const timeNames={return_bps:"涨跌",gap_bps:"跳空",volume_ratio:"量比",ma_distance_sigma:"距均线",pattern_text:"形态",after_hours_bps:"盘后"};
    const later=new Map();
    for(const [k,t] of Object.entries(y.field_at||{}))if(timeNames[k]&&Date.parse(t)>=Date.parse(y.available_at)&&t!==y.available_at){
      if(!later.has(t))later.set(t,[]);
      later.get(t).push(timeNames[k]);
    }
    for(const [time,items] of later)source.append(p(items.join("、")+" 在 "+local(time)+" ET 才可计算。","note"));
  }
  source.append(p("涨跌和跳空均以可比前收为起点，分别算到收盘和开盘。距均线用收盘价减 20 日均价，再除以收盘价和日对数收益标准差。量比使用当日以前的 20 个交易日。","note"));
  return {basis,source};
}

function marketInferences(row){
  const inference=box("",node("h4","市场推断"));
  if(!row.inferences?.length)inference.append(p("没有可验证的推断。"));
  for(const item of row.inferences||[])inference.append(p(item.text),p((item.basis==="two_closes"?"两日收盘位置":"已核新闻")+" · 置信度 "+pct(item.confidence)+" · 可用 "+local(item.available_at)+" ET","note"));
  return inference;
}

function ruleName(r){
  return r.metric+" "+({lt:"<",le:"≤",gt:">",ge:"≥",eq:"="}[r.op]||r.op)+" "+r.threshold+" "+r.unit;
}
function checkPanel(row,r,card){
  const checks=row.invalidation||[], plans=(r.schedule_decisions||row.upcoming||[]).filter(x=>x.symbol===row.symbol);
  const out=box("checking"), sources=new Map((r.news||[]).map(x=>[x.ref,x]));
  function originals(keys){
    const record=box("");
    for(const ref of new Set(keys)){
      const a=sources.get(ref);
      if(a)record.append(reportItem(a));
      else record.append(p("依据编号 "+short(ref)+(row.days?.some(x=>x.snapshot_ref===ref)?" · 见交易观测的行情快照":" · 正文未随本快照提供"),"note"));
    }
    return details("查看依据",record);
  }
  if(checks.length){
    const section=box("company-checks",node("h4","论点失效检查"));
    for(const x of checks){
      const rule=x.rule;
      const item=(r.review?.tasks||[]).find(t=>t.scope===row.symbol+"/"+rule.metric&&t.check&&
        t.check.state===x.state&&Object.entries(rule).every(([k,v])=>t.check.rule[k]===v));
      const label=x.state==="clear"?"未触发":x.state==="triggered"?"已触发":x.withdrawn?"当期依据失效 · 待核":x.conflict?"同日观测冲突 · 待核":"缺少合格观测 · 待核";
      const entry=box("rule-check block",p(ruleName(rule)+"　·　"+label,x.state==="clear"?"":"warn"),
        p(rule.condition+" · 验证期 "+rule.horizon+" 个季度","note"));
      if(x.observed_on)entry.append(p("观测日 "+x.observed_on+(x.value!=null?"　·　实测 "+x.value+" "+rule.unit:"")));
      else if(x.value!=null)entry.append(p("实测 "+x.value+" "+rule.unit));
      if(x.source_available_at)entry.append(p("保留依据可知 "+local(x.source_available_at)+" ET","note"));
      if(x.available_at)entry.append(p((x.source_available_at?"同日撤件后判定 ":"可知 ")+local(x.available_at)+" ET","note"));
      if(x.withdrawn)entry.append(p((x.withdrawn_at?"失效 "+local(x.withdrawn_at)+" ET · ":"")+"当期原值已撤下，不使用早期数值。","note"));
      if(item)entry.append(p((item.owner==="Agent2"?"公司重评":"指标补核")+"任务 "+short(item.id)+" · "+item.action));
      else if(x.request_reassessment)entry.append(p("已申请重评，原评分保留。"));
      entry.append(originals([rule.source_ref,...x.evidence_refs]));
      section.append(entry);
    }
    out.append(section);
  }
  if(plans.length){
    const labels={earnings:"财报",guidance:"指引",rating:"评级",product:"产品",macro:"宏观",personnel:"人事",expiry:"期权到期",other:"其他"};
    const section=box("company-plans",node("h4","预定事项与变更"));
    const same=card&&card.research_version===r.version&&card.symbol===row.symbol&&card.target===r.target;
    for(const v of plans){
      const state=v.state==="withdrawn"?"依据失效 · 待新公告":v.state==="conflict"?"声明冲突 · 不采用":v.state==="cancelled"?"已取消 · 不采用":"已登记";
      const line=box("plan-entry block",p([v.scheduled_day,labels[v.type],v.major?"重大":"",state].filter(Boolean).join(" · ")),
        p((v.schedule_ref?"事项 "+v.schedule_ref+" · ":"")+"核定 "+local(v.available_at)+" ET","note"));
      if(v.statement_at)line.append(p("原件 "+local(v.source_at)+" ET · 声明 "+local(v.statement_at)+" ET","note"));
      if(same&&(!v.state||v.state==="scheduled")&&v.scheduled_day===card.target&&card.event_flags?.includes(v.type))
        line.append(p("日卡 "+short(card.version)+" 含"+labels[v.type]+"标记。"));
      if(v.state!=="withdrawn")line.append(originals(v.article_refs||[]));
      else line.append(p((v.withdrawn_at?"失效 "+local(v.withdrawn_at)+" ET · ":"")+"请以重新核定的公告为准，较早的安排不会自动恢复。","note"));
      section.append(line);
    }
    out.append(section);
  }
  return out;
}
function marketObservation(row,r,card=null){
  const linked=r.observation_inputs?.[row.symbol]||{};
  const {basis,source}=marketFacts(row,linked,r.at);
  const h=row.history;
  const why={NO_RECENT_DAY:"缺最近交易日行情",INCOMPLETE_FEATURES:"缺少完整量比、涨跌或跳空，无法匹配",
    ADJUSTMENT_UNVERIFIED:"缺同版复权序列",INSUFFICIENT_MATURED_RESIDUALS:"成熟的次日残差不足",ZERO_FEATURE_VARIANCE:"历史特征没有足够变化",NO_MATCH:"没有同时满足条件的样本"};
  const inference=marketInferences(row);
  const result=panel(row.symbol+" · 交易观测",p("研究截止 "+local(r.at)+" ET　·　版本 "+short(r.version),"note"),basis,
    details("计算依据与收件时间",source),
    box("cols",inference,box("",node("h4","历史契合 · "+h.sample_count+" 例"),
      p(h.summary||why[h.reason]||"暂无可评价的历史样本。"),
      h.confidence!=null?p("置信度 "+pct(h.confidence),"note"):p("样本不足时不估置信度。","note"))),
    checkPanel(row,r,card),
    details("匹配规则、推断与行情原件",view({市场推断:row.inferences,历史契合:h,观测输入:linked,数据缺项:row.gaps})),
    details("事件、预定事项与论点失效条件",view({新闻:row.news,将发生:row.upcoming,失效条件:row.invalidation})));
  result.classList.add("observation");
  result.dataset.symbol=row.symbol;
  return result;
}
