"use strict";
// The normal desk cursor never joins to a future label. This is the separate,
// read-only post-session projection, addressed by the original run and issue.
function stampedSelector(label,items,value,onchange){
  const control=node("select");
  control.setAttribute("aria-label",label);
  selectOptions(control,items,value);
  control.onchange=()=>onchange(control.value);
  const group=node("label",label,"pick");
  group.append(control);
  return group;
}
const scoreLabels={intraday:"开盘至收盘",overnight:"前收至开盘",close:"前收至收盘",six_minutes:"未来六分钟",
  original:"原模型",shrink:"收缩候选",prior:"训练期方向先验",residual:"残差候选",segments:"分时段收缩",window:"六分钟均值",d1:"漂移候选 D1",frozen:"冻结版",model:"原预测",market:"市场 β",zero:"同风险零收益",unit_gate:"门控固定为一",ofi:"订单流",yesterday:"昨日风险",naive:"零收益"};
const hitText=hit=>hit===true?"命中":hit===false?"未命中":"无有效票";
function scoreLine(name,point,actual){
  const scored=actual!=null&&point.available;
  return [scoreLabels[name]||tr(name),bp(point.mean_bps),pct(point.p_up,2),bp(point.sigma_bps),
    bp(actual),scored?bp(point.error_bps):"—",scored?hitText(point.hit):"—",scored?num(point.log_score,5):"—"];
}
function eventTable(head,rows){
  const result=table(head,rows);
  for(const cell of result.querySelectorAll("td"))cell.dataset.heading=head[cell.cellIndex];
  return result;
}
function sampleLine(window){
  if(!window)return "没有可用收件";
  const summary=window.samples+" / 20 可比"+(window.first?" · "+window.first+" 至 "+window.last:"");
  return summary+(window.ratio!=null?"":!window.samples&&window.clock===null?" · 观察时刻未核":
    window.samples<20?" · 可比日不足":window.mean===0?" · 分母为零":" · 缺本期量");
}
function volumeEffect(risk){
  if(!risk)return box("");
  const daily=risk.volume_window,pre=risk.pre_volume_window;
  if(!daily)return p("此卡使用较早的量比口径，原估计照存。不能确认 20 日时段一致，量比不作比较。","note");
  const rows=[["正盘",daily],["盘前",pre]].map(([name,w])=>[name,w?.day,count(w?.volume),num(w?.mean,2),num(w?.ratio,4),sampleLine(w)]);
  const body=box("volume-effect",table(["时段","比较日","当期量","此前均量","量比","基准窗口"],rows),
    p("按前 20 个交易日逐日核对。正盘只比较相同时长，盘前只比较同来源、同观察时刻。","note"));
  if(pre)body.append(p("盘前数据来自 "+pre.source+"，观察时间 "+(pre.clock?pre.clock+" ET":"未核实")+"。","note"));
  if(pre?.observations?.length)body.append(details("查看盘前量比的逐日输入",eventTable(
    ["日期","成交量","观察 ET","收件 ET"],
    pre.observations.map(x=>[x.day,count(x.volume),x.observed_at?hm(x.observed_at):"—",x.available_at?hm(x.available_at):"—"]))));
  for(const [label,w] of [["正盘",daily],["盘前",pre]]){
    if(w?.missing?.length)body.append(p(label+"缺少可比量的日期　"+w.missing.join("、"),"note"));
  }
  if(risk.volume_bps==null)body.append(p("没有可用量比，风险估计保留其余合格项。","note"));
  else body.append(p("成交量对日内波动的增量 "+bp(risk.volume_bps)+"。量比只影响风险。"));
  return details("成交量如何影响波动估计",body);
}
function eventCalculation(row){
  const e=row.evidence;
  const start=row.partial?"首笔成交":"开盘";
  const intro=p(start+" "+local(e.start)+" ET　至收盘 "+local(e.end)+" ET。"+
    (row.partial?"首笔成交回执于 "+local(e.trade_received)+" ET 收到，隔夜不计。":""));
  const rows=e.legs.map((b,i)=>[["个股","市场","板块"][i]+" · "+b.symbol,money(b.start_price),money(b.close),
    bp(b.move_bps),num(b.coefficient,4),bp(b.contribution_bps)]);
  return details("D+"+row.k+" · "+row.day+"　核对日内残差 "+bp(row.id_bps),box("event-calculation",
    intro,
    e.legacy_volume?p("此笔按早期口径登记，原量比保留在来源中，不用于同时段比较。","note"):
      p("正盘量比 "+num(row.volume_ratio,4)+"　"+sampleLine(e.volume_window)+
       (e.volume_window?.missing?.length?"。无可比量的日期　"+e.volume_window.missing.join("、"):""),"note"),
    eventTable(["角色与代码",start,"收盘","变动","系数","计入残差"],rows),
    p("三项贡献之和为日内残差。系数已含扣减符号，按未舍入数值核算。事前系数截止 "+local(row.beta_cutoff)+" ET。","note"),
    eventTable(["代码","价格来源","复权版","收盘行情收件 ET"],e.legs.map(b=>[b.symbol,b.source,b.version,local(b.received)]))));
}
const expandedEvents=new Set();
function eventWindows(events,windows,area="day"){
  const out=box("event-windows");
  const progress={
    BEFORE_CLOSE:"尚未收盘",DIFFERENT_EVENT_EDITION:"事件或基准已换版",MISSING_EVENT_WINDOW:"尚无匹配窗口",
    NO_PRE_EVENT_BETA:"缺事前市场或板块系数",PENDING_EVENT_RECEIPT:"待登记",ADJUSTED_LABEL_MISSING:"缺同口径复权行情",
    PARTIAL_TRADE_MISSING:"缺首笔合格成交",EVENT_INTERRUPTED:"窗口中断",CALENDAR_RANGE:"超出已核日历"
  };
  for(const event of events){
    const rows=windows.filter(x=>x.symbol===event.symbol&&x.event_id===event.event_id&&x.version===event.version).sort((a,b)=>a.k-b.k);
    const name=({earnings:"财报",guidance:"公司指引",macro:"宏观",expiry:"到期"})[event.kind]||tr(event.kind);
    const direction=({positive:"正向",negative:"负向",neutral:"中性"})[event.direction_group];
    const head=event.symbol+" · "+name+" · "+event.first_day+"　"+direction+"　已成熟 "+rows.filter(x=>x.status==="mature").length+" / "+rows.length;
    const item=box("event-followup",
      p("方向 "+num(event.direction,3)+" · 强度 "+num(event.intensity,2)+" · "+event.reason),
      p("首次可知 "+local(event.first_known_at)+" ET　·　可用 "+local(event.available_at)+" ET　·　事件 "+short(event.event_id),"note"));
    if(event.direction_group==="neutral")item.append(p("中性事件保留实际反应，不为收益预测增加方向分。","callout"));
    item.append(eventTable(["交易日序号","日期","状态","隔夜残差","日内残差","量比","跳空","登记时间 ET"],rows.map(x=>[
      "D+"+x.k,x.day||"—",x.status==="mature"?(x.partial?"盘中起算":"已成熟"):progress[x.reason]||tr(x.reason),
      bp(x.on_bps),bp(x.id_bps),num(x.volume_ratio),x.gap==null?"—":x.gap?"是":"否",local(x.label_at)])),
      p("残差扣除事前估计的市场与板块影响。各行是单日变化，不能据此断定因果。","note"),
      ...rows.filter(x=>x.status==="mature"&&x.evidence?.legs?.length===3).map(eventCalculation),
      details("事件依据与窗口来源",view({事件:event,逐日反馈:rows})));
    const section=details(head,item);
    const key=JSON.stringify([area,event.symbol,event.event_id,event.version]);
    section.open=expandedEvents.has(key);
    section.addEventListener("toggle",()=>{
      if(section.isConnected)section.open?expandedEvents.add(key):expandedEvents.delete(key);
    });
    out.append(section);
  }
  return out;
}
function openingHistory(plan,version){
  if(!plan?.rows?.length)return box("");
  const chosen=plan.rows.find(r=>r.selected&&r.version===plan.picked);
  if(version&&chosen?.version!==version)return p("未能核对这张卡的盘前选版，保留原卡。","warn");
  const label=k=>({friday:"周五预估",initial:"周末初估",initialization:"回放初估",v1:"原版 v1",v2:"盘前 v2"})[k]||k;
  const status=chosen?(plan.activated?"已启用 ":"按当前资料拟用 ")+label(chosen.revision)+" · "+short(chosen.version):
    plan.rows.some(x=>x.revision==="v1"||x.revision==="initialization")?"暂不启用":"尚待 v1";
  const flag=plan.rows.some(r=>r.revision==="v2");
  const why=chosen?.revision==="v1"&&flag?"盘前 v2 未采用。"+plan.reasons.map(tr).join(" · "):
    chosen?.revision==="v2"?"盘前资料已齐，保留原版 v1。":
    chosen?"":plan.reasons.map(tr).join(" · ");
  const action=x=>x.selected?(plan.activated?"已启用":"待启用"):
    !x.eligible?"不合格":x.revision==="v2"?"未采用":x.revision==="v1"?"原版保留":"仅估计";
  const b=x=>Number.isFinite(x)?num(x,4)+" bp":"—";
  const body=box("opening-history",
    p(plan.target+" · "+status),
    why?p(why,chosen?.revision==="v1"||!chosen?"warn":"note"):box(""),
    eventTable(["版本","截止 ET","日内预期","隔夜预期","日内波动","选用状态","日卡"],plan.rows.map(x=>
      [label(x.revision),local(x.at),b(x.id),b(x.on),b(x.sigma),action(x),short(x.version)])));
  if(chosen&&!plan.activated)body.append(p("最终以启用任务的复核和当日实际记录为准。","note"));
  return body;
}
function missingDaily(rows,at){
  const out=box("opening-missing");
  for(const item of rows||[]){
    const codes=item.symbols.length?item.symbols.join("、")+" 的":"";
    out.append(p((at?"截至 "+local(at)+" ET，":"")+"缺少 "+item.day+" "+codes+"合格日线。补齐后在下一次估计使用，已过时点不补签。","warn"));
  }
  return out;
}
function lockedGap(d){
  const cfg=d.active_settings,symbol=cfg?.symbol;
  if(d.activated||!symbol)return box("");
  const changed=JSON.stringify(cfg)!==JSON.stringify(d.selection);
  const state=d.day_issued===true?"当日已启用，当前停报":d.day_issued===false?"当日未启用先验卡":
    "当前无可用日卡，旧服务未提供当日启用记录";
  return box("locked-gap",p(d.day+" · "+symbol+" · "+state,"warn"),
    p("当日锁定 "+symbol+" · 市场 "+cfg.market+" · 板块 "+cfg.sector+
      (changed?"。当前选择 "+d.selection.symbol+"，两组设置分开计算。":""),"note"),
    missingDaily(d.day_missing,d.day_cutoff),
    d.day_gaps?.length?gaps(d.day_gaps):box(""));
}
function candleContext(c){
  if(!c||c.status!=="ready")return c?.status==="flat"?"高低同价，方向不可测":"等待完整 K 线";
  const names={hammer:"锤子线",hanging_man:"上吊线",inverted_hammer:"倒锤子线",shooting_star:"流星线",
    dragonfly_doji:"蜻蜓十字",gravestone_doji:"墓碑十字",bullish_engulfing:"看涨吞没",
    bearish_engulfing:"看跌吞没",dark_cloud:"乌云盖顶",piercing:"刺穿",morning_star:"早晨之星",evening_star:"黄昏之星",
    long_body:"长实体",long_lower:"长下影",long_upper:"长上影",doji:"十字",high_wave:"高浪",
    spinning_top:"纺锤",harami:"包孕",three_white_soldiers:"三白兵",three_black_crows:"三只乌鸦"};
  const states={pending:"待确认",confirmed:"已确认",invalidated:"反向失效",expired:"未确认到期"};
  const flags=(c.flags||[]).map(x=>names[x]||x);
  const turns=(c.turns||[]).map(v=>(names[v.name]||v.name)+"（"+states[v.state]+"）");
  if(c.window)flags.push(c.window.direction>0?"上升窗口":"下降窗口");
  return [...turns,...flags].join("、")||"未见特定形态";
}
function dayHistoryGap(slot){
  const through=slot.through&&slot.through<slot.target?"，三路共同历史截至 "+slot.through:"";
  return "制卡时，上一交易日的个股、市场和板块日线未齐"+through+
    "。本卡无法推算收盘价、上涨概率和放量概率，预期收益仅供诊断。";
}
function dayCandleView(x,price,mu,version,y=null,closeGap=null){
  if(!x)return box("");
  const h=x.heat, c=x.candle, spec=x.parameters;
  if(!spec?.ref||!x.target||!x.through||x.through>=x.target||
     (y&&(y.version!==version||y.parameters!==spec.ref)))return p("日线版本不一致，暂不显示该项。","warn");
  const out=box("day-terms",box("row",node("h4",x.target+" · 下一交易日"),pill(spec.version)));
  if(x.status==="lagged"){
    out.append(p(dayHistoryGap(x),"note"));
    return out;
  }
  const hot=h?.status==="ready";
  out.append(stats([["预期收盘价",money(price),"前收至收盘 "+ret(mu)],
     ["收盘上涨概率",pct(x.p_up,2),"波动 "+bp(x.sigma_close)],
     ["放量概率",hot?pct(h.probability,2):"缺成交量",hot?"每分钟量达到前五日均量的 "+num(h.threshold,2)+" 倍":"等待可比样本"],
     ["日线蜡烛图贡献",bp(x.contribution_bps),"计入日内一次 · 权重 "+num(spec.daily_weight,2)]]));
  if(c?.status==="ready"){
    const trend=c.trend==null?"趋势未就绪":c.trend===1?"此前上涨":c.trend===-1?"此前下跌":"此前横盘";
    out.append(p(x.through+" · "+trend+" · "+candleContext(c)+" · 方向分 "+num(c.score,4)),
      p("开 "+money(c.open)+"　高 "+money(c.high)+"　低 "+money(c.low)+"　收 "+money(c.close)+"　·　基础波动 "+bp(x.scale_bps),"note"));
  }else out.append(p(candleContext(c),"note"));
  if(hot)out.append(p("最近量比 "+num(h.last_ratio,2)+"。此前相同状态出现 "+h.samples+" 次，随后放量 "+h.events+" 次。按 "+h.all_samples+" 次可比转移的总体频率收缩。","note"));
  if(y)out.append(table(["成熟结果","实际","核对"],[
    closeGap==="CLOSE_ANCHOR_MISMATCH"?["收盘方向","前收不一致","未计分"]:
      ["收盘方向",y.up==null?"缺前收":y.up?"上涨":"未上涨","实际减预测 "+bp(y.error_bps)],
    ["交易热度",y.hot==null?"缺量比":(y.hot?"放量":"未放量")+" · "+num(y.ratio,2)+" 倍","概率平方误差 "+num(y.heat_brier,4)]]));
  out.append(details("日线形态、输入和参数版本",view({日卡版本:version,交易日:x.target,截至:x.through,形态:c,成交:h,参数:spec,实际:y})));
  return out;
}
function minuteCandleView(x,contribution,dayTerm){
  if(!x?.periods)return box("");
  const rows=Object.entries(x.periods).map(([k,v])=>[k+" 分钟",v.end?hm(v.end):"预热中",pct(v.weight,0),num(v.score,4),candleContext(v)]);
  return box("day-terms",
    p((Number.isFinite(contribution)?"分钟蜡烛图贡献 "+num(contribution,5)+" bp":"分钟蜡烛图尚未计入")+
      "　·　方向分 "+num(x.score,4)+"　·　权重 "+num(x.weight,2)),
    Number.isFinite(dayTerm)?p("日线贡献 "+num(dayTerm,4)+" bp 已在日卡内，由漂移传入，不再相加。","note"):box(""),
    table(["周期","最后闭合 ET","占比","方向分","形态与确认"],rows),
    details("查看已闭合 K 线与参数引用",view(x)));
}
function dailyTerms(r){
  const a=r.attribution;
  if(!a||a.version!==r.card_version||a.symbol!==r.symbol||a.target!==r.day)
    return p("无法按原版本核对这张日卡的分项。保留原结果，不采用后到资料。","warn");
  const {on,id,phi}=a.terms, b=v=>Number.isFinite(v)?num(v,4)+" bp":"—";
  const events=r.basis.events||[];
  const eventTerm=(key,v)=>events.some(e=>Number.isFinite(e[key]))?b(v):(events.length?"缺可用幅度":"无可计入事件");
  const info=box("day-terms",
    p(a.symbol+" · "+a.target+" · 日卡 "+short(a.version)+" · 截止 "+local(a.cutoff)+" ET"),
    p("每个时段把本股模型与市场 β 基准各取一半。下表分项为合并前的对数基点，按原精度求和。","note"),
    table(["收益分项","隔夜","日内"],[
      ["个股 α",b(on.alpha),b(id.alpha)],
      ["市场 β × 隔夜市场估计",b(on.market),"不适用"],
      ["板块 β × 隔夜板块估计",b(on.sector),"不适用"],
      ["隔夜预期 × −"+num(phi,3),"不适用",b(id.overnight)],
      ["事件已计入量",eventTerm("on",on.event),eventTerm("id",id.event)],
      ...(Number.isFinite(a.day_slot?.contribution_bps)?[
        ["其余弱信号","不适用",b(id.weak-2*a.day_slot.contribution_bps)],
        ["日线蜡烛图","不适用",b(2*a.day_slot.contribution_bps)]
      ]:[["弱信号已计入量","不适用",b(id.weak)]]),
      ["本股模型合计",b(on.raw),b(id.raw)],
      ["市场 β 基准",b(on.benchmark),b(id.benchmark)],
      ["合并后预期",b(on.final),b(id.final)]
    ]),
    p("前收至收盘 "+b(a.close)+"。日内回调项使用合并后的隔夜预期。未获准的事件幅度不参与求和。","note"));
  const basis=(v)=>v.basis==="premarket"?a.pre_day+" 盘前":"相邻收盘至开盘均值";
  const group=box("term-inputs",eventTable(["角色","隔夜输入","隔夜口径","日内基准输入"],[
    [a.market+" · 市场",b(a.market_forecast.on),basis(a.market_forecast),b(a.market_forecast.id)],
    [a.sector+" · 板块",b(a.sector_forecast.on),basis(a.sector_forecast),"不适用"]
  ]),p("历史均值使用 22 个交易日内的 21 组相邻数据。市场日内基准取后 21 天开盘至收盘的平均收益，再乘以市场 β。日线版本 "+short(a.panel_version)+"。","note"));
  if(a.lag)group.append(p("最近一个交易日资料不全，窗口截至 "+a.inputs[a.symbol].at(-1).day+"。","warn"));
  for(const code of [a.symbol,a.market,a.sector]){
    const series=a.inputs[code], pre=a.pre[code], last=series.at(-1);
    group.append(details(code+" · "+series[0].day+" 至 "+last.day,box("",
      p(last.source+" · "+(last.adjustment==="raw"?"未复权":"复权 "+(last.edition||""))+
        (pre?" · "+a.pre_day+" 盘前 "+b(pre.pre_bps)+" · "+pre.source+" · "+local(pre.available_at)+" ET 可知":" · 未取得可用盘前数据"),"note"),
      eventTable(["交易日","开盘","最高","最低","收盘","成交量","可知时刻 ET"],series.map(x=>
        [x.day,money(x.open),money(x.high),money(x.low),money(x.close),count(x.volume),local(x.available_at)])))));
  }
  info.append(details("估计所用的三路日线与盘前输入",group));
  const buckets=[],size=30/a.minutes;
  const time=k=>hm(Date.parse(a.session)+k*a.minutes*60000).slice(0,5);
  for(let i=0;i<a.slots.length;i+=size){
    const share=a.shares.slice(i,i+size).reduce((s,x)=>s+x,0);
    buckets.push([time(i)+" – "+time(i+size),pct(share,3),b(a.slots[i]),b(Math.sqrt(share)*a.sigma)]);
  }
  info.append(details("日内分时波动 · "+a.slots.length+" 格",box("term-risk",
    p("每 "+a.minutes+" 分钟一格，同一半小时内等分方差。全日波动 "+b(a.sigma)+"，"+
      (a.method==="rv_shrinkage"?"使用历史已实现波动与先验的收缩估计。":"沿用 U 形先验。")+"这里仅列先验风险，盘中预测另见「盘中预测」。","note"),
    eventTable(["时段 ET","方差份额","每格波动","半小时波动"],buckets))));
  return details("隔夜与日内预期如何算出",info);
}
function trialInputs(c,r){
  if(!r||r.card_version!==c.version||r.day!==c.target||r.symbol!==c.symbol||r.basis?.company?.version!==c.research_version)
    return p("这版试算未留存完整估计依据，不能用更新后的公司资料补算。","note");
  return box("day-origin",p("制卡研究 "+short(c.research_version)+" · 记录于 "+local(r.received_at)+" ET。下方按原卡核对，最新研究另列。","note"),
    dailyTerms(r),linkedResearch(r));
}
function linkedResearch(r){
  const basis=r.basis,firm=basis.company,fit=basis.fitted_company,cohort=basis.cohort,w=basis.coefficient_inputs;
  const score=x=>x.score==null?"暂无完整排名":num(x.score)+" 分 · 第 "+x.rank+" / "+x.ranked+" 名";
  const chosen=box("linked-scores",
    p(r.symbol+" · "+(firm.category||"未分组")+" · "+score(firm)),
    p("研究截止 "+local(firm.at)+" ET · 版本 "+short(firm.version)+"。已核材料 "+count(basis.registered)+
      " 份，新闻档案 "+count(basis.article_count)+" 条。","note"));
  if(firm.score_version||firm.covered_weight){
    if(firm.first_assessed_at&&firm.first_assessed_at!==firm.assessed_at)
      chosen.append(p("首次分项 "+local(firm.first_assessed_at)+" ET · 同业补齐 "+local(firm.assessed_at)+" ET","note"));
    chosen.append(p("分项评估 "+local(firm.assessed_at)+" ET · 评分版 "+short(firm.score_version)+" · 已覆盖 "+pct(firm.covered_weight,0)+" 的权重。","note"),
      table(["分项","原分","权重","加权分","依据"],weightKeys.map((k,i)=>{
        const a=firm.reasons[k],why=a?.reason||((a?.pct!=null)?num(a.pct)+"% · "+(a.method||"")+((a.peers!=null)?" · 同业 "+a.peers+" 家":""):"待补资料");
        return [dims[i],firm.scores[k],num(firm.weights[k],2)+"%",num(firm.contributions[k],4),why];
      })));
    if(firm.score==null)chosen.append(p("缺少有效分项或排名资格，分项区间仅供查阅。","note"));
  }else chosen.append(p("本次未取得有效的公司评分，试阅分数未用于这张卡。","note"));
  chosen.append(node("h4","同类估计与个股基线"),
    p(cohort.start+" 至 "+cohort.end+" · "+cohort.effective_sessions+" 个交易日 · "+
      (cohort.peers.length?"同业 "+cohort.peers.join("、"):"使用固定市场先验")),
    p("基线估计于 "+local(basis.fitted_at)+" ET，依据研究 "+short(fit.version)+"。"+
      (w.score==null?"当时缺完整评分，使用中性精度倍率。":"当时为 "+score(fit)+"。")+
      "精度倍率 "+num(w.multiplier,4)+"，调整个股观测权重。","note"));
  if(fit.version!==firm.version)chosen.append(p("当日研究已更新，基线沿用估计时的版本。","note"));
  const names={alpha_id_bps:"日内 α",alpha_on_bps:"隔夜 α",sigma_id_bps:"日内 σ",sigma_on_bps:"隔夜 σ"};
  chosen.append(table(["项目","先验","个股观测","收缩后估计"],Object.entries(names).map(([k,l])=>
    [l,bp(basis.precision[k]?.prior),bp(basis.precision[k]?.local),bp(r.parameters[k]?.estimate)])),
    p("市场 β "+num(r.parameters.beta_market?.estimate,4)+" · 板块 β "+num(r.parameters.beta_sector?.estimate,4),"note"));
  chosen.append(node("h4","每日更新"));
  chosen.append(volumeEffect(basis.risk));
  if(basis.events.length){
    chosen.append(table(["事件","首次可知 ET","可用 ET","年龄（交易日）","隔夜","日内","响应"],basis.events.map(x=>
      [({earnings:"财报",guidance:"公司指引",macro:"宏观",expiry:"到期"})[x.kind]||tr(x.kind),local(x.first_known_at),local(x.available_at),x.k,bp(x.on),bp(x.id),
       ({NO_COLD_AMPLITUDE:"缺少获准幅度",DECAY:"冷启动衰减",DECAY_EXPIRED:"已过衰减窗口"})[x.mode]||tr(x.mode)])));
    for(const x of basis.events)if(x.disclosure)chosen.append(disclosureEvidence(x.disclosure));
  }else chosen.append(p("此卡没有可计入收益的事件增量。","note"));
  if(r.event_results?.length){
    const issue={BEFORE_CLOSE:"尚未收盘",DIFFERENT_EVENT_EDITION:"事件或基准已换版",MISSING_EVENT_WINDOW:"无匹配的事件窗口",
      NO_PRE_EVENT_BETA:"缺事前市场或板块系数",PENDING_EVENT_RECEIPT:"等待标签登记",ADJUSTED_LABEL_MISSING:"缺同口径复权行情",
      PARTIAL_TRADE_MISSING:"缺事件后首笔合格成交",EVENT_INTERRUPTED:"窗口发生中断"};
    chosen.append(node("h4","事件标签 · 独立登记"),
      p("从个股收益中扣除事前估计的市场与板块影响。同一窗口可能受多条消息影响。","note"),
      table(["事件","进度","隔夜残差","日内残差","量比","跳空","登记时间 ET"],r.event_results.map(v=>[
        short(v.event_id),v.status==="mature"?(v.partial?"盘中起算":"已成熟"):issue[v.reason]||tr(v.reason),
        bp(v.on_bps),bp(v.id_bps),num(v.volume_ratio),v.gap==null?"—":v.gap?"是":"否",local(v.label_at)])),
      details("事件窗口、事前系数与标签来源",view(r.event_results)));
  }
  if(basis.tracked_events?.length&&r.event_windows?.length)chosen.append(
    node("h4","事件后续 · 第 0、1、2、3、5、10 个交易日"),
    eventWindows(basis.tracked_events,r.event_windows,["result",r.day,r.card_version,r.slot]));
  if(basis.titles.length)chosen.append(table(["证据","渠道","来源","标题","首次收件 ET"],basis.titles.map(x=>
    [short(x.ref),x.channel,x.publisher,x.title,local(x.first_seen_at)])));
  chosen.append(details("查看研究版本、证据引用和估计细节",view({评估:firm,估计时评分:fit,估计研究:basis.fitted_research,精度:w,
    同类:cohort,事件响应:basis.events,日内弱信号:basis.weak,风险:basis.risk,研究缺口:basis.gaps})));
  return details("当日公司评分与先验依据",chosen);
}
const candidateName=k=>({
 seed:"基础形态组合",gate_lookup:"状态门控",ofi:"订单流失衡",c2_marubozu:"两分钟光头光脚线",
 c2_spinning_top:"两分钟纺锤线",c2_doji_loose:"十字星宽松档",c2_doji_strict:"十字星严格档",
 c2_doji_body_ratio_x_vwap_distance:"十字星 × 距成交量加权均价",momentum_5m_x_volume_ratio:"五分钟动量 × 量比",
 c2_doji_body_ratio_x_momentum_15m:"十字星 × 十五分钟动量",c2_doji_body_ratio_x_ma10_distance:"十字星 × 距十格均线",
 c2_lower_long_x_low_distance:"长下影线 × 距日内低点",c2_upper_long_x_high_distance:"长上影线 × 距日内高点",
 c2_confirmed_hammer:"已确认锤子线",c2_confirmed_shooting_star:"已确认流星线",
 c2_confirmed_bullish_engulfing:"已确认看涨吞噬",c2_confirmed_bearish_engulfing:"已确认看跌吞噬",
 c2_confirmed_morning_star:"已确认启明星"
})[k]||k||"未标记";
function candidateComparison(x,actual){
  if(x.status==="invalid")return p("同期候选未通过签发核对，本格只显示主预测。","warn");
  if(x.status==="ineligible")return p("候选在模型冻结时尚未登记或当日尚未生效，本格只显示主预测。","warn");
  const scheme=x.plan,point=x.point;
  const out=box("block",node("h4","同期影子候选 · "+short(x.version)),
    p(candidateName(x.candidate_id)+"　·　样本外共同检验 "+count(x.validation_days)+" 日　·　"+x.effective_from+" 开始跟踪。","note"),
    p("主预测覆盖开盘首格，候选与订单流等基准从第 "+(scheme.first_slot+1)+" 格起共同对照。"+
      "常规日 "+scheme.regular+" 格，提前收盘日 "+scheme.early_close+" 格。","note"));
  if(x.status==="opening")out.append(p("本格不在共同窗口内，仅核对主预测。","note"));
  else if(!point)out.append(p("未取得同格候选，不能用本格计入完整比较日。","warn"));
  else{
    out.append(stats([["候选预测",bp(point.mean_bps),"波动 "+bp(point.sigma_bps)],
      ["实际",bp(actual),"同一六分钟窗口"],["实际减候选",bp(point.error_bps),actual==null?"待标签":hitText(point.hit)],
      ["候选上涨概率",pct(point.p_up,2),"对数得分 "+num(point.log_score,5)]]),
      p(x.control_available?"候选与原预测同时登记，未替换主预测。":"本格缺合格的真实订单流对照，不能计作有效比较日。","note"),
      details("候选版本与因子贡献",view({影子版本:x.version,发出:x.issued_at,记录:x.forecast_digest,门控:x.gate,贡献:x.contributions})));
  }
  return out;
}
const decisionName=status=>({SHADOW:"进入影子观察",REJECTED:"未通过",PENDING:"待补样本",QUEUED:"等待上一候选结束",
    VALIDATED_RESEARCH:"通过研究复核",SHADOW_LOSS:"未胜出",ROLLBACK_ALERT:"触发回退",UNVERIFIED_RETIREMENT:"缺移除依据"})[status]||tr(status);
