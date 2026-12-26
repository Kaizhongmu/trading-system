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
  frozen:"冻结版",model:"原预测",market:"市场 β",zero:"同风险零收益",unit_gate:"门控固定为一",ofi:"订单流",yesterday:"昨日风险",naive:"零收益"};
const hitText=hit=>hit===true?"命中":hit===false?"未命中":"无有效票";
function scoreLine(name,point,actual){
  return [scoreLabels[name]||tr(name),bp(point.mean_bps),pct(point.p_up,2),bp(point.sigma_bps),
    bp(actual),bp(point.error_bps),actual==null||!point.available?"—":hitText(point.hit),num(point.log_score,5)];
}
function pricingResult(r){
  if(r.status==="missing"||r.status==="stopped")
    return box("",p((r.status==="stopped"?"已停报":"没有签发记录")+" · "+r.day+"　"+r.symbol,"warn"),
      gaps(r.gaps||[r.reason]),p("只显示该日已落账的结果，缺失时格不重新签发。","note"));
  const isSlot=r.slot!=null,trip=r.downstream,t=r.training,n=r.next_activation;
  const item=r.points.find(x=>x.target===(isSlot?"six_minutes":"intraday"));
  const sign=r.status==="mature"?"已核实际值":"等待独立标签";
  const name=r.symbol+"　"+r.day+(isSlot?"　"+hm(r.start)+" – "+hm(r.end):"　"+r.revision);
  const out=box("outcome",box("row",node("h4",name),pill(sign,r.status!=="mature")));
  out.append(stats([[isSlot?"六分钟估计":"日内估计",ret(item.model.mean_bps),bp(item.model.mean_bps)],
      ["实际",ret(item.actual_bps),bp(item.actual_bps)],
      ["实际减预测",bp(item.model.error_bps),item.actual_bps==null?"未计分":hitText(item.model.hit)],
      ["上涨概率",pct(item.model.p_up,2),"预测波动 "+bp(item.model.sigma_bps)]]));
  const cols=["目标或基准","预测","上涨概率","波动","实际","实际减预测","方向","对数得分"];
  out.append(table(cols,r.points.map(v=>scoreLine(v.target,v.model,v.actual_bps))));
  if(r.prices){
    const z=r.prices;
    out.append(p(isSlot?"起点 "+money(z.base)+"　终点 "+money(z.last.close)+"　于 "+local(z.last.available_at)+" ET 收到终点":
      "参考前收 "+money(z.previous?.close)+"　开盘 "+money(z.session.open)+"　收盘 "+money(z.session.close)+"　于 "+local(z.session.available_at)+" ET 收到当日日线"));
    out.append(p("标签登记于 "+local(r.label_at)+" ET。误差以对数基点计算，正值表示实际值高于预测。","note"));
  }else out.append(p("等待目标窗口结束及可比的独立行情到达。缺失和中断均不按零值计分。","note"));
  const paired=r.points.filter(x=>x.controls.length);
  if(paired.length)out.append(details("同一窗口的基准与冻结版",box("",...paired.map(z=>box("",node("h4",scoreLabels[z.target]),
    table(cols,[scoreLine("model",z.model,z.actual_bps),...z.controls.map(x=>scoreLine(x.method,x,z.actual_bps))]))))));
  out.append(p("输入截止 "+local(isSlot?r.input_cutoff:r.cutoff)+" ET　·　日卡 "+short(r.card_version)+"　·　盘中参数 "+short(r.model_version),"note"));
  const evidence=box("",table(["代码","交易日","终点","开盘","收盘","成交量","资料来源","可知时间 ET"],
    r.input_bars.filter(Boolean).map(b=>[b.symbol,b.day,hm(b.end),money(b.open),money(b.close),count(b.volume),b.source,local(b.available_at)])),
    p("表中为输入窗口末端取得的行情。先验卡使用截至 "+r.window_end+" 的历史序列。","note"),
    table(["基线","日卡启用 ET","趋势","震荡","事件","此前日内误差数"],[[short(r.baseline_version),local(r.activated_at),
      pct(r.regime.trend),pct(r.regime.range),pct(r.regime.event),r.calibration_errors]]),
    details("完整版本与输入引用",view({研究:r.research_ref,基线:r.baseline_version,先验:r.card_version,
      参数:r.model_version,模型记录:r.model_ref,特征:r.features_digest,预测:r.prediction_ref,实际值来源:r.source,估计参数:r.parameters})));
  if(isSlot)evidence.append(p("签发 "+local(r.issued_at)+" ET　·　"+tr(r.model_used)+"　·　"+(r.cost_bps==null?"成本不可核，不给方向建议":"核过的往返成本 "+bp(r.cost_bps))),
    view({漂移:r.drift,门控:r.gate,贡献:r.contributions}));
  out.append(details(isSlot?"核对同格输入与特征":"核对当时日线、三阶段估计和版本",evidence));
  if(trip)out.append(p("同版日卡实际用于 "+trip.count+" 个盘中预测，停报 "+trip.stopped+" 格。"+
    (trip.count?"首末格为 "+hm(trip.first)+" 至 "+hm(trip.last)+" ET。":"没有已发时格证明盘中使用。")));
  out.append(node("h4","下一周期如何处理"));
  if(t){
    out.append(p(local(t.at)+" ET　·　可用分钟样本 "+count(t.samples)+"，新候选 "+t.new_candidates+"。"+
      (t.label_known?"本次标签已在当时登记。":"本次标签在当时尚不可用。")));
    if(!t.active)out.append(p("未启用新的盘中因子模型。"+(t.gaps||[]).map(tr).join(" · "),"note"));
    if(t.decisions?.length)out.append(details("候选取舍",view(t.decisions)));
  }else out.append(p("在本次可见范围内，尚无同一配置的后续训练记录。","note"));
  if(n?.issued){
    out.append(p(n.day+" 启用日卡 "+short(n.card_version)+"，采用 "+n.errors_used+" 条已成熟日内误差。"+
      (n.model_version===r.model_version?"盘中参数保持 "+short(n.model_version):"盘中参数变更为 "+short(n.model_version))+"。"+
      (n.first_consumed?"首次实际预测在 "+hm(n.first_consumed)+" ET。":"未发现该日已发的盘中预测。")));
  }else out.append(p(n?n.day+" 未启用日卡。":"当前范围尚无下一次同配置启用记录。","note"));
  return out;
}
function resultBlock({symbol,day,run="",slot=null,choices=[],auto=false}){
  const heading=slot!=null?"历史时格与六分钟实际值":"历史日卡与实际值";
  const out=panel(heading,p((run?"隔离回放 · "+run:"本机记录")+"　·　单独查看事后结果，原预测不变。","note"));
  const body=box("block");
  let serial=0;
  async function show(date){
    const stamp=++serial;
    body.replaceChildren(p("正在读取 "+symbol+" 的 "+date+" 记录…","note"));
    const params=new URLSearchParams({symbol,day:date});
    if(run)params.set("run",run);
    if(slot!=null)params.set("slot",slot);
    try{
      const resp=await fetch("/api/result?"+params,{cache:"no-store",signal:AbortSignal.timeout(18000)});
      if(!resp.ok)throw Error();
      const value=await resp.json();
      if(stamp!==serial)return;
      if(value.symbol!==symbol||value.day!==date||value.slot!==slot||(value.run||"")!==run)throw Error();
      body.replaceChildren(pricingResult(value));
    }catch{
      if(stamp===serial)body.replaceChildren(p("无法核对同一标的和窗口的记录。","warn"),button("重读该日",()=>show(date)));
    }
  }
  if(choices.length)out.append(stampedSelector("核对交易日",choices.map(d=>[d,symbol+" · "+d]),day,show));
  out.append(body);
  if(auto)show(day);else body.append(button("查看事后结果与后续模型",()=>show(day)));
  return out;
}


