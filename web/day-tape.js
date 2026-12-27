"use strict";
// One lease per visible selection. The display fetch never requests an issue or a model run.
window.DayTape=(()=>{
  const by=id=>document.getElementById(id);
  const fmt=new Intl.DateTimeFormat("zh-CN",{timeZone:"America/New_York",hourCycle:"h23",hour:"2-digit",minute:"2-digit",second:"2-digit"});
  const clock=t=>Number.isFinite(Date.parse(t))?fmt.format(new Date(t)):"—";
  const dayStatus={current:"收盘价已收",missing:"缺日线",late:"日线迟到",unusable:"日线未通过核对",halted:"停牌"};
  const reasons={cancelled:"本笔成交已撤销",stale:"行情已过时",permission:"无有效查看许可",offline:"显示源断线",rejected:"成交或时钟未通过核对",
    delayed:"延迟行情",halted:"停牌或复牌待核",conflict:"成交序号或日线范围冲突",source_conflict:"分钟来源或口径冲突",
    closed:"常规盘已结束",not_configured:"未接通逐笔成交",disconnected:"行情连接中断",switching:"选择已变，正在重新读取"};
  const basis={adjusted:"复权",raw:"原价"};
  // Full-desk reads and incremental reads share request order. Retain just one
  // selected lease across canvas teardown and the minute/day buttons.
  const tickets=new WeakMap();
  let generation=0,latest=null;
  const begin=()=>++generation;
  const bind=(chart,ticket)=>{if(chart)tickets.set(chart,ticket);};
  const identity=(d,c)=>JSON.stringify([d.mode,d.run,c.historical,c.symbol,c.day,d.selection_revision,d.token]);
  const priced=q=>q?.state==="trade"||q?.state==="minute";
  function retained(d,chart){
    if(!latest||latest.scope!==identity(d,chart)||chart.historical||chart.phase!=="during")return null;
    const stamp=Date.parse(chart.cutoff),ticket=tickets.get(chart);
    if(latest.quote?.state==="switching"||ticket!=null&&ticket<=latest.ticket||
       stamp<latest.stamp||stamp===latest.stamp&&!priced(latest.quote)&&priced(chart.today))return latest;
    return null;
  }
  function preview(d,chart){
    const q=retained(d,chart)?.quote||chart.today;
    if(chart.preview?.state==="forming"&&q?.reason==="cancelled")return {state:"cancelled"};
    if(chart.preview?.state==="forming"&&["switching","permission","halted","disconnected","offline","rejected","delayed","cancelled","conflict"].includes(q?.state))
      return {state:({switching:"permission",conflict:"source_conflict",disconnected:"offline"})[q.state]||q.state};
    return chart.preview;
  }
  function origin(name){
    if(!name)return "未接入";
    if(!/^https?:/.test(name))return name;
    try{return new URL(name).hostname;}catch{return "来源未核";}
  }
  function sameSeries(a,b){
    return a.source&&a.source===b.source&&a.currency==="USD"&&a.currency===b.currency&&
      a.venue_scope&&a.venue_scope===b.venue_scope&&a.basis===b.basis&&
      (a.basis==="raw"&&!a.action_days?.length||a.basis==="adjusted"&&a.edition&&a.edition===b.edition);
  }
  function mount({price,duration,dateTime}){
    const pane=by("plotFrame"),meta=by("tapeMeta"),lastPrice=by("lastPrice"),tag=by("barTag");
    let current,quote,scope="",cursor=-Infinity,disposed=false,historyOnly=false;
    let watch,timeout,request,pendingTicket,canvas,canvasKey="",lastPaint="",viewKey="",series=0,lastClose;
    const nodes=["b","p","p","p","p","button"].map(name=>document.createElement(name));
    const [badge,source,stamps,lag,history,toggle]=nodes;
    toggle.type="button";toggle.className="historySwitch";
    toggle.onclick=()=>{historyOnly=!historyOnly;paint();};
    meta.replaceChildren(...nodes);
    function put(node,text){
      if(node.textContent!==text)node.textContent=text;
      node.hidden=!text;
    }
    function paint(){
      if(disposed)return;
      const {chart,d}=current,view=chart.daily,day=chart.day;
      const q=quote||{},trade=q.state==="trade",minute=q.state==="minute";
      const active=(trade||minute)&&Number.isFinite(q.price);
      const live=active&&q.bar?.day===day&&q.bar.forming===true?q.bar:null;
      const split=!!(lastClose&&live&&!sameSeries(view,q));
      if(!split)historyOnly=false;
      const separate=split&&!historyOnly, key=separate?"today":series;
      const next=JSON.stringify([key,q,historyOnly,chart.phase,chart.historical]);
      if(lastPaint===next)return;
      lastPaint=next;
      if(canvasKey!==key||!canvas){
        canvas?.destroy();
        canvas=DayCanvas.mount(pane,chart.symbol,separate?[]:(view.prices||[]));
        canvasKey=key;
      }
      canvas.update(historyOnly?null:live);
      const prior=lastClose?lastClose.day+" 收盘":"无收盘日线";
      put(lastPrice,price(active?q.price:lastClose?.close));
      put(tag,active?(trade?"最新成交 ":"分钟收值 ")+clock(q.observed)+" ET":prior);
      const archived=chart.historical||d.mode==="replay";
      const state=trade?"逐笔成交":minute?"按分钟更新":reasons[q.reason]||reasons[q.state];
      const descriptor=active?(live?" · 当日未闭":" · 开盘至今数据不全，未画当日柱"):"";
      put(badge,archived?"历史回看":state?state+descriptor:dayStatus[view.state]||"未取得日线");
      const stock=q.observed?q:view;
      const failedSource=!q.observed&&q.source?"　·　当日来源 "+origin(q.source):"";
      const adjustment=basis[stock.basis]||"口径未核";
      put(source,"来源 "+origin(stock.source)+" · "+adjustment+(stock.venue_scope?" · "+stock.venue_scope:"")+" · 美东时间"+failedSource);
      const observed=q.observed||view.closed_at;
      const received=q.observed?q.received:(d.bar_study?.sources?.find(x=>x.kind==="daily"&&x.symbol===chart.symbol)?.received||view.received);
      const known=q.observed?q.receipt_kind==="known":(!d.bar_study&&!!received);
      const delay=(Date.parse(received)-Date.parse(observed))/1000;
      const event=trade?"交易所成交 ":minute?"分钟截止 ":"数据 ";
      put(stamps,event+(q.observed?clock(observed)+" ET":view.as_of||"—")+(known?"　可知 ":"　实收 ")+dateTime(received));
      put(lag,archived&&d.bar_study?"按闭柱后 1 秒模拟可见。实际下载较晚，实时延迟未知。":
        (known?"可知延时 ":"收件延时 ")+duration(delay)+(q.delay_seconds?"　源声明延迟 "+duration(q.delay_seconds):"")+
        (active?" · "+(minute?"非逐笔成交":"全市场覆盖未核"):""));
      put(history,active&&lastClose?prior+" "+price(lastClose.close)+(split?" · 历史与当日口径分开显示":""):"");
      put(toggle,split?(historyOnly?"返回当日 K 线":"看历史日 K"):"");
    }
    function cancel(){
      clearTimeout(watch);clearTimeout(timeout);
      request?.abort();request=null;
    }
    function accept(packet,stamp,ticket){
      if(disposed||stamp<cursor)return;
      if(stamp===cursor&&quote?.state==="trade"&&packet?.state==="trade"&&
          packet.source===quote.source&&packet.venue_scope===quote.venue_scope&&packet.sequence<quote.sequence)return;
      cursor=stamp;
      const {chart,d}=current;
      clearTimeout(timeout);
      if(chart.historical||chart.phase!=="during"||d.run)packet=null;
      if(packet?.state==="trade"||packet?.state==="minute"){
        const now=d.mode==="fixture"?stamp:Math.max(stamp,Date.now());
        const until=Date.parse(packet.until),at=Date.parse(packet.observed);
        if(!(Date.parse(chart.opening)<=at&&at<=Date.parse(packet.received)&&
             Date.parse(packet.received)<=stamp&&now<until&&until<=Date.parse(chart.closing))){
          packet={state:"stale",poll:packet.poll};
        }else if(d.mode==="local"){
          timeout=setTimeout(()=>{
            if(!disposed&&quote===packet)accept({state:"stale",poll:packet.poll},cursor,begin());
          },Math.max(0,until-Date.now()+1));
        }
      }
      quote=packet;
      latest={scope,stamp,ticket,quote};
      paint();
      schedule();
    }
    function schedule(){
      if(!disposed&&!request&&!watch&&!document.hidden&&quote?.poll&&current.d.service?.day_tape&&
         !current.chart.historical&&!current.d.run&&current.chart.phase==="during"){
        watch=setTimeout(()=>{watch=null;poll();},1000);
      }
    }
    async function poll(){
      if(disposed||document.hidden||!quote?.poll||request)return;
      const {d,chart}=current;
      const controller=new AbortController(),key=scope,ticket=begin();
      request=controller;pendingTicket=ticket;
      const valid=()=>!disposed&&key===scope&&request===controller&&!document.hidden;
      const limit=setTimeout(()=>controller.abort(),2500);
      try{
        const r=await fetch("/api/day-quote",{cache:"no-store",signal:controller.signal,headers:{
          "X-Desk-Token":d.token,"X-Session-Day":chart.day,"X-Desk-Symbol":chart.symbol,"X-Selection-Revision":d.selection_revision
        }});
        if(!valid())return;
        if(r.status===409||r.status===403){
          accept({state:"switching"},cursor,ticket);return;
        }
        if(!r.ok)throw Error("read");
        const data=await r.json();
        if(!valid())return;
        if(data.symbol!==chart.symbol||data.day!==chart.day||data.mode!==d.mode||
           data.selection_revision!==d.selection_revision||!Number.isFinite(Date.parse(data.as_of))||!data.quote)throw Error("scope");
        accept(data.quote,Date.parse(data.as_of),ticket);
      }catch{
        if(valid())accept({state:"disconnected",poll:true},cursor,ticket);
      }finally{
        clearTimeout(limit);
        if(request===controller){request=null;schedule();}
      }
    }
    function show(d,chart){
      const key=identity(d,chart);
      if(key!==scope){
        cancel();watch=null;scope=key;cursor=-Infinity;historyOnly=false;lastPaint="";canvasKey="";
      }
      current={d,chart};
      const historyKey=JSON.stringify([chart.daily,d.bar_study?.run]);
      if(viewKey!==historyKey){viewKey=historyKey;series++;}
      lastClose=chart.daily.prices?.findLast(x=>Number.isFinite(x.close));
      const saved=retained(d,chart);
      const stamp=saved?.stamp??Date.parse(chart.cutoff);
      if(stamp>=cursor){
        const ticket=saved?.ticket??tickets.get(chart)??begin();
        if(request&&!saved&&pendingTicket<ticket){request.abort();request=null;}
        if(!tickets.has(chart))tickets.set(chart,ticket);
        accept(saved?saved.quote:chart.today,stamp,ticket);
        schedule();
      }else paint();
    }
    return {show,destroy(){disposed=true;cancel();canvas?.destroy();toggle.onclick=null;}};
  }
  return {mount,begin,bind,preview};
})();