const decisionReason=reason=>({NET_INCREMENT_DID_NOT_PASS:"扣成本增益未达门槛",S31_S34_WARMUP:"有效交易日不足",
    INSUFFICIENT_COMMON_OOS_DAYS:"共同样本外日不足",FRESH_OOS_REQUIRED:"等待未用过的检验日"})[reason]||tr(reason);
function trainingDisposition(t){
  const block=box("block decision-list");
  const previous=!t.decisions?.length&&t.last_decision;
  const choices=previous?previous.decisions:t.decisions;
  if(previous)block.append(node("h4","最近一次候选取舍"),
    p(local(previous.at)+" ET　·　适用日 "+previous.target+"　·　模型 "+short(previous.model_version)+
      (previous.candidate_version?"　·　影子版本 "+short(previous.candidate_version):""),"note"));
  if(choices?.length){
    block.append(table(["候选","共同检验日",previous?"当时处理":"本轮处理","原因"],choices.map(d=>[candidateName(d.candidate_id),
      d.review?.common_sessions!=null?count(d.review.common_sessions)+" 日":"—",decisionName(d.status),
      (d.reasons||[]).map(decisionReason).join("、")||(d.status==="SHADOW"?"通过样本外检验":"见候选取舍")])),details("候选取舍",view(previous||choices)));
  }
  const c=t.candidate;
  if(c){
    block.append(p(candidateName(c.candidate_id)+" · "+(c.active?"影子跟踪中 ":"影子复核结束 ")+short(c.version)+"　·　已配对 "+count(c.paired_days)+" 日　·　实钟连续有效 "+count(c.credited)+" / 10 日。"));
    if(c.evaluated)block.append(p(c.day+"　"+(c.paired==null?"当日缺完整比较依据，未计入配对日。":
      (c.primary!=null?"核对主预测 "+count(c.primary)+" 格，":"")+"共同比较 "+count(c.paired)+" 格。"+
      (c.valid?"已有独立实钟回执。":"未计入实钟有效日。")),"note"));
    if(c.sample)block.append(details("查看当日比较依据",view(c)));
  }
  return block;
}
function issueDetails(r,model){
  const c=r.cost_coverage||{outcome:"UNKNOWN"}, span=box("block");
  span.append(p("签发 "+local(r.issued_at)+" ET　·　"+tr(r.model_used)+"　·　以下均按签发时的输入核对。","note"));
  if(c.outcome==="UNKNOWN"){
    const why={COST_EXPIRED_AT_ISSUE:"成本凭证在签发时已过期",CONFLICTING_COSTS:"同时收到不一致的成本凭证",
      COST_INPUT_MISSING:"缺少签发时的行情",COST_INPUT_MISMATCH:"签发成本与原件不一致"};
    span.append(p((why[c.reason]||"往返成本不可核")+"，不提供方向建议。","callout"));
  }else{
    const covered=c.outcome==="COVERED", estimate=Math.abs(model.mean_bps);
    const precise=estimate!==c.round_trip_bps&&num(estimate,4)===num(c.round_trip_bps,4);
    const amount=v=>(precise?String(v):num(v,4))+" bp";
    span.append(p((covered?"已覆盖估计往返成本，仅作历史复盘。":"未覆盖往返成本，不提供方向建议。")+
      " 预测幅度 "+amount(estimate)+(covered?" > ":" ≤ ")+amount(c.round_trip_bps),"callout"));
    const f=c.basis, e=c.evidence;
    span.append(details("签发时的成本依据",box("",
      p("价差 "+amount(f.spread_bps)+" ＋ 入场滑点 "+amount(f.entry_slippage_bps)+" ＋ 退出滑点 "+amount(f.exit_slippage_bps)),
      p("同一时段 "+count(f.sample_count)+" 个样本　·　中位 "+amount(c.round_trip_bps)+"　·　压力档 "+amount(c.stress_bps)),
      p("样本截至 "+local(f.as_of)+" ET　·　收件 "+local(e.available_at)+" ET　·　有效至 "+local(e.valid_until)+" ET","note"),
      view({成本版本:f.cost_version,时段:f.time_bucket,来源:e.source,核对引用:e.verified_ref,样本摘要:e.digest}))));
  }
  if(r.candle)span.append(minuteCandleView(r.candle,r.candle_bps,r.daily_candle_bps));
  const parts=Object.entries(r.contributions||{}).sort((a,b)=>Math.abs(b[1])-Math.abs(a[1]));
  span.append(p("日卡漂移 "+bp(r.drift)+"　·　门控 "+num(r.gate)+"　·　"+
    (parts.length?"主要因子贡献（含门控）":r.model_used==="WARMUP_DRIFT"?"因子预热中，本格只用漂移" :Number.isFinite(r.candle_bps)?"本格采用漂移和蜡烛图贡献":"本格仅有漂移贡献"),"note"));
  if(parts.length)span.append(table(["因子","贡献"],parts.slice(0,5).map(([k,v])=>[candidateName(k),bp(v)])));
  return span;
}
function pendingWindow(r){
  const end=local(r.end)+" ET";
  switch(!r.reason&&r.window_ended===false?"BEFORE_WINDOW_END":r.reason){
    case "DAY_INTERRUPTED":return ["窗口中断 · 未计分",tr(r.reason)];
    case "ANCHOR_INTERRUPTED":return ["起价中断 · 未计分","签发后确认起价所在分钟的个股、市场或板块有交易中断，保留原预测，不计实际值和误差。"];
    case "WINDOW_INTERRUPTED":return ["窗口中断 · 未计分","六分钟窗口内存在停牌或资格中断，已保留当时预测。"];
    case "BEFORE_WINDOW_END":return ["窗口尚未结束","目标窗口至 "+end+"，结束后再核对同一标的的实际行情。"];
    case "DAILY_CLOSE_MISSING":return ["缺收盘行情","窗口已于 "+end+" 结束。收到 "+r.symbol+" 当日日线后自动核对。"];
    case "MARKET_MINUTE_CONFLICT":return ["同格行情冲突 · 未计分","本窗口的已闭合行情出现冲突。保留原预测，禁止改用其他终价。"];
    case "MARKET_MINUTE_EVIDENCE":return ["行情无法核实 · 未计分","请核对本窗口的授权、原件和收件回执。"];
    case "MINUTE_WINDOW_GAP":return ["缺分钟行情","窗口已于 "+end+" 结束。需补齐 "+r.symbol+" 同一窗口的六根已闭合分钟柱。"];
    case "LABEL_BASIS_MISMATCH":return ["行情口径不符","已有行情与签发时的来源或价格口径不一致。收到同来源、同口径的价格后再核算。"];
    case "WAITING_FOR_SETTLEMENT":return ["待结算","可比行情已到，等待结算任务登记独立标签。"];
    default:return ["等待独立标签","等待同一窗口的可比行情和结算凭据。"];
  }
}
function closingFacts(r){
  const c=r.closing,issued=r.status==="mature";
  const show=box("closing-facts",node("h4",r.symbol+" · "+r.day+"　事后收盘观测"));
  if(!c){
    const why={BEFORE_WINDOW_END:"收盘后再核对行情。",DAY_INTERRUPTED:"当日行情或资格中断，未生成收盘观测。",DAILY_CLOSE_MISSING:"尚无当日可核实的收盘行情。"};
    show.append(p(why[r.close_reason]||"缺少同口径的收盘原件。","note"));
    return show;
  }
  const last=c.days.at(-1),bar=c.inputs[r.day];
  if(c.symbol!==r.symbol||c.day!==r.day||last?.day!==r.day||!bar||!last.snapshot_ref||
      bar.snapshot_ref!==last.snapshot_ref||issued&&(c.at!==r.label_cutoff||
      ["open","close","source","available_at"].some(k=>bar[k]!==r.prices.session[k]))){
    show.append(p("收盘原件与当前标的或窗口不一致，暂不显示观测。","warn"));
    return show;
  }
  const {basis,source}=marketFacts(c,c.inputs,c.at);
  show.append(p((issued?"与结算使用同一份日线。":"当日没有签发日卡。这些行情仅供事后查阅，不计入预测成绩。")+
    "行情截至 "+local(c.at)+" ET，未回填当时的输入。","note"),
    p("跳空 "+bp(last.gap_bps)+"　·　前收到收盘 "+bp(last.return_bps)+"　·　收盘位置 "+pct(last.close_position)+
      "　·　成交量 "+count(bar.volume)),
    details("核对两日交易观测与原件",box("",basis,source)));
  if(r.post_close){
    show.append(postPrice(r.symbol,r.day,bar,r.post_close,r.as_of),
      p("盘后观测单独更新，日卡仍按正盘收盘价结算。","note"));
  }
  if(issued&&c.inferences?.length)show.append(marketInferences(c));
  return show;
}
// The live page re-reads both the clock and the historical record every
// five seconds. Keep just disclosure positions for this issue, never its DOM,
// forecasts or labels. Missing/withdrawn data cannot be recovered from here.
const openResults=new Map();
function keepResultPlace(root,identity){
  const key=JSON.stringify(identity);
  const opened=openResults.get(key)||new Set();
  const titles=new Map();
  for(const section of root.querySelectorAll("details")){
    if(section.parentElement?.classList.contains("event-windows"))continue;
    const caption=section.querySelector(":scope > summary")?.textContent;
    if(!caption)continue;
    // Residual details have the realized value in the title. D+ and date
    // identify the window even when the outcome becomes available later.
    const label=caption.split("　核对日内残差")[0];
    const n=titles.get(label)||0;
    titles.set(label,n+1);
    const id=JSON.stringify([label,n]);
    if(opened.has(id))section.open=true;
    section.addEventListener("toggle",()=>{
      if(!section.isConnected)return;
      if(section.open)opened.add(id);else opened.delete(id);
      openResults.delete(key);
      if(opened.size)openResults.set(key,opened);
      if(openResults.size>8)openResults.delete(openResults.keys().next().value);
    });
  }
  return root;
}
function reserveResultSpace(node,identity){
  const key=JSON.stringify(identity);
  const same=[...document.querySelectorAll("[data-journal]")].find(x=>x.dataset.journal===key);
  node.dataset.journal=key;
  if(same)node.style.minHeight=same.getBoundingClientRect().height+"px";
}
const comparisonGaps={SHORT_WINDOW:"闭合历史不足六分钟",WINDOW_GAP:"窗口内缺少已核时格",
  WINDOW_RESTART:"窗口跨过数据重置",WINDOW_MISMATCH:"窗口的行情、时点或版本不一致",
  SEGMENT_OUTPUT_MISMATCH:"分段预测与概率或收盘价不一致",SEGMENT_RECEIPT:"分段记录未通过核对",
  MISSING_MEAN_UNCERTAINTY:"历史均值缺少不确定性估计",SEGMENT_INPUT_MISMATCH:"日卡与历史输入不一致"};
