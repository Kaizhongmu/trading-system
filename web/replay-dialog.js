"use strict";

let latestReplaySubmission=0, latestReplayAccepted=0;

function studyDate(day){
  if(typeof day!=="string"||!/^\d{4}-\d{2}-\d{2}$/.test(day))return NaN;
  const at=Date.parse(day);
  return Number.isFinite(at)&&new Date(at).toISOString().slice(0,10)===day?at:NaN;
}
function matchingStudy(items,symbol,day){
  const at=studyDate(day);
  if(!Number.isFinite(at))return null;
  // Prefer the closest covering end. For ties preserve the newest actual local save.
  const covers=(items||[]).filter(v=>v.symbol===symbol&&studyDate(v.last)>=at&&studyDate(v.last)<at+14*86400000);
  return covers.sort((a,b)=>a.last.localeCompare(b.last))[0]||null;
}

// This dialog never submits a selection or causes a market-data request.
function replayDialog(d,openResult,requested=null){
  if(!d?.replay_available)return;
  const dialog=$("replayDialog"),form=$("replayForm"),run=$("runReplay");
  const symbol=$("replaySymbol"),end=$("replayEnd"),scope=$("replayScope");
  const progress=$("replayProgress"),actions=$("replayActions");
  const key="local-replay-"+d.service.workspace;
  let version=null,saved=null,extra={},timer=null,active=true,request=0,unavailable=null;
  function lastRun(value){
    try{
      if(value===null)sessionStorage.removeItem(key);
      else if(value)sessionStorage.setItem(key,value);
      return sessionStorage.getItem(key);
    }catch{return null;}
  }
  function lock(busy){
    const disabled=busy||(!saved&&!extra.pin&&!Object.keys(bars).length);
    symbol.disabled=end.disabled=disabled;
    run.disabled=disabled||Boolean(unavailable&&unavailable===symbol.value);
  }
  let mostRecent=null,catalog=d.studies||[],bars={};
  const itemFor=()=>bars[symbol.value], stock=()=>itemFor()?.symbol||symbol.value;
  function selectionText(){
    if(unavailable&&symbol.value===unavailable){
      scope.textContent=unavailable+" 未在当前本机组或有效研究名单中。可查询已保存结果，无法新建该股回放。";
      return;
    }
    const info=itemFor();
    if(info){
      scope.textContent="历史 K 线模拟 · "+info.symbol+" / "+info.market+" / "+info.sector+
        "。分钟样本范围 "+info.first+" 至 "+info.last+"，缺格保留。每根 K 线闭合后 1 秒模拟可见。原始收件较晚，无实钟计日。";
      return;
    }
    const other=extra.choices?.[symbol.value];
    if(other){
      scope.textContent="原研究名单 "+extra.scope.version+" · "+other.category+"。自 "+local(extra.scope.available_at)+
        " 核验后才生成日卡。市场 "+other.market+" · 板块 "+other.sector+" · 同业 "+(other.peers.join("、")||"未指定")+
        "。不使用试阅评分，不运行盘中预测，未核准交易。";
      return;
    }
    if(!saved){scope.textContent="请先在本机研究中保存关注股票、市场与板块基准。";return;}
    const compare=symbol.value!==saved.symbol;
    const peer=saved.peers.map(x=>x===symbol.value?saved.symbol:x);
    scope.textContent=(compare?"本次将同业与关注股互换。":"使用本机已保存的研究设置。")+
      "市场 "+saved.market+" · 板块 "+saved.sector+" · 同业 "+(peer.join("、")||"未指定")+
      " · 每 "+saved.minutes+" 分钟。缺少合格资料的日期会保留缺口。"+
      (extra.gap?"原研究名单不可核实或已过期，仅显示本机组别。":"");
  }
  const errors={
    BAR_GROUP_CHANGED:"历史样本组已变动，请重新打开回放。",
    INVALID_SPLIT_SAMPLE:"分钟文件与来源回执不一致，请恢复对应版本。",
    BAR_DAILY_RECEIPT:"日线文件与来源回执不一致，请恢复对应版本。",
    NO_ARCHIVE_MINUTES:"所选日期之前没有可用的分钟行情。",
    RESTART_REQUIRED:"本机程序已更新。请重启工作台后再运行。",
    SELECTION_CHANGED:"本机选股已改变，请重新读取后再确认。",
    PRICE_LIST_CHANGED:"原研究名单已变动、过期或无法核实，请重新读取。",
    REPLAY_BUSY:"另一份回放正在计算，请先查看进度。",
    NOT_CLOSED:"请选择已收盘的交易日，周末和休市日不可用。",
    PLAN_MISSING:"上次在保存输入前中断，请重新运行。",
    STOPPING:"本机服务正在停止。请在重启后续跑。",
    CODE_CHANGED_NEW_RUN_REQUIRED:"程序版本已变，请用当前版本新建回放，或用原版本恢复。",
    ENVIRONMENT_CHANGED_NEW_RUN_REQUIRED:"运行环境已变，请用原环境恢复或新建回放。"
  };
  function failure(code){
    lock(false);
    progress.textContent=errors[code]||"暂时无法核实回放。请重新读取进度，已保存的记录不会覆盖。";
    actions.replaceChildren(button("重新读取进度",()=>poll(true)));
    if(!saved&&!extra.pin&&!Object.keys(bars).length||["PRICE_LIST_CHANGED","SELECTION_CHANGED","REPLAY_BUSY"].includes(code))lock(true);
  }
  function navigate(job,tab){
    dialog.close();openResult(job,tab);
  }
  function show(job){
    mostRecent=job;
    actions.replaceChildren();
    lock(false);
    updateSaved();
    if(!job){
      const previous=lastRun();
      if(previous&&!d.runs?.includes(previous)){
        progress.textContent="上一份回放可能中断。可按保存的原输入继续。";
        actions.append(button("继续上次回放",()=>submit({resume:previous})));
      }else progress.textContent="";
      return;
    }
    const prefix=job.symbol+" · "+job.first+" 至 "+job.last+"　";
    if(job.status==="running"||job.status==="evaluating"){
      lock(true); lastRun(job.run);
      progress.textContent=prefix+(job.status==="evaluating"?"核对标签和误差…":job.day?
        (job.day<job.first?"正在预热 ":"正在回放 ")+job.day:"正在读取历史资料…")+"　可以关闭窗口，稍后再查看。";
      timer=setTimeout(()=>poll(false),1600);
    }else if(job.status==="done"){
      lastRun(null);
      progress.textContent="最近完成　"+prefix+(job.daily?job.observed?"当日日卡已结算":job.interrupted?"日卡已保留，窗口中断未计分":"已有日卡，等待实际值":"当日没有可用日卡")+
          (job.daily_only?"。本次只研究日线。":"，盘中发出 "+job.issued+" 格。");
      if(job.bar_study)progress.textContent+=" 两周内按 K 线闭合时刻模拟 "+job.total_issued+" 格，已结算 "+job.total_labeled+" 格。";
      const label=job.symbol===stock()&&job.last===end.value?"":job.symbol+" · "+job.last+" · ";
      actions.append(button(label+(job.daily?"查看当日日卡":"查看当日缺项"),()=>navigate(job,"day")));
      if(!job.daily_only)actions.append(button(label+"查看盘中时格",()=>navigate(job,"live")));
      actions.append(button(label+"查看回放评估",()=>navigate(job,"report")));
    }else{
      progress.textContent=prefix+(job.status==="paused"?"上次已暂停。":errors[job.reason]||"计算未完成。请核对本机输入。")+
        "　运行名 "+job.run;
      actions.append(button("按原输入继续",()=>submit({resume:job.run})));
    }
  }
  function updateSaved(){
    const savedButton=$("reuseReplay"),hint=$("reuseHint");
    // A resumed job is not a new save. The current inventory owns date ties.
    const item=matchingStudy(catalog.filter(x=>!!x.bar_study===!!itemFor()),stock(),end.value);
    savedButton.hidden=hint.hidden=!item;
    savedButton.onclick=null;
    if(!item)return;
    const selected=end.value;
    savedButton.textContent="查 "+item.symbol+" 已存结果";
    hint.textContent="打开截至 "+item.last+" 的原回放，查看 "+selected+"。沿用该次设置，核验后显示。";
    savedButton.onclick=()=>{
      if(!active||item.symbol!==stock()||selected!==end.value)return;
      navigate({...item,selectedDay:selected},"day");
    };
  }
  function changed(){
    if(!symbol.disabled)lock(false);
    selectionText();
    updateSaved();
    if(mostRecent?.status==="done"){
      if(mostRecent.symbol===stock()&&!!mostRecent.bar_study===!!itemFor()&&mostRecent.last===end.value)show(mostRecent);
      else{
        progress.textContent="已切换查询条件。可查已有结果，或重新运行。";
        actions.replaceChildren();
      }
    }
  }
  async function poll(refresh){
    const id=++request;
    clearTimeout(timer);
    try{
      const response=await fetch("/api/replay",{cache:"no-store",signal:AbortSignal.timeout(8000)});
      if(!response.ok)throw Error();
      const options=await response.json();
      if(!active||id!==request)return;
      if(refresh||options.version!==version||options.price_list?.pin!==extra.pin){
        saved=options.settings; version=options.version; extra=options.price_list||{};
        const choices=saved?[saved.symbol,...saved.peers].map(x=>[x,x]):[];
        for(const x of Object.keys(extra.choices||{}))choices.push([x,x+" · 名单日线"]);
        bars=Object.fromEntries((options.bar_groups||[]).map(x=>["bar/"+x.symbol,x]));
        for(const [key,x] of Object.entries(bars))choices.push([key,x.symbol+" · 历史分钟模拟"]);
        const task=options.task, prev=task?.bar_study?"bar/"+task.symbol:task?.symbol;
        const restore=!requested&&task&&lastRun()===task.run&&choices.some(([s])=>prev===s);
        if(requested&&bars["bar/"+requested]&&!choices.some(([s])=>requested===s))requested="bar/"+requested;
        unavailable=requested&&!choices.some(([s])=>requested===s)?requested:null;
        if(unavailable)choices.unshift([unavailable,unavailable+" · 当前不可新建"]);
        selectOptions(symbol,choices,requested||(restore?prev:saved?.symbol||choices[0]?.[0]||""));
        end.max=options.latest; end.value=restore?task.last:itemFor()?.last||options.latest;
        selectionText();
      }
      catalog=options.studies||d.studies||[];
      show(options.task);
    }catch{if(active&&id===request)failure();}
  }
  async function submit(body){
    if(!active)return;
    clearTimeout(timer);
    const id=++request, submission=++latestReplaySubmission;
    lock(true); actions.replaceChildren();progress.textContent="正在提交隔离回放…";
    try{
      const response=await fetch("/api/replay",{method:"POST",headers:{"Content-Type":"application/json","X-Desk-Token":d.token},
        body:JSON.stringify(body),signal:AbortSignal.timeout(15000)});
      const data=await response.json();
      // A later request can be rejected as busy. Only an accepted study
      // supersedes a previous receipt, even while both dialogs are closed.
      if(response.status===202&&submission>latestReplayAccepted){
        latestReplayAccepted=submission;
        lastRun(data.status==="done"?null:data.run);
      }
      if(!active||id!==request||submission!==latestReplaySubmission)return;
      if(response.status!==202){failure(data.error);return;}
      show(data);
    }catch{if(active&&id===request)failure();}
  }
  form.onsubmit=event=>{
    event.preventDefault();
    if(!run.disabled&&symbol.value&&symbol.value!==unavailable){
      const body={symbol:stock(),last:end.value,version};
      if(itemFor())body.bar_study=itemFor().ref;
      if(extra.choices?.[symbol.value])body.price_list=extra.pin;
      submit(body);
    }
  };
  $("closeReplay").onclick=()=>dialog.close();
  dialog.onclose=()=>{active=false;clearTimeout(timer);};
  symbol.onchange=()=>{end.value=itemFor()?.last||end.max;changed()};
  end.oninput=end.onchange=changed;
  $("reuseReplay").hidden=$("reuseHint").hidden=true;
  lock(true);scope.textContent="";actions.replaceChildren();symbol.replaceChildren();
  end.value="";progress.textContent="正在读取本机选股和收盘日…";
  dialog.showModal();poll(true);
}

