"use strict";
// The display cursor is the same checked snapshot as the model pane. It has no write APIs.
window.PriceBoard=(()=>{
  const by=id=>document.getElementById(id);
  const wrap=by("deskLayout"),left=by("tape"),right=by("modelPair"),grip=by("deskGrip");
  let dayTape=null,pairKey="",dailyKey="";
  let active=null,frame="minute",explicit=false,scope="",listener=null,expiry=null,viewIndex=null;
  const price=x=>Number.isFinite(x)?x.toLocaleString("zh-CN",{minimumFractionDigits:2,maximumFractionDigits:4}):"—";
  const vol=x=>Number.isFinite(x)?x.toLocaleString("zh-CN",{maximumFractionDigits:0}):"—";
  const bp=x=>Number.isFinite(x)?(x>=.005?"+":"")+(Math.abs(x)<.005?"0.00":x.toFixed(2))+" bp":"—";
  const pct=x=>Number.isFinite(x)?(x*100).toFixed(1)+"%":"—";
  const fmt=new Intl.DateTimeFormat("zh-CN",{hourCycle:"h23",hour:"2-digit",minute:"2-digit",second:"2-digit",timeZone:"America/New_York"});
  const time=t=>Number.isFinite(Date.parse(t))?fmt.format(new Date(t)):"—";
  const dateTime=t=>Number.isFinite(Date.parse(t))?local(t)+" ET":"—";
  const phase={closed:"休市",before:"盘前",during:"交易中",after:"已收盘"};
  const status={halted:"停牌或复牌待核",cancelled:"本笔成交已撤销",historical:"历史回看",closed:"未开市",not_configured:"未接通盘中显示源",permission:"无有效查看许可",
    offline:"显示源断线",rejected:"快照时间或标的不符",stale:"快照已过时",delayed:"延迟行情",forming:"本机快照 · 未闭柱",source_conflict:"来源冲突或停牌"};
  function el(tag,txt,cls){
    const x=document.createElement(tag);
    if(txt!==undefined)x.textContent=txt;
    if(cls)x.className=cls;
    return x;
  }
  function add(parent,tag,txt,cls){const x=el(tag,txt,cls);parent.append(x);return x;}
  function duration(seconds){
    if(!Number.isFinite(seconds)||seconds<0)return "未核";
    if(seconds<60)return Math.round(seconds)+" 秒";
    if(seconds<3600)return Math.floor(seconds/60)+" 分 "+Math.floor(seconds%60)+" 秒";
    if(seconds<86400)return Math.floor(seconds/3600)+" 小时";
    return Math.floor(seconds/86400)+" 天";
  }
  function draw(canvas,items,dayMode,readout,chart){
    const box=canvas.getBoundingClientRect(),w=box.width,h=box.height;
    if(w<1||h<1)return;
    const dpr=Math.min(3,window.devicePixelRatio||1);
    canvas.width=Math.round(w*dpr);canvas.height=Math.round(h*dpr);
    const ctx=canvas.getContext("2d");
    ctx.scale(dpr,dpr);
    const all=items.filter(x=>Number.isFinite(x.close));
    if(!all.length)return;
    const last=all.at(-1),label=x=>dayMode?x.day.slice(5):time(x.start).slice(0,5);
    const padding=9,left=padding,width=w-78,right=width+left,top=14,bottom=h*.696;
    const lo=Math.min(...all.map(x=>x.low)),hi=Math.max(...all.map(x=>x.high));
    const span=Math.max(hi-lo,last.close*.001,.002),min=lo-span*.08,max=min+span*1.16;
    const y=v=>bottom-(v-min)/(max-min)*(bottom-top);
    const ix=a=>dayMode?items.indexOf(a):(Date.parse(a.start)-Date.parse(chart.opening))/60000;
    const count=dayMode?items.length:Math.max(ix(last)+1,Math.min(30,(Date.parse(chart.closing)-Date.parse(chart.opening))/60000));
    const step=width/count,x=b=>left+(ix(b)+.5)*step;
    const up="#60dab3",down="#fa817b",ink="#e4ebf0",line="#33383f",dim="#9aa6b4";
    function stroke(a,b,c,d,color,dash=[]){
      ctx.strokeStyle=color;ctx.beginPath();ctx.setLineDash(dash);
      ctx.moveTo(a,b);ctx.lineTo(c,d);ctx.stroke();ctx.setLineDash([]);
    }
    ctx.font='11px -apple-system, BlinkMacSystemFont, sans-serif';
    ctx.textAlign="left";ctx.textBaseline="middle";
    for(let i=0;i<5;i++){
      const v=min+(max-min)*i/4,T=y(v);
      stroke(left,T,right,T,line);
      ctx.fillStyle=dim;
      if(Math.abs(T-y(last.close))>15)ctx.fillText(price(+v.toFixed(span>.4?2:4)),right+5,T);
    }
    const vb=h-25,vt=bottom+27,highest=Math.max(...all.map(x=>x.volume||0),1);
    stroke(left,vb,right,vb,line);
    ctx.fillStyle=dim;ctx.fillText("成交量",left,bottom+16);
    const bw=Math.max(.6,Math.min(18,step*.68));
    for(const a of all){
      const X=x(a),col=a.forming?"#eeb966":a.close>a.open?up:a.close<a.open?down:ink;
      stroke(X,y(a.low),X,y(a.high),col);
      ctx.fillStyle=col;
      const Y=Math.min(y(a.open),y(a.close)),H=Math.max(1,Math.abs(y(a.close)-y(a.open)));
      if(a.forming){ctx.strokeStyle=col;ctx.strokeRect(X-bw/2,Y,bw,H);}
      else ctx.fillRect(X-bw/2,Y,bw,H);
      if(a.volume>0){
        const vh=Math.max(.75,a.volume/highest*(vb-vt));
        ctx.globalAlpha=.43;ctx.fillRect(X-bw/2,vb-vh,bw,vh);ctx.globalAlpha=1;
      }
    }
    const mark=y(last.close),col=last.forming?"#eeb966":last.close>=last.open?up:down;
    stroke(left,mark,right,mark,col,[4,4]);
    ctx.fillStyle=col;ctx.fillRect(right,mark-10,65,20);ctx.fillStyle="#101416";
    ctx.fillText(price(last.close),right+4,mark);
    ctx.fillStyle=dim;ctx.textAlign="center";
    const n=w>550?5:3;
    for(let i=0;i<n;i++){
      const index=Math.round((count-1)*i/(n-1)),x0=Math.max(22,Math.min(right-14,left+step*(index+.5)));
      const text=dayMode?label(items[index]):time(new Date(Date.parse(chart.opening)+index*60000).toISOString()).slice(0,5);
      ctx.fillText(text,x0,h-10);
    }
    const selected=viewIndex===null?last:all[Math.min(viewIndex,all.length-1)];
    if(viewIndex!==null)stroke(x(selected),top,x(selected),vb,ink,[3,3]);
    readout.textContent=(dayMode?selected.day:time(selected.start).slice(0,5))+(selected.forming?" 未闭":"")+"　开 "+price(selected.open)+"　高 "+price(selected.high)+"　低 "+price(selected.low)+"　收 "+price(selected.close)+"　量 "+vol(selected.volume);
    function pick(i){
      const changed=i!==viewIndex;viewIndex=i;
      if(changed)draw(canvas,items,dayMode,readout,chart);
    }
    canvas.onpointermove=e=>{
      const goal=e.clientX-canvas.getBoundingClientRect().left;
      let closest=0;
      for(let i=1;i<all.length;i++)if(Math.abs(goal-x(all[i]))<Math.abs(goal-x(all[closest])))closest=i;
      pick(closest);
    };
    canvas.onpointerleave=()=>pick(null);
    canvas.onkeydown=e=>{
      if(e.key==="Escape"){pick(null);return;}
      if(!["ArrowLeft","ArrowRight","Home","End"].includes(e.key))return;
      e.preventDefault();
      const i=(viewIndex??all.length-1)+(e.key==="ArrowLeft"?-1:1);
      pick(e.key==="Home"?0:e.key==="End"?all.length-1:Math.max(0,Math.min(all.length-1,i)));
    };
  }
  function renderPlot(){
    listener?.disconnect();clearTimeout(expiry);
    if(!active)return;
    const {d,chart}=active;
    const pane=by("plotFrame"),bar=by("tapeMeta");
    if(!pane||!bar)return;
    const daily=frame==="daily",live=window.DayTape?.preview?.(d,chart)||chart.preview,minutes=chart.minute;
    for(const button of left.querySelectorAll("[data-cadence]"))button.setAttribute("aria-pressed",String(button.dataset.cadence===frame));
    const subject=chart.historical?(d.bar_study?"历史 K 线模拟":"历史回放"):d.mode==="fixture"?"隔离测试":"本机研究";
    by("tapePhase").textContent=subject+" · "+(phase[chart.phase]||"时段未知")+(chart.session_type==="early_close"?" · 早收":"");
    if(daily&&window.DayTape&&window.DayCanvas){
      dayTape??=DayTape.mount({price,duration,dateTime});
      dayTape.show(d,chart);
      return;
    }
    dayTape?.destroy();dayTape=null;
    const forming=!daily&&live.state==="forming"&&
      (d.mode==="fixture"||Date.parse(live.until)>Date.now());
    const view=daily?chart.daily:minutes;
    const list=daily?[...(view.prices||[])]:[...minutes.bars];
    if(forming)list.push(live.bar);
    const newest=list.findLast(x=>Number.isFinite(x.close));
    by("lastPrice").textContent=price(newest?.close);
    by("barTag").textContent=daily?(newest?.day?newest.day+" 收盘":"无日线"):
      forming?"形成中":newest?time(newest.start).slice(0,5)+" 已闭":"无分钟柱";
    pane.replaceChildren();bar.replaceChildren();
    const state=live.state==="forming"&&!forming?"stale":live.state;
    const badge=daily?({current:"收盘价已收",missing:"缺日线",late:"日线迟到",unusable:"行情未通过核对",halted:"停牌"}[view.state]||"未取得日线"):
      minutes.halted?"停牌或复牌待核":status[state]||"未接通";
    const missing=minutes.gaps||0;
    if(newest){
      const quote=add(pane,"p","","barReading");
      const canvas=add(pane,"canvas",undefined,"priceCanvas");
      canvas.setAttribute("role","img");canvas.tabIndex=0;
      canvas.setAttribute("aria-label",chart.symbol+(daily?" 日 K 线":" 1 分钟 K 线")+"与成交量，可用左右方向键查看");
      const redraw=()=>{if(canvas.isConnected)draw(canvas,list,daily,quote,chart);};
      listener=new ResizeObserver(redraw);listener.observe(canvas);
      requestAnimationFrame(redraw);
    }else{
      add(pane,"p",daily?"当前可见时点还没有合格的日线。":
         chart.phase==="closed"?"今日休市，切到日 K 可查看此前收盘。":
         chart.phase==="before"?"常规交易尚未开始。":chart.historical?"此日截至当前时点没有可核的分钟行情。":"尚未收到该股票的有效分钟行情。","plotEmpty");
    }
    add(bar,"b",badge+(!daily&&missing?" · 缺 "+missing+" 根":""));
    const received=forming?live.received:daily?(d.bar_study?.sources?.find(x=>x.kind==="daily"&&x.symbol===chart.symbol)?.received||view.received):minutes.received;
    const observed=forming?live.observed:daily?view.closed_at:minutes.observed;
    const origin=forming?live.source:view.source;
    const lag=(Date.parse(received)-Date.parse(observed))/1000;
    let source=origin||(!daily&&live.source)||"未接入";
    try{if(/^https?:/.test(source))source=new URL(source).hostname;}catch{source="来源未核";}
    add(bar,"p","来源 "+source+"　·　"+(daily?"日线":"分钟线")+"　·　美东时间");
    const known=!daily&&!forming&&minutes.receipt_kind==="known";
    add(bar,"p","数据 "+(daily?view.as_of||"—":time(observed))+(known?"　可知 ":"　实收 ")+dateTime(received));
    if(chart.historical&&d.bar_study){
      add(bar,"p","按闭柱后 1 秒模拟可见。实际下载较晚，实时延迟未知。");
    }else{
      add(bar,"p",(known?"可知延时 ":"收件延时 ")+duration(lag)+(!daily&&live.delay_seconds?"　源声明延迟 "+duration(live.delay_seconds):"")+
        (!daily&&!chart.historical?"　·　全市场实时覆盖未核":""));
    }
    if(!daily&&forming&&live.quote){
      add(bar,"p","买一 "+price(live.quote.bid)+"　卖一 "+price(live.quote.ask)+"　·　"+live.quote.source+"，仅供查看");
    }
    if(!daily&&forming&&d.mode==="local")expiry=setTimeout(renderPlot,Math.max(0,Date.parse(live.until)-Date.now()+5));
  }
  function metric(group,label,value,negative){
    const block=add(group,"div");
    add(block,"small",label);
    add(block,"strong",value,negative===true?"fall":negative===false?"rise":"");
  }
  function dayMetrics(group,c){
    const slot=c.day_slot;
    if(!slot){
      add(group,"p","推算收盘价 "+price(c.implied_close)+"　·　预期收益 "+bp(c.mu_close),"pairSources");
      add(group,"p","该版本未计算上涨和放量概率。","pairSources");
      return;
    }
    const strip=add(group,"div",undefined,"modelMetrics");
    if(slot.status==="lagged"){
      for(const label of ["推算收盘价","上涨概率","放量概率"])metric(strip,label,"—");
      add(group,"p","预期收益 "+bp(c.mu_close),"pairSources");
      add(group,"p",dayHistoryGap(slot),"pairWarning");
      return;
    }
    metric(strip,"推算收盘价",price(c.implied_close));
    metric(strip,"上涨概率",pct(slot.p_up));
    metric(strip,"放量概率",slot.heat?.status==="ready"?pct(slot.heat.probability):"—");
    add(group,"p","预期收益 "+bp(c.mu_close)+(Number.isFinite(slot.contribution_bps)?"　日线蜡烛 "+bp(slot.contribution_bps):"")+(Number.isFinite(c.implied_close)?"　·　按前收换算":"　·　本卡未提供推算收盘价，收益仅供诊断"),"pairSources");
    if(slot.heat?.status!=="ready")add(group,"p","可比成交量不足，暂不计算放量概率。","pairWarning");
  }
  // Model inputs only. Never borrow a chart candle or a later polling receipt.
  function minuteLegs(d,s){
    const a=d.live,slot=d.slot_status,locked=d.active_settings||d.selection;
    const keys=["symbol","market","sector"],end=Date.parse(a?.end);
    const phase=d.chart?.phase??d.market?.phase;
    if(!a||!s||!["ISSUED","STOPPED"].includes(slot?.state)||a.symbol!==s.symbol||
       slot.symbol!==s.symbol||a.day!==d.day||slot.day!==d.day||a.slot!==slot.slot||
       end!==Date.parse(slot.end)||!(end<=Date.parse(a.at)&&Date.parse(a.at)<=Date.parse(d.as_of))||
       (d.mode!=="replay"&&phase&&phase!=="during")||
       keys.some(k=>!s[k]||s[k]!==locked?.[k]||s[k]!==d.selection?.[k]))return null;
    const reasons=a.prediction?.gaps||[],feeds=a.quality?.feeds||{};
    const labels={NO_MINUTES:"未收到",MINUTE_LATE:"含迟到柱",STALE:"行情过期",
      MISSING_OR_DUPLICATE_MINUTE:"缺柱或重复",MINUTE_GAP:"分钟断档",MINUTE_ORDER:"时序异常",
      MINUTE_BASIS:"来源或口径不符",MINUTE_NOT_KNOWN:"截止时不可知",HALT_STATUS:"交易中断",
      HALTED_OR_WARMUP:"停牌或复牌预热",OPEN_UNAVAILABLE:"开盘价缺失"};
    const rows=keys.map((k,i)=>{
      const prefix=k.toUpperCase()+"_",code=reasons.find(x=>x.startsWith(prefix))?.slice(prefix.length);
      const feed=feeds[k],seen=a.minute_observations?.[k];
      const passed=!code&&feed&&Date.parse(feed.end)===end&&end<=Date.parse(feed.available_at)&&
        Date.parse(feed.available_at)<=Date.parse(a.at)&&Number.isInteger(feed.bars)&&feed.bars>0;
      const observed=code&&code!=="NO_MINUTES"&&seen?.symbol===s[k]&&
        Date.parse(seen.end)<=end&&Date.parse(seen.end)<=Date.parse(seen.known)&&
        Date.parse(seen.known)<=Date.parse(a.at)&&Date.parse(slot.opening)<Date.parse(seen.end);
      const stamp=passed?feed.end:observed?seen.end:null;
      const index=passed?feed.basis?.[1]==="index_points"&&feed.basis?.[4]===k+"_index":observed&&seen.index;
      const role=["个股","市场","板块"][i]+(i&&index?"指数":"");
      const status=passed?"已核 "+feed.bars+" 根":code?(labels[code]||"未通过"):"未核实";
      return [role+" · "+s[k],status,stamp?time(stamp):"—",passed?feed.source:"—"];
    });
    const failed=reasons.some(k=>/^(SYMBOL|MARKET|SECTOR)_(NO_MINUTES|MINUTE_|STALE|MISSING_OR_DUPLICATE_MINUTE)/.test(k));
    const hold=reasons.some(k=>k.startsWith("HOLD_"));
    const hint=failed?"个股、市场指数和板块指数须从开盘连续到格末，按时送达并核验。"+(hold?"停报须独立复核解除。":"")+"过格不补发。":"";
    return {rows,hint};
  }
  function drivers(m){
    // Use only additive terms in the signed prediction. A raw feature is not a reason.
    const values=Object.entries(m.contributions||{}).map(([id,value])=>({
      name:typeof candidateName==="function"?candidateName(id):tr(id),value,
    }));
    values.push({name:"日卡漂移",value:m.drift},{name:"分钟蜡烛",value:m.candle_bps});
    return values.filter(x=>Number.isFinite(x.value)&&x.value!==0)
      .sort((a,b)=>Math.abs(b.value)-Math.abs(a.value)).slice(0,2);
  }
  function probability(first,m){
    const p=m.p_up,known=Number.isFinite(p)&&p>=0&&p<=1;
    const side=known&&p!==.5?(p>.5?"rise":"fall"):"";
    const hero=add(first,"div",undefined,"forecastHero");
    const direction=add(hero,"div",undefined,"forecastSide "+side);
    add(direction,"small","模型方向");
    add(direction,"strong",!known?"未提供":side==="rise"?"偏涨":side==="fall"?"偏跌":"中性");
    const chance=add(hero,"div",undefined,"forecastChance");
    const row=add(chance,"div");
    add(row,"small","上涨概率");
    const percent=known?pct(p):"—";
    const nearHalf=side&&percent===pct(.5);
    add(row,"strong",nearHalf?(p>.5?">":"<")+percent:percent);
    if(known){
      const meter=add(chance,"div",undefined,"chanceTrack");
      meter.setAttribute("aria-hidden","true");
      const fill=add(meter,"i",undefined,side);
      fill.style.width=(100*p)+"%";
      add(meter,"span");
    }
  }
  function evidence(first,m){
    const main=drivers(m);
    if(!main.length){
      add(first,"p","本格没有可核对的非零贡献。","pairSources");
      return;
    }
    const list=add(first,"div",undefined,"drivers");
    add(list,"small","主要贡献");
    for(const item of main){
      const row=add(list,"div",undefined,"driver");
      add(row,"span",item.name);
      const value=Math.abs(item.value)<.005?item.value.toExponential(1)+" bp":bp(item.value);
      add(row,"b",value,item.value>0?"rise":"fall");
    }
  }
  function modelPair(d,context){
    const {card,label,prediction:m,symbol,issue,modelAt,reason,authority}=context;
    const slot=d.slot_status||{};
    const nextDaily=JSON.stringify([symbol,card?.version,context.trial?.version,label,d.day,d.day_gaps,authority]);
    const next=JSON.stringify([context.page,authority,symbol,d.day,slot.slot,slot.state,slot.next_due,
      m?.digest,m?.model_version,m?.cost_bps,issue,modelAt,reason,nextDaily,
      d.live?.minute_observations,by("issueEvidence")?.dataset.forecast]);
    if(pairKey===next&&right.childElementCount===2){
      const stamp=!m&&right.firstElementChild.querySelector(".pairStamp");
      if(stamp)stamp.textContent="核对时间 "+dateTime(d.as_of);
      return;
    }
    pairKey=next;
    const first=el("article"),second=el("article");
    first.dataset.symbol=symbol;first.dataset.session=d.day;first.dataset.mode=d.mode;
    const head=(group,title,stamp)=>{
      const line=add(group,"div",undefined,"pairTop");
      add(line,"h2",title);add(line,"small",stamp);
    };
    head(first,"未来 6 分钟",authority);
    const back=add(first.firstElementChild,"button","看 K 线 ↑","mobileJump");
    back.type="button";back.setAttribute("aria-controls","tape");
    back.onclick=()=>left.scrollIntoView({block:"start"});
    if(Number.isFinite(m?.mean_bps)){
      first.dataset.model=m.model_version||"";
      first.dataset.forecast=m.digest;first.dataset.slot=String(slot.slot);
      first.dataset.prior=m.card_version||"";
      add(first,"p",time(issue)+" – "+time(m.horizon_end)+" ET　·　"+time(modelAt)+" 发出","pairStamp");
      probability(first,m);
      const strip=add(first,"div",undefined,"modelMetrics minuteFigures");
      metric(strip,"预期收益",bp(m.mean_bps),m.mean_bps===0?undefined:m.mean_bps<0);
      metric(strip,"波动 σ",bp(m.sigma_bps).replace(/^\+/,""));
      metric(strip,"数据截止",time(m.input_cutoff));
      evidence(first,m);
      const source=by("issueEvidence");
      if(context.page==="live"&&source&&m.digest&&source.dataset.forecast===m.digest){
        const inspect=add(first,"button","查看时格依据 ↓","evidenceLink");
        inspect.type="button";inspect.setAttribute("aria-controls",source.id);
        inspect.onclick=()=>{
          const source=by("issueEvidence");
          if(!source?.isConnected||source.dataset.forecast!==m.digest||!first.isConnected)return;
          source.open=true;
          source.querySelector("summary").focus({preventScroll:true});
          source.scrollIntoView({block:"start"});
        };
      }
      const costs=!Number.isFinite(m.cost_bps)?"成本未知，不给方向建议":Math.abs(m.mean_bps)<=m.cost_bps?"未覆盖往返成本，不给方向建议":"估计往返成本 "+bp(m.cost_bps)+" · 仅供研究";
      add(first,"p",costs,"pairWarning");
      add(first,"p","模型 "+short(m.model_version)+"　先验 "+short(m.card_version),"pairSources pairId");
    }else {
      add(first,"strong","暂无盘中预测","noIssue");
      add(first,"p",reason||"等待有效日卡和已核验的三路行情。","pairMissing");
      add(first,"p","核对时间 "+dateTime(d.as_of),"pairStamp");
      const next=d.slot_status?.next_day||d.market?.next_market;
      if(["closed","after"].includes(d.chart?.phase)&&next)
        add(first,"p","下个交易日 "+next+" · 09:30 ET 开盘","pairSources");
      const legs=d.slot_status?.state==="STOPPED"&&symbol===d.selection?.symbol&&minuteLegs(d,d.selection);
      if(legs?.hint){
        const section=add(first,"div",undefined,"pairSources");
        add(section,"strong",time(d.live.end)+" ET 时格 · 各路最后闭柱");
        for(const [name,status,stamp] of legs.rows)add(section,"div",name+"　"+status+"　"+stamp);
        add(section,"div",legs.hint);
      }
    }
    if(!d.chart.historical&&slot.symbol===symbol&&d.chart.phase==="during"&&slot.next_due)
      add(first,"p","每 "+(d.active_settings||d.selection).minutes+" 分钟一格 · 下次核对 "+time(slot.next_due)+" ET","pairSources slotClock");
    if(nextDaily===dailyKey&&right.childElementCount===2){
      right.firstElementChild.replaceWith(first);
      return;
    }
    dailyKey=nextDaily;
    head(second,card?.target>d.day?"下一交易日预测":"交易日预测",label);
    if(card&&card.symbol===symbol&&card.target&&Number.isFinite(card.mu_close)){
      second.dataset.prior=card.version;
      const made=card.at&&Number.isFinite(Date.parse(card.at))?"　·　生成于 "+dateTime(card.at):"";
      add(second,"p","目标 "+card.target+"　·　先验 "+short(card.version)+made,"pairStamp");
      dayMetrics(second,card);
      const trial=context.trial;
      if(trial){
        const preview=add(second,"section",undefined,"trialPair");
        preview.dataset.trial=trial.version;
        head(preview,"日线模型试算","单独研究 · 未启用");
        add(preview,"p","目标 "+trial.target+"　·　试算 "+short(trial.version)+"　·　"+dateTime(trial.at),"pairStamp");
        dayMetrics(preview,trial);
        const gaps=(trial.gaps||[]).filter(k=>["AGENT3_INCOMPLETE","INSUFFICIENT_CALIBRATION_CLOSE"].includes(k));
        add(preview,"p",[...gaps.map(tr),"不替换已登记的先验卡"].join(" · "),"pairWarning");
      }
    }else add(second,"p","尚无该交易日可用的先验卡。"+(d.day_gaps||[]).slice(0,2).map(tr).join(" · "),"pairMissing");
    right.replaceChildren(first,second);
  }
  function hide(){
    dayTape?.destroy();dayTape=null;pairKey=dailyKey="";
    listener?.disconnect();clearTimeout(expiry);active=null;
    wrap.classList.remove("chartOpen");left.hidden=grip.hidden=right.hidden=true;
    left.replaceChildren();right.replaceChildren();
  }
  function layout(percent){
    const share=Math.max(34,Math.min(63,Math.round(percent)));
    wrap.style.setProperty("--chart-share",share+"%");
    grip.setAttribute("aria-valuenow",String(share));
  }
  let moving=false;
  grip.onpointerdown=e=>{if(e.button!==0)return;e.preventDefault();moving=true;grip.setPointerCapture(e.pointerId);};
  grip.onpointermove=e=>{if(moving){const r=wrap.getBoundingClientRect();layout(100*(e.clientX-r.left)/r.width);}};
  grip.onlostpointercapture=()=>{moving=false;};
  grip.ondblclick=()=>layout(49);
  grip.onkeydown=e=>{
    if(!["ArrowLeft","ArrowRight","Home","End"].includes(e.key))return;
    e.preventDefault();
    layout(e.key==="Home"?34:e.key==="End"?63:Number(grip.getAttribute("aria-valuenow"))+(e.key==="ArrowRight"?2:-2));
  };
  function show(d,context){
    const chart=d.chart;
    if(!chart||chart.error||chart.symbol!==context.symbol||chart.day!==d.day||chart.cutoff!==d.as_of||
       chart.daily?.symbol!==context.symbol||!Array.isArray(chart.minute?.bars)){
      hide();return;
    }
    const next=[d.mode,d.run||"",chart.symbol,chart.day,d.selection_revision||"",chart.historical,d.token].join("/");
    if(next!==scope){hide();scope=next;viewIndex=null;explicit=false;}
    if(!explicit)frame=context.page==="day"||!chart.minute.bars.length&&chart.preview.state!=="forming"?"daily":"minute";
    const before=active;active={chart,d};
    wrap.classList.add("chartOpen");left.hidden=grip.hidden=right.hidden=false;
    if(!before||before.chart.symbol!==chart.symbol||!by("plotFrame")){
      left.replaceChildren();
      const head=add(left,"div",undefined,"boardHead");
      const title=add(head,"div");add(title,"h2",chart.symbol);add(title,"small").id="tapePhase";
      const choices=add(head,"div",undefined,"frameSwitch");
      for(const [key,text] of [["minute","1 分钟"],["daily","日 K"]]){
        const b=add(choices,"button",text);b.type="button";b.dataset.cadence=key;
        b.onclick=()=>{explicit=true;frame=key;viewIndex=null;renderPlot();};
      }
      const jump=add(head,"button","看预测 ↓","mobileJump");
      jump.type="button";jump.setAttribute("aria-controls","modelPair");
      jump.onclick=()=>right.scrollIntoView({block:"start"});
      const row=add(left,"div",undefined,"lastTrade");
      add(row,"strong").id="lastPrice";add(row,"small").id="barTag";add(row,"small","美东 "+chart.day).id="tapeDay";
      add(left,"div").id="plotFrame";add(left,"div").id="tapeMeta";
      const actions=add(left,"div",undefined,"boardActions");
      const copy=add(actions,"button","复制 "+chart.symbol);copy.type="button";
      copy.onclick=async()=>{
        if(active?.chart.symbol!==chart.symbol)return;
        try{await navigator.clipboard.writeText(chart.symbol);copy.textContent="已复制 "+chart.symbol;}
        catch{copy.textContent="请手动复制 "+chart.symbol;}
      };
      const a=add(actions,"a","在 Fidelity 看盘 ↗");
      a.target="_blank";a.rel="noopener noreferrer";a.referrerPolicy="no-referrer";
      a.href="https://www.fidelity.com/trading/trader-desktop-user-guide/introduction/";
      add(left,"p","链接打开官方桌面版指南。请在 Fidelity 独立应用粘贴代码。","boardHint");
    }
    by("tapeDay").textContent="美东 "+chart.day;
    if(frame==="daily"||!before||before.chart.cutoff!==chart.cutoff||before.d.run!==d.run||before.chart.symbol!==chart.symbol||before.chart.preview?.state!==chart.preview.state||before.d.mode!==d.mode||context.page!==before.page)renderPlot();
    active.page=context.page;
    modelPair(d,context);
  }
  window.addEventListener?.("pagehide",hide);
  return {show,hide,minuteLegs};
})();