function alternativeRow(r,x,actual,rows){
  const a=x.alternative,minute=r.slot!=null;
  const invalid=()=>p("同窗候选未能核对，保留已核实的原始结果。","warn");
  if(!a)return x.comparison_gap?invalid():box("");
  if(a.card_version!==r.card_version||a.issued_at!==x.issued_at||
      a.issued_at!==(minute?r.issued_at:r.activated_at)||
      a.version!==(minute?"SV136-W6":"day-segments/1"))return invalid();
  if(a.gap)return p(a.version+" 未发出，"+(comparisonGaps[a.gap]||"未通过输入核对")+"。","note");
  const v=a.forecast;
  if(!v?.available||v.method!==(minute?"window":"segments")||v.sigma_bps!==x.forecast.sigma_bps||
      ![v.mean_bps,v.p_up,v.sigma_bps].every(Number.isFinite))return invalid();
  if(minute){
    if(a.window_end!==r.start||a.horizon_end!==r.end||
        Date.parse(a.window_end)-Date.parse(a.window_start)!==360000||
        Date.parse(a.horizon_end)-Date.parse(a.window_end)!==360000)return invalid();
    rows.push(scoreLine("window",v,actual));
    return p(a.version+"　"+hm(a.window_start)+" 至 "+hm(a.window_end)+" ET，共 "+a.slots+
      " 个已闭合时格，平均残差 "+bp(a.window_bps)+"。预测窗口从 "+hm(r.start)+" 开始。","note");
  }
  if(a.event!==x.event)return invalid();
  rows.push(scoreLine("segments",v,actual));
  return p(a.version+"　隔夜 "+bp(a.mu_on)+"，盘中 "+bp(a.mu_id)+"，分别保留历史均值的 "+
    pct(a.weight_on)+" 和 "+pct(a.weight_id)+"。相对上一候选 "+bp(a.delta_bps)+
    "，候选收盘价 "+money(a.price)+"。"+(a.unpriced_events?"部分事件缺少影响估计。":""),"note");
}
function residualComparison(r){
  const x=r.residual_comparison;
  if(!x||!["fixture","replay"].includes(r.mode)||x.card_version!==r.card_version)return box("");
  const minute=r.slot!=null,point=x.forecast,where=minute?"未来六分钟":"次日收盘";
  const primary=r.points.find(v=>v.target===(minute?"six_minutes":"close"));
  if(!primary||!point?.available||(minute&&r.issued_at!==x.issued_at))return box("");
  const mismatch=!minute&&r.close_gap==="CLOSE_ANCHOR_MISMATCH",actual=mismatch?null:primary.actual_bps;
  const event={matched:"已复核的首版事件与残差同向",missing_or_partial:"事件材料不完整，仅比较价格部分",
    no_directional_event:"没有可用的方向事件",no_matching_event:"没有匹配首版事件"};
  const phase={open:"开盘",middle:"日中",close:"尾盘"},risk={low:"低波动",high:"高波动",unknown:"波动分位未知"};
  const note=minute
    ? phase[x.phase]+" · "+risk[x.risk]+"，以残差反向的 "+pct(x.fraction,2)+" 计算漂移，按预测波动限幅。"
    : (event[x.event]||"事件状态待核对")+"，反转系数乘 "+num(x.damping,3)+"。"+
      (x.beta_method==="fixed_market_prior"?"沿用固定市场先验，板块权重为零。":"")+"候选收盘价 "+money(x.price)+"。";
  const rows=[scoreLine("model",primary.model,actual),scoreLine("residual",point,actual)];
  const next=alternativeRow(r,x,actual,rows);
  return details("隔离研究 · "+where+"残差候选",box("block residual",
    p(x.version+"　·　"+local(x.issued_at)+" ET 同窗保存，原预测仍生效。","note"),
    p("个股残差 "+bp(x.residual_bps)+"。"+note+
      (Number.isFinite(x.delta_bps)?"相对原模型 "+bp(x.delta_bps)+"。":"")),next,
    mismatch?p("前收不一致，原模型和候选均不计收盘成绩。","warn"):box(""),
    table(["版本","预测","上涨概率","波动","实际","实际减预测","方向","对数得分"],rows)));
}
function frozenComparison(r,item){
  const x=r.shrink_comparison;
  if(!x||x.card!==r.card_version||x.primary!==r.prediction_ref||x.issued_at!==r.issued_at||
     Date.parse(x.horizon_end)!==Date.parse(r.end)||Date.parse(x.locked_at)>Date.parse(r.issued_at))
    return p("收缩候选缺少同一时点的有效记录，仅显示已核对的预测。","warn");
  const actual=item.actual_bps,rows=[scoreLine("model",item.model,actual)];
  const alt=r.residual_comparison?.alternative;
  if(alt?.forecast?.available&&alt.issued_at===x.issued_at&&alt.card_version===x.card)
    rows.push(scoreLine("window",alt.forecast,actual));
  rows.push(scoreLine("shrink",x.forecast,actual));
  const cause=x.gap==="NO_WINDOW"?"连续六分钟输入不齐":"成熟训练日不足两天";
  const effect=x.status==="research"?(x.coefficient===0?"权重为零，本格保留原预测。":"按冻结权重修正原预测。"):cause+"，本格沿用原预测。";
  const prior=x.prior_up==null?"训练期方向先验未知，成熟方向样本不足。":
    "训练期上涨概率 "+pct(x.prior_up,2)+"，来自此前 "+x.prior_days+" 日的 "+x.prior_samples+" 个非平盘结果。"+
    (actual==null?"等待目标窗口成熟。":actual===0?"实际平盘，不计概率。":(x.prior_up===0.5?"中性不投票":hitText(x.prior_hit))+"，Brier "+num(x.prior_brier,6)+"。");
  return details("隔离研究 · 训练期先验与六分钟收缩",box("block frozen-fit",
    p(x.version+" · "+local(x.locked_at)+" ET 冻结 · "+short(x.fit_digest),"note"),
    p("拟合使用此前 "+x.days+" 日的 "+x.samples+" 个成熟窗口，权重 "+num(x.coefficient,4)+"。"+effect),
    p(prior,"note"),table(["版本","预测","上涨概率","波动","实际","实际减预测","方向","对数得分"],rows)));
}
function pricingResult(r){
  if(r.status==="missing"||r.status==="stopped"){
    const blocked=box("",p((r.status==="stopped"?"已停报":"没有签发记录")+" · "+r.day+"　"+r.symbol,"warn"),
      gaps(r.gaps||[r.reason]),p("只显示该日已落账的结果，缺失时格不重新签发。","note"));
    if(r.status==="stopped")blocked.append(openingHistory(r.opening),missingDaily(r.missing,r.cutoff));
    if(r.status==="stopped"&&r.slot==null)blocked.append(closingFacts(r));
    return blocked;
  }
  const isSlot=r.slot!=null,trip=r.downstream,t=r.training,n=r.next_activation;
  const item=r.points.find(x=>x.target===(isSlot?"six_minutes":"intraday"));
  const [sign,whyPending]=r.status==="mature"?["已核实际值"]:pendingWindow(r);
  const name=r.symbol+"　"+r.day+(isSlot?"　"+hm(r.start)+" – "+hm(r.end):"　"+r.revision);
  const out=box("outcome",box("row",node("h4",name),pill(sign,r.status!=="mature")));
  if(r.bar_study)out.append(p("历史 K 线模拟 · 每根闭合后 1 秒进入回放。真实收件较晚，不代表当时能够收到。","note"));
  out.append(stats([[isSlot?"六分钟估计":"日内估计",ret(item.model.mean_bps),bp(item.model.mean_bps)],
      ["实际",ret(item.actual_bps),bp(item.actual_bps)],
      ["实际减预测",bp(item.model.error_bps),item.actual_bps==null?"未计分":hitText(item.model.hit)],
      [isSlot?"上涨概率":"日内上涨概率",pct(item.model.p_up,2),"预测波动 "+bp(item.model.sigma_bps)]]));
  const mismatch=!isSlot&&r.close_gap==="CLOSE_ANCHOR_MISMATCH";
  const actual=v=>mismatch&&v.target!=="intraday"?null:v.actual_bps;
  if(mismatch)out.append(p("制卡前收 "+money(r.card_previous_close)+" 与结算前收 "+money(r.prices?.previous?.close)+
    " 不一致。保留原预测，前收到开盘、前收到收盘及上涨概率不计分。日内与交易热度单独核算。","warn"));
  if(!isSlot&&r.day_slot)out.append(dayCandleView(r.day_slot,r.implied_close,r.points.find(v=>v.target==="close")?.model?.mean_bps,r.card_version,r.day_outcome,r.close_gap));
  if(!isSlot&&r.day_slot?.status==="lagged")out.append(p(
    "前收至收盘仅核对收益和分布误差。原日卡未给出收盘上涨概率，不计收盘方向命中。隔夜和日内概率按各自时段的收益分布换算。","note"));
  const cols=["目标或基准","预测","上涨概率","波动","实际","实际减预测","方向","对数得分"];
  out.append(table(cols,r.points.map(v=>scoreLine(v.target,v.model,actual(v)))));
  if(r.prices){
    const z=r.prices;
    out.append(p(isSlot?"起点 "+money(z.base)+"　终点 "+money(z.last.close)+"　于 "+local(z.last.archive_received_at||z.last.available_at)+" ET 收到终点":
      "参考前收 "+money(z.previous?.close)+"　开盘 "+money(z.session.open)+"　收盘 "+money(z.session.close)+"　于 "+local(z.session.archive_received_at||z.session.available_at)+" ET 收到当日日线"));
    if(r.label_cutoff&&Date.parse(r.label_cutoff)!==Date.parse(r.label_at)){
      out.append(p("结算行情截至 "+local(r.label_cutoff)+" ET，标签在 "+(Date.parse(r.label_at)-Date.parse(r.label_cutoff))+" 毫秒后登记。","note"));
    }
    out.append(p("标签登记于 "+local(r.label_at)+" ET。误差以对数基点计算，正值表示实际值高于预测。","note"));
  }else out.append(p(whyPending+" 缺失和中断均不按零值计分。",!r.reason&&r.window_ended===false?"note":"warn"));
  if(!isSlot&&r.status==="mature")out.append(closingFacts(r));
  const paired=r.points.filter(x=>x.controls.length);
  if(paired.length)out.append(details("同一窗口的基准与冻结版",box("",...paired.map(z=>box("",node("h4",scoreLabels[z.target]),
    table(cols,[scoreLine("model",z.model,actual(z)),...z.controls.map(x=>scoreLine(x.method,x,actual(z)))]))))));
  out.append(p("输入截止 "+local(isSlot?r.input_cutoff:r.cutoff)+" ET　·　日卡 "+short(r.card_version)+"　·　盘中参数 "+short(r.model_version),"note"));
  if(isSlot)out.append(issueDetails(r,item.model));
  if(isSlot&&["fixture","replay"].includes(r.mode)&&r.residual_gap==="RESIDUAL_SPEC_UNAVAILABLE"){
    out.append(p("隔离研究的六分钟残差参数缺失或版本不符，本格仅显示原模型结果。","note"));
  }else if(r.residual_comparison)out.append(residualComparison(r));
  if(isSlot&&["fixture","replay"].includes(r.mode)&&(r.shrink_comparison||r.shrink_gap))
    out.append(frozenComparison(r,item));
  if(r.candidate)out.append(candidateComparison(r.candidate,item.actual_bps));
  if(r.opening)out.append(details("盘前各版与实际启用记录",openingHistory(r.opening,r.card_version)));
  if(!isSlot)out.append(dailyTerms(r));
  if(r.basis)out.append(linkedResearch(r));
  const evidence=box("",r.input_bars.some(Boolean)?box("",table(["代码","交易日","终点","开盘","收盘","成交量","资料来源","可知时间 ET"],
    r.input_bars.filter(Boolean).map(b=>[b.symbol,b.day,hm(b.end),money(b.open),money(b.close),count(b.volume),b.source,local(b.available_at)])),
    p("表中为输入窗口末端取得的行情。先验卡使用截至 "+r.window_end+" 的历史序列。","note")):
      p("未能核对当时的输入行情，暂不显示价格。","warn"),
    table(["基线","日卡启用 ET","趋势","震荡","事件","此前日内误差数"],[[short(r.baseline_version),local(r.activated_at),
      pct(r.regime.trend),pct(r.regime.range),pct(r.regime.event),r.calibration_errors]]),
    details("完整版本与输入引用",view({研究:r.research_ref,基线:r.baseline_version,先验:r.card_version,
      参数:r.model_version,模型记录:r.model_ref,特征:r.features_digest,预测:r.prediction_ref,实际值来源:r.source,估计参数:r.parameters})));
  if(isSlot)evidence.append(view({漂移:r.drift,门控:r.gate,贡献:r.contributions}));
  out.append(details(isSlot?"核对同格输入与特征":"核对当时日线、三阶段估计和版本",evidence));
  if(r.minute_scheduled===false)out.append(p("本次未安排盘中预测，仅核对日线结果。"));
  else if(trip)out.append(p("同版日卡实际用于 "+trip.count+" 个盘中预测，停报 "+trip.stopped+" 格。"+
    (trip.count?"首末格为 "+hm(trip.first)+" 至 "+hm(trip.last)+" ET。":"没有已发时格证明盘中使用。")));
  out.append(node("h4","下一周期如何处理"));
  if(t){
    out.append(p(local(t.at)+" ET　·　可用分钟样本 "+count(t.samples)+"，新候选 "+t.new_candidates+"。"+
      (t.label_known?"本次标签已在当时登记。":"本次标签在当时尚不可用。")));
    if(!t.active)out.append(p("未启用新的盘中因子模型。"+(t.gaps||[]).map(tr).join(" · "),"note"));
    if(t.decisions?.length||t.candidate||t.last_decision)out.append(trainingDisposition(t));
  }else{
    out.append(p("在本次可见范围内，尚无同一配置的后续训练记录。","note"));
    if(r.last_decision)out.append(trainingDisposition({last_decision:r.last_decision}));
  }
  if(n?.issued){
    out.append(p(n.day+" 启用日卡 "+short(n.card_version)+"，采用 "+n.errors_used+" 条已成熟日内误差。"+
      (r.minute_scheduled===false?"":
        (n.model_version===r.model_version?"盘中参数保持 "+short(n.model_version):"盘中参数变更为 "+short(n.model_version))+"。"+
        (n.first_consumed?"首次实际预测在 "+hm(n.first_consumed)+" ET。":"未发现该日已发的盘中预测。"))));
  }else out.append(p(n?n.day+" 未启用日卡。":"当前范围尚无下一次同配置启用记录。","note"));
  return keepResultPlace(out,["research",r.run,r.symbol,r.day,r.slot,r.card_version,r.prediction_ref]);
}
// Poll visible journal entries even when the live tiles have not changed.
// The last projection is held only by this DOM instance, never by navigation.
const journalChecks=new WeakMap();
function pollJournals(root){
  for(const item of root.querySelectorAll("[data-journal]"))journalChecks.get(item)?.();
}
function journalRevision(entry){
  // Top-level as_of is the query clock. Nested cutoffs belong to the result.
  return JSON.stringify({...entry,as_of:undefined});
}
function resultBlock({symbol,day,run="",slot=null,choices=[],auto=false,stopped=false}){
  const heading=slot!=null?"历史时格与六分钟实际值":stopped?"当日未发卡 · 收盘后核对":"历史日卡与实际值";
  const out=panel(heading,p((run?"隔离回放 · "+run:"本机记录")+"　·　单独查看事后结果，原预测不变。","note"));
  const body=box("block");
  let serial=0,reading=false,version=null;
  async function show(date,background=false){
    if(background&&reading)return;
    const stamp=++serial;
    reading=true;
    if(!background){
      version=null;
      reserveResultSpace(body,["research",run,symbol,date,slot]);
      body.replaceChildren(p("正在读取 "+symbol+" 的 "+date+" 记录…","note"));
    }
    const params=new URLSearchParams({symbol,day:date});
    if(run)params.set("run",run);
    if(slot!=null)params.set("slot",slot);
    try{
      const resp=await fetch("/api/result?"+params,{cache:"no-store",signal:AbortSignal.timeout(run?145000:18000)});
      if(!resp.ok)throw Error();
      const value=await resp.json();
      if(stamp!==serial)return;
      if(value.symbol!==symbol||value.day!==date||value.slot!==slot||(value.run||"")!==run)throw Error();
      const next=journalRevision(value);
      if(next===version)return;
      body.replaceChildren(pricingResult(value));
      version=next;
    }catch{
      if(stamp===serial){
        version=null;
        body.replaceChildren(p("无法核对同一标的和窗口的记录。","warn"),button("重读该日",()=>show(date)));
      }
    }finally{
      if(stamp===serial){reading=false;body.style.minHeight="";}
    }
  }
  if(auto&&!choices.length)journalChecks.set(body,()=>show(day,true));
  if(choices.length)out.append(stampedSelector("核对交易日",choices.map(d=>[d,symbol+" · "+d]),day,show));
  out.append(body);
  if(auto)show(day);else body.append(button(stopped?"查看事后收盘行情":"查看事后结果与后续模型",()=>show(day)));
  return out;
}