// Directory names are hints only. Show numbers solely from a verified, matching report.
function savedCompanyDays(item,data){
  const r=data?.report;
  if(data?.mode!=="replay"||data.run!==item.run||data.selection?.symbol!==item.symbol||
     r?.run!==item.run||r.last!==item.last||!Array.isArray(r.days)||r.days.length!==14)throw Error("study");
  const study=r.initialization?.bar_study;
  const source=study?.sources?.find(x=>x.kind==="daily"&&x.symbol===item.symbol);
  if(study&&(!source||!Number.isFinite(Date.parse(source.received))))throw Error("source");
  const start=studyDate(r.first);
  if(!Number.isFinite(start)||r.days[13]?.day!==r.last)throw Error("range");
  const days=r.days.map((v,i)=>{
    if(studyDate(v.day)!==start+i*86400000||v.symbol&&v.symbol!==item.symbol)throw Error("date");
    const closed=v.session==="closed",onlyDaily=Boolean(r.initialization?.price_study)||v.minute_scheduled===false;
    if(!closed&&v.symbol!==item.symbol)throw Error("company");
    const issued=!closed&&v.daily===true;
    const interrupted=issued&&v.gaps?.includes("DAY_INTERRUPTED");
    const mature=issued&&!interrupted&&v.settled===true&&Number.isFinite(v.actual_id);
    const state=closed?"休市":!issued?"无可用日卡":interrupted?"窗口中断，未计分":mature?"已结算":"等待日标签";
    return {v,state,closed,onlyDaily,issued,mature,interrupted,archiveReceived:source?.received};
  });
  return days.reverse();
}