// Previously computed single-stock development sample. Its day, clock, model
// and read permissions are independent of both the local and replay journals.
let archivedPoint=null,pointTimer,pointChoice={};
function forgetPoint(drop=false){
  clearTimeout(pointTimer);
  if(archivedPoint){
    archivedPoint.stop?.abort();
    archivedPoint.node.replaceChildren();
  }
  archivedPoint=null;
  if(drop)pointChoice={};
}
function pointCurrent(now){
  if(!archivedPoint)return false;
  if(now<archivedPoint.seen||now>=archivedPoint.until){forgetPoint();return false}
  archivedPoint.seen=now;return true;
}
const pointMessages={
  SHORT_WINDOW:"开盘后尚不足 30 分钟，等待完整窗口。",GAP_SLOTS:"近期分钟行情不连续，须等完整窗口。",
  NO_ISSUED_SLOT:"当日没有可核的已发时格。",MISSING_SIX_MINUTES:"目标窗口缺行情，实际值与误差留缺。",
  SYMBOL_OUT_OF_SCOPE:"股票不在这批已核样本中。",DAY_OUT_OF_SCOPE:"日期不在这批已核样本中。",
  SLOT_OUT_OF_SCOPE:"时格超出交易时段。",END_OF_DEVELOPMENT:"已到开发段边界。",NO_UPDATE:"本轮没有新版本。",
  missing:"本机缺完整研究原件。",expired:"已过原件核验有效期。",unverified:"历史原件核验失败。"
};
function pointOutput(v){
  const x=v.point,f=v.follow_up;
  const out=box("block");
  if(v.reason)out.append(p(pointMessages[v.reason]||pointMessages[v.status]||"本格无法核验。","warn"));
  if(!x)return out;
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
    box("",node("h4","同一窗口对照"),table(["方法","估计 bp","对数得分"],[
      ["个股模型",num(x.mean_bps,4),num(x.log_score,6)],["同风险零收益",num(x.zero_bps,4),num(x.matched_zero_log_score,6)],
      ["同格市场 β",num(x.market_beta_bps,4),num(x.market_beta_log_score,6)]]),
      p("同格市场估计 "+bp(x.market_mean_bps)+"，β 为 "+num(x.market_beta,4)+"。","note"))));
  if(f){
    out.append(node("h4","后续更新与实际加载"),
      p(f.next_version?f.next_day+" 加载 "+short(f.next_version)+"，只用截至 "+f.next_through+" 的标签。":pointMessages[f.next_reason]||"缺下一日记录。"),
      p((f.included_in_update?"本格进入本日更新。":"本格未进入本日更新。")+"本轮合计新增 "+count(f.added_rows)+" 行。"+
        (f.effective_day?"按两日滞后规则，"+f.effective_day+" 加载更新版 "+short(f.updated_version)+"。":pointMessages[f.effective_reason]||"没有后续生效记录。")));
  }
  out.append(details("核对来源、时钟和版本",view({来源:v.evidence.source,研究:v.evidence.study,旧版快照:v.as_of,独立复演:v.reviewed_at,
    本次读取:v.checked_at,模型:x.version,预测:v.evidence.forecast_sha256,标签:v.evidence.review_sha256,
    市场对照:v.evidence.beta_forecast_sha256,次日版本:f?.next_version,更新版:f?.updated_version})));
  return out;
}
function historyPoint(){
  if(pointCurrent(Date.now()))return archivedPoint.node;
  const content=box("block");
  const group=panel("按股票和时格复盘",p("既有个股研究 · 开发样本。选择只影响本区，不改变当前选股，不计入近期回放或影子日。","note"),content);
  const state={node:group,until:Infinity,seen:Date.now(),serial:0};
  archivedPoint=state;
  async function select(options){
    const id=++state.serial;
    state.stop?.abort();state.stop=new AbortController();
    content.replaceChildren(p("正在读取当时的输入、预测和结果…","note"));
    try{
      const query=new URLSearchParams(options);
      const response=await fetch("/api/history-point?"+query,{cache:"no-store",
        signal:AbortSignal.any([state.stop.signal,AbortSignal.timeout(18000)])});
      if(!response.ok)throw Error();
      const v=await response.json();
      if(archivedPoint!==state||id!==state.serial)return;
      const now=Date.now(),until=Date.parse(v.valid_until),checked=Date.parse(v.checked_at);
      if(!v.history_only||v.production!==false||v.orders!==false||v.day_credit!==0||v.eligible!==false||
        !["verified","gap","out_of_scope"].includes(v.status)||now<state.seen||
        !(Date.parse(v.as_of)<=checked&&checked<=now&&now<until)){
        content.replaceChildren(p(pointMessages[v.status]||"本机历史材料当前不可用。","warn"),button("重新读取",()=>select({})));
        return;
      }
      state.until=until;state.seen=now;
      clearTimeout(pointTimer);
      pointTimer=setTimeout(()=>{if(archivedPoint===state){forgetPoint();reload()}},Math.min(2147483600,until-now+10));
      if(v.status==="out_of_scope"){
        content.replaceChildren(p(pointMessages[v.reason]||"选择超出可核范围。"),button("选择可用范围",()=>select({})));
        return;
      }
      const fields=box("pickers",
        stampedSelector("复盘股票",v.symbols.map(s=>[s,s]),v.symbol,s=>select({symbol:s,day:v.day})),
        stampedSelector("复盘日期",v.days.map(d=>[d,d]),v.day,d=>select({symbol:v.symbol,day:d})));
      if(v.slots.length){
        fields.append(stampedSelector("复盘时格",v.slots.map(z=>[String(z.slot),hm(z.end)+(z.issued?"":" · 未发")]),
          String(v.slot),k=>select({symbol:v.symbol,day:v.day,slot:k})));
      }
      pointChoice={symbol:v.symbol,day:v.day};if(v.slot!=null)pointChoice.slot=String(v.slot);
      if(v.point&&(!v.evidence?.checked_prices||v.slots.find(a=>a.slot===v.slot)?.end!==v.point.slot_end))throw Error();
      content.replaceChildren(fields,pointOutput(v));
    }catch{
      if(archivedPoint===state&&id===state.serial)content.replaceChildren(p("无法核对当时的价格或预测记录。","warn"),button("重读原件",()=>select(options)));
    }
  }
  select(pointChoice);
  return group;
}