// Previously computed single-stock development sample. Its day, clock, model
// and read permissions are independent of both the local and replay journals.
// Keep only an expiring cursor in this tab. Every render still reads the
// authorized files. Do not restore a payload, an order or a live selection.
function sampleLocation(search){
  const q=new URLSearchParams(search);
  if(!q.has("sample"))return null;
  const sample=q.get("sample"),day=q.get("day"),slot=q.get("slot");
  if([...q].length!==3||!/^[a-f0-9]{24}$/.test(sample)||!/^\d{4}-\d\d-\d\d$/.test(day)||
      !/^(0|[1-9]\d{0,2})$/.test(slot))return {invalid:true};
  return {sample,day,slot};
}
const pointKey="research.history-point.v1";
let pointChoice;
function recallPoint(now){
  try{
    const s=pointChoice||JSON.parse(sessionStorage.getItem(pointKey));
    if(s&&Number.isFinite(s.checked)&&Number.isFinite(s.until)&&s.checked<=now&&now<s.until&&
      typeof s.symbol==="string"&&/^[A-Z][A-Z0-9.-]{0,11}$/.test(s.symbol)&&
      typeof s.day==="string"&&/^\d{4}-\d{2}-\d{2}$/.test(s.day)&&
      (s.slot===null||Number.isInteger(s.slot)&&s.slot>=0&&s.slot<1000)){
      const ask={symbol:s.symbol,day:s.day};
      if(s.slot!==null)ask.slot=String(s.slot);
      return ask;
    }
  }catch{}
  storePoint(null);
  return {};
}
function storePoint(v){
  pointChoice=v?{symbol:v.symbol,day:v.day,slot:v.slot??null,
    checked:Date.parse(v.checked_at),until:Date.parse(v.valid_until)}:null;
  try{
    if(pointChoice)sessionStorage.setItem(pointKey,JSON.stringify(pointChoice));
    else sessionStorage.removeItem(pointKey);
  }catch{}
}
function requestPoint(v,options){
  if(!v.symbols.includes(options.symbol)||!v.days.includes(options.day)||
    options.slot!==undefined&&!v.slots.some(s=>String(s.slot)===options.slot))return false;
  storePoint({...options,slot:options.slot===undefined?null:Number(options.slot),
    checked_at:v.checked_at,valid_until:v.valid_until});
  return true;
}
function samePoint(asked,v){
  return (asked.sample===undefined||asked.sample===v.sample)&&
    (asked.symbol===undefined||asked.symbol===v.symbol)&&v.symbols.includes(v.symbol)&&
    (asked.day===undefined||asked.day===v.day)&&v.days.includes(v.day)&&
    (asked.slot===undefined||asked.slot===String(v.slot))&&
    (v.slot==null?v.reason==="NO_ISSUED_SLOT"&&!v.slots.some(s=>s.issued):
      v.slots.some(s=>s.slot===v.slot&&s.issued===Boolean(v.point)));
}
let archivedPoint=null,pointTimer;
function forgetPoint(drop=false){
  clearTimeout(pointTimer);
  if(archivedPoint){
    archivedPoint.stop?.abort();
    archivedPoint.node.replaceChildren();
  }
  archivedPoint=null;
  if(drop)pointChoice=undefined;
}
function pointCurrent(now){
  if(!archivedPoint)return false;
  if(now<archivedPoint.seen||now>=archivedPoint.until){forgetPoint();return false}
  archivedPoint.seen=now;return true;
}
const pointMessages={
  SAMPLE_UNAVAILABLE:"此链接与已核材料、日期或时格不符，未载入其他记录。",
  SHORT_WINDOW:"开盘后尚不足 30 分钟，等待完整窗口。",GAP_SLOTS:"本日行情曾断档，后续格未发。请改选较早的已发格或其他日期。",
  NO_ISSUED_SLOT:"当日没有可核的已发时格。",MISSING_SIX_MINUTES:"目标窗口缺行情，实际值与误差留缺。",
  SYMBOL_OUT_OF_SCOPE:"股票不在这批已核样本中。",DAY_OUT_OF_SCOPE:"日期不在这批已核样本中。",
  SLOT_OUT_OF_SCOPE:"时格超出交易时段。",END_OF_DEVELOPMENT:"已到开发段边界。",NO_UPDATE:"本轮没有新版本。",
  missing:"本机缺完整研究原件。",expired:"已过原件核验有效期。",unverified:"历史原件核验失败。"
};
const dayControlGap={NO_MARKET_FORECAST:"同格市场未发",SHORT_HISTORY:"估计 β 的共同历史不足",MARKET_VARIANCE:"市场波动不可用"};
function dayReviewOK(v){
  const r=v.day_review;
  if(!v.point)return r==null;
  if(!r||r.day!==v.day||r.symbol!==v.symbol||r.version!==v.point.version||
    ![r.scheduled,r.issued,r.short_window,r.gap_slots,r.labeled,r.missing_targets,r.paired,r.unpaired].every(n=>Number.isInteger(n)&&n>=0)||
    r.scheduled!==v.slots.length||r.issued!==v.slots.filter(a=>a.issued).length||
    r.scheduled!==r.issued+r.short_window+r.gap_slots||r.issued!==r.labeled+r.missing_targets||
    r.labeled!==r.paired+r.unpaired)return false;
  function validGroup(group,keys){
    return keys.every(k=>{
      const x=group?.sides?.[k];
      return x&&Number.isFinite(x.mae_bps)&&Number.isFinite(x.rmse_bps)&&Number.isFinite(x.log_score)&&
        [x.covered_80,x.covered_90].every(p=>Number.isFinite(p)&&p>=0&&p<=1)&&
        [x.width_80_bps,x.width_90_bps,x.sigma_bps].every(w=>Number.isFinite(w)&&w>0)&&
        (k==="model"||Number.isFinite(group.delta?.[k]))&&
        Number.isInteger(x.hits)&&Number.isInteger(x.votes)&&x.hits>=0&&x.hits<=x.votes&&x.votes<=group.n&&
        (!k.includes("zero")||x.votes===0)&&
        (x.votes?Math.abs(x.hit_rate-x.hits/x.votes)<1e-12:x.hit_rate===null);
    });
  }
  if(r.labeled&&!validGroup(r.all_labeled,["model","original_zero"]))return false;
  if(r.paired&&!validGroup(r.common,["model","zero_prediction","market_beta","original_zero"]))return false;
  return (r.labeled?r.all_labeled?.n===r.labeled:r.all_labeled===null)&&
    (r.paired?r.common?.n===r.paired:r.common===null);
}
function historyReview(r){
  const names={model:"个股模型",original_zero:"原零收益",zero_prediction:"同风险零收益",market_beta:"同格市场 β"};
  const block=box("block history-day",node("h4",r.symbol+"　"+r.day+" · 当日六分钟复盘"),
    p(count(r.scheduled)+" 格中，预热 "+count(r.short_window)+" 格，行情断档后停报 "+count(r.gap_slots)+" 格。模型 "+short(r.version)+"。","note"),
    stats([["已发",count(r.issued),"每两分钟一格"],["可评分",count(r.labeled),"缺实际值 "+count(r.missing_targets)+" 格"],
      ["三方共同",count(r.paired),"未配对 "+count(r.unpaired)+" 格"],["平均绝对误差",bp(r.all_labeled?.sides.model.mae_bps),"全部可评分的个股预测"]]));
  if(r.unpaired)block.append(p(Object.entries(r.unmatched_reasons).map(([k,n])=>(dayControlGap[k]||"缺市场对照")+" "+count(n)+" 格").join("，")+"。","warn"));
  function section(title,g){
    if(!g)return box("block",node("h4",title),p("没有满足这组要求的样本。","note"));
    const rows=["model","zero_prediction","market_beta","original_zero"].filter(k=>g.sides[k]).map(key=>[key,g.sides[key]]).map(([key,x])=>[
      names[key],num(x.mae_bps),num(x.rmse_bps),x.votes?x.hits+"/"+x.votes+" · "+pct(x.hit_rate):key.includes("zero")?"不适用":"无有效票",
      num(x.log_score,6),num(g.delta[key],6),num(x.sigma_bps),
      pct(x.covered_80)+" / "+num(x.width_80_bps),pct(x.covered_90)+" / "+num(x.width_90_bps)]);
    return box("block event-calculation",node("h4",title+" · "+count(g.n)+" 格"),
      eventTable(["方法","平均绝对误差","均方根误差","方向命中","平均对数分","模型减对照","波动 σ","80% 覆盖 / 宽度","90% 覆盖 / 宽度"],rows));
  }
  block.append(section("全部有实际值的预测",r.all_labeled),section("同格市场可比样本",r.common),
    p("误差、波动和区间宽度用 bp 表示。对数分越高越好，分差为模型减该行对照。原零收益单独估波动，另两项对照沿用个股波动。","note"),
    p("实际不变不投方向票，零收益基准不判方向。相邻六分钟窗口有重叠，单日仅供描述，不计影子日。","note"));
  return block;
}
function pointOutput(v){
  const x=v.point,f=v.follow_up;
  const out=box("block");
  if(v.reason)out.append(p(pointMessages[v.reason]||pointMessages[v.status]||"本格无法核验。","warn"));
  if(!x){
    const end=v.slots?.find(a=>a.slot===v.slot)?.end;
    if(end)out.prepend(node("h4",v.symbol+"　"+v.day+"　"+hm(end)+" ET · 未发"));
    return out;
  }
  const title=v.symbol+"　"+v.day+"　"+hm(x.slot_end)+" – "+hm(x.horizon_end)+" ET";
  out.append(box("row",node("h4",title),pill(x.actual_bps!=null?"已核结果":"标签缺失",x.actual_bps==null)),
    stats([["六分钟预期",ret(x.mean_bps),num(x.mean_bps,4)+" bp"],["上涨概率",pct(x.p_up,2),"由原正态分布换算"],
      ["实际涨跌",ret(x.actual_bps),bp(x.actual_bps)],["实际减预测",bp(x.error_bps),x.hit==null?"无有效票":hitText(x.hit)]]),
    p("预测波动 "+bp(x.sigma_bps)+"　·　模型 "+short(x.version)+"　·　估计至 "+x.through+"　·　"+count(x.fit_rows)+" 个训练样本。"),
    p("往返成本不可核，不提供交易方向。历史原价无当年实收时钟、板块指数及完整订单流。","note"));
  const factors={bar_2_bps:"最近 2 分钟",momentum_5_bps:"5 分钟动量",momentum_15_bps:"15 分钟动量",momentum_30_bps:"30 分钟动量"};
  const deltas=x.inputs.map(a=>[factors[a.name]||a.name,num(a.value_bps,4),num(a.contribution_bps,4)]);
  out.append(box("cols",box("",node("h4","当时输入与贡献"),
      table(["因子","原值 bp","贡献 bp"],[["截距","—",num(x.intercept_bps,4)],...deltas])),
    box("event-calculation",node("h4","同一窗口对照"),eventTable(["方法","估计 bp","误差 bp","波动 bp","对数分"],[
      ["个股模型",num(x.mean_bps,4),num(x.error_bps,4),num(x.sigma_bps),num(x.log_score,6)],
      ["原零收益",num(x.zero_bps,4),num(x.actual_bps,4),num(x.zero_sigma_bps),num(x.zero_log_score,6)],
      ["同风险零收益",num(x.zero_bps,4),num(x.actual_bps,4),num(x.sigma_bps),num(x.matched_zero_log_score,6)],
      ["同格市场 β",num(x.market_beta_bps,4),num(x.actual_bps!=null&&x.market_beta_bps!=null?x.actual_bps-x.market_beta_bps:null,4),
        num(x.market_beta_bps!=null?x.sigma_bps:null),num(x.market_beta_log_score,6)]]),
      p(x.market_gap?dayControlGap[x.market_gap]||"缺市场对照。":"同格市场估计 "+bp(x.market_mean_bps)+"，β 为 "+num(x.market_beta,4)+"。","note"))));
  if(f){
    out.append(node("h4","后续更新与实际加载"),
      p(f.next_version?f.next_day+" 加载 "+short(f.next_version)+"，只用截至 "+f.next_through+" 的标签。":pointMessages[f.next_reason]||"缺下一日记录。"),
      p((f.included_in_update?"本格进入本日更新。":"本格未进入本日更新。")+"本轮合计新增 "+count(f.added_rows)+" 行。"+
        (f.effective_day?"按两日滞后规则，"+f.effective_day+" 加载更新版 "+short(f.updated_version)+"。":pointMessages[f.effective_reason]||"没有后续生效记录。")));
  }
  out.append(historyReview(v.day_review));
  out.append(details("核对来源、时钟和版本",view({来源:v.evidence.source,研究:v.evidence.study,旧版快照:v.as_of,独立复演:v.reviewed_at,
    本次读取:v.checked_at,模型:x.version,预测:v.evidence.forecast_sha256,标签:v.evidence.review_sha256,
    市场对照:v.evidence.beta_forecast_sha256,对照复核:v.evidence.beta_review_sha256,次日版本:f?.next_version,更新版:f?.updated_version})));
  return out;
}
function historyPoint(link=null,remote=false){
  const route=link?location.search:"";
  if(pointCurrent(Date.now())&&archivedPoint.route===route)return archivedPoint.node;
  forgetPoint();
  const content=box("block");
  const group=panel("按股票和时格复盘",p("既有个股研究 · 开发样本。选择只影响本区，不改变当前选股，不计入近期回放或影子日。","note"),content);
  const state={node:group,route,until:Infinity,seen:Date.now(),serial:0};
  archivedPoint=state;
  if(link){
    const back=node("a","返回盘中预测，改选历史时格","sample-link");
    back.href="/#live";
    group.append(back);
    if(link.invalid){
      content.replaceChildren(p(pointMessages.SAMPLE_UNAVAILABLE,"warn"));
      return group;
    }
  }
  async function select(options){
    const id=++state.serial;
    state.stop?.abort();state.stop=new AbortController();
    content.replaceChildren(p(remote||link?"正在核对历史输入和已封存结果，首次取回可能需要稍候…":"正在读取当时的输入、预测和结果…","note"));
    try{
      const query=new URLSearchParams(options);
      const response=await fetch("/api/history-point?"+query,{cache:"no-store",
        signal:AbortSignal.any([state.stop.signal,AbortSignal.timeout(remote||link?175000:18000)])});
      if(!response.ok)throw Error();
      const v=await response.json();
      if(archivedPoint!==state||id!==state.serial)return;
      const now=Date.now(),until=Date.parse(v.valid_until),checked=Date.parse(v.checked_at);
      if(!v.history_only||v.production!==false||v.orders!==false||v.day_credit!==0||v.eligible!==false||
        !["verified","gap","out_of_scope"].includes(v.status)||now<state.seen||
        !(Date.parse(v.as_of)<=checked&&checked<=now&&now<until)){
        content.replaceChildren(p(pointMessages[v.status]||"本机历史材料当前不可用。","warn"),button("重新读取",()=>select(options)));
        return;
      }
      state.until=until;state.seen=now;
      clearTimeout(pointTimer);
      pointTimer=setTimeout(()=>{if(archivedPoint===state){forgetPoint();reload()}},Math.min(2147483600,until-now+10));
      if(v.status==="out_of_scope"){
        content.replaceChildren(p(pointMessages[v.reason]||"选择超出可核范围。"));
        if(!link)content.append(button("选择可用范围",()=>{storePoint(null);select({});}));
        return;
      }
      if(!samePoint(options,v))throw Error();
      function choose(query){
        if(requestPoint(v,query))return select(query);
      }
      const fields=box("pickers",
        stampedSelector("复盘股票",v.symbols.map(s=>[s,s]),v.symbol,s=>choose({symbol:s,day:v.day})),
        stampedSelector("复盘日期",v.days.map(d=>[d,d]),v.day,d=>choose({symbol:v.symbol,day:d})));
      if(v.slots.length){
        const items=v.slots.map(z=>[String(z.slot),hm(z.end)+(z.issued?"":" · 未发")]);
        if(v.slot==null)items.unshift(["","全天未发"]);
        fields.append(stampedSelector("复盘时格",items,String(v.slot??""),
          k=>choose(k===""?{symbol:v.symbol,day:v.day}:{symbol:v.symbol,day:v.day,slot:k})));
      }
      fields.append(button("回到初始样本",()=>{storePoint(null);select({});}));
      if(v.point&&(!v.evidence?.checked_prices||v.slots.find(a=>a.slot===v.slot)?.end!==v.point.slot_end))throw Error();
      if(!dayReviewOK(v))throw Error();
      if(link){
        if(v.slot==null)throw Error();
        const back=group.querySelector(".sample-link");
        back.onclick=()=>storePoint(v);
        content.replaceChildren(pointOutput(v));
      }else{
        if(v.slot!=null&&/^[a-f0-9]{24}$/.test(v.sample)){
          const jump=node("a","打开本格结果链接","sample-link");
          jump.href="/?"+new URLSearchParams({sample:v.sample,day:v.day,slot:String(v.slot)})+"#live";
          fields.append(jump);
        }
        content.replaceChildren(fields,pointOutput(v));
        storePoint(v);
      }
    }catch{
      if(archivedPoint===state&&id===state.serial)content.replaceChildren(p("无法核对当时的价格或预测记录。","warn"),button("重读原件",()=>select(options)));
    }
  }
  if(remote&&!link)content.append(p("早期开发样本已归档。按需取回原始记录，闲置后释放，不影响正在运行的预测。","note"),
    button("取回历史样本",()=>select(recallPoint(Date.now()))));
  else select(link||recallPoint(Date.now()));
  return group;
}

// Keep live tiles on their real clock. Browse the local journal independently of
// today's selection. Remember the small navigation key, never a forecast or a label.
const localChoices=new Map();
function journalPicker(rows,intraday,approved=false){
  const days=rows.filter(d=>!intraday||d.slots.length);
  if(!days.length)return null;
  const title=(approved?"核准影子":"本机研究")+(intraday?"时格":"日卡");
  const store="research.journal."+title;
  const content=box("block");
  const group=panel(title+"复盘",p("按当日锁定的标的和时格查看历史。这里的选择不改变当前跟踪对象。","note"),content);
  let saved=localChoices.get(store);
  if(!saved)try{saved=JSON.parse(sessionStorage.getItem(store))}catch{}
  const key=d=>d.day+"/"+d.symbol;
  function choose(row,which){
    const options=row.slots;
    const entry=intraday&&(options.find(x=>x[0]===which)||options.find(x=>x[3])||options.find(x=>x[2]&&x[3]!==null)||options[0]);
    const slot=entry?entry[0]:null;
    const choice={id:key(row),slot};
    localChoices.set(store,choice);
    try{sessionStorage.setItem(store,JSON.stringify(choice))}catch{}
    const dateField=stampedSelector(title+"交易日",days.map(d=>[key(d),d.symbol+" · "+d.day+
      (d.issued?d.labeled===null?" · 标签未通过":d.labeled?" · 已核结果":"":" · 未启用")]),key(row),k=>choose(days.find(d=>key(d)===k)));
    const bar=box("row",dateField);
    if(entry)bar.append(stampedSelector(title+"时间",options.map(([i,t,issued,labeled])=>
      [String(i),hm(t)+(issued===null?" · 已隔离":labeled===null?" · 标签未通过":labeled?" · 已核结果":issued?" · 无标签":" · 停报")]),String(slot),i=>choose(row,Number(i))));
    const query={symbol:row.symbol,day:row.day,slot,auto:true};
    const rejected=entry?entry[3]===null:row.labeled===null;
    content.replaceChildren(bar,rejected?p("此项标签的登记时间与结算任务不符。请核对原始收件记录，当前未计误差。","warn"):approved?approvedResult(query):resultBlock(query));
  }
  choose(days.find(d=>key(d)===saved?.id)||days.find(d=>d.issued&&(intraday?d.slots.some(x=>x[2]&&x[3]!==null):d.labeled!==null))||days[0],saved?.slot);
  return group;
}