function companyDays(d,symbol){
  if(mode||d.mode!=="local"||!symbol)return null;
  const runs=(d.studies||[]).filter(x=>x.symbol===symbol).sort((a,b)=>b.last.localeCompare(a.last));
  if(!runs.length)return null;
  const out=box("company-days"),versions=node("select"),content=box("");
  versions.setAttribute("aria-label",symbol+" 的回放版本");
  selectOptions(versions,runs.map(x=>[x.run,"截至 "+x.last+(x.bar_study?" · 历史 K 线模拟":"")+" · "+x.run.slice(-6)]),runs[0].run);
  const choose=box("row",versions,p("只读已保存的回放。保留本机选股和权重。","note"));
  let sequence=0;
  const render=(item,row)=>{
    const {v,state,closed,onlyDaily,issued,mature}=row;
    function open(tab){
      mode=item.run;day=v.day;slot="";filter="";lane="";
      switchView(tab);
    }
    const boxTitle=node("h4",symbol+" · "+v.day+"　"+state);
    content.replaceChildren(boxTitle);
    if(row.archiveReceived)content.append(p("历史 K 线模拟 · 闭合后 1 秒模拟可见。"+symbol+" 日线实际收件 "+local(row.archiveReceived)+" ET。不计实钟影子日。","note"));
    if(closed){
      content.append(p("休市日没有新的日卡或盘中时格。","note"));
      return;
    }
    if(issued){
      const error=mature&&Number.isFinite(v.mu_id)?v.actual_id-v.mu_id:null;
      content.append(p((v.session==="early_close"?"提前收盘 · ":"")+"开盘至收盘 · 日卡 "+short(v.card)+" · "+(v.revision||"原版本")+" · 截止 "+local(v.cutoff)+" ET","note"),
        stats([["预期收益",bp(v.mu_id),ret(v.mu_id)],["波动",bp(v.sigma_day),"日内估计"],
          ["实际收益",mature?bp(v.actual_id):"—",mature?ret(v.actual_id):state],
          ["误差",bp(error),"实际减预期"]]));
      if(mature)content.append(p((row.archiveReceived?"模拟标签时间　":"实际值可用时间　")+local(v.label_at||v.observed)+" ET","note"));
    }else{
      content.append(gaps(v.gaps||[]));
    }
    if(onlyDaily)content.append(p("这次回放仅安排日线研究。","note"));
    else{
      content.append(p("六分钟预测　"+v.issued+" / "+v.planned+" 格发出 · "+v.labeled+" 格有标签"+
        (v.missing_sources?" · "+v.missing_sources+" 格缺行情":"")+"。","note"));
      if(Object.keys(v.reasons||{}).length)content.append(details("盘中未发出原因",view(v.reasons)));
    }
    const buttons=box("row",button(issued?"打开当日日卡":"查看当日缺项",()=>open("day")));
    if(!onlyDaily)buttons.append(button("查看当日盘中",()=>open("live")));
    content.append(buttons);
  };
  const read=async()=>{
    const item=runs.find(x=>x.run===versions.value),token=++sequence;
    const ready=()=>token===sequence&&out.isConnected&&versions.value===item.run;
    content.replaceChildren(p("正在核对所选公司的回放…","note"));
    if(!item)return;
    try{
      const response=await fetch("/api/desk?"+new URLSearchParams({run:item.run}),{cache:"no-store",signal:AbortSignal.timeout(145000)});
      if(!response.ok)throw Error("report");
      const rows=savedCompanyDays(item,await response.json());
      if(!ready())return;
      const date=node("select");
      date.setAttribute("aria-label",symbol+" 的历史结果日期");
      selectOptions(date,rows.map(x=>[x.v.day,x.v.day+" · "+x.state]),item.last);
      date.onchange=()=>{
        if(!ready())return;
        const row=rows.find(x=>x.v.day===date.value);
        if(row)render(item,row);
      };
      choose.replaceChildren(versions,date);
      date.onchange();
    }catch{
      if(ready())content.replaceChildren(p("未能核验本次回放。可重试或选择其他版本。","warn"),button("重读公司结果",read));
    }
  };
  versions.onchange=()=>{choose.replaceChildren(versions);read()};
  out.append(button("按日期核对 "+symbol+" 的结果",()=>{
    out.replaceChildren(node("h4","已保存的历史回放"),choose,content,
      p("按当时输入和模型计算。当前公司的试阅材料与调权不改变已发日卡。","note"));
    read();
  }));
  return out;
}
