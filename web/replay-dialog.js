"use strict";

let latestReplaySubmission=0, latestReplayAccepted=0;

// This dialog never submits a selection or causes a market-data request.
function replayDialog(d,openResult){
  if(!d?.replay_available)return;
  const dialog=$("replayDialog"),form=$("replayForm"),run=$("runReplay");
  const symbol=$("replaySymbol"),end=$("replayEnd"),scope=$("replayScope");
  const progress=$("replayProgress"),actions=$("replayActions");
  const key="local-replay-"+d.service.workspace;
  let version=null,saved=null,extra={},timer=null,active=true,request=0;
  function lastRun(value){
    try{
      if(value===null)sessionStorage.removeItem(key);
      else if(value)sessionStorage.setItem(key,value);
      return sessionStorage.getItem(key);
    }catch{return null;}
  }
  function lock(busy){
    const disabled=busy||(!saved&&!extra.pin);
    run.disabled=symbol.disabled=end.disabled=disabled;
  }
  function selectionText(){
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
    if(!saved&&!extra.pin||["PRICE_LIST_CHANGED","SELECTION_CHANGED","REPLAY_BUSY"].includes(code))lock(true);
  }
  function navigate(job,tab){
    dialog.close();openResult(job,tab);
  }
  function show(job){
    actions.replaceChildren();
    lock(false);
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
      actions.append(button(job.daily?"查看当日日卡":"查看当日缺项",()=>navigate(job,"day")));
      if(!job.daily_only)actions.append(button("查看盘中时格",()=>navigate(job,"live")));
      actions.append(button("查看回放评估",()=>navigate(job,"report")));
    }else{
      progress.textContent=prefix+(job.status==="paused"?"上次已暂停。":errors[job.reason]||"计算未完成。请核对本机输入。")+
        "　运行名 "+job.run;
      actions.append(button("按原输入继续",()=>submit({resume:job.run})));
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
        selectOptions(symbol,choices,saved?.symbol||choices[0]?.[0]||"");
        end.max=options.latest; end.value=options.latest;
        selectionText();
      }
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
    if(!run.disabled){
      const body={symbol:symbol.value,last:end.value,version};
      if(extra.choices?.[symbol.value])body.price_list=extra.pin;
      submit(body);
    }
  };
  $("closeReplay").onclick=()=>dialog.close();
  dialog.onclose=()=>{active=false;clearTimeout(timer);};
  symbol.onchange=selectionText;
  lock(true);scope.textContent="";actions.replaceChildren();symbol.replaceChildren();
  end.value="";progress.textContent="正在读取本机选股和收盘日…";
  dialog.showModal();poll(true);
}