const shadowReasons={
  GATE_VALIDATION:"门控复核与模型评估无法对应，等待核准原件。",
  GATE_TABLE_PIN:"门控表与批准版本不一致，等待完整原件。",
  UNMAPPED_GATE:"条件门控表缺少状态档位，本次无法加载模型。",
  GATE_VALUE:"门控倍率超出该档范围，需要重新复核。",
  GATE_EXTREME:"高波动倍率与基础档不相符，本次无法加载模型。",
  PRIOR_INPUT_REVOKED:"该版输入已撤回，需重新核定",PRIOR_DRAFT_MISSING:"待复核原件缺失",PRIOR_DRAFT_CONFLICT:"待核草案或原始输入已更改，已撤下",
  PRIOR_CONFIG:"日卡原件或保管目录配置不合格",PRIOR_PROFILE_MISSING:"缺少盘前授权输入配置",
  PRIOR_DATE_MISSING:"当日尚无盘前输入",PRIOR_V1_MISSING:"缺少当日 v1 的原件配置",PRIOR_CLOCK:"原件尚不可用或超过时限",
  PRIOR_INPUT_MISSING:"周包或日频增量原件未到",PRIOR_INPUT_PIN:"原件不匹配",PRIOR_VERSION:"版本不符或未到截止时间",
  R02_CANDLE_2M_WARMUP:"等待第一根完整的 2 分钟 K 线，开盘连续时最早 09:32 ET。",
  R02_CANDLE_6M_WARMUP:"等待第一根完整的 6 分钟 K 线，开盘连续时最早 09:36 ET。",
  R02_CANDLE_12M_WARMUP:"等待第一根完整的 12 分钟 K 线，开盘连续时最早 09:42 ET。",
  R02_DISTANCE_2M_WARMUP:"距离形态需要前五根完整的 2 分钟柱，开盘连续时最早 09:42 ET。",
  R02_DISTANCE_6M_WARMUP:"距离形态需要前五根完整的 6 分钟柱，开盘连续时最早 10:06 ET。",
  R02_DISTANCE_12M_WARMUP:"距离形态需要前五根完整的 12 分钟柱，开盘连续时最早 10:42 ET。",
  R02_MOMENTUM_5M_WARMUP:"5 分钟动量预热中，开盘连续时最早 09:36 ET。复牌后重新累计。",
  R02_MOMENTUM_15M_WARMUP:"15 分钟动量预热中，开盘连续时最早 09:46 ET。复牌后重新累计。",
  R02_MOMENTUM_30M_WARMUP:"30 分钟动量预热中，开盘连续时最早 10:00 ET。复牌后重新累计。",
  R02_MOMENTUM_5M_REFERENCE:"缺 5 分钟动量对应的独立波动率核准记录，本格停报。",
  R02_MOMENTUM_15M_REFERENCE:"缺 15 分钟动量对应的独立波动率核准记录，本格停报。",
  R02_MOMENTUM_30M_REFERENCE:"缺 30 分钟动量对应的独立波动率核准记录，本格停报。",
  R02_MOMENTUM_REFERENCE:"动量对应的独立波动率核准记录不符，请检查日卡与复核原件。",
  R02_MOMENTUM_SCALE:"该回看窗口的日卡方差不足，无法计算动量，需重新复核波动率。",
  R02_MOMENTUM_CLOCK:"动量时间与已闭合的决策格不符，请检查分钟收件和日卡时段。",
  R09_DUAL_APPROVAL:"盘前缺少双路独立许可或七秒选择规则，日卡仍可查看。",
  R09_MODEL_SCOPE:"备选模型与主模型的标的、日卡、行情或规则不匹配，待独立复核。",
  R09_READY_CLOCK:"订单流入件和复核时刻不相容，需要新时格核收。",
  R09_CHOICE_CHANGED:"两路选择或所选原件有变，本格已撤下，等待下一格。",
  R09_CHOICE_REQUIRED:"找不到所选模型记录，不能追发本格。",
  R09_EARLY_LOCK:"未到规定的七秒选择时点。",
  R09_LATE_REVIEW:"核验完成已超过七秒截止，不能补选。",
  R09_NOT_VERIFIED_BY_CUTOFF:"七秒内未完成独立复核，等待下一格。",
  R09_PROXY_INPUT:"代理原件须为单独收件的逐笔成交，不能混用盘口。",
  R09_MODEL_REJECTED:"该路模型未通过本格就绪核验。",
  R09_GATE_EXPIRED:"这一路已核验，但凭据在第七秒或更早到期。",
  R09_GATE_CONFLICT:"截至第七秒，同一根分钟柱已收到相矛盾的订单流。",
  R09_GATE_WITHDRAWN:"第七秒核对时，原件或其复核已缺失或变更。",
  R09_GATE_UNCERTAIN:"跨过选择时点后发现原件有变，无法确认第七秒的状态。",
  R09_NO_READY_FLOW:"第七秒未能确定可用模型，本格停报，等待下一格。",
  R09_MIXED_FLOW_DAY:"两套模型分格使用，保留组合表现，分开估计。",
  R02_FLOW_AUTHORITY:"主模型缺少独立核准的逐笔来源或训练版本。日卡仍可核对。",
  R02_FLOW_SOURCE:"逐笔来源、场所或对应的分钟原件不符，待同口径新格。",
  R02_FLOW_MISSING:"未收到本格主因子所需的盘口或成交，待下一格原件与复核到齐。",
  R02_REVERSAL_PROFILE:"反转周期、形态或方向倍率未获本版核准。等待新版盘前原件。",
  R02_REVERSAL_SESSION:"本交易日不足以形成完整确认窗口，等待适用交易日。",
  R02_REVERSAL_WARMUP:"开盘或复牌后的完整 K 线不足，继续等待本周期收盘。",
  R02_REVERSAL_CLOCK:"形态或确认收盘与交易时格不符，待重新核准。",
  R02_RESTART_HISTORY:"历史记录的复牌起点相互矛盾，待同一来源重核。当前格不发出。",
  R02_REVERSAL_HISTORY:"同一历史窗口的价格、来源或形态不一致，待复核历史。",
  R02_REVERSAL_GEOMETRY:"所需形态柱振幅或实体为零，本格无法判断。",
  R02_REVERSAL_BACKGROUND:"此前窗口的实体或波动不足，无法确认趋势背景。等待新的完整窗口。",
  R02_REVERSAL_REFERENCE:"缺少同一日卡和时格的反转形态复核件，等待下一格。",
  R02_REVERSAL_PRICES:"形态价格与已闭合的分钟原件不一致，已撤下本格。",
  R02_FLOW_PENDING:"已收到订单流核验件，但采样结束时尚未生效。等待下一格。",
  R02_FLOW_REVIEW:"缺少本格主模型订单流回执，独立对照回执不能代用。",
  R02_FLOW_CONFLICT:"本格订单流原件有冲突，待下一格核准的单一原件。",
  R02_FLOW_CHANGED:"订单流原件或回执已变更，当前格已撤下。",
  R02_FLOW_PROOF:"主模型订单流回执与所用原件不符，待重新核准。",
  R02_FLOW_TAPE:"盘口或成交断序、缺前档或方向不明，待下一格完整原件。",
  R02_FLOW_CLOCK:"订单流与复核未在格末后七秒内到齐，不追发本格。",
  R02_FLOW_HISTORY:"历史订单流数值或来源无法核对，待重核历史。",
  FLOW_NO_ANCHOR:"成交窗口之前缺少连续记录。开盘或复牌后需重新积累。",
  R02_RESIDUAL_REFERENCE:"三路残差缺本格独立回执，待核下一格。",
  R02_RESIDUAL_BASELINE:"所用周度系数与日卡基线不符或未获核准，待新版完整签件。",
  R02_RESIDUAL_MAPPING:"市场、板块指数与原估计口径未核。待独立核准映射。",
  R02_RESIDUAL_CONTINUITY:"相邻历史时格的前收、原件或复牌分界不一致。待核准连续历史后重算。",
  R02_RESIDUAL_HISTORY:"历史残差与当时可用的原件不符。待新核准历史。",
  R02_RESIDUAL_CLOCK:"残差窗口不完整，待连续已闭合的两分钟行情。",
  R02_RESIDUAL_PRICES:"残差起止价格或三路依据不匹配，待核下一格。",
  R02_OPENING_PLAN:"开盘方案与模型因子或交易时段不一致。待独立复核新版本。",
  R02_OPENING_REFERENCE:"缺本格开盘方案核准记录。本格停报，待核下一格。",
  R02_OPENING_INTERRUPTED:"预热期间行情中断。等待连续行情及全部因子重新就绪。",
  R02_OPENING_CLOCK:"开盘时格与预热方案不一致。本格停报。",
  R02_OPENING_OPERAND:"形态预热中，交互项所需的位置或 VWAP 资料缺失。待完整时格。",
  R02_OPENING_DIRECTION:"该预热记录带有不适用的方向，已隔离。仅可查原记录摘要。",
  R02_OPENING_REQUIRED:"已到可用时点的因子缺失。待完整时格。",
  R02_VOLUME_HISTORY:"同格历史量比无效。请核对原始成交量、历史均量及独立签件。",
  R02_VOLUME_PROFILE:"量比参考资料的版本、时格或成交量不符，请重新核准盘前资料。",
  R02_VOLUME_SCOPE:"量比窗口与当日股票、日历或收盘时格不符。",
  R02_VOLUME_DATES:"需要最近 20 个同长度交易日的相同时格，不得跳过缺日。",
  R02_VOLUME_MISSING:"此前 20 个同长度交易日的同格成交量未齐。本格停报，待完整时格。",
  R02_VOLUME_ZERO_MEAN:"同格 20 日均量为零，量比无定义。本格停报。",
  R02_VOLUME_CURRENT:"本格个股两分钟成交量未核，待下一格原件齐全。",
  R02_VOLUME_REFERENCE:"缺本格量比的独立核准记录。本格停报，待核下一格。",
  R02_FEATURE_SET:"因子版本与盘前批准不符，请重新核对模型与来源。",
  R02_UNSUPPORTED:"该版未核准这些因子，需匹配的模型、历史及独立复核。",
  R02_MA10_WARMUP:"十格均线预热中。需从开盘或复牌起积满十根完整的两分钟柱，开盘连续时最早 09:50 ET 可计算。",
  R02_MISSING_CURRENT:"本格缺少模型要求的原始值，待下一格三路输入齐全后重算。",
  R02_MISSING_OR_WARMUP:"同位置历史未满，连续值需 252 个同长交易日，形态标记需 20 日。缺口不填零。",
  R02_INSUFFICIENT_PHASES:"完整的半小时时段少于三个，需补齐历史后重新核验。",
  R02_ZERO_SCALE:"同位置历史没有可用波动，暂停标准化，等待新一期历史通过复核。",
  R02_MISSING_PANEL:"缺盘前冻结的同位置历史",R02_PANEL_PIN:"历史与已核准版本不符",FEATURE_CHANGED:"待核特征已变化",
  SHADOW_NOT_ENABLED:"未启用核准影子投递",NO_APPROVED_ACTIVATION:"本日尚无已启用的核准日卡",
  CONFIG_MISSING:"缺少独立授权配置",NO_SHADOW_DAY:"当日不在获准日程内",SHADOW_INDEPENDENCE:"交付和验收来源未分开",
  NO_SHADOW_REVIEW:"缺少盘前复核原件",SHADOW_EXPIRED:"授权已过期",SHADOW_VALIDITY:"分钟许可或行情有效期与原件不符",PRIVATE_INPUT:"原件的文件权限不符合要求",PRIVATE_DIRECTORY:"保管目录的权限不符合要求",SHADOW_CLOCK:"签发时钟回退",SHADOW_SLOT_EXPIRED:"本格已过期",
  GATE_LINK:"送审包与训练记录不符，等待独立复核原件",GATE_ORIGIN:"缺少原提案或同次送审记录",
  GATE_LINK_CLOCK:"拟合、送审或审批时序无效，等待符合时钟的新版本",GATE_NOT_PENDING:"送审资格已失效，等待重新检验",
  GATE_SOURCE_RETIRED:"提案依据已撤回，等待新来源",GATE_PANEL_WITHDRAWN:"原配对样本已失效，等待新检验段",
  GATE_FIT_CHANGED:"模型与送审系数或全表不符，等待匹配版本",GATE_EVALUATION_CHANGED:"复核结果与送审样本或对照不符",
  GATE_FAMILY:"检验项目与预登记不一致，需独立复核",
  DAILY_ARCHIVE_UNAVAILABLE:"缺少已审核的日卡原件",NO_VALIDATED_SLOT_MODEL:"缺已验证的盘中模型",
  SHADOW_ROSTER:"股票、同业或指数与获准名单不符",SHADOW_SELECTION:"所选组合与锁定版本不符",
  WAITING_FOR_SLOT:"等待本日首个已闭合时格",NO_SLOT_REVIEW:"缺本格的独立回执",NO_FEATURE_DELIVERY:"缺本格特征原件",
  HALTED_OR_WARMUP:"停牌或复牌预热中，需连续两根已闭合分钟线",
  SHADOW_MINUTE_GAP:"缺同一时格的三路完整行情",SHADOW_MINUTE_MISMATCH:"分钟行情与受验原件不一致",
  SHADOW_RECEIPT_CLOCK:"实收或复核时间不在准入窗口",SHADOW_SLOT_REVIEW:"本格独立回执未通过",
  SHADOW_MODEL_CLOCK:"模型尚未生效",LATE_COMPUTE:"本格计算已超过十秒",SHADOW_CODE_CHANGED:"盘中程序版本变化",
  SHADOW_ANCHOR_INTERRUPTED:"起价所在分钟有交易中断，保留原预测，不计实际值和误差",
  SHADOW_LABEL_GAP:"缺少已核验的同窗价格，待原始行情到齐后由结算任务复核",
  SHADOW_LABEL_BASIS:"价格口径不一致，需核对币种、复权和交易场所",SHADOW_WINDOW_INTERRUPTION:"预测窗口内有停牌或交易中断，本格不计分",
  SHADOW_DAY_INTERRUPTION:"当日有交易中断，无法按完整交易日计分",SHADOW_ANCHOR:"原始起点行情不一致，需复核",
  WAITING_FOR_SETTLEMENT:"价格已到，待结算任务登记实际值",ISSUE_INTERRUPTION:"行情中断，当前值已撤下",
  WAIT_NEW_SLOT:"原时格曾中断，等下一合格时格",HOLD_PART1:"日频保护尚未解除",HOLD_PART2:"盘中保护尚未解除",INPUT_PIN:"原件与独立复核摘要不一致"
};
function shadowGaps(items){
  return p(items.map(k=>shadowReasons[k]||tr(k)).join(" · "),"warn");
}
function dailyOrigin(d){
  const source=d.draft_origin,r=d.release;
  const line=box("prior-lineage");
  if(source){
    if(source.prior_card_id!==d.prior.prior_card_id||source.version!==d.version||source.message_id!==r?.message_id)throw Error();
    line.append(p("采用本机草案 "+short(source.draft_pin)+"　·　输入 "+short(source.input_pin)+"　·　登记 "+local(source.observed_at)+" ET"));
  }else line.append(p("核准日卡未关联到可核实的本机草案。","note"));
  if(r)line.append(p("交付 "+local(r.generated_at)+" ET　·　收件 "+local(r.received_at)+" ET　·　生效 "+local(r.effective_from)+" ET","note"));
  return line;
}
function verifiedDay(d){
  if(!d.issued)return shadowGaps(d.gaps);
  const c=d.prior,b=d.weekly.baseline,regime=c.regime;
  const out=box("block",box("row",node("h4",d.symbol+"　"+d.day+"　"+d.version),pill("先验 "+short(c.prior_card_id))),
    stats([["隔夜预期",ret(c.mu_on_bps),bp(c.mu_on_bps)],["日内预期",ret(c.mu_id_bps),bp(c.mu_id_bps)],
      ["日内波动",bp(c.sigma_day_bps),c.rv_basis],["有效样本",count(b.effective_sessions),"截至 "+b.window_end]]),
    table(["趋势","震荡","事件","市场 β","板块 β","前收"],[[pct(regime.trend),pct(regime.range_bound),pct(regime.event),
        num(b.beta_market?.estimate??b.beta_market,4),num(b.beta_sector?.estimate??b.beta_sector,4),money(c.previous_close)]]),
    p("输入截止 "+local(c.cutoff_at)+" ET　·　启用 "+local(d.at)+" ET　·　"+(d.slot_ready?"盘中预载 "+short(d.model_digest):"盘中未就绪")),
    dailyOrigin(d),details("同类估计、周基线和事件响应",view(d.weekly)),
    details("核对获准事件、原件和版本",view({时点与来源:d.source,日卡:c,周度回执:d.weekly_receipt,
           版本:d.archive_digest,复核:d.reviewed_digest,盘前授权:d.opening_pin,日卡交付:d.release,采用草案:d.draft_origin})));
  return out;
}
function orderComparison(c){
  const states={FLOW_NO_ANCHOR:"首档缺少窗口前的连续盘口",NO_ORDER_FLOW:"未收到同格核准盘口",
    NO_CONTROL_REVIEW:"缺本格独立盘口回执，已撤下对照",PRIVATE_INPUT:"盘口原件权限异常，已撤下对照",FLOW_CHANGED:"盘口原件有冲突",FLOW_LATE:"整包晚于可用期限",FLOW_SOURCE:"数据源或场所不在获准范围",
    MISSING_OR_WARMUP:"同位置历史不足",ZERO_SCALE:"历史尺度为零",INSUFFICIENT_PHASES:"完整时段不足三个",
    FLOW_OPENING:"开盘预热格只记录盘口，不做共同对照",NO_OFI_MODEL:"缺少开盘前冻结的订单流系数",FLOW_NOT_ELIGIBLE:"逐笔不连续或超时",PROXY_ONLY:"仅有成交方向代理"};
  const v=c.raw,n=c.norm;
  const out=box("block",node("h4","独立订单流对照"));
  if(v)out.append(p((c.mode==="TRUE_OFI"?"最优盘口净变化 ":"成交量方向代理 ")+num(v.raw,2)+"　·　"+v.venue+"　·　"+v.source));
  if(n)out.append(p("同位置历史 "+n.observations+" / "+n.required+" 日　·　标准化值 "+num(n.value,5)+"　·　订单流系数 "+num(c.beta,5)));
  if(c.mean_bps!=null)out.append(p("仅用订单流的预期 "+num(c.mean_bps,5)+" bp　·　对照版本 "+short(c.model)));
  else out.append(p((states[c.reason]||tr(c.reason))+"，不参与真订单流评分。","note"));
  out.append(details("核对盘口时钟、来源与对照版本",view(c)));
  return out;
}
function tradeReadings(r,d){
  const o=r.primary_flow,f=r.forecast,x=r.features,series=d?.primary_series;
  const quotes=f?.ofi_mode==="TRUE_OFI",key=quotes?"primary_ofi":"signed_volume";
  const mode=quotes?"TRUE_OFI":"SIGNED_VOLUME_PROXY",method=quotes?"reviewed-best-quotes/1":"reviewed-tick-rule/1";
  const factors=(x?.factors||[]).filter(k=>["signed_volume","primary_ofi"].includes(k.factor_id));
  if(!factors.length&&!o&&!series&&!["TRUE_OFI","SIGNED_VOLUME_PROXY"].includes(f?.ofi_mode))return null;
  const fail=()=>p("主模型"+(quotes?"的最优盘口":"的逐笔成交")+"和本格回执不一致，已撤下该格结果。","warn");
  const factor=factors[0],v=factor?.value,q=o?.proof;
  const t=Date.parse(r.end),start=Date.parse(o?.start),stamp=Date.parse(o?.sampled_at),
    from=Date.parse(o?.valid_from),last=Date.parse(o?.last_at),first=Date.parse(o?.anchor_at),
    posted=Date.parse(o?.provider_at),received=Date.parse(o?.received_at),approved=Date.parse(q?.verified_at);
  const terms=f?.contributions?.filter(c=>c.factor_id===key)||[],delta=terms[0]?.contribution_bps;
  if(!o||!q||!Number.isInteger(r.slot)||r.slot<1||r.slot!==o.slot||o.symbol!==r.symbol||o.day!==r.day||
     o.method!==method||o.mode!==mode||o.factor_id!==key||factor?.factor_id!==key||f.ofi_mode!==mode||x?.ofi_mode!==mode||
     ((series||quotes)&&(!series||series.profile!==o.profile||series.method!==o.method||
       series.series_ref!==o.series||series.factor_id!==key))||
     x.instrument_id!==r.symbol||x.target_session!==r.day||x.slot_minutes!==2||f.slot_end!==o.end||
     Date.parse(o.end)!==t||Date.parse(x.slot_end)!==t||start+120000!==t||Date.parse(factor?.source_bar_end)!==t||
     Date.parse(factor?.effective_from)!==t||!x.feature_snapshot_id||f.feature_snapshot_id!==x.feature_snapshot_id||
     !o.minute||o.minute!==r.anchors?.equity?.bar_hash||!o.tape||!o.anchor||!o.series||!o.panel||!o.profile||
     !o.reference||o.reference!==x.order_flow_quality_ref||!r.proof?.approved_refs?.includes(o.reference)||
     q.schema!=="reviewed-flow-factor/1"||q.purpose!=="M3_FACTOR"||q.complete!==true||
     q.slot!==r.slot||q.symbol!==r.symbol||q.day!==r.day||q.series_ref!==o.series||
     !q.opening_pin||q.opening_pin!==r.proof.opening_pin||!q.reviewer||q.reviewer!==r.proof.reviewer||
     !(from<=first&&first<start&&start<=last&&last<t&&t<=posted&&posted<=received&&received<=stamp&&
       posted<=approved&&approved<=stamp&&stamp<=t+7000&&stamp===Date.parse(x.received_at)&&
       stamp<=Date.parse(x.available_at)&&Date.parse(x.available_at)<=Date.parse(f.issued_at))||
     !Number.isInteger(o.count)||!Number.isFinite(o.raw)||(quotes?
        (!Number.isInteger(o.updates)||o.updates<1||o.count<=o.updates||!o.prior_quote||!o.last_quote||
         !(first<=Date.parse(o.prior_at)&&Date.parse(o.prior_at)<start)||o.volume!=null||o.trades!=null):
        (!Number.isInteger(o.trades)||o.trades<1||o.count<=o.trades||!Number.isFinite(o.volume)||
         o.volume<=0||Math.abs(o.raw)>o.volume||o.updates!=null))||
     factors.length!==1||terms.length!==1||!Number.isFinite(delta)||v?.transform!=="WINSOR_Z"||
     v.reference_ref!==o.series||v.raw!==o.raw||!Number.isFinite(v.z))return {error:fail()};
  if(quotes)return {body:box("block used-book",node("h4","最优盘口订单流　"+hm(o.start)+" – "+hm(o.end)+" ET"),
    stats([["盘口净变化",num(o.raw,2),o.updates+" 次档位更新"],
           ["时段标准化",num(v.z,5),"同源历史盘口"],
           ["预测贡献",num(delta,5)+" bp","已计入主模型"]]),
    p("按最优买卖价和挂量逐次计算净变化。窗口前最后一档用于计算首个变化，独立对照另行核准。","note"),
    table(["场所","来源","前一档 ET","末次更新 ET"],[[o.venue,o.source,hm(o.prior_at),hm(o.last_at)]]),
    p("收件 "+hm(o.received_at)+" ET　·　核准 "+hm(q.verified_at)+" ET　·　系列 "+short(o.series),"note"),
    details("核对盘口原件摘要、历史和回执",view(o)))};
  return {body:box("block used-trades",node("h4","有符号成交量代理　"+hm(o.start)+" – "+hm(o.end)+" ET"),
    stats([["有符号成交量",num(o.raw,2),o.trades+" 笔成交，共 "+num(o.volume,2)],
           ["时段标准化",num(v.z,5),"逐笔成交同一时段"],
           ["预测贡献",num(delta,5)+" bp","已计入主模型"]]),
    p("按逐笔价格变动判定方向。同价沿用最近已知方向，窗口前的成交只用于确定方向。独立盘口对照另算。","note"),
    table(["场所","来源","前置成交","最后成交","收件","核准"],
      [[o.venue,o.source,hm(o.anchor_at),hm(o.last_at),hm(o.received_at),hm(q.verified_at)]]),
    details("核对逐笔原件摘要、历史和回执",view(o)))};
}
function candleReadings(r){
  const f=r.forecast,x=r.features;
  const bars=(x?.factors||[]).filter(a=>/^c(2|6|12)_(?!(confirmed|weak)_flag_)/.test(a.factor_id));
  if(!bars.length)return null;
  const fail=()=>p("形态因子的来源时点或版本无法核对，请重新读取该格。","warn");
  const used=new Map(f.contributions.map(v=>[v.factor_id,v.contribution_bps])),end=Date.parse(f.slot_end);
  if(!Number.isInteger(r.slot)||r.slot<0||x.slot_minutes!==2||x.instrument_id!==r.symbol||x.target_session!==r.day||
    !x.feature_snapshot_id||f.feature_snapshot_id!==x.feature_snapshot_id||x.prior_card_id!==f.prior_card_id||
    !Number.isFinite(end)||end!==Date.parse(x.slot_end)||end!==Date.parse(r.end))return fail();
  const elapsed=2*(r.slot+1),rows=[];
  const labels={body_ratio:"实体占比",close_pos:"收盘位置",doji_body_ratio:"十字星",marubozu:"光头光脚",
    upper_long:"长上影",lower_long:"长下影",spinning_top:"螺旋桨",harami:"孕线",body_z:"实体标准分",near:"近距",far:"远距",equal:"等距"};
  for(const item of bars){
    const key=item.factor_id,[,minutes,field]=key.match(/^c(2|6|12)_(.*)$/),span=Number(minutes);
    const close=end-(elapsed%span)*60000,intersection=field.includes("_x_");
    const v=item.value,binary=v?.transform==="CENTER_BINARY",scaled=binary?v.centered:v?.z;
    if(span>elapsed||Date.parse(item.source_bar_end)!==(intersection?end:close)||Date.parse(item.effective_from)!==end||
      !Number.isFinite(used.get(key))||!Number.isFinite(scaled)||
      (binary?typeof v.raw!=="boolean":v?.transform!=="WINSOR_Z"||!Number.isFinite(v?.raw)))return fail();
    rows.push([span+" 分钟",hm(close),labels[field]||field,binary?(v.raw?"是":"否"):num(v.raw,5),
      num(scaled,5),num(used.get(key),5)]);
  }
  rows.sort((a,b)=>parseInt(a[0],10)-parseInt(b[0],10));
  const note=bars.some(a=>a.factor_id.includes("_x_"))?"位置交互另用本格截至 "+hm(end)+" ET 的距离。":"";
  return box("used-candles",node("h4","本格使用的已闭合 K 线"),
    table(["周期","收盘 ET","形态或数值","原值","标准化值","贡献 bp"],rows),
    p("以开盘为起点，按最后一根完整 K 线计算。"+note,"note"));
}
function reversalReadings(r,d){
  const issued=r.forecast,obs=r.reversals,x=r.features,profile=d?.reversal_profile;
  const keys=(x?.factors||[]).filter(k=>/^c(2|6|12)_(confirmed|weak)_flag_/.test(k.factor_id));
  if(!obs&&!keys.length&&!profile)return null;
  const fail=()=>({error:p("反转形态、确认时间与核准原件无法对应，已撤下本格结果。","warn")});
  const end=Date.parse(r.end),elapsed=2*(r.slot+1);
  if(!keys.length||!obs||keys.length!==Object.keys(obs).length||!Number.isInteger(r.slot)||r.slot<0||
     !Number.isFinite(end)||end!==Date.parse(issued?.slot_end)||Date.parse(x.slot_end)!==end||
     x.instrument_id!==r.symbol||x.target_session!==r.day||x.slot_minutes!==2||!x.feature_snapshot_id||
     x.feature_snapshot_id!==issued.feature_snapshot_id||!x.prior_card_id||x.prior_card_id!==issued.prior_card_id||
     profile?.method!=="reviewed-reversals/1"||profile.weak_scale!==0.25||profile.decision!=="S29"||
     !Array.isArray(profile.factors)||profile.factors.length!==keys.length)return fail();
  const labels={hammer:"锤子",hanging_man:"上吊线",inverted_hammer:"倒锤子",shooting_star:"流星线",
    dragonfly_doji:"蜻蜓十字",gravestone_doji:"墓碑十字",bullish_engulfing:"看涨吞没",
    bearish_engulfing:"看跌吞没",morning_star:"早晨之星"};
  const rows=[],terms=[],seen=new Set();
  for(const t of keys){
    const key=t.factor_id,a=obs[key],v=t.value;
    const [,n,stage,pattern]=key.match(/^c(2|6|12)_(confirmed|weak)_flag_(.*)$/);
    const period=Number(n),confirmed=stage==="confirmed",phase=confirmed?"confirmation":"weak";
    const dir=["hanging_man","shooting_star","gravestone_doji","bearish_engulfing"].includes(pattern)?-1:1;
    const delay=confirmed?2:0,lag=delay+(elapsed-delay)%period;
    const closed=end-lag*60000,formed=closed-(confirmed?period*60000:0);
    const due=!confirmed||lag===2,scale=dir*(confirmed?1:profile.weak_scale);
    const legs=issued.contributions.filter(z=>z.factor_id===key);
    const delta=legs[0]?.contribution_bps;
    if(!a||seen.has(key)||!Object.hasOwn(labels,pattern)||!profile.factors.includes(key)||
       !profile.periods?.includes(period)||a.method!==profile.method||a.key!==key||a.period!==period||
       a.symbol!==r.symbol||a.day!==r.day||a.prior_card_id!==x.prior_card_id||a.pattern!==pattern||
       a.phase!==phase||a.direction!==dir||a.multiplier!==scale||!Number.isInteger(a.reset)||a.reset<0||
       elapsed-lag-Math.ceil(a.reset/period)*period<period*((pattern.includes("engulfing")||pattern==="morning_star"?16:15)+(confirmed?1:0))||
       Date.parse(a.formed_at)!==formed||Date.parse(a.source_bar_end)!==closed||Date.parse(a.effective_from)!==end||
       Date.parse(t.source_bar_end)!==closed||Date.parse(t.effective_from)!==end||a.due!==due||
       !Number.isFinite(a.boundary)||a.boundary<=0||(confirmed?!Number.isFinite(a.confirmation_close)||
       a.confirmation_close<=0||a.active&&dir*(a.confirmation_close-a.boundary)<=0:a.confirmation_close!==null)||
       typeof a.active!=="boolean"||!due&&a.active||v?.transform!=="CENTER_BINARY"||v.raw!==a.active||
       !Number.isFinite(v.centered)||Math.abs(v.centered)>1||!v.reference_ref||!a.prefix||!a.original||
       !a.history||!a.reference||!r.proof?.approved_refs?.includes(a.reference)||
       legs.length!==1||!Number.isFinite(delta))return fail();
    seen.add(key);
    const title=period+" 分钟 · "+labels[pattern];
    rows.push([title,hm(formed),confirmed?hm(closed):"尚未确认",hm(end),
      !due?"非确认时格":a.active?(confirmed?"突破确认":"弱信号"):"未触发"]);
    terms.push([title,dir>0?"向上":"向下",num(a.boundary,4),confirmed?num(a.confirmation_close,4):"—",
      num(v.centered,5),num(scale,2),num(delta,5)]);
  }
  return {body:box("block used-reversals",node("h4","反转形态与六分钟预测"),
    table(["形态","形成 ET","验证收盘 ET","用于预测 ET","判定"],rows),
    table(["形态","检验方向","突破边界","验证收盘价","中心化值","方向倍率","贡献 bp"],terms),
    p("用紧随形态的完整 K 线收盘价检验，严格越过边界后仅在下一个两分钟时格确认。弱信号在中心化后乘以 0.25。未触发时也要扣除历史触发率。","note"),
    details("核对形态的原始时点和独立回执",view(obs)))};
}
function momentumReadings(r){
  const f=r.forecast,x=r.features;
  const inputs=(x?.factors||[]).filter(a=>/^momentum_(5|15|30)m$/.test(a.factor_id));
  if(!inputs.length&&!r.momentum?.length)return null;
  const fail=()=>p("动量与日卡、窗口或波动率核准记录不符，暂不展示分项。","warn");
  const end=Date.parse(f.slot_end),approved=new Set(r.proof?.approved_refs||[]);
  if(!Array.isArray(r.momentum)||r.momentum.length!==inputs.length||x?.slot_minutes!==2||
     x.instrument_id!==r.symbol||x.target_session!==r.day||!x.feature_snapshot_id||
     x.feature_snapshot_id!==f.feature_snapshot_id||x.prior_card_id!==f.prior_card_id||
     !Number.isInteger(r.slot)||r.slot<0||end!==Date.parse(x.slot_end)||end!==Date.parse(r.end))return fail();
  const rows=[],seen=new Set();
  for(const m of r.momentum){
    const key=m.factor_id,n=m.minutes,bar=inputs.find(t=>t.factor_id===key),v=bar?.value;
    const delta=f.contributions.find(t=>t.factor_id===key)?.contribution_bps;
    if(![5,15,30].includes(n)||n>2*(r.slot+1)||key!=="momentum_"+n+"m"||seen.has(key)||
      !bar||!approved.has(m.reference_ref)||m.instrument_id!==r.symbol||Date.parse(m.slot_end)!==end||
      Date.parse(m.start)!==end-n*60000||Date.parse(m.available_at)!==end-2*(r.slot+1)*60000||
      Date.parse(bar.source_bar_end)!==end||Date.parse(bar.effective_from)!==end||
      !Number.isFinite(m.sigma_bps)||m.sigma_bps<=0||!Number.isFinite(delta)||
      v?.transform!=="WINSOR_Z"||!Number.isFinite(v.raw)||!Number.isFinite(v.z)||
      !Number.isFinite(v.raw*m.sigma_bps))return fail();
    seen.add(key);
    rows.push([n+" 分钟",hm(m.start),num(v.raw*m.sigma_bps,5),num(m.sigma_bps,5),
      num(v.raw,5),num(v.z,5),num(delta,5)]);
  }
  return box("used-momentum",node("h4","截至 "+hm(end)+" ET 的动量"),
    table(["回看","起点 ET","收益 bp","波动 σ bp","收益 / σ","标准化值","贡献 bp"],rows),
    p("收益由原始动量乘以对应波动率换算。每个窗口只累计日卡中已过去的分钟方差。","note"));
}
function volumeReadings(r){
  const f=r.forecast,x=r.features,o=r.volume,b=o?.baseline;
  const fields=(x?.factors||[]).filter(v=>v.factor_id==="volume_ratio");
  if(!fields.length&&!o)return null;
  const fail=()=>p("量比与本格行情或历史核准记录不符，暂不展示分项。","warn");
  const item=fields[0],v=item?.value,anchor=r.anchors?.equity;
  const delta=f.contributions.find(t=>t.factor_id==="volume_ratio")?.contribution_bps;
  const end=Date.parse(r.end),valid=n=>Number.isFinite(n)&&n>=0;
  if(!o||fields.length!==1||b?.basis!=="same-slot-volume/1"||b.day!==r.day||b.symbol!==r.symbol||
     !Number.isInteger(r.slot)||r.slot<0||b.slot!==r.slot||!Number.isFinite(end)||Date.parse(b.end)!==end||
     Date.parse(f.slot_end)!==end||Date.parse(x.slot_end)!==end||Date.parse(item.source_bar_end)!==end||
     Date.parse(item.effective_from)!==end||x.slot_minutes!==2||b.prior_card_id!==f.prior_card_id||
     x.prior_card_id!==f.prior_card_id||!x.feature_snapshot_id||x.feature_snapshot_id!==f.feature_snapshot_id||
     x.target_session!==r.day||x.instrument_id!==r.symbol||!anchor||anchor.symbol!==r.symbol||
     anchor.source!==b.feed?.source_ref||anchor.adjustment_version!==b.feed?.adjustment_version||
     o.inputs?.length!==2||o.inputs[1]!==anchor.bar_hash||!r.proof?.approved_refs?.includes(o.reference)||
     !Array.isArray(b.days)||b.days.length!==20||b.days.some((d,i)=>!/^\d{4}-\d{2}-\d{2}$/.test(d)||
        d>=r.day||(i>0&&d<=b.days[i-1]))||!Array.isArray(b.values)||b.values.length!==20||!b.values.every(valid)||
     !valid(o.volume)||!valid(o.mean)||!o.mean||!valid(o.ratio)||v?.transform!=="WINSOR_Z"||
     !Number.isFinite(v.z)||!Number.isFinite(delta)||v.raw!==o.ratio||o.ratio!==o.volume/o.mean)return fail();
  const mean=b.values.reduce((total,n)=>total+n,0)/20;
  if(!Number.isFinite(mean)||Math.abs(mean-o.mean)>32*Number.EPSILON*o.mean)return fail();
  const span=hm(end-120000)+" – "+hm(end)+" ET";
  return box("used-volume",node("h4","同一时格量比　"+span),
    stats([["本格成交量",num(o.volume,2),"两根已闭合分钟柱"],["同格日均量",num(o.mean,2),"此前 20 个同长度交易日"],
      ["量比",num(o.ratio,5)+" 倍","标准化值 "+num(v.z,5)],["预测贡献",num(delta,5)+" bp","已计入该格预测"]]),
    details("查看 20 日计算依据",box("",p(b.days[0]+" 至 "+b.days[19]+" · "+span+" · "+b.feed.source_ref,"note"),
       table(["交易日","同格成交量"],b.days.map((day,i)=>[day,num(b.values[i],2)])))));
}
function residualReadings(r,d){
  const o=r.residual,b=d.residual_basis,f=r.forecast,x=r.features;
  const key="residual_bps",fields=(x?.factors||[]).filter(t=>t.factor_id===key);
  if(!o&&!b&&!fields.length)return null;
  const invalid=()=>p("残差的基准、原始价格或复核记录不一致，暂不展示分项。","warn");
  const term=f.contributions.find(c=>c.factor_id===key),v=fields[0]?.value,base=d.weekly?.baseline;
  const t=Date.parse(f.slot_end),kind=o?.start_kind;
  if(!b||!o||b.method!=="cohort-overnight-residual/1"||o.method!==b.method||!b.mapping||
    !Number.isInteger(r.slot)||r.slot<0||o.slot!==r.slot||o.symbol!==r.symbol||o.day!==r.day||
    !Number.isFinite(t)||Date.parse(o.end)!==t||Date.parse(o.start)!==t-120000||Date.parse(x?.slot_end)!==t||
    d.prior?.prior_card_id!==f.prior_card_id||b.prior_card_id!==f.prior_card_id||o.prior_card_id!==f.prior_card_id||
    base?.baseline_id!==b.baseline_id||b.baseline_id!==o.baseline_id||b.baseline_id!==d.prior?.baseline_id||
    !b.source?.snapshot_hash||b.source.snapshot_hash!==d.source?.baseline?.snapshot_hash||
    !b.weekly_receipt||b.weekly_receipt!==d.weekly_receipt||!o.reference||!r.proof?.approved_refs?.includes(o.reference)||
    !Number.isInteger(o.reset)||o.reset<0||o.reset>2*r.slot||kind!==(o.reset===2*r.slot?"open":"close")||
    fields.length!==1||Date.parse(fields[0].source_bar_end)!==t||Date.parse(fields[0].effective_from)!==t||
    v?.transform!=="WINSOR_Z"||!Number.isFinite(v.z)||!Number.isFinite(term?.contribution_bps))return invalid();
  const rows=[],moves={},part={};
  for(const [role,label] of [["equity","个股"],["market","市场"],["sector","板块"]]){
    const leg=o.legs?.[role],a=r.anchors?.[role],s=role==="equity",beta=s?1:b["beta_"+role]?.estimate;
    const map=b.mapping[role];
    if(!leg||!a||!leg.start_hash||!leg.stop_hash||leg.stop_hash!==a.bar_hash||a.close!==leg.close||
      Date.parse(a.end)!==t||![leg.start,leg.close].every(n=>Number.isFinite(n)&&n>0)||!Number.isFinite(beta)||
      (s?a.symbol!==r.symbol:beta!==base["beta_"+role]?.estimate||map?.instrument_id!==a.symbol||
        map?.kind!==role+"_index"||map?.price_basis!=="index_points"))return invalid();
    const value=o.moves?.[role];
    if(!Number.isFinite(value)||Math.abs(value-10000*(Math.log(leg.close)-Math.log(leg.start)))>1e-8)return invalid();
    moves[role]=value;part[role]=value*beta;
    rows.push([label+" "+a.symbol,num(leg.start,5),num(leg.close,5),num(value,5),s?"—":num(beta,5),
      num(s?value:-part[role],5)]);
  }
  const raw=moves.equity-part.market-part.sector;
  if(!Number.isFinite(raw)||v.raw!==o.residual_bps||Math.abs(v.raw-raw)>1e-8)return invalid();
  return box("used-residual",node("h4","市场与板块残差　"+hm(o.start)+" – "+hm(o.end)+" ET"),
    stats([["两分钟残差",num(raw,5)+" bp","个股收益减去两项基准影响"],
      ["时段标准化",num(v.z,5),"同一时段的历史资料"],["预测贡献",num(term.contribution_bps,5)+" bp","已计入本格"]]),
    table(["来源",kind==="open"?"本格开盘":"上格收盘","格末收盘","收益 bp","β","带符号分项 bp"],rows),
    p("β 来自剔除目标股后的同类隔夜收益估计。盘中沿用已核周基线 "+short(b.baseline_id)+"，以当时的三路闭合价格计算。","note"),
    details("核对周基线、指数映射和三路原件",view({周基线:b,本格:o})));
}
function openingUse(r,d){
  const a=r.application,q=d.opening_plan;
  if(!q&&!a)return null;
  const f=r.forecast,values=r.features?.factors,starts=q?.starts,
    i=r.slot,end=Date.parse(f.slot_end),first=q?.first_factor_slot;
  if(!a||q?.method!=="reviewed-opening-drift/1"||!starts||!Array.isArray(values)||
     !Number.isInteger(i)||i<0||!Number.isFinite(end)||!Number.isInteger(first)||first<=0||
     a.first_factor_slot!==first||!a.plan_digest||!a.reference||!r.proof?.approved_refs?.includes(a.reference)||
     !Object.values(starts).every(n=>Number.isInteger(n)&&n>=0)||Math.max(...Object.values(starts))!==first||
     !Array.isArray(a.waiting)||new Set(values.map(row=>row.factor_id)).size!==values.length||
     values.length!==Object.keys(starts).length||r.features?.prior_card_id!==f.prior_card_id||
     r.features?.feature_snapshot_id!==f.feature_snapshot_id||Date.parse(r.features?.slot_end)!==end)throw Error();
  const waiting=Object.keys(starts).filter(k=>starts[k]>i).sort(),warm=waiting.length>0;
  if((warm&&f.cost?.direction!=="NONE")||(warm&&f.cost?.outcome==="COVERED"&&
       (f.cost.restriction!=="WARMUP_DRIFT"||f.cost.opening_ref!==a.reference))||
     (!warm&&f.cost?.opening_ref))throw Error();
  if(a.model_used!==(warm?"WARMUP_DRIFT":"VALIDATED")||
     waiting.length!==a.waiting.length||waiting.some((key,n)=>a.waiting[n]!==key)||
     values.some(row=>!Object.hasOwn(starts,row.factor_id)||(waiting.includes(row.factor_id)?
       row.value?.transform!=="MISSING"||row.value?.reason!=="RT18_CLOCK_WARMUP"||
       Date.parse(row.source_bar_end)!==end||Date.parse(row.effective_from)!==end:
       !["WINSOR_Z","CENTER_BINARY"].includes(row.value?.transform)))||
     (warm?(f.contributions.length||f.drift_bps!==f.r_hat_bps):
       f.contributions.length!==values.length||values.some(row=>!f.contributions.some(t=>t.factor_id===row.factor_id))))throw Error();
  const at=n=>hm(new Date(end+(n-i)*120000).toISOString()),time=at(first)+" ET";
  const info=box("opening-use",node("h4",warm?"开盘预热 · 仅先验漂移":"因子已就绪 · 完整模型"),
    p("盘前已核准第 "+(first+1)+" 格起使用完整因子，首格时点 "+time+"。本格复核 "+short(a.reference)+"。","note"));
  if(warm)info.append(p("本格只使用日卡和截至格末的价格计算漂移。仅核对预测误差，不作方向建议、模拟交易或因子训练。","note"),
    table(["因子","最早可用 ET","本格状态"],Object.keys(starts).sort().map(k=>[k,at(starts[k]),
       waiting.includes(k)?"窗口尚未闭合":"已核，暂不计入"])));
  info.append(details("开盘规则及逐格回执",view({规则:q,本格:a})));
  return {info,warm};
}
function flowSelection(r,d){
  const c=r.flow_choice,policy=d?.flow_policy,f=r.forecast,issued=f.kind==="PREDICTION";
  const fail=()=>({error:p("两路模型的选择记录、时刻或版本不一致，已撤下该格结果。","warn")});
  if(!c)return policy&&r.slot>0&&issued?fail():null;
  const stamp=t=>{
    if(typeof t!=="string")return NaN;
    const m=t.match(/\.(\d{1,6})(?:Z|[+-]\d\d:\d\d)$/);
    return Date.parse(t)*1000+Number((m?.[1]||"").padEnd(6,"0").slice(3));
  };
  const clock=t=>hm(t)+(t.match(/\.\d+/)?.[0]?.replace(/0+$/,"").replace(/^\.$/,"")||"");
  const end=stamp(r.end),gate=stamp(c.gate),locked=stamp(c.at),book="primary_ofi",ticks="signed_volume";
  const labels={[book]:"最优盘口",[ticks]:"成交量代理"};
  if(!policy||policy.method!=="quote-first/1"||c.method!==policy.method||c.policy!==policy.digest||
     !policy.digest||policy.deadline_ms!==7000||!(gate===end+7000000&&gate<=locked&&locked<=stamp(r.at))||
     c.slot!==r.slot||c.slot<1||c.day!==r.day||c.symbol!==r.symbol||
     c.prior!==d.prior?.prior_card_id||!c.qualified||!c.gaps||!policy.review_ref||
     !policy.primary||!policy.proxy||policy.proxy===policy.primary)return fail();
  if(Object.keys(c.qualified).length!==2||![book,ticks].every(k=>Object.hasOwn(c.qualified,k))||
     Object.keys(c.gaps).some(k=>!Object.hasOwn(labels,k)||c.qualified[k]))return fail();
  const excluded=c.excluded===undefined?{}:c.excluded;
  if(!excluded||Array.isArray(excluded)||typeof excluded!=="object"||
     Object.keys(excluded).some(k=>!Object.hasOwn(labels,k)||!excluded[k]||c.qualified[k]!==null||!c.gaps[k]))return fail();
  const unknown=!!excluded[book]&&c.gaps[book]==="R09_GATE_UNCERTAIN";
  const winner=c.qualified[book]?book:!unknown&&c.qualified[ticks]?ticks:null;
  if(winner!==c.branch||c.degraded!==(winner===ticks)||
    (winner?c.model!==(winner===book?policy.primary:policy.proxy):c.model!==null))return fail();
  const rows=[];
  for(const k of [book,ticks]){
    const veto=excluded[k],q=c.qualified[k]||veto;
    if(!q){
      if(!c.gaps[k])return fail();
      rows.push([labels[k],"—","—","未就绪"]);
      continue;
    }
    if(q.branch!==k||q.slot!==r.slot||q.day!==r.day||q.symbol!==r.symbol||q.policy!==c.policy||
       q.model!==(k===book?policy.primary:policy.proxy)||!q.witness||!q.binding||!q.minute||!q.series||
       !(end<=stamp(q.arrival)&&stamp(q.arrival)<=stamp(q.approved)&&end<=stamp(q.flow_review)&&
         stamp(q.flow_review)<=stamp(q.approved)&&stamp(q.approved)<=stamp(q.at)&&stamp(q.at)<=gate))return fail();
    if(veto||Object.hasOwn(q,"valid_until")){
      const cause=c.gaps[k],limit=stamp(q.valid_until);
      if(!Number.isFinite(limit)||!q.factor_pin||!q.panel_pin||
         ((cause==="R09_GATE_EXPIRED")!==(limit<=gate))||
         (veto&&!["R09_GATE_EXPIRED","R09_GATE_CONFLICT",locked===gate?"R09_GATE_WITHDRAWN":"R09_GATE_UNCERTAIN"].includes(cause)))return fail();
    }
    rows.push([labels[k],clock(q.arrival),clock(q.at),veto?"已排除":k===winner?"已锁定":"未采用"]);
  }
  if(issued){
    const q=c.qualified[winner],o=r.primary_flow;
    if(!q||!o||c.model!==d.model_digest||q.minute!==o.minute||q.series!==o.series||
       (q.valid_until&&!(stamp(q.valid_until)===stamp(r.expires_at)&&stamp(f.issued_at)<stamp(q.valid_until)))||
       q.payload!==r.proof?.payload||stamp(q.approved)!==stamp(r.proof?.verified_at)||
       stamp(q.arrival)!==stamp(o.received_at)||stamp(q.flow_review)!==stamp(o.proof?.verified_at)||
       c.prior!==f.prior_card_id||!(locked<=stamp(r.input_cutoff)&&stamp(r.input_cutoff)<=stamp(f.issued_at))||
       o.factor_id!==winner||o.mode!==f.ofi_mode)return fail();
  }
  const title=winner===book?"优先使用最优盘口":winner?
    excluded[book]?"盘口在选择时不可用，锁定成交量代理":"L2 未及时就绪，锁定成交量代理":
    unknown?"盘口撤件时间不明，本格停报":Object.keys(excluded).length?"两路均不可用":"两路均未就绪";
  const out=box("block flow-choice",node("h4",title),
    p("核验截止 "+clock(c.gate)+" ET　·　实际锁定 "+clock(c.at)+" ET","note"),
    table(["来源","收件 ET","核验完成 ET","选择"],rows));
  for(const [key,why] of Object.entries(c.gaps)){
    if(labels[key])out.append(p(labels[key]+"　"+(shadowReasons[why]||tr(why)),"note"));
  }
  out.append(p("本格只采用一套已核准模型。独立盘口对照另算，锁定后不改选。","note"),
    details("核对两个模型版本和选择回执",view({盘前:policy,本格:c})));
  return {body:out};
}
function conditionalReading(f,d,warm){
  const m=d?.conditional;
  if(!m)return null;
  const fail=()=>({error:p("日卡状态、门控表和本格倍率无法对应，已撤下该预测。","warn")});
  const tags={trend_strong:"趋势较强",trend_weak:"趋势较弱",event:"事件优先",range_bound:"震荡",
    no_dominant:"无主导状态",unclassified:"未分类"};
  const g=m.grant,table=m.table,key=f.g_branch,q=d.prior?.q_sigma;
  if(typeof key!=="string")return fail();
  const high=key.startsWith("extreme_"),base=high?key.slice(8):key;
  if(g?.mode!=="LOOKUP"||g.table_version!=="conditional-lookup/1"||!g.table_ref||!g.validation_ref||
     f.prior_card_id!==d.prior?.prior_card_id||!Object.hasOwn(tags,base)||!table||
     typeof f.g!=="number"||!(f.g>=0.5&&f.g<=2)||table[key]!==f.g||
     !Number.isFinite(q)||q<0||q>1||high!==(q>=.9&&base!=="event")||
     (high&&!((table[base]===1&&f.g===1)||Math.max(.5,.8*table[base])===f.g)))return fail();
  const effect=warm?"因子仍在预热，本格只用漂移。":f.g===1?"倍率为一，保留原因子贡献。":
      "因子贡献按本格倍率计算，日卡漂移保持不变。";
  const highNote=high&&f.g!==1?"　·　基础倍率 "+num(table[base],5)+" × 0.8，下限 0.5":"";
  return {body:box("block conditional-gate",node("h4","状态门控　"+(high?"高波动 · ":"")+tags[base]),
    p("波动率分位 "+pct(q,2)+highNote+"　·　本格倍率 "+num(f.g,6)),
    p(effect,"note"),details("核对盘前门控表及验证版本",view({本格档位:key,批准:g,门控表:table})))};
}
function verifiedIssue(r,d){
  const f=r.forecast,choice=flowSelection(r,d);
  if(choice?.error)return choice.error;
  if(f.kind!=="PREDICTION")return choice?box("block",shadowGaps(f.reason_codes),choice.body):shadowGaps(f.reason_codes);
  const opening=openingUse(r,d);
  const mapping=conditionalReading(f,d,opening?.warm);
  if(mapping?.error)return mapping.error;
  const trade=opening?.warm?null:tradeReadings(r,d);
  if(trade?.error)return trade.error;
  const reversals=opening?.warm?null:reversalReadings(r,d);
  if(reversals?.error)return reversals.error;
  const z=(!r.current||f.cost.outcome==="UNKNOWN"||Date.parse(r.cost_proof?.valid_until)>Date.now())?
    f.cost:{outcome:"UNKNOWN",direction:"NONE"};
  const cost=z.outcome==="UNKNOWN"?"成本未知，不提供方向建议":z.outcome==="BELOW_COST"?"未覆盖往返成本，不提供方向建议":opening?.warm?"已覆盖估计成本 · 开盘漂移不提供方向建议":"已覆盖估计成本 · 仅供本机影子观察";
  const out=box("block",box("row",node("h4",r.symbol+"　"+r.day+"　"+hm(f.slot_end)+" – "+hm(f.horizon_end)+" ET"),
       pill("模型 "+short(d.model_digest))),stats([["六分钟预期",ret(f.r_hat_bps),num(f.r_hat_bps,5)+" bp"],
       ["上涨概率",pct(f.p_up,2),"正态分布估计"],["预测波动",bp(f.sigma_6min_bps),"六分钟尺度"],
       ["往返成本",bp(z.round_trip_cost_bps),z.outcome==="UNKNOWN"?"未核":"已核"]]),p(cost,"callout"),
    table(["主要贡献","对数基点"],[["先验漂移",num(f.drift_bps,5)],...f.contributions.slice().sort((a,b)=>
      Math.abs(b.contribution_bps)-Math.abs(a.contribution_bps)).map(c=>[c.factor_id,num(c.contribution_bps,5)])]),
    p("签发 "+hm(f.issued_at)+" ET　·　日卡 "+short(f.prior_card_id)+"　·　模型版本 "+d.model_version+"　·　订单流 "+(f.ofi_mode==="MISSING"?"缺失":f.ofi_mode==="SIGNED_VOLUME_PROXY"?"逐笔成交量代理":f.ofi_mode==="TRUE_OFI"?"最优盘口 OFI":tr(f.ofi_mode)),"note"),
    r.market_control?p("签发时市场 β 基准 "+num(r.market_control.mean_bps,5)+" bp　·　已收盘两分钟市场变动 "+num(r.market_control.observed_bps,5)+" bp × β "+num(r.market_control.beta,5)+"。","note"):
      p("原格没有预存市场 β 基准。","note"),
    details("核对三路行情、特征和回执",box("",table(["标的","格末","收盘","来源","实收 ET","原件"],Object.values(r.anchors).map(
       a=>[a.symbol,hm(a.end),money(a.close),a.source,hm(a.available_at),short(a.bar_hash)])),
       view({输入截至:r.input_cutoff,分钟有效期:r.validity,特征:r.features,动量波动率:r.momentum,待核特征:r.feature_delivery,市场基准:r.market_control,历史成本依据:r.cost_proof,权重门控:f.g,模型:d.model_digest,预测:f.forecast_id,交付:r.envelope,独立读取:r.proof}))));
  if(mapping)out.append(mapping.body);
  if(choice)out.append(choice.body);
  if(opening)out.append(opening.info);
  if(opening?.warm)return out;
  const candles=candleReadings(r);
  if(candles)out.append(candles);
  if(reversals)out.append(reversals.body);
  const momentum=momentumReadings(r);
  if(momentum)out.append(momentum);
  const volume=volumeReadings(r);
  if(volume)out.append(volume);
  const residual=residualReadings(r,d);
  if(residual)out.append(residual);
  if(trade)out.append(trade.body);
  if(r.ofi_control)out.append(orderComparison(r.ofi_control));
  return out;
}
function shadowExecution(x){
  const r=x.executions,pair=x.execution,leg=pair?.outcome;
  const label=r.revision==="night"?"夜间截止":"收盘核对";
  const out=box("block",node("h4","可执行价格复盘 · "+label),
    p("按签发后可执行价格模拟，已核往返 "+r.execution.completed+" 次。无实际下单。","note"));
  if(x.excluded_tape)out.append(p("本格独立执行原件已排除，不能用于模型对照。"+tr(x.excluded_tape),"note"));
  if(x.excluded_execution==="WARMUP_DRIFT")out.append(p("开盘预热格不模拟交易。","note"));
  if(x.excluded_execution==="OVERLAP")out.append(p("此格已有模拟持仓，日汇总不再开仓。","note"));
  if(x.excluded_execution==="NO_EXIT_WINDOW")out.append(p("本格签发后剩余交易时间不足，无法在收盘前完成六分钟持仓。","note"));
  if(leg?.status==="MEASURED"){
    if(r.flow_policy){
      if(r.flow_policy!==x.daily.flow_policy?.digest||pair.model_used_digest!==x.daily.model_digest||
        pair.flow_branch!==x.issue?.flow_choice?.branch||pair.forecast!==x.issue?.forecast.forecast_id)throw Error();
      out.append(p("模拟所用模型 "+short(pair.model_used_digest)+"　·　对应预测 "+short(pair.forecast),"note"));
    }
    out.append(p("模拟入场 "+hm(leg.entry_at)+"　·　退出 "+hm(leg.exit_at)+" ET。"),
      box("fill-values",...[["毛收益 bp",leg.gross_bps],["扣成本 bp",leg.net_bps],["压力档 bp",leg.pressure_75_bps]].map(
        ([k,v])=>box("",node("small",k),node("b",num(v,5))))),
      p("逐格独立模拟。日汇总按单一持仓排除重叠，六分钟收盘价误差单独计算。","note"),
      details("核对可执行价格依据",view(pair)));
  }else if(x.slot!=null&&!x.excluded_execution){
    out.append(p(x.issue?.forecast.kind!=="PREDICTION"?"本格未签发预测。":x.issue?.forecast.cost?.direction==="NONE"?"本格没有方向，不模拟下单。":"本格缺合格执行原件。","note"));
  }
  out.append(p(r.net_return==null?"缺少完整有效的执行记录，不计算当日净收益。":"当日净收益 "+pct(r.net_return,4)+"，压力档 "+pct(r.execution.stress_return,4)+"。","note"),
     details("日汇总及排除原因",view(r)));
  return out;
}
function gateUse(a,{submission,prior,day,symbol,slot,until,origin,tableRef}){
  const f=a?.first;
  const times=[a?.submitted_at,a?.fit_at,a?.reviewed_at,a?.approved_at,a?.loaded_at,until].map(Date.parse);
  if(!a?.submission||a.comparison_ref!=="approved-gate/1/"+a.submission||!a.model_digest||!a.training||
      !a.prior_card_id||!a.table_ref||!a.opening_pin||!a.model_review||!a.origin||!a.day||
      (submission&&submission!==a.submission)||(prior&&prior!==a.prior_card_id)||(origin&&origin!==a.origin)||
      (tableRef&&tableRef!==a.table_ref)||(day&&day!==a.day)||!times.every((t,i)=>Number.isFinite(t)&&(!i||t>=times[i-1]))||
      (f&&(f.submission!==a.submission||f.model_digest!==a.model_digest||f.table_ref!==a.table_ref||
        !f.forecast_id||f.prior_card_id!==a.prior_card_id||f.model_used!=="VALIDATED"||
        !Number.isInteger(f.slot)||f.slot<0||!f.g_branch||!Number.isFinite(f.g)||f.g<.5||f.g>2||
        !(times[4]<=Date.parse(f.end)&&Date.parse(f.end)<=Date.parse(f.issued_at)&&
          Date.parse(f.issued_at)<=times[5]&&Date.parse(f.issued_at)-Date.parse(f.end)<=10000)))){
    return p("无法将载入的模型与原送审包及发出记录相互核对。","warn");
  }
  const branch=a.branch==="primary_ofi"?"盘口":a.branch==="signed_volume"?"逐笔成交":"盘中";
  const card=box("block gate-use",node("h4","状态门控 · "+(f?"已实际采用":"已载入，尚无适用预测")),
    p("盘前载入 "+local(a.loaded_at)+" ET　·　"+branch+"模型 "+short(a.model_digest)+"　·　先验卡 "+short(a.prior_card_id)),
    p("提案 "+short(a.origin)+"　·　送审包 "+short(a.submission)+"　·　倍率表 "+short(a.table_ref),"note"));
  if(f){
    card.append(p("首次采用 "+local(f.issued_at)+" ET　·　预测 "+short(f.forecast_id)+"　·　倍率 "+num(f.g,6)));
    if(day!==a.day||slot!==f.slot)card.append(button("查看首次采用的预测与误差",()=>{
      const key="research.journal.核准影子时格",choice={id:a.day+"/"+symbol,slot:f.slot};
      localChoices.set(key,choice);
      try{sessionStorage.setItem(key,JSON.stringify(choice))}catch{}
      switchView("live");
    }));
  }else card.append(p("等待这套模型实际发出预测。开盘预热、停报和其他分支不计入。","note"));
  card.append(details("核对审批、训练及首次使用原件",view(a)));
  return card;
}
function candidatePanel(note,why){
  const x=note.conditional_candidate;
  if(!x)return null;
  const card=x.origin?.card,trial=x.last_test;
  const state={PENDING:"待检验",WAITING:"等待全新样本",REJECTED:"未通过",REVIEW_REQUIRED:"待独立复核",
    EXCLUDED:"不适用",WITHDRAWN:"材料已撤回"}[x.status];
  if(!state||card?.candidate_id!=="gate_lookup"||!card.rule_key||!x.origin?.card_ref||
    !x.registered_model||!x.series||!x.after_day||!Number.isFinite(x.parameters?.gate_pseudocount)||
    !Array.isArray(x.reasons)||!card.source?.verified_ref||
    (trial&&!(Number.isInteger(trial.common)&&trial.common>=0&&trial.common<=trial.sessions&&trial.through===x.after_day))||
    (x.status==="REVIEW_REQUIRED"&&(!x.submission||x.comparison_ref!=="approved-gate/1/"+x.submission||
        !x.table_ref||!trial||trial.common<60||!x.valid_from))){
    return p("候选提案或交接版本无法核对，请查看最近一份完整的夜间记录。","warn");
  }
  const box1=box("block gate-candidate",node("h4","状态门控候选 · "+state),
    p("登记 "+local(x.registered_at)+" ET　·　提案 "+short(x.origin.card_ref)+"　·　原模型 "+short(x.registered_model),"note"),
    p("依据 "+card.source.work+"（"+card.source.year+"） · "+card.source.chapter_or_page+
      "　·　向 1 收缩的权重 "+num(x.parameters.gate_pseudocount,2)));
  if(trial)box1.append(p((x.status==="WITHDRAWN"?"撤回前的原检验（仅历史） ":"上次检验 ")+(trial.first||"—")+" 至 "+(trial.last||trial.through)+
      "　·　共同有效 "+trial.common+" / "+trial.sessions+" 日"));
  if(x.status==="PENDING"||x.status==="WAITING")box1.append(p("仅用 "+x.after_day+
      " 之后的新样本。完整检验窗口中已有 "+x.fresh_sessions+" / "+x.required+" 日可供核对。"));
  if(x.status==="REVIEW_REQUIRED")box1.append(p("送审包 "+short(x.submission)+"　·　门控表 "+short(x.table_ref)+
      "　·　"+x.fitted+" 条配对拟合观测。最早适用日 "+x.valid_from+"，须另获开盘许可。"));
  const controls={market:"市场 β",zero:"零收益",ofi:"独立盘口",without:"移除候选",unit_gate:"门控固定为 1",
    net_increment:"净增益",net:"净额",stress:"压力成本净额"};
  if(x.reasons.length){
    const reasons=x.reasons.map(r=>{
      const tag=r.match(/^(.+)_(S34_SHORT|DID_NOT_PASS)$/);
      const label=tag&&controls[tag[1].toLowerCase()];
      if(!label)return why([r]);
      return label+(tag[2]==="S34_SHORT"?"样本不足":"未达门槛");
    });
    box1.append(p(reasons.join("，"),"note"));
  }
  const checks=note.trials?.gate_lookup?.comparisons;
  if(checks&&trial?.cutoff===note.cutoff){
    const scores=Object.keys(controls).filter(k=>checks[k]).map(k=>{
      const v=checks[k],n=v.paired_sessions;
      const measured=v.status==="MEASURED"&&Number.isFinite(v.mean)&&Number.isFinite(v.t);
      const status=!measured?"未测":n<60?"样本不足":v.passed?"通过":"未通过";
      const unit=["net","net_increment","stress"].includes(k)?"基点":"对数得分差";
      return [controls[k],n,measured?num(v.mean,5):"—",unit,measured?num(v.t,3):"—",status];
    });
    box1.append(table(["对照","日数","均值","单位","t 值","结果"],scores),
      p("先在同一交易日内计算均值，再对共同有效日等权平均。净额、压力成本净额和净增益为模拟值。","note"));
  }
  box1.append(details("核对原提案、规则和已用检验期",view(x)));
  return box1;
}
function shadowReview(x){
  const review=x.review,out=box("block",node("h4","收盘复盘与训练"));
  if(!review)out.append(p("尚无当日收盘复盘，保留已签发的逐格记录。","note"));
  else out.append(p("收盘核对样本 "+review.metrics.n+"　·　平均绝对误差 "+bp(review.metrics.mae_bps)));
  if(review?.opening_samples!=null)out.append(p("已成熟的开盘漂移 "+review.opening_samples+" 格，完整因子 "+review.factor_samples+
      " 格。全日误差包含预热格，因子配对与训练排除预热格。","note"));
  if(review?.flow_scope){
    const scope=review.flow_scope,n=scope.counts;
    out.append(p("成熟格所用订单流　最优盘口 "+n.primary_ofi+" 格　·　成交量代理 "+n.signed_volume+" 格"));
    if(n.primary_ofi&&n.signed_volume)out.append(p("两套模型各用本身的系数。保留整套选择规则的实际表现，不拼成任一模型的完整训练日。","note"));
    if(review.flow_metrics){
      const versions=x.daily.flow_policy;
      if(!versions||scope.policy!==versions.digest||scope.models.primary_ofi!==versions.primary||
        scope.models.signed_volume!==versions.proxy)throw Error();
      for(const [branch,label] of [["primary_ofi","最优盘口"],["signed_volume","成交量代理"]]){
        const slice=review.flow_metrics[branch],m=slice.model;
        if(!Number.isInteger(m.n)||m.n<0||m.n>n[branch])throw Error();
        if(m.n)out.append(box("flow-score",
          p(label+"模型 "+short(scope.models[branch])+"　·　完整因子 "+m.n+" 格"),
          p("平均绝对误差 "+bp(m.mae_bps)+"　·　对数得分 "+num(m.log_score,5),"note"),
          details("查看该模型的同窗基准",table(["基准","配对数","对数得分差"],
            Object.entries(slice.paired).map(([key,v])=>[key==="drift"?"只用漂移":scoreLabels[key]||key,v.n,
              v.n?num(v.delta_log_score,5):"无配对"])))));
      }
    }
  }
  if(review?.missing?.R02_FLOW_CHANGED)out.append(p("截至收盘复盘时已收到冲突的主模型逐笔原件，"+
    review.missing.R02_FLOW_CHANGED+" 格不计入收盘核对样本及配对。保留原预测和实际值。","warn"));
  if(review?.disputed_quotes)out.append(p("截至收盘复盘时已收到冲突的盘口原件，排除 "+review.disputed_quotes+
    " 格独立订单流对照。主预测和其他基准照常计分。","warn"));
  if(review?.pairs){
    out.append(p("计划 "+review.planned+" 格，发出 "+review.issued+" 格。"+
        (review.missing?.DISPUTED_MINUTE?"存在无法核实的分钟行情。保留当时记录，本日不参与训练。":
          review.panel&&review.flow_scope&&!review.flow_scope.fit_branch?"全日已复盘，两路样本不混合训练。":
          review.panel?"全日样本已交给夜间训练。":"全日样本不完整，本日不参与训练。"),"note"),
       table(["同窗基准","配对数","平均对数得分差"],Object.entries(review.pairs).map(([key,v])=>
        [key==="drift"?"只用漂移":scoreLabels[key]||key,v.n,v.n?num(v.delta_log_score,5):"无可比资料"])),
       p("得分差为原预测减基准。缺少的订单流和成交成本不计分。","note"));
  }
  for(const note of x.training||[]){
    const names={R09_MIXED_FLOW_DAY:"两路各自未覆盖全部适用时格，不合并拟合",NO_COMPLETE_SESSION:"上个交易日没有完整样本",S31_S34_WARMUP:"训练或样本外交易日不足",
      NO_ELIGIBLE_NEW_EVIDENCE:"本期没有新候选",NO_APPROVED_CHANGE:"本期没有获准变更",
      ALREADY_ACTIVE:"本版已使用",NO_SIGNED_FACTOR_HISTORY:"没有同窗核准特征",AWAIT_FRESH_OOS:"等待新样本外交易日",
      REQUIRES_INDEPENDENT_REVIEW:"需独立复核",GATE_ORIGIN:"未核实提案原件",GATE_RULE_CHANGED:"规则或文献依据已变更",
      GATE_SOURCE_RETIRED:"文献已撤回",GATE_PANEL_WITHDRAWN:"检验日行情、独立盘口、成本或成交证据已失效",
      GATE_ALREADY_APPLIED:"现用版本已有门控，当前比较不适用",GATE_REFIT_COVERAGE:"最近训练窗的配对日不足",
      FRESH_OOS_REQUIRED:"等待新的完整检验窗口",WAIT_WEEKLY_REFIT:"等待周五复估",
      UNIT_GATE_DID_NOT_PASS:"未胜过固定为 1 的门控",WITHOUT_DID_NOT_PASS:"未胜过移除候选的版本"};
    const why=items=>items.map(x=>names[x]||decisionReason(x)).join("，");
    const line=note.revision==="friday"?"周五复估":"夜间审核";
    out.append(node("h4",line+" · "+local(note.cutoff)+" ET"),
        p((note.decision==="RETAIN"?"保留原模型 ":"未完成训练，保留原模型 ")+short(note.fit_model||note.model)+"。"+why(note.reasons)+"。"));
    const disputes=Object.entries(note.excluded||{}).filter(([,reason])=>reason==="DISPUTED_MINUTE").map(([day])=>day);
    if(disputes.length)out.append(p("因分钟行情存疑排除 "+disputes.join("、")+"。先前的复盘保留。","note"));
    if(note.decision==="RETAIN"){
      out.append(p("有效 "+note.complete+" / "+note.closed+" 个交易日，共 "+note.points+" 格。隔离最近 "+note.embargo+
        " 日后可拟合 "+note.train_days+" 日，所需样本外交易日 "+note.required_oos+"。","note"));
      if(note.applicable_points!=null)out.append(p("完整日中符合因子时点的样本 "+note.applicable_points+" 格，已排除开盘预热，仍需满足隔离期和训练门槛。","note"));
      if(note.coverage)out.append(p("完整日入库资料（隔离前） · 成本 "+note.coverage.cost+" 格，真实盘口 "+
        note.coverage.flow+" 格，独立可执行价格 "+note.coverage.execution+" 格。可执行价格包括重叠窗口，净值只计不重叠的模拟成交。","note"));
      const plan=note.comparison_plan;
      if(plan){
        out.append(p("主预测仍需完整交易日。历史盘口对照从第 "+(plan.first_slot+1)+" 格起配对，常规日 "+
          plan.regular+" 格，提前收盘日 "+plan.early_close+" 格。"+(plan.first_slot>1?"配对还需等所用因子预热完毕。":"首格缺少前一笔盘口。"),"note"));
        if(Object.keys(note.trials||{}).length)out.append(table(["历史配对","检验日","共同有效日","最近一折盘口训练日"],
          Object.entries(note.trials).map(([name,t])=>[name,t.sessions,t.common_sessions,t.folds.at(-1)?.ofi_train_days])));
      }
      if(note.study_id)out.append(p("研究拟合 "+short(note.study_id)+"，尚未启用。"));
      const candidate=candidatePanel(note,why);
      if(candidate)out.append(candidate);
      const state=note.conditional_candidate,follow=state?.submission&&x.gate_followup?.[state.submission];
      if(follow&&state.status==="REVIEW_REQUIRED")out.append(gateUse(follow,{
        submission:state.submission,origin:state.origin.card_ref,tableRef:state.table_ref,symbol:x.symbol,until:x.as_of}));
      const others=note.decisions.filter(c=>!candidate||c.candidate!=="gate_lookup");
      if(others.length)out.append(table(["候选","本期处理"],others.map(c=>[c.candidate,why(c.reasons)])));
      if(note.watch.length)out.append(table(["现用因子","观测日","原版减移除后得分"],note.watch.map(v=>[v.factor,v.day_count,v.day_count?num(v.gain_nats,5):"待观察"])));
    }
    out.append(details("核对版本、样本和训练依据 "+short(note.version),view(note)));
  }
  if(!x.training?.length)out.append(p("尚无本日之后的夜间训练结论。","note"));
  return out;
}
function firstUse(x){
  const item=x.first_issue,c=x.daily.prior;
  const policy=x.daily.flow_policy;
  let expected=x.daily.model_digest;
  if(policy){
    if(!policy.digest||policy.digest!==item.flow_policy_ref||policy.method!=="quote-first/1"||
       !policy.primary||!policy.proxy||policy.primary===policy.proxy||
       ![policy.primary,policy.proxy].includes(expected))throw Error();
    if(item.slot===0){
      if(item.flow_branch!==null||item.model_used!=="WARMUP_DRIFT")throw Error();
      expected=policy.primary;
    }else if(item.flow_branch==="primary_ofi")expected=policy.primary;
    else if(item.flow_branch==="signed_volume")expected=policy.proxy;
    else throw Error();
  }else if(item.flow_policy_ref||item.flow_branch)throw Error();
  if(!c||item.prior_card_id!==c.prior_card_id||item.model_digest!==expected||
      item.end!==x.first||!x.uses||!Number.isInteger(item.slot)||item.slot<0||!item.forecast_id)throw Error();
  const group=box("prior-usage",p("首个实际预测 "+short(item.forecast_id)+"　·　"+local(item.issued_at)+" ET　·　"+num(item.r_hat_bps,5)+" bp"),
    p("读取日卡 "+short(item.prior_card_id)+"　·　特征 "+short(item.feature_snapshot_id)+"　·　模型 "+short(item.model_digest),"note"));
  if(item.model_used==="WARMUP_DRIFT")group.append(p("首格为已核准的开盘漂移，仅用于误差复盘。","note"));
  if(x.slot==null)group.append(button("查看首格预测与实际值",()=>{
    const key="research.journal.核准影子时格",choice={id:x.day+"/"+x.symbol,slot:item.slot};
    localChoices.set(key,choice);
    try{sessionStorage.setItem(key,JSON.stringify(choice))}catch{}
    switchView("live");
  }));
  return group;
}
function approvedResult({symbol,day,slot}){
  const out=box("shadow-result",p("正在核对原件和事后标签…","note"));
  reserveResultSpace(out,["approved",symbol,day,slot]);
  let version=null,reading=false;
  async function load(){
    if(reading)return;
    reading=true;
    const query=new URLSearchParams({symbol,day});
    if(slot!=null)query.set("slot",slot);
    try{
      const response=await fetch("/api/shadow-result?"+query,{cache:"no-store",signal:AbortSignal.timeout(20000)});
      if(!response.ok)throw Error();
      const x=await response.json();
      if(x.day!==day||x.symbol!==symbol||x.slot!==slot||x.schema!=="reviewed-shadow/1"||x.production!==false||x.day_credit!==0)throw Error();
      const next=journalRevision(x);
      if(version===next)return;
      const z=x.label;
      out.replaceChildren(p((x.mode==="fixture"?"隔离测试":"本机影子")+" · 历史记录　"+day+"　"+symbol,"note"),
        slot==null?verifiedDay(x.daily):x.status==="excluded"?shadowGaps([x.excluded_issue.reason]):verifiedIssue(x.issue,x.daily));
      if(x.status==="excluded")out.append(p(hm(x.excluded_issue.end)+" ET　·　原记录 "+short(x.excluded_issue.snapshot)+"。该格不计分。","note"));
      else if(x.status==="stopped")out.append(p("已停报，本格不计分。"));
      else if(!z&&x.settlement_gaps?.length)out.append(p("窗口已于 "+local(x.due_at)+" ET 结束，尚无有效标签。","warn"),shadowGaps(x.settlement_gaps));
      else if(!z)out.append(p("目标窗口尚未结束，等待同标的、同口径的独立标签。","note"));
      else if(slot==null)out.append(table(["目标","预测","实际","实际减预测"],["overnight","intraday","close"].map(
          k=>[scoreLabels[k],bp(z.realized[k]-z.errors[k]),bp(z.realized[k]),bp(z.errors[k])])),p("结果登记 "+local(z.available_at)+" ET。"));
      else{
        const f=x.issue.forecast,cols=["估计","预测 bp","实际 bp","实际减预测 bp","对数得分"];
        const line=(name,mu,delta,score)=>[name,num(mu,5),num(z.actual_bps,5),num(delta,5),num(score,5)];
        out.append(node("h4","同一六分钟窗口的实际值与误差"),table(cols,[line("原预测",f.r_hat_bps,z.error_bps,z.log_score),
            ...Object.entries(z.controls).map(([k,v])=>line(k==="drift"?"只用漂移":scoreLabels[k],v.mean_bps,v.error_bps,v.log_score))]),
            p("起点 "+money(x.issue.anchors.equity.close)+"　终点 "+money(z.prices.equity.close)+"　·　登记 "+local(z.available_at)+" ET。"),
            p("同窗市场实际 "+bp(z.realized.market)+"，板块实际 "+bp(z.realized.sector)+"。","note"));
      }
      if(x.excluded_slots?.length)out.append(p("已隔离 "+x.excluded_slots.length+" 条预热记录。同日其余结果可单独核对，原日汇总不展示。","warn"));
      out.append(p((x.excluded_slots?.length?"同版先验用于以下可核的 ":"同版先验实际进入 ")+x.uses+" 个预测。"+(x.uses?"首末格 "+hm(x.first)+" 至 "+hm(x.last)+" ET。":"")));
      if(x.first_issue)out.append(firstUse(x));
      for(const item of x.gate_adoptions||[])out.append(gateUse(item,{prior:x.daily.prior?.prior_card_id,
        symbol:x.symbol,day:x.day,slot:x.slot,until:x.as_of}));
      if(x.executions)out.append(shadowExecution(x));
      if(!x.excluded_slots?.length)out.append(shadowReview(x));
      const n=x.next;
      out.append(node("h4","后续模型"),p(n?n.day+" 锁定 "+short(n.model_digest)+"，训练样本 "+n.samples+"。"+n.reason+
          (n.first_issued_at&&n.first_forecast?"　首次实际发出 "+hm(n.first_issued_at)+" ET，预测 "+short(n.first_forecast)+"，窗口起点 "+hm(n.first)+" ET。"+(n.first_branch?"所用模型 "+short(n.first_model)+"。":""):"　当日尚无完整模型实际发出的可核预测。"):"尚无下一期获准版本。当前记录保留原模型。"));
      keepResultPlace(out,["approved",symbol,day,slot,x.daily?.prior?.prior_card_id,x.issue?.forecast?.forecast_id]);
      version=next;
    }catch{
      version=null;
      out.replaceChildren(p("未能核准这条记录，已撤下预测。","warn"),button("重新核对",load));
    }finally{
      reading=false;
      out.style.minHeight="";
    }
  }
  journalChecks.set(out,load);
  load();
  return out;
}
function priorDrafts(d){
  const now=Date.now(),list=(d.prior_drafts||[]).filter(x=>x.day===d.day&&x.symbol===d.selection.symbol&&
    !x.issued&&(d.mode==="fixture"||Date.parse(x.observed_at)<=now&&Date.parse(x.valid_until)>now));
  if(!list.length||mode)return null;
  const group=panel("盘前日卡交接",p("草案需独立复核，不能用于盘中预测。仅展示本日 09:00 ET 锁定前的状态。","note"));
  for(const x of list){
    const t=x.symbol+" · "+x.day+" · "+x.version+"　"+hm(x.observed_at)+" ET";
    if(x.status==="REVIEW_REQUIRED"&&x.prior){
      const c=x.prior;
      group.append(node("h4",t+"　待复核"),table(["日内预期","隔夜预期","日内波动","已核事件","草案版本"],
        [[bp(c.mu_id_bps),bp(c.mu_on_bps),bp(c.sigma_day_bps),x.sources.event_count,short(c.prior_card_id)]]),
        details("核对待审原件和来源",view({截止:c.cutoff_at,原卡:c,周度与每日输入:x.sources,输入:x.input_pin,草案:x.draft_pin})));
    }else group.append(node("h4",t+"　尚未交付"),shadowGaps(x.gaps));
  }
  return group;
}
function shadowArea(d,intraday){
  const x=d.approved;
  if(!x||mode)return null;
  const out=box("");
  const fixture=d.mode==="fixture";
  const now=Date.now();
  const dayReady=x.daily&&(fixture||Date.parse(x.daily.valid_until)>now&&Date.parse(x.daily.at)<=now);
  const live=dayReady&&x.live&&(fixture||Date.parse(x.live.expires_at)>now&&Date.parse(x.live.at)<=now);
  const title=(fixture?"隔离测试 · ":"")+"核准影子"+(intraday?"预测":"日卡");
  if(intraday&&live)out.append(panel(title,verifiedIssue({...x.live,current:!fixture},x.daily)));
  else if(!intraday&&dayReady)out.append(panel(title,verifiedDay(x.daily)));
  else if(x.enabled){
    const last=intraday?x.last_valid:x.last_daily;
    out.append(panel(title+" · 当前无结果",shadowGaps(x.gaps.length?x.gaps:["SHADOW_EXPIRED"]),
      p((last?"同股最近签发 "+last.symbol+" "+(intraday?local(last.end)+" ET":last.day)+"。":"同股尚无已签发记录。")+
        "需有效日卡、同一版本模型、三路闭合行情和独立时格回执。缺失时格不补发。","note")));
  }else if(intraday)out.append(p("核准影子未启用。当前仅显示本机研究或注明日期的历史样本。","note"));
  const journal=journalPicker(x.history||[],intraday,true);
  if(journal)out.append(journal);
  return out;
}

function comparisonDays(block){
  const keys=["model","residual","alternative"];
  const values=(r,key)=>keys.map(k=>key==="hits"?(r.votes?r.hits[k]:"—"):num(r.brier[k],6)).join(" / ");
  const body=(label,r)=>[label,r.planned,[r.original_issued,r.previous_issued,r.issued].join(" / "),
    r.planned?pct(r.issued/r.planned):"—",r.labeled,r.votes,values(r,"hits"),r.votes?r.always_down:"—",r.probability_n,values(r,"brier")];
  const stops=block.days.flatMap(r=>Object.entries(r.gaps).map(([k,n])=>r.day+" "+(comparisonGaps[k]||k)+" "+n));
  return box("matched-candidates",
    p(block.version+"　按原模型、上一残差候选、本次候选排列。命中只比较三版都有方向且实际非平盘的同一批预测。"),
    table(["交易日","应发","三版实发","新发出率","有标签","共同票","三版命中","恒跌命中","概率数","三版 Brier"],
      [...block.days.map(r=>body(r.day,r)),body("合计",block)]),
    p("Brier 越小越好，合计按 "+block.probability_days+" 个有共同概率样本的交易日等权。"+
      "实际平盘 "+block.flat+"，至少一版中性且实际非平盘 "+block.neutral+"。"+
      (block.gated==null?"":"新窗启用门控 "+block.gated+" 格。"),"note"),
    stops.length?p("候选未发出　"+stops.join("，")+"。","note"):box(""));
}
function shrinkDays(block){
  const keys=["model","window","prior","shrink"],total=block.totals;
  const common=(label,r)=>{
    const c=r.common;
    return [label,r.planned,keys.map(k=>r.full[k].issued).join(" / "),c.probability_n,c.votes,
      c.votes?keys.map(k=>c.hits[k]).join(" / "):"—",keys.map(k=>num(c.brier[k],6)).join(" / ")];
  };
  const display=(label,r,measure,fmt)=>{
    const c=r.coverage[measure];
    return [label,measure==="direction"?"命中率":"Brier",fmt(c.total),fmt(c.paired),fmt(c.window_selection),fmt(c.model_selection)];
  };
  const days=[...block.days.map(r=>[r.day,r]),["合计",total]];
  return details("隔离研究 · 按日冻结的方向先验与收缩权重",box("block shrink-report",
    p(block.version+" · 原模型、六分钟均值、训练期方向先验、收缩候选依次排列。仅比较四版同时可评分的时格。"),
    table(["交易日","应发","四版实发","共同概率数","共同票","四版命中","四版 Brier"],days.map(([label,r])=>common(label,r))),
    table(["版本","有标签","平盘","中性","命中 / 票","可评","Brier"],keys.map(k=>{
      const a=total.full[k];
      return [scoreLabels[k],a.labeled,a.flat,a.neutral,a.hits+" / "+a.votes,a.probability_n,num(a.brier,6)];
    })),
    p("预热 "+total.warmup+" 格，其中 "+total.warmup_labeled+" 格有标签。拟合可用 "+total.fitted+" 格，修正 "+total.changed+" 格，回退 "+total.fallback+" 格。","note"),
    table(["冻结日","先验天数 / 票","训练期上涨概率","拟合天数 / 窗","权重","版本"],block.days.map(r=>{
      const f=r.fit;
      return [r.day,f?f.prior_days+" / "+f.prior_samples:"—",pct(f?.prior_up,2),
        f?f.days+" / "+f.samples:"—",num(f?.coefficient,4),short(f?.digest)];
    })),
    node("h4","六分钟均值与原模型的差距"),
    p("各项均用六分钟均值减原模型。总差等于同窗变化加两端覆盖差。命中率以百分点计，Brier 越小越好。","note"),
    table(["交易日","指标","总差","同窗变化","均值覆盖差","原版覆盖差"],days.flatMap(([label,r])=>[
      display(label,r,"direction",v=>Number.isFinite(v)?num(100*v,3):"—"),display(label,r,"brier",v=>num(v,6))])),
    p("各日等权。收缩相对六分钟均值的共同 Brier 日均差 "+num(block.deltas.window.mean,6)+
      "，标准误 "+num(block.deltas.window.se,6)+"，可评 "+block.deltas.window.days+" 日。缺样本时不作优劣判断。","note")));
}
function accuracyPanel(r){
  const data=r.accuracy;
  if(!data)return box("");
  const rows=[],differences=[];
  const names={close:"次日收盘",up:"次日上涨",heat:"次日放量",six_minutes:"未来六分钟"};
  const min=data.six_minutes;
  for(const [key,name] of Object.entries(names)){
    const info=data[key];
    if(!info||key==="six_minutes"&&r.initialization?.price_study)continue;
    const m=info.model;
    rows.push([name,info.planned,info.issued,info.labeled,m.n,info.paired,
      info.planned?pct(info.issued/info.planned):"—",num(m.brier,4),pct(m.ece)]);
    for(const [kind,x] of Object.entries(info.pairs)){
      const a=info.common_deltas[kind];
      const label=kind==="pooled"?"历史放量频率":kind==="ofi"?"真实订单流":scoreLabels[kind]||tr(kind);
      differences.push([name,label,x.n,x.days,num(x.delta,5),num(x.se,5),a.days,num(a.delta,5),num(a.se,5)]);
    }
  }
  const splits={open:"开盘",middle:"日中",close:"尾盘",low:"低波动",high:"高波动",unknown:"风险分位未知"};
  const list=Object.entries(min.slices).map(([key,row])=>[splits[key]||key,row.planned,row.model.n,
    pct(row.model.direction),bp(row.model.mae_bps),num(row.model.brier,4),row.zero.n,num(row.zero.delta,5),num(row.zero.se,5)]);
  const trial=min.drift_comparison;
  const residuals=[["次日",data.close.residual_comparison],["六分钟",min.residual_comparison]]
    .filter(([,v])=>v);
  const residualBlock=residuals.length?details("隔离研究 · 残差候选",box("block residual-report",
    p("只用同一时点保存的候选。次日平盘计为未涨，六分钟平盘不计概率。按交易日平均的 Brier 改善为正时，候选的概率误差更小。"),
    table(["目标","候选","应发","实发","有标签","命中 / 票","概率数","Brier","启用门控格数"],residuals.map(([title,v])=>
      [title,v.version,v.planned,v.issued,v.labeled,v.model.hits+" / "+v.model.votes,v.probability.model.n,num(v.probability.model.brier,6),v.gated??"—"])),
    table(["目标","同窗对照","配对数","日数","日均 Brier 改善","标准误"],residuals.flatMap(([title,v])=>
      Object.entries(v.probability.pairs).map(([key,x])=>[title,scoreLabels[key]||key,x.n,x.days,num(x.delta,6),num(x.se,6)]))),
    ...[data.close.segment_comparison,min.window_comparison].filter(Boolean).map(comparisonDays),
    min.shrink_comparison?shrinkDays(min.shrink_comparison):box(""),
    p("发出率和方向票分别核算。启用门控格数只计签发时有波动分位且原模型 g ≠ 1 的实发格。缺少同窗样本的对照不作优劣判断，研究结果不替换现行模型。","note"))):box("");
  const direction=[["次日收盘",data.close],["未来六分钟",min],["六分钟漂移候选",trial],
    ...residuals.map(([title,v])=>[title+"残差候选",v])]
    .filter(([,v])=>v?.direction_stats&&v.model.n).map(([key,v])=>{
      const s=v.direction_stats, m=v.model;
      return [key,m.hits+" / "+m.votes,pct(m.direction),s.flat,s.neutral,s.predicted_up,s.predicted_down,s.always_up,s.always_down,s.days,pct(s.daily),pct(s.se)];
    });
  const change=trial?details("隔离候选 · "+trial.version,box("",
    p("只改变原模型的漂移项。两份预测同格保存，使用同一到期标签，预热期单列。未替换当前模型。"),
    trial.model.votes&&!(trial.direction_stats.predicted_up&&trial.direction_stats.predicted_down)
      ? p("全部方向票相同，等同于"+(trial.direction_stats.predicted_up?"恒涨":"恒跌")+"。无法证明能分辨涨跌。","callout"):box(""),
    table(["同窗对照","配对数","交易日","日均 log score 改善","标准误"],
      Object.entries(trial.pairs).map(([key,x])=>[key==="original"?"原模型":scoreLabels[key]||tr(key),x.n,x.days,num(x.delta,5),num(x.se,5)])),
    p("全对照交集 "+trial.paired+" 格。开发回放不能证明未来效果。","note"))):box("");
  return panel("按预测目标核对",
    p("次日收盘价格平均绝对误差 "+num(data.close.mae_price,3)+"（报价单位）。次日上涨按收盘严格高于前收计算。放量按当次日卡门槛结算。"),
    table(["目标","应发","实发","有标签","可评分","全对照交集","发出率","Brier","校准误差"],rows),
    min.planned?p("预热期只发漂移 "+min.warmup+" 格，成熟 "+min.warmup_labeled+" 格，不计因子成绩。"+
      (min.paired?"":(min.pairs.ofi.n?"":"缺可配对的真实订单流。")+"六分钟对照没有共同样本，无法判断整体胜负。"),"note"):box(""),
    direction.length?details("方向命中与日间差异",box("",
      p("按未四舍五入的预测与实际收益同号计命中。平盘优先排除，其余零预测不投票。恒涨与恒跌用相同票。按日等权的标准误仅描述日间差异。"),
      table(["预测","命中 / 票","命中率","平盘","中性","看涨票","看跌票","恒涨命中","恒跌命中","交易日","日均命中","日均标准误"],direction))):box(""),
    change,residualBlock,
    details("逐项配对与日均差",box("",
      p("同股同窗逐项配对，先日内平均，再按日等权。正值表示收盘和六分钟的 log score 上升，或上涨和放量的 Brier 降低。标准误未校正跨日相关，不足两天留空。"),
      table(["目标","对照","配对数","日数","日均改善","标准误","交集日数","交集改善","交集标准误"],differences))),
    list.length?details("六分钟分时与波动分组",table(["分组","应发","可评分","方向命中","MAE","Brier","对零配对","日均改善","标准误"],list)):box(""),
    details("次日结果与版本",table(["目标日","版本","签发 ET","预期收盘","实际收盘","上涨概率","放量概率","实际量比","标签可用 ET"],
      data.daily.map(x=>[x.day,short(x.version),local(x.issued_at),num(x.price,3),x.gap==="CLOSE_ANCHOR_MISMATCH"?"前收不一致，未计分":num(x.actual_price,3),pct(x.p_up),pct(x.heat),num(x.ratio),local(x.label_at)]))));
}
