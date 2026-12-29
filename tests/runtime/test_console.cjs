// Run with node --test tests/runtime/test_console.cjs. No service or real data.
"use strict";
const {test}=require("node:test"),assert=require("node:assert/strict"),vm=require("node:vm");
const code=require("node:fs").readFileSync(require.resolve("../../web/console.js"),"utf8");
const fragment=code.slice(code.indexOf("let pastPanel="),code.indexOf("let awaitingRefresh="));
const flush=()=>new Promise(resolve=>setImmediate(resolve));
test("intraday holds distinguish a ten-bar warmup, a missing value and historic gaps",()=>{
  const source=require("node:fs").readFileSync(require.resolve("../../web/results.js"),"utf8");
  const ctx={p:v=>v,tr:v=>v};
  vm.runInNewContext(source.slice(source.indexOf("const shadowReasons="),source.indexOf("function dailyOrigin(")),ctx);
  assert.match(ctx.shadowGaps(["R02_MA10_WARMUP"]),/预热.*十根.*两分钟.*09:50/);
  assert.match(ctx.shadowGaps(["R02_MISSING_CURRENT"]),/本格缺少/);
  assert.match(ctx.shadowGaps(["R02_MISSING_OR_WARMUP"]),/252.*20 日/);
});

test("slot coverage cannot borrow counts from a later close or the daily model",()=>{
  const ctx={tr:code=>"other "+code};
  vm.runInNewContext(code.slice(code.indexOf("function incidentReason("),code.indexOf("function recoveryPanel(")),ctx);
  const code18="T18_DAILY_MISSING",alert={part:"PART2",at:"2026-11-27T13:01:00-05:00"};
  const q={session_date:"2026-11-27",expected:102,missing:102,would_alert:true};
  const safety={at:alert.at,day:q.session_date,parts:{PART2:{T18:q}}};
  const render=()=>ctx.incidentReason({safety},alert,code18);
  assert.match(render(),/盘中.*102 格中有 102 格缺资料或未核对/);
  assert.equal(ctx.incidentReason({safety},{...alert,part:"PART1"},code18),"other "+code18);
  assert.equal(ctx.incidentReason({safety},alert,"OTHER"),"other OTHER");
  q.missing=103;assert.doesNotMatch(render(),/102|103/);
  q.missing=4;safety.at="2026-11-30T16:01:00-05:00";assert.doesNotMatch(render(),/102/);
  safety.at=alert.at;q.session_date="2026-11-30";assert.doesNotMatch(render(),/102/);
});

function boot(){
  let time=10000,requests=0;
  const context={
    Date:{now:()=>time,parse:Date.parse},AbortSignal,
    fetch:async()=>{requests++;return {ok:true,json:async()=>({
      status:"verified",history_only:true,as_of:new Date(1000),checked_at:new Date(9000),
      valid_until:new Date(120000),day_credit:0,orders:false,production:false
    })}},
    box:()=>({replaceChildren(...v){this.values=v;}}),panel:()=>"absent",
    setTimeout:()=>1,clearTimeout(){},p:()=>"",button:()=>"",reload(){}
  };
  vm.runInNewContext(fragment+'\nshowPast=()=>"visible";',context);
  return {view:now=>{time=now;return context.historyPanel();},requests:()=>requests,reset:()=>context.resetPast()};
}
for(const time of [120000,121000,15000]){
  test("remove old output when wall time moves from 20000 to "+time+" without timer",async()=>{
    const check=boot(),first=check.view(10000);
    await flush();
    assert.equal(first.values[0],"visible");
    assert.equal(check.view(20000),first);
    const second=check.view(time);
    assert.notEqual(second,first);
    assert.equal(first.values.length,0);
    assert.equal(check.requests(),2);
    await flush();
    if(time>=120000)assert.equal(second.values[0],"absent");
  });
}
test("a pending response cannot restore a panel after leaving it",async()=>{
  const check=boot(),pending=check.view(10000);
  check.reset();
  await flush();
  assert.equal(pending.values.length,0);
});
const clockFns=code.slice(code.indexOf("function currentTrial("),code.indexOf("function refreshTrial("));
const policy={};
vm.runInNewContext(clockFns,policy);
test("company preview and its changes disappear at expiry, before eligibility or on rollback",()=>{
  for(const [now,seen,ok] of [[10000,9999,true],[19999,15000,true],[20000,19999,false],[21000,0,false],[9999,0,false],[13000,15000,false]]){
    const a={as_of:new Date(10000).toISOString(),valid_until:new Date(20000).toISOString(),companies:[{symbol:"AAA"}]};
    const r={archive:a,old_changes:[{valid_until:a.valid_until}]};
    assert.equal(policy.currentTrial(r,now,seen),!ok);
    assert.equal(r.archive.companies.length,ok?1:0);
    assert.equal(r.old_changes?.length||0,ok?1:0);
    if(!ok){
      policy.currentTrial(r,12000,0);
      assert.equal(r.archive.companies.length,0);
    }
  }
});
test("local current values and their cost decisions have independent deadlines",()=>{
  const a={valid:true,at:new Date(12000),prediction:{expires_at:new Date(20000),cost_bps:.23,direction:"DOWN"},
    quality:{cost_receipt:{valid_until:new Date(14000)}}};
  assert.equal(policy.currentLocal(a,11999),false);
  assert.equal(policy.currentLocal(a,12000),true);
  assert.equal(policy.currentLocal(a,19999),true);
  assert.equal(policy.currentLocal(a,20000),false);
  assert.equal(policy.currentCost(a,true,13999).cost_bps,.23);
  assert.equal(policy.currentCost(a,true,14000).direction,"NONE");
  assert.equal(policy.currentCost(a,true,14000).cost_bps,null);
  assert.equal(policy.currentCost(a,false,20000).direction,"DOWN");
  assert.equal(a.prediction.cost_bps,.23);
});
test("a local card cannot survive activation, early close, clock rollback or next-day recovery",()=>{
  const row={selection:{},mode:"local",as_of:"2026-12-28T08:35:00-05:00",market:{session_type:"regular"}};
  const ready=(time,changes={})=>policy.dayFresh({...row,...changes},Date.parse(time));
  assert.equal(ready("2026-12-28T08:34:59-05:00"),false);
  assert.equal(ready("2026-12-28T08:59:59-05:00"),true);
  assert.equal(ready("2026-12-28T09:00:00-05:00"),false);
  assert.equal(ready("2026-12-28T09:31:00-05:00"),false);
  assert.equal(ready("2026-12-28T09:31:00-05:00",{mode:"replay"}),true);
  const day={as_of:"2026-12-28T09:31:00-05:00"};
  assert.equal(ready("2026-12-29T09:31:00-05:00",day),false);
  assert.equal(ready("2026-12-28T13:00:00-05:00",day),true);
  const early={...day,market:{session_type:"early_close",refresh_at:"2026-12-28T13:00:00-05:00"}};
  assert.equal(ready("2026-12-28T13:00:00-05:00",early),false);
});
test("on first visit the old pre-open response is retried only for the same active request",()=>{
  let queue=[],calls=0;
  const context=vm.createContext({mode:"",epoch:1,location:{hash:"#day"},setTimeout:fn=>queue.push(fn),reload:()=>calls++});
  vm.runInContext(code.slice(code.indexOf("function retryDay("),code.indexOf("async function reload(")),context);
  context.retryDay(1,1000);queue.pop()();assert.equal(calls,1);
  context.retryDay(1,1000);context.location.hash="#live";queue.pop()();assert.equal(calls,1);
  context.location.hash="#day";context.retryDay(1,1000);context.epoch++;queue.pop()();assert.equal(calls,1);
});
test("the current card and history render the shrunk beta estimates",()=>{
  const results=require("node:fs").readFileSync(require.resolve("../../web/results.js"),"utf8");
  let data;
  const stub=()=>null;
  const context=vm.createContext({box:()=>({append:stub}),node:stub,stats:stub,pill:stub,p:stub,table:(_,r)=>{data=r},
    local:stub,details:stub,view:stub,short:stub,count:stub,ret:stub,bp:stub,pct:stub,money:stub});
  vm.runInContext(code.match(/const num=.*;/)[0]+"\n"+results.slice(results.indexOf("function dailyOrigin("),results.indexOf("function verifiedIssue(")),context);
  context.verifiedDay({issued:true,prior:{regime:{}},weekly:{baseline:{beta_market:{estimate:2.155144},beta_sector:{estimate:-1.346061}}}});
  assert.equal(data[0][3],"2.1551");assert.equal(data[0][4],"-1.3461");
  const row={prior:{prior_card_id:"A"},version:"v1",draft_origin:{prior_card_id:"A",version:"v1",message_id:"ready"},release:{message_id:"ready"}};
  context.dailyOrigin(row);
  assert.throws(()=>context.dailyOrigin({...row,version:"v2"}));
  assert.throws(()=>context.dailyOrigin({...row,prior:{prior_card_id:"B"}}));
  assert.throws(()=>context.dailyOrigin({...row,release:{message_id:"late"}}));
});

test("pending evidence requires exact source, time, current version and no final review",()=>{
  const ctx=vm.createContext({});
  vm.runInContext(code.slice(code.indexOf("function pendingLeads("),code.indexOf("function sources(")),ctx);
  const at="2026-01-01T08:00:00-05:00",status="awaiting_source_check",role="agent1";
  const item={title:"sample",url:"https://example.invalid/source",publisher:"Press",finding:"reported",limitation:"partial"};
  const a={ref:"hash",first_seen_at:at,latest:true,usable:false,status:"lead",title:item.title,
    publisher:item.publisher,reference:{url:item.url},method:"subscription_web",channel:"Web Search"};
  const check={article_ref:"hash",title:item.title,status,role,at};
  const note={at,status,role,usable:false,items:[item],checks:[check]};
  const select=(change={},n={},draft="pending",t=at)=>ctx.pendingLeads({at:t,news:[{...a,...change}]},
    [{...note,...n}],{rows:[{lead_refs:[a.ref],status:draft},{lead_refs:["unrelated"],status:"rejected"}]});
  const prior={rows:[],linked:[{lead_refs:["hash"],status:"rejected"}]};
  assert.equal(ctx.pendingLeads({at,news:[a]},[note],prior).size,0);
  const active=select().get("hash");
  assert.equal(active.finding,"reported");assert.equal(active.related.length,1);
  for(const change of [{ref:"v2"},{first_seen_at:at.replace("08:","07:")},{usable:true},{latest:false},
    {status:"accepted"},{method:"other"},{channel:"Apple News"},{publisher:"other"},{reference:{url:"other"}}]){
    assert.equal(select(change).size,0);
  }
  assert.equal(select({},{checks:[{...check,role:"agent2"}]}).size,0);
  assert.equal(select({},{usable:true}).size,0);
  assert.equal(select({},{},"pending",at.replace("08:","07:")).size,0);
  for(const v of ["delivered","rejected","superseded"])assert.equal(select({},{},v).size,0);
});
test("research refresh reacts to newly captured evidence and draft review",()=>{
  const ctx=vm.createContext({page:"research"});
  vm.runInContext(code.slice(code.indexOf("function dayVersion("),code.indexOf("function refreshTrial(")),ctx);
  const data={day:"2026-01-01",notes:[],briefs:{rows:[]}};
  const initial=ctx.frontVersion(data);
  data.notes.push({at:"2026-01-01T08:00:00-05:00"});
  const received=ctx.frontVersion(data);
  assert.notEqual(initial,received);
  data.briefs.rows.push({status:"rejected"});assert.notEqual(received,ctx.frontVersion(data));
});

test("completion of a price refresh and an older date settling each refresh the open day",()=>{
  const ctx=vm.createContext({page:"day"});
  vm.runInContext(code.slice(code.indexOf("function dayVersion("),code.indexOf("function refreshTrial(")),ctx);
  const data={day:"2026-11-30",local_history:[{day:"2026-11-30",labeled:false},{day:"2026-11-27",labeled:false}]};
  const previous=ctx.dayVersion(data);
  data.daily_refresh={finished:"2026-11-30T16:04:00-05:00"};
  const received=ctx.dayVersion(data);
  assert.notEqual(previous,received);
  data.local_history[1].labeled=true;
  assert.notEqual(received,ctx.dayVersion(data));
});

test("late event-only receipts refresh an open day and its historical selection",()=>{
  const ctx=vm.createContext({page:"day"});
  vm.runInContext(code.slice(code.indexOf("function dayVersion("),code.indexOf("function refreshTrial(")),ctx);
  const row={day:"2026-11-30",reason:"PARTIAL_TRADE_MISSING",status:"pending"};
  const data={day:"2026-12-01",counts:{},research:{event_tracking:{windows:[row]}}};
  const before=ctx.frontVersion(data);
  Object.assign(row,{status:"mature",reason:null,label_at:"2026-12-01T10:18:01-05:00"});
  const mature=ctx.frontVersion(data);
  assert.notEqual(before,mature);
  data.counts.settlement=1;
  assert.notEqual(mature,ctx.frontVersion(data));
});

test("a closed target never says its window is still open",()=>{
  const source=require("node:fs").readFileSync(require.resolve("../../web/results.js"),"utf8");
  const ctx=vm.createContext({local:x=>x,tr:x=>x});
  vm.runInContext(source.slice(source.indexOf("function pendingWindow("),source.indexOf("function pricingResult(")),ctx);
  const name=reason=>ctx.pendingWindow({reason,symbol:"UNIT",end:"13:00"})[0];
  assert.equal(ctx.pendingWindow({reason:null,window_ended:false,end:"13:00"})[0],"窗口尚未结束");
  assert.equal(name("DAILY_CLOSE_MISSING"),"缺收盘行情");
  assert.equal(name("MINUTE_WINDOW_GAP"),"缺分钟行情");
  assert.equal(name("LABEL_BASIS_MISMATCH"),"行情口径不符");
  assert.equal(name("WAITING_FOR_SETTLEMENT"),"待结算");
});

test("an unverified outcome is never the default when a verified slot is available",()=>{
  const results=require("node:fs").readFileSync(require.resolve("../../web/results.js"),"utf8");
  let selected=null,select=null,choices;
  const stub=()=>({append(){},replaceChildren(){}});
  const ctx=vm.createContext({
    p:stub,panel:stub,box:stub,hm:t=>t,
    stampedSelector:(name,options,chosen,change)=>{
      if(name.endsWith("时间")){select=change;choices=options;}
    },
    resultBlock:x=>{selected=x.slot;return stub()}
  });
  vm.runInContext(results.slice(results.indexOf("const localChoices"),results.indexOf("const shadowReasons")),ctx);
  const rows=[{symbol:"AA",day:"2026-11-30",issued:true,labeled:null,slots:[[2,"09:36",true,false],[1,"09:34",true,null],[0,"09:32",true,true]]}];
  ctx.journalPicker(rows,true);
  assert.equal(selected,0);
  assert.match(choices[1][1],/标签未通过/);
  assert.doesNotMatch(choices[1][1],/已核结果/);
  selected=null;
  select("1");
  assert.equal(selected,null);
  select("2");
  assert.equal(selected,2);
});

test("the receipt survives closing before acknowledgement without superseding a newer run",async()=>{
  const script=require("node:fs").readFileSync(require.resolve("../../web/replay-dialog.js"),"utf8");
  const nodes=new Map(),pending=[],book=new Map();
  const stub=()=>({children:[],showModal(){},close(){this.onclose()},append(...v){this.children.push(...v)},replaceChildren(...v){this.children=v}});
  const $=id=>{if(!nodes.has(id))nodes.set(id,stub());return nodes.get(id)};
  const options={version:"fixed",settings:{symbol:"AAA",peers:["DDD"],market:"BBB",sector:"CCC",minutes:2},latest:"2026-11-27"};
  const state={replay_available:true,token:"test",service:{workspace:"test"},runs:[]};
  const ctx=vm.createContext({$,clearTimeout,setTimeout:()=>{},AbortSignal,button:label=>label,selectOptions:(el,choices,value)=>el.value=value,
    sessionStorage:{setItem:(k,v)=>book.set(k,v),getItem:k=>book.get(k),removeItem:k=>book.delete(k)},
    fetch:async(url,opts)=>opts.method==="POST"?new Promise(resolve=>pending.push((run,status=202)=>resolve({status,json:async()=>status===202?{status:"running",run}:{error:"REPLAY_BUSY"}}))):{ok:true,json:async()=>options}});
  vm.runInContext(script,ctx);
  const flush=()=>new Promise(done=>setImmediate(done));
  async function send(){
    ctx.replayDialog(state,()=>{});await flush();
    $("replayForm").onsubmit({preventDefault(){}});$("closeReplay").onclick();
  }
  await send();pending[0]("first");await flush();
  ctx.replayDialog(state,()=>{});await flush();
  assert.deepEqual($("replayActions").children,["继续上次回放"]);
  $("closeReplay").onclick();
  await send();await send();
  pending[2]("new");await flush();pending[1]("older");await flush();
  assert.deepEqual([...book.values()],["new"]);
  for(const reversed of [false,true]){
    book.clear();pending.length=0;
    await send();await send();
    const responses=[()=>pending[0]("accepted"),()=>pending[1](null,409)];
    if(reversed)responses.reverse();
    for(const response of responses){response();await flush();}
    assert.deepEqual([...book.values()],["accepted"]);
    ctx.replayDialog(state,()=>{});await flush();
    assert.deepEqual($("replayActions").children,["继续上次回放"]);
    $("closeReplay").onclick();
  }
});

test("a sole list study is opened by verified name only when there is no default",async()=>{
  let url,returned="one",calls=0;
  const ctx=vm.createContext({URLSearchParams,AbortSignal,fetch:async request=>{
    calls++;url=request;return {ok:true,json:async()=>({report:{run:returned}})};
  }});
  vm.runInContext(code.slice(code.indexOf("async function soleStudy("),code.indexOf("async function reload(")),ctx);
  const single={runs:["one"]};
  await ctx.soleStudy(single);
  assert.equal(url,"/api/desk?run=one");
  assert.equal(single.report.run,"one");
  for(const other of [{runs:[]},{runs:["one","two"]},{runs:["one"],report:{run:"first"}},
    {runs:["one"],report_error:"REPORT_UNVERIFIED"}])await ctx.soleStudy(other);
  assert.equal(calls,1);
  returned="wrong";
  const invalid={runs:["one"]};
  await ctx.soleStudy(invalid);
  assert.equal(invalid.report,undefined);
  assert.equal(invalid.report_error,"REPORT_UNVERIFIED");
});

test("bookmarks use local identifiers and the latest closed stock range",()=>{
  const ctx=vm.createContext({URLSearchParams});
  vm.runInContext(code.slice(code.indexOf("function studyLocation("),code.indexOf("function syncStudyAddress(")),ctx);
  const key="a".repeat(24),read=ctx.studyLocation;
  assert.equal(read("?no=parameters"),null);
  assert.equal(read("?study="+key+"&day=2026-11-27&slot=0").slot,"0");
  for(const tail of ["&day=x","&slot=0","&day=2026-11-27&slot=-1","&study="+key,"&run=else","&day="])
    assert.equal(read("?study="+key+tail).key,"invalid");
  const one={symbol:"Y",last:"2026-11-25",run:"a"},two={symbol:"X",last:"2026-11-27",run:"b"};
  const rows=ctx.latestStudies([one,two,{...two,run:"older"},{...one,last:"2026-11-27",run:"c"}]);
  assert.equal(rows[0].run,"b");assert.equal(rows[1].run,"c");
});

test("completed interrupted day is distinguished from an outstanding outcome",async()=>{
  const js=require("node:fs").readFileSync(require.resolve("../../web/replay-dialog.js"),"utf8");
  const nodes=new Map();
  const $=id=>{if(!nodes.has(id))nodes.set(id,{showModal(){},replaceChildren(){},append(){}});return nodes.get(id)};
  const project={status:"done",symbol:"AAA",first:"2026-11-14",last:"2026-11-27",run:"a",
      daily_only:true,daily:true,observed:false,interrupted:true};
  const ctx=vm.createContext({$,clearTimeout,AbortSignal,button:label=>label,selectOptions(){},
    fetch:async()=>({ok:true,json:async()=>({task:project,latest:project.last})})});
  vm.runInContext(js,ctx);
  const run=async()=>{ctx.replayDialog({replay_available:true,service:{workspace:"test"}},()=>{});await flush();return $("replayProgress").textContent};
  assert.match(await run(),/中断未计分/);
  project.interrupted=false;
  assert.match(await run(),/等待实际值/);
  project.observed=true;
  assert.match(await run(),/已结算/);
});

test("the default date displayed before reload follows a stock change when covered",async()=>{
  let received;
  const choice={},entries=[{run:"current",symbol:"B",last:"2026-11-30"}];
  const ctx=vm.createContext({$:()=>choice,URLSearchParams,AbortSignal,selectOptions(){},screen(){},empty:v=>v,
    ownerNotice(){},mode:"earlier",day:"",slot:"",epoch:0,openingStudy:null,state:null,archivedPoint:null,pastPanel:null,
    refreshTrial(){},message(){},render(){},armNextSlot(){},syncStudyAddress(){},location:{hash:"#day"},page:"day",
    fetch:async()=>({ok:true,json:async()=>({mode:"replay",run:"earlier",day:"2026-11-27",studies:entries})}),
    switchView(){received=[ctx.mode,ctx.day]}});
  vm.runInContext(code.slice(code.indexOf("function latestStudies("),code.indexOf("function syncStudyAddress("))+
    code.slice(code.indexOf("function studySelect("),code.indexOf("function switchView("))+
    code.slice(code.indexOf("async function reload("),code.indexOf('window.addEventListener("popstate"')),ctx);
  await ctx.reload();
  ctx.studySelect(ctx.state);
  choice.value="B";choice.onchange();
  assert.deepEqual(received,["current","2026-11-27"]);
  ctx.day="2026-11-16";choice.onchange();
  assert.deepEqual(received,["current","2026-11-30"]);
});

test("slot failures and missing deliveries do not fall back to the previous issue",()=>{
  const ctx={};
  vm.runInNewContext(code.slice(code.indexOf("function slotMessage"),code.indexOf("function slotNotice")),ctx);
  for(const [state,label] of [["CLOSED","休市"],["BEFORE","盘前"],["FAULT","计算失败"],
    ["FIRST_SLOT","预热"],["MISSED","错过签发时限"],["NO_RECEIPT","未收到时格结果"],["EXPIRED","已过期"]]){
    assert.ok(ctx.slotMessage(state,[]).includes(label));
  }
  for(const [reason,label] of [["MARKET_NO_MINUTES","输入缺失"],["SYMBOL_MINUTE_LATE","输入过期"],
    ["LATE_COMPUTE","计算超时"],["SECTOR_HALT_STATUS","交易中断"],["UNVERIFIED_LISTING","未获准"]]){
    assert.ok(ctx.slotMessage("STOPPED",["HOLD_ALL",reason]).includes(label));
  }
});

test("never link to warm-up or to another stock outside a selected study",()=>{
  const ctx={};
  vm.runInNewContext(code.slice(code.indexOf("function previousIssue"),code.indexOf("function slotMessage")),ctx);
  const before={symbol:"AAA",day:"2026-11-27",slot:3},info={last:before,symbol:"AAA"};
  const page={day:"2026-11-30",study_range:["2026-11-30","2026-12-01"]};
  assert.equal(ctx.previousIssue(info,page,true),null);
  assert.equal(ctx.previousIssue(info,page,false),before);
  page.study_range[0]=before.day;
  assert.equal(ctx.previousIssue(info,page,true),before);
  info.symbol="NEW";
  assert.equal(ctx.previousIssue(info,page,true),null);
});

test("opening a completed study changes tabs with one verified read",()=>{
  const pushed=[],reads=[];
  const ctx=vm.createContext({location:{hash:"#research",href:"http://127.0.0.1/?study=old#research"},URL,
    history:{pushState:(v,_,href)=>pushed.push(href)},deskSearch:"?study=old",clearTimeout(){},expiryTimer:0,
    $:()=>({replaceChildren(){}}),screen(){},empty(){},reload(){reads.push(true)}});
  vm.runInContext(code.slice(code.indexOf("function switchView("),code.indexOf('$("environment").onchange')),ctx);
  ctx.switchView("day");
  assert.deepEqual(pushed,["http://127.0.0.1/#day"]);
  assert.equal(ctx.location.hash,"#research"); // no native hashchange enqueued
  assert.equal(reads.length,1);
});

function savedDialog(){
  const ctx={};
  vm.runInNewContext(require("node:fs").readFileSync(require.resolve("../../web/replay-dialog.js"),"utf8"),ctx);
  return ctx;
}

test("saved stock query matches the closest covering run, never a warmup or another stock",()=>{
  const {matchingStudy}=savedDialog();
  const rows=[
    {symbol:"ZZZ",run:"different",last:"2026-11-20"},
    {symbol:"AAA",run:"later",last:"2026-11-27"},
    {symbol:"AAA",run:"newest",last:"2026-11-23"},
    {symbol:"AAA",run:"older",last:"2026-11-23"}
  ];
  for(const day of ["2026-11-10","2026-11-20","2026-11-23"])assert.equal(matchingStudy(rows,"AAA",day).run,"newest");
  assert.equal(matchingStudy(rows,"AAA","2026-11-24").run,"later");
  for(const day of ["2026-11-09","2026-11-28","2026-02-31","",undefined])assert.equal(matchingStudy(rows,"AAA",day),null);
  assert.equal(rows[0].symbol,"ZZZ");
});

test("a company can read only a matching sealed 14-day report and distinguish earned zero from gaps",()=>{
  const {savedCompanyDays}=savedDialog();
  const item={symbol:"AAA",run:"isolated",last:"2026-11-27"};
  const days=Array.from({length:14},(_,i)=>({day:"2026-11-"+(14+i),symbol:"AAA",daily:false,session:"regular"}));
  days[0]={day:days[0].day,session:"closed"};
  Object.assign(days[1],{daily:true,actual_id:0,settled:true,gaps:["DAY_INTERRUPTED"]});
  Object.assign(days[2],{daily:true,actual_id:0,settled:true});
  Object.assign(days[3],{daily:true,actual_id:null,settled:true});
  Object.assign(days[4],{daily:true,actual_id:0,settled:false});
  const data={mode:"replay",run:item.run,selection:{symbol:"AAA"},report:{...item,first:days[0].day,days}};
  const result=()=>savedCompanyDays(item,data).reverse();
  const states=Array.from(result(),v=>v.state);
  assert.deepEqual(states.slice(0,6),["休市","窗口中断，未计分","已结算","等待日标签","等待日标签","无可用日卡"]);
  assert.equal(result().filter(v=>v.mature).length,1);
  const recorded="2026-12-01T11:00:00-05:00";
  data.report.initialization={bar_study:{sources:[{kind:"daily",symbol:"BBB",received:recorded}]}};
  assert.throws(result);
  data.report.initialization.bar_study.sources.push({kind:"daily",symbol:"AAA",received:recorded});
  assert(result().every(v=>v.archiveReceived===recorded));
  data.report.initialization={price_study:true};
  assert(result().every(v=>v.onlyDaily));
  for(const f of [
    x=>x.mode="local",x=>x.run="other",x=>x.selection.symbol="BBB",x=>x.report.run="other",
    x=>x.report.days.pop(),x=>x.report.days[0].symbol="BBB",x=>x.report.days[2].symbol=null,
    x=>x.report.days[4].day=x.report.days[3].day,x=>x.report.first="2026-11-12",x=>x.report.last="2026-11-26"
  ]){
    const wrong=JSON.parse(JSON.stringify(data)); f(wrong);
    assert.throws(()=>savedCompanyDays(item,wrong));
  }
});

test("a completed resume leaves the newer saved study first in the date picker",async()=>{
  const nodes=new Map();
  const $=id=>{
    if(!nodes.has(id))nodes.set(id,{showModal(){},close(){},replaceChildren(){},append(){}});
    return nodes.get(id);
  };
  const old={status:"done",symbol:"AAA",first:"2026-11-14",last:"2026-11-27",run:"old",daily:true};
  const recent={...old,run:"recent"};
  const options={settings:{symbol:"AAA",peers:[],market:"BBB",sector:"CCC",minutes:3},
      latest:old.last,task:old,studies:[recent,old]};
  const ctx=vm.createContext({$,clearTimeout,AbortSignal,button:label=>label,
    selectOptions:(el,choices,v)=>el.value=v,fetch:async()=>({ok:true,json:async()=>options})});
  vm.runInContext(require("node:fs").readFileSync(require.resolve("../../web/replay-dialog.js"),"utf8"),ctx);
  let selected=null;
  for(const previous of [[old],[recent,old]]){
    ctx.replayDialog({replay_available:true,service:{workspace:"test"},studies:previous},job=>selected=job);
    await flush();
    $("reuseReplay").onclick();
    assert.equal(selected.run,"recent");
    assert.equal(selected.selectedDay,old.last);
    selected=null;
  }
});

test("a running service distinguishes minute source, review, expiry and collection from issue",()=>{
  const ctx={hm:v=>v,num:(v,p)=>v.toFixed(p)};
  vm.runInNewContext(code.slice(code.indexOf("function minuteText("),code.indexOf("function minutePanel(")),ctx);
  const day="2026-11-27",end=day+"T09:31:00-05:00",clock=t=>day+"T"+t+"-05:00";
  const service={minute_bridge:false},data={service,day,as_of:clock("09:31:01"),market:{phase:"during"}};
  const text=()=>ctx.minuteText(data).join(" ");
  assert.match(text(),/收件未开启/);
  Object.assign(service,{minute_bridge:true,minute_stream:true});
  assert.match(text(),/尚无当日/);
  const notice=service.minute_notice={day,status:"PREOPEN",missing:["minutes.json"]};
  assert.match(text(),/配置缺失.*minutes.json/);
  Object.assign(notice,{missing:[],stage:"approval",reason_codes:["APPROVAL_PIN"]});
  assert.match(text(),/许可未核实/);
  notice.reason_codes=["MINUTE_SELECTION"];
  assert.match(text(),/标的与许可不符/);
  Object.assign(notice,{stage:"opening",reason_codes:["PRODUCER_OPENING_PIN"]});
  assert.match(text(),/独立核验未就绪/);
  notice.reason_codes=["OPENING_HOLD"];
  assert.match(text(),/未解除的停报/);
  Object.assign(notice,{stage:"waiting_bars",reason_codes:[],as_of:clock("09:30:57"),until:clock("15:00:00")});
  assert.match(text(),/等待首根.*尚未收件/);
  notice.as_of=clock("09:30:30");
  assert.doesNotMatch(text(),/来源范围已核/);
  notice.as_of=clock("09:30:57");
  notice.until=clock("09:31:00");
  assert.doesNotMatch(text(),/来源范围已核/);
  Object.assign(notice,{status:"WAITING",end,reason_codes:["MINUTE_VERIFICATION_PENDING"]});
  assert.match(text(),/待独立核验/);
  Object.assign(notice,{layout:"by_symbol",waiting_roles:["sector_index"],reason_codes:["STREAM_MISSING"]});
  assert.match(text(),/按证券分别接收.*尚未收齐的原件有板块指数/);
  Object.assign(notice,{waiting_roles:[],reason_codes:["MINUTE_VERIFICATION_PENDING"]});
  data.as_of=clock("09:31:10");
  assert.match(text(),/已过截止/);
  const row=data.minute_pull={end,status:"BLOCKED",reason_codes:["MINUTE_DEADLINE"],waiting_for:notice.reason_codes};
  assert.match(text(),/独立核验超时/);
  Object.assign(row,{reason_codes:["LATE_MINUTE"],as_of:clock("09:31:10.350"),waiting_for:[]});
  data.as_of=clock("09:31:11");
  row.last_wait={...notice,as_of:clock("09:31:09.900")};
  assert.match(text(),/截止前最后等待独立核验.*9.900 秒/);
  for(const changed of [{day:"2026-11-26"},{end:clock("09:30:00")},{as_of:clock("09:31:10")}]){
    row.last_wait={...notice,as_of:clock("09:31:09.900"),...changed};
    assert.match(text(),/行情收件超时/);
  }
  row.status="NO_APPROVED_MINUTE_SOURCE";
  assert.match(text(),/未找到可核准/);
  Object.assign(row,{status:"MINUTE_ONLY",rows:3,as_of:clock("09:31:03"),reason_codes:[],waiting_for:[]});
  assert.match(text(),/已核 3 路.*3.000 秒.*收件与签发分开.*影子计算未开启/);
  row.stream={published_at:{market_index:clock("09:31:00.350")}};
  row.producer={received_at:{market_index:clock("09:31:01.500")}};
  assert.match(text(),/市场指数发布 \+0.350 秒，收件 \+1.500 秒/);
  row.producer.received_at.market_index=clock("09:31:04");
  assert.doesNotMatch(text(),/市场指数发布/);
  Object.assign(row,{status:"BLOCKED",reason_codes:["GLOBAL_GUARD"],rows:0});
  assert.match(text(),/全部标的暂停收件.*指数/);
  row.reason_codes=["EQUITY_GUARD"];
  assert.match(text(),/所选个股暂停收件/);
  Object.assign(row,{status:"PARTIAL_MINUTE",rows:3,reason_codes:[]});
  assert.match(text(),/最近已核收件.*仅核当前三路/);
  data.live={day,end,prediction:{gaps:["MARKET_MINUTE_GUARD"]}};
  assert.match(text(),/全部标的暂停收件.*旧批次/);
  data.live.prediction.gaps=["MARKET_MINUTE_EVIDENCE"];
  assert.match(text(),/旧收件凭据无法核实/);
  data.live.day="2026-11-25";
  assert.match(text(),/最近已核收件/);
  data.as_of=clock("09:32:10");
  assert.match(text(),/回执已过期/);
  Object.assign(row,{end:clock("09:32:00"),status:"BLOCKED",reason_codes:["STREAM_CONFLICT"],conflicting_end:end});
  assert.match(text(),/前一分钟的重传.*09:32.*09:31.*相关时格暂停展示/);
  row.reason_codes=["STREAM_PREFIX_CHANGED"];
  assert.match(text(),/前一分钟的封存行情已被改写.*09:32.*09:31/);
  row.reason_codes=["STREAM_TAIL_CHANGED"];
  assert.match(text(),/前一分钟的重传.*09:32.*09:31/);
  row.conflicting_end=row.end;
  assert.match(text(),/同格分钟行情冲突/);
  data.live={day,end:clock("09:38:00"),prediction:{gaps:["MARKET_MINUTE_CONFLICT"]}};
  data.as_of=clock("09:38:09");
  data.minute_pull={end:clock("09:38:00"),status:"MINUTE_ONLY",rows:3,reason_codes:[]};
  data.minute_conflict=clock("09:34:00");
  assert.match(text(),/此前分钟行情存在冲突.*09:34.*09:38/);
  data.minute_conflict=clock("09:40:00");
  assert.doesNotMatch(text(),/09:40/);
  data.live.prediction.gaps=["MARKET_MINUTE_EVIDENCE"];
  assert.match(text(),/旧收件凭据无法核实/);
  data.minute_evidence_gap=clock("09:31:00");
  assert.match(text(),/此前分钟原件无法核实.*09:31.*09:38/);
  data.day="2026-11-30";
  assert.match(text(),/尚无当日收件/);
  data.market.phase="closed";
  assert.match(text(),/休市/);
});

test("editing an unrelated stock does not carry the previous live group into the new study",()=>{
  const ctx={};
  vm.runInNewContext(code.slice(code.indexOf("function companySelection("),code.indexOf("function setup(")),ctx);
  const s={symbol:"AAA",market:"MKT",sector:"ONE",peers:["BBB","CCC","DDD"],category:"A"};
  const selected=ctx.companySelection(s,{symbol:"ccc",category:"other"});
  assert.equal(selected.category,"A");
  assert.equal(selected.peers,"BBB, AAA, DDD");
  const form=row=>({elements:Object.fromEntries(Object.entries(row).map(([k,value])=>[k,{value}]))});
  assert(ctx.sameStudyGroup(form(selected),s));
  assert(!ctx.sameStudyGroup(form({...selected,sector:"TWO"}),s));
  for(const choice of [{symbol:"FFF",category:"B"},{category:"B"}]){
    const draft=ctx.companySelection(s,choice);
    assert.equal(draft.sector,"");
    assert.equal(draft.peers,"");
    assert.equal(draft.category,"B");
    assert(!ctx.sameStudyGroup(form(draft),s));
  }
  assert.deepEqual(s.peers,["BBB","CCC","DDD"]);
});

test("a stock outside the verified replay list never submits the first symbol instead",async()=>{
  const nodes=new Map(),posts=[];
  const $=id=>{if(!nodes.has(id))nodes.set(id,{showModal(){},replaceChildren(){},append(){}});return nodes.get(id)};
  const options={settings:{symbol:"AAA",peers:["BBB"],market:"MKT",sector:"ONE",minutes:2},latest:"2026-11-27",
    version:"v",studies:[{run:"historic",symbol:"CCC",last:"2026-11-27"}]};
  const ctx=vm.createContext({$,clearTimeout,AbortSignal,button:label=>label,selectOptions:(el,choices,v)=>el.value=v,
    fetch:async(url,o)=>{if(o.method==="POST")posts.push(JSON.parse(o.body));return {ok:true,json:async()=>options}}});
  vm.runInContext(require("node:fs").readFileSync(require.resolve("../../web/replay-dialog.js"),"utf8"),ctx);
  ctx.replayDialog({replay_available:true,service:{workspace:"test"}},()=>{},"CCC");
  await flush();
  assert.equal($("replaySymbol").value,"CCC");
  assert.match($("replayScope").textContent,/无法新建/);
  assert.equal($("reuseReplay").hidden,false);
  assert.equal($("runReplay").disabled,true);
  $("replayForm").onsubmit({preventDefault(){}});
  await flush();
  assert.deepEqual(posts,[]);
  $("replaySymbol").value="BBB";
  $("replaySymbol").onchange();
  assert.equal($("runReplay").disabled,false);
  assert.match($("replayScope").textContent,/同业 AAA/);
});

test("daily sample must bind to the same stock, date and issue with both denominators",()=>{
  const ctx={};
  const src=require("node:fs").readFileSync(require.resolve("../../web/results.js"),"utf8");
  vm.runInNewContext(src.slice(src.indexOf("function dayReviewOK("),src.indexOf("function historyReview(")),ctx);
  const side={votes:0,hits:0,hit_rate:null,mae_bps:3,rmse_bps:3,log_score:-2,covered_80:1,covered_90:1,width_80_bps:4,width_90_bps:6,sigma_bps:2};
  const model={...side,votes:1,hits:1,hit_rate:1};
  const all_labeled={sides:{model,original_zero:side},n:2,delta:{original_zero:0}};
  const common={sides:{model,original_zero:side,zero_prediction:side,market_beta:model},n:1,delta:{original_zero:0,zero_prediction:0,market_beta:0}};
  const day_review={symbol:"AA",day:"2022-10-03",version:"v1",scheduled:4,issued:3,short_window:1,gap_slots:0,labeled:2,missing_targets:1,paired:1,unpaired:1,all_labeled,common};
  const v={point:{version:"v1"},symbol:day_review.symbol,day:day_review.day,day_review,slots:[false,true,true,true].map(issued=>({issued}))};
  assert(ctx.dayReviewOK(v));
  for(const edit of [{symbol:"BB"},{day:"2022-10-04"},{version:"v2"},{gap_slots:1},{issued:4},{labeled:1},{paired:2},{common:null},
    {all_labeled:{...all_labeled,n:1}},{common:{...common,sides:{...common.sides,zero_prediction:model}}}]){
    assert(!ctx.dayReviewOK({...v,day_review:{...day_review,...edit}}));
  }
  assert(!ctx.dayReviewOK({...v,point:null}));
  assert(ctx.dayReviewOK({...v,point:null,day_review:null}));
});

async function loadLanding(hash,support,overrides={},fail=false,switchedTo=null){
  const requests=[],panels=[],shown=[],nodes={},token="8".repeat(64);
  const info={service:"trading-research",workspace:"unit",mode:"local",token};
  const current=support===true;
  if(support!==undefined)info.current_view=support;
  const record={mode:info.mode,token,service:{...info},research:{},
    ...(current?{view:"current",report:null}:{report:{run:"archive"},report_error:"old"}),...overrides};
  const ctx=vm.createContext({
    ownerNotice(){},URLSearchParams,AbortSignal,mode:"",day:"",slot:"",state:null,page:"research",location:{hash},
    reading:0,archivedPoint:null,pastPanel:null,epoch:0,openingStudy:null,
    $:k=>nodes[k]??={replaceChildren(){},open:false},screen(){},box(){},empty(){},button(){},
    resetPast(){},forgetPoint(){},retryDay(){},currentTrial(){},refreshTrial(){},syncStudyAddress(){},
    message(){},dayFresh(){return true},render(){shown.push(ctx.state)},armNextSlot(){},console:{warn(){}},
    fetch:async (q,options)=>{
      requests.push(q);
      if(q==="/api/status")return {ok:true,json:async()=>info};
      panels.push(options?.headers?.["X-Desk-Panel"]);
      if(switchedTo)ctx.location.hash=switchedTo;
      return {ok:!fail,json:async()=>record};
    }
  });
  vm.runInContext(code.slice(code.indexOf("async function soleStudy("),code.indexOf('window.addEventListener("popstate"')),ctx);
  await ctx.reload();
  return {requests,shown,panels};
}
test("only current live reads omit research detail, never a tab switch or a legacy response",async()=>{
  for(const hash of ["","#live","#log","#research","#day","#report"]){
    for(const support of [true,undefined]){
      const {panels}=await loadLanding(hash,support);
      assert.deepEqual(panels,[hash==="#live"&&support?"live":undefined]);
    }
  }
  assert.equal((await loadLanding("#live",true,{panel:"live"})).shown.length,1);
  assert.equal((await loadLanding("#research",true,{panel:"live"})).shown.length,0);
  assert.equal((await loadLanding("#live",true,{panel:"live"},false,"#day")).shown.length,0);
});
test("new assets open a running legacy worker and omit its archive only on the landing views",async()=>{
  for(const support of [true,undefined]){
    for(const hash of ["","#live","#log","#research"]){
      const {requests,shown}=await loadLanding(hash,support);
      assert.deepEqual(requests,["/api/status",support?"/api/desk?view=current":"/api/desk?"]);
      assert.equal(shown.length,1);
      assert.equal(shown[0].report,null);
      assert(!shown[0].report_error);
    }
  }
  for(const hash of ["#day","#report"]){
    const {requests,shown}=await loadLanding(hash,undefined);
    assert.deepEqual(requests,["/api/desk?"]);
    assert.equal(shown[0].report.run,"archive");
  }
});
test("a broken or different worker cannot fall back to a different view",async()=>{
  for(const support of [true,undefined]){
    for(const overrides of [{token:"7".repeat(64)},{mode:"fixture"},{run:"other"},{research:[]},
      {service:{workspace:"other",current_view:support}},{service:{workspace:"unit",current_view:!support}},
      ...(support?[{report:{run:"archive"}},{view:"old"}]:[])]){
      const result=await loadLanding("#live",support,overrides);
      assert.equal(result.shown.length,0);
      assert.equal(result.requests.length,2);
    }
  }
  assert.deepEqual((await loadLanding("",false)).requests,["/api/status"]);
  const refused=await loadLanding("",true,{},true);
  assert.equal(refused.shown.length,0);
  assert.deepEqual(refused.requests,["/api/status","/api/desk?view=current"]);
});

test("an interrupted last read on pagehide cannot report a failure in the departing view",async()=>{
  let listener, reject, warnings=0;
  const ctx=vm.createContext({
    window:{addEventListener:(key,f)=>{if(key==="pagehide")listener=f}},
    ownerNotice(){},URLSearchParams,AbortSignal,mode:"",day:"",slot:"",state:null,page:"live",location:{hash:"#live"},
    reading:0,archivedPoint:null,pastPanel:null,epoch:0,openingStudy:null,expiryTimer:0,updateTimer:0,nextSlotTimer:0,
    clearTimeout(){},console:{warn(){warnings++}},fetch:()=>new Promise((_,r)=>{reject=r})
  });
  vm.runInContext(code.slice(code.indexOf("async function soleStudy("),code.indexOf('window.addEventListener("popstate"'))+
    code.slice(code.indexOf('window.addEventListener("pagehide"'),code.indexOf('window.addEventListener("pageshow"')),ctx);
  const pending=ctx.reload();
  assert.equal(ctx.reading,1);
  listener();
  reject(new TypeError("navigation"));
  await pending;
  assert.equal(ctx.reading,0);
  assert.equal(ctx.epoch,2);
  assert.equal(warnings,0);
});

test("v2 from an older running service without its opening record never becomes the assumed version",()=>{
  const ctx=vm.createContext({panel:(...items)=>items,box:()=>"",p:msg=>msg,gaps:items=>items.join(" · ")});
  for(const [a,b] of [["function study(","function marketBlock("],["function noOpening(","let pastPanel="]]){
    vm.runInContext(code.slice(code.indexOf(a),code.indexOf(b)),ctx);
  }
  const card={target:"date",symbol:"XYZ",sigma_day:15,mu_id:-4,version:"rev"};
  const d={market:{next_market:"date",phase:"before"},selection:{symbol:"XYZ"},provisional:card};
  for(const gaps of [[],["NO_SECTOR_PRE"]]){
    d.prepared={target:"date",revision:"v2",card,holds:[],gaps};
    assert.equal(ctx.study(d),null);
    assert.match(ctx.studyPanel(d)[1],/未提供盘前选版/);
    d.prepared.opening={picked:"original"};
    assert.equal(ctx.study(d),null);
    d.prepared.fallback={card:{...card,version:"original",mu_id:3}};
    assert.equal(ctx.study(d).card.mu_id,3);
    d.prepared.opening.picked="rev";
    assert.equal(ctx.study(d).card.mu_id,-4);
  }
});

test("older trial stops on a refused or missed opening, with no leftover estimates or gaps",()=>{
  const ctx=vm.createContext({});
  for(const [a,b] of [["function study(","function marketBlock("],["function noOpening(","let pastPanel="]]){
    vm.runInContext(code.slice(code.indexOf(a),code.indexOf(b)),ctx);
  }
  const cfg={symbol:"XYZ"}, day="2026-10-26", tomorrow="2026-10-27";
  const trial={target:day,symbol:"XYZ",sigma_day:25,version:"trial",gaps:["old"]};
  const early={selection:cfg,day,market:{next_market:day,phase:"before"},provisional:trial,
    provisional_missing:[{day:"2026-10-23",symbols:["BBB"]}],provisional_basis:{id:1},provisional_holds:["old"]};
  assert.equal(ctx.study(early).card,trial);
  const locked={...early,active_settings:cfg};
  for(const d of [locked,{...locked,market:null},{...early,market:{phase:"during",next_market:tomorrow}},
    {...locked,market:{phase:"during",next_market:tomorrow}},{...locked,market:{phase:"after",next_market:tomorrow}}]){
    assert.equal(ctx.study(d),null);
    assert.equal(ctx.studyPanel(d),null);
    const cleaned=ctx.pendingView(d);
    assert.equal(cleaned.provisional,null);
    assert.equal(cleaned.provisional_basis,null);
    assert.equal(cleaned.provisional_holds.length,0);
    assert.equal(cleaned.provisional_missing.length,0);
  }
  const next={...locked,market:{phase:"after",next_market:tomorrow},provisional:{...trial,target:tomorrow}};
  assert.equal(ctx.study(next).card.target,tomorrow);
  assert.equal(locked.provisional,trial);
});

test("prior status distinguishes a missing issuance field from either issuance decision",()=>{
  const src=require("node:fs").readFileSync(require.resolve("../../web/results.js"),"utf8");
  const ctx=vm.createContext({box:(...items)=>items.join(" "),p:x=>x,missingDaily:()=>""});
  vm.runInContext(src.slice(src.indexOf("function lockedGap("),src.indexOf("function dailyTerms(")),ctx);
  const cfg={symbol:"XYZ",market:"BBB",sector:"CCC"};
  const d={active_settings:cfg,selection:cfg,day:"2026-10-26"};
  for(const data of [d,{...d,day_issued:null}]){
    assert.match(ctx.lockedGap(data),/XYZ · 当前无可用日卡，旧服务未提供当日启用记录/);
    assert.doesNotMatch(ctx.lockedGap(data),/已启用|未启用/);
  }
  assert.match(ctx.lockedGap({...d,day_issued:true}),/当日已启用，当前停报/);
  assert.match(ctx.lockedGap({...d,day_issued:false}),/当日未启用先验卡/);
});

test("older day responses without a market snapshot drop a same-day trial at New York open",()=>{
  const ctx=vm.createContext({});
  vm.runInContext(code.slice(code.indexOf("function study("),code.indexOf("function marketBlock(")),ctx);
  for(const [day,zone,next] of [["2026-06-01","-04:00","2026-06-02"],["2026-12-28","-05:00","2026-12-29"]]){
    const selection={symbol:"XY"};
    const old=(t,target=day,active_settings=null)=>ctx.pendingView({day,market:null,selection,active_settings,
      as_of:day+"T"+t+zone,provisional:{target,symbol:selection.symbol,sigma_day:24}});
    assert.equal(old("09:29:59").provisional.sigma_day,24);
    assert.equal(old("09:29:59",day,selection).provisional,null);
    for(const t of ["09:30:00","09:32:08","16:00:00"])assert.equal(old(t).provisional,null);
    assert.equal(old("16:05:02",next,selection).provisional.target,next);
  }
});

test("a local historical result link pins one reviewed sample without a ticker",()=>{
  const data=require("node:fs").readFileSync(require.resolve("../../web/results.js"),"utf8");
  const ctx=vm.createContext({URLSearchParams});
  vm.runInContext(data.slice(data.indexOf("function sampleLocation("),data.indexOf("let archivedPoint=")),ctx);
  const sample="a".repeat(24),day="2021-01-12",slot="14",q="?sample="+sample+"&day="+day+"&slot="+slot;
  assert.equal(ctx.sampleLocation("?study="+sample),null);
  assert.deepEqual({...ctx.sampleLocation(q)},{sample,day,slot});
  for(const bad of [q+"&slot=0",q+"&study="+sample,q+"&symbol=XYZ",q+"x",q.replace("14","014"),
      q.replace(sample,"short"),q.replace("day=","when="),q.split("&slot")[0]]){
    assert.equal(ctx.sampleLocation(bad).invalid,true);
  }
  const returned={symbol:"XYZ",symbols:["XYZ"],days:[day],day,slot:14,slots:[{slot:14,issued:true}],point:{},sample};
  assert.ok(ctx.samePoint(ctx.sampleLocation(q),returned));
  assert.ok(!ctx.samePoint(ctx.sampleLocation(q),{...returned,sample:"b".repeat(24)}));
  assert.ok(!ctx.samePoint(ctx.sampleLocation(q),{...returned,slot:11}));
});

test("history selection restores the exact cursor, never a forecast or a previous permission",()=>{
  const data=require("node:fs").readFileSync(require.resolve("../../web/results.js"),"utf8");
  const fragment=data.slice(data.indexOf("const pointKey="),data.indexOf("let archivedPoint="));
  let s;
  const ctx=vm.createContext({sessionStorage:{setItem:(_,v)=>s=v,getItem:()=>s,removeItem:()=>{s=null}}});
  vm.runInContext(fragment,ctx);
  const v={symbol:"XYZ",symbols:["XYZ","YY"],day:"2021-01-12",days:["2021-01-12","2021-01-11"],
    checked_at:"2021-01-12T11:00:00Z",valid_until:"2021-01-12T11:01:00Z",
    slot:0,slots:[{slot:0,issued:false}],point:null,reason:"SHORT_WINDOW",review:{private:1}};
  ctx.storePoint(v);
  const saved=s,now=Date.parse(v.checked_at);
  assert.deepEqual(Object.keys(JSON.parse(s)).sort(),["checked","day","slot","symbol","until"]);
  const reload=(raw,when=now)=>{
    s=raw;
    vm.runInContext("pointChoice=undefined",ctx);
    return {...ctx.recallPoint(when)};
  };
  const asked=reload(saved);
  assert.deepEqual(asked,{symbol:v.symbol,day:v.day,slot:"0"});
  assert.ok(ctx.samePoint(asked,v));
  assert.ok(!ctx.samePoint(asked,{...v,symbol:"YY"}));
  assert.ok(!ctx.samePoint(asked,{...v,day:"2021-01-11"}));
  assert.ok(!ctx.samePoint(asked,{...v,slot:2}));
  assert.ok(!ctx.samePoint(asked,{...v,point:{}}));
  assert.deepEqual(reload(saved,now-1),{});
  assert.deepEqual(reload(saved,now+60000),{});
  assert.deepEqual(reload("["),{});
  assert.deepEqual(reload(JSON.stringify({...JSON.parse(saved),symbol:"A&b=2"})),{});
  // A reload while the new query is failing or pending must not go back to
  // previously issued numbers. A stock or day change clears the old slot.
  const previous={...v,slot:17,point:{},slots:[...v.slots,{slot:17,issued:true}]};
  ctx.storePoint(previous);
  assert.ok(ctx.requestPoint(previous,asked));
  assert.deepEqual(reload(s),asked);
  assert.ok(!ctx.requestPoint(previous,{...asked,symbol:"OTHER"}));
  assert.ok(!ctx.requestPoint(previous,{...asked,slot:"2"}));
  assert.deepEqual(reload(s),asked);
  const change={symbol:"YY",day:v.day};
  assert.ok(ctx.requestPoint(previous,change));
  assert.deepEqual(reload(s),change);
  assert.deepEqual(reload(s,now+60000),{});
  const outage={...v,slot:null,reason:"NO_ISSUED_SLOT"};
  ctx.storePoint(outage);
  const again=reload(s);
  assert.deepEqual(again,{symbol:v.symbol,day:v.day});
  assert.ok(ctx.samePoint(again,outage));
  assert.ok(!ctx.samePoint(again,{...outage,slots:[{slot:0,issued:true}]}));
  ctx.storePoint(null);
  assert.equal(s,null);
  const blocked=vm.createContext({});
  vm.runInContext(fragment,blocked);
  blocked.storePoint(v);
  assert.deepEqual({...blocked.recallPoint(now)},asked);
});

test("manual refresh discards the point and study before waiting, then rechecks after the queue",async()=>{
  let release,clears=0,reads=0;
  const nodes={refresh:{},settings:{open:false}};
  const ctx=vm.createContext({page:"live",mode:"",resetPast(){clears++},forgetPoint(){clears++},
    $:k=>nodes[k],message(){},updateTimer:0,reload(){reads++},clearTimeout(){},setTimeout(){},
    post:()=>new Promise(resolve=>{release=resolve})});
  vm.runInContext(code.slice(code.indexOf("let awaitingRefresh="),code.indexOf("function priceStudyLine("))+
    code.slice(code.indexOf('$("refresh").onclick='),code.indexOf("function studyLocation(")),ctx);
  const click=nodes.refresh.onclick();
  assert.equal(clears,2);
  // An older desk poll completed before the refresh acknowledgement.
  ctx.progressRefresh({service:{status:"online",refreshed_at:"2025-02-04T05:00:01Z"}});
  assert.ok(nodes.refresh.disabled);
  assert.equal(reads,0);
  release({requested_at:"2025-02-04T05:01:00Z"});
  await click;
  assert.equal(reads,1);
  assert.equal(clears,4);
  ctx.progressRefresh({service:{status:"refresh"}});
  assert.ok(nodes.refresh.disabled);
  ctx.progressRefresh({service:{status:"online",refreshed_at:"2025-02-04T05:01:01Z"}});
  assert.ok(!nodes.refresh.disabled);
  assert.equal(vm.runInContext("awaitingRefresh",ctx),null);
});

test("idle ticks keep the panel but expiries, selection and late labels invalidate it",()=>{
  const ctx=vm.createContext({minuteText:d=>d.service.tick});
  vm.runInContext(code.slice(code.indexOf("function liveRevision("),code.indexOf("function live(d,")),ctx);
  const pivot=Date.parse("2025-02-04T15:00:00Z");
  const data={token:"desk",mode:"local",selection:{symbol:"A",minutes:2},market:{phase:"during"},
    service:{workspace:"one",minute_bridge:true,tick:"pending"},
    approved:{daily:{valid_until:new Date(pivot+22000).toISOString()},
      live:{at:new Date(pivot-10000).toISOString(),expires_at:new Date(pivot+15000).toISOString(),
        cost_proof:{valid_until:new Date(pivot+5000).toISOString()}}},
    live:{prediction:{expires_at:new Date(pivot+7000).toISOString()},
      quality:{cost_receipt:{valid_until:new Date(pivot+2000).toISOString()}}},
    slot_status:{end:new Date(pivot-109000).toISOString()},local_history:[{slots:[[0,"09:32",true,false]]}]};
  const key=(ms=0)=>ctx.liveRevision(data,pivot+ms);
  const old=key();
  data.as_of=new Date(pivot+1000).toISOString();
  assert.equal(key(1000),old);
  for(const t of [2000,5000,7000,11000,15000,22000])assert.notEqual(key(t-1),key(t));
  for(const change of [
    ()=>data.local_history[0].slots[0][3]=true,()=>data.service.tick="late",
    ()=>data.selection.symbol="B",()=>data.approved.gaps=["INACTIVE_TARGET"],
    ()=>data.token="changed",()=>data.market.phase="closed"
  ]){
    const previous=key();change();assert.notEqual(key(),previous);
  }
});

test("history rechecks ignore query time alone, never evidence times or follow-up values",()=>{
  const src=require("node:fs").readFileSync(require.resolve("../../web/results.js"),"utf8");
  const ctx=vm.createContext({});
  vm.runInContext(src.slice(src.indexOf("function journalRevision("),src.indexOf("function resultBlock(")),ctx);
  const value={as_of:"now",basis:{as_of:"then"},points:[{actual_bps:null}]};
  const start=ctx.journalRevision(value);
  value.as_of="later";
  assert.equal(ctx.journalRevision(value),start);
  value.basis.as_of="new evidence";
  assert.notEqual(ctx.journalRevision(value),start);
  const changed=ctx.journalRevision(value);
  value.points[0].actual_bps=0;
  assert.notEqual(ctx.journalRevision(value),changed);
  const matured=ctx.journalRevision(value);
  value.training={decision:"RETAIN"};
  assert.notEqual(ctx.journalRevision(value),matured);
});

test("a failed daily evidence join cannot be called an empty day",()=>{
  const source=require("node:fs").readFileSync(require.resolve("../../web/research-evidence.js"),"utf8");
  const lines=[],box=()=>({append(){}}),ctx={mode:false,box,p:x=>lines.push(x),panel:box,
    short:()=>"",local:()=>"",details:box,gaps:box};
  vm.runInNewContext(source.slice(source.indexOf("function dailyEvidence("),source.indexOf("function candleText(")),ctx);
  function text(gaps){
    lines.length=0;
    ctx.dailyEvidence({daily_news:{symbol:"UNIT",items:[],pending:[],late:[],events:[],gaps}},{});
    return lines.join(" ");
  }
  assert.match(text(["DAILY_EVIDENCE_GAP"]),/未通过核验/);
  assert.doesNotMatch(text(["DAILY_EVIDENCE_GAP"]),/没有收到|未登记本股事件/);
  assert.match(text(["RESEARCH_NOT_AVAILABLE"]),/尚无可查/);
  assert.match(text([]),/没有收到/);
});

test("a local archive can be opened before choosing any live stock",()=>{
  let view,reads=0;
  function box(type,...children){return {type,children,dataset:{},append(...v){children.push(...v)}}}
  const ctx={mode:"",page:"research",postingRefresh:false,awaitingRefresh:null,expiryTimer:null,
    box,p:x=>x,button:x=>x,panel:box,node:box,screen:x=>view=x,clearTimeout(){},
    historyPoint(){reads++;return "point";},historyPanel(){return "summary";},body:{}};
  vm.runInNewContext(code.slice(code.indexOf("function beforeSelection("),code.indexOf("function render(poll")),ctx);
  const show=(mode="local",poll=false)=>ctx.beforeSelection({mode},poll);
  show();
  assert.match(JSON.stringify(view),/设置股票/);
  assert.match(JSON.stringify(view),/查看历史六分钟结果/);
  assert.equal(reads,0);
  ctx.page="live";
  show();
  assert.deepEqual(view.children.slice(1),["point","summary"]);
  assert.match(JSON.stringify(view),/设置股票/);
  ctx.body.firstElementChild=view;
  ctx.archivedPoint={node:{isConnected:true}};ctx.pastPanel={isConnected:true};
  show("local",true);
  assert.equal(reads,1);
  ctx.postingRefresh=true;
  show("local",true);
  assert.doesNotMatch(JSON.stringify(view),/point|summary/);
  ctx.postingRefresh=false;
  ctx.archivedPoint=null;
  show("local",true);
  assert.equal(reads,2);
  for(const mode of ["fixture","replay"]){
    show(mode);
    assert.doesNotMatch(JSON.stringify(view),/point|summary|查看历史/);
  }
  ctx.mode="some-replay";
  show();
  assert.equal(reads,2);
});

test("after-hours observations require the same close, source, edition and as-of receipt",()=>{
  const file=require("node:fs").readFileSync(require.resolve("../../web/research-evidence.js"),"utf8");
  const ctx={box:(...v)=>v,p:v=>v,hm:v=>v,money:v=>v,num:v=>v,local:v=>v,ret:v=>v,node:(_,s)=>s,view:v=>v,details:(_,x)=>x};
  vm.runInNewContext(file.slice(file.indexOf("function postPrice("),file.indexOf("function marketFacts(")),ctx);
  const day="2026-11-27",at=hm=>day+"T"+hm+":00-05:00",symbol="AAA";
  const bar={edition:"fixture-1",source:"fixture",close:70,available_at:at("13:01")};
  const evidence={symbol,day,source:"fixture",venue_scope:"all",edition:bar.edition,currency:"USD",close:71,
    start:at("13:00"),end:at("17:00"),received_at:at("17:00"),available_at:at("17:01"),
    upstream_at:at("17:01"),transport_at:at("17:02"),sha256:"a".repeat(64)};
  const extra={symbol,day,regular_close:70,regular_at:bar.available_at,available_at:at("17:02"),bps:10000*Math.log(71/70),evidence};
  const draw=(changes={},asOf=at("17:02"))=>ctx.postPrice(symbol,day,bar,{...extra,...changes},asOf);
  assert.equal(draw()[0],"post-observation");
  assert.match(draw({reason:"POST_CONFLICT"}),/冲突/);
  assert.match(draw({},at("17:01")),/暂不展示/);
  for(const change of [{bps:null},{bps:0},{regular_close:69},{evidence:null},
    ...[{day:"2026-11-28"},{symbol:"BBB"},{source:"elsewhere"},{edition:"other"},{currency:"EUR"},
        {close:0},{end:at("17:04")},{start:at("17:00")},{sha256:""}].map(x=>({evidence:{...evidence,...x}}))]){
    assert.match(draw(change),/暂不展示/);
  }
});

test("a reviewed multi-period candle has its own close and the current decision time",()=>{
  const source=require("node:fs").readFileSync(require.resolve("../../web/results.js"),"utf8");
  const ctx={p:x=>x,box:(...x)=>x,table:(_,rows)=>rows,node:(_,x)=>x,hm:t=>new Date(t).toISOString().slice(11,19),num:x=>x};
  vm.runInNewContext(source.slice(source.indexOf("function candleReadings("),source.indexOf("function verifiedIssue(")),ctx);
  const day="2026-03-31",end=day+"T13:44:00Z",last=day+"T13:42:00Z";
  const factor_id="c12_upper_long";
  const link={slot_end:end,feature_snapshot_id:"ref",prior_card_id:"fixed"};
  const forecast={...link,contributions:[{factor_id,contribution_bps:0.12}]};
  const bar={factor_id,source_bar_end:last,effective_from:end,value:{transform:"CENTER_BINARY",centered:-0.4,raw:false}};
  const current={...link,slot_minutes:2,target_session:day,instrument_id:"AA"};
  function read(delta={},changes={}){
    const features={...current,factors:[{...bar,...delta}],...changes};
    return ctx.candleReadings({forecast,day,symbol:"AA",slot:6,end,features});
  }
  const result=read();
  assert.equal(result[0],"used-candles");
  assert.deepEqual(Array.from(result[2][0]),["12 分钟","13:42:00","长上影","否",-0.4,0.12]);
  for(const delta of [{source_bar_end:end},{effective_from:last},{value:{...bar.value,raw:null}}]){
    assert.match(read(delta),/无法核对/);
  }
  assert.match(read({},{feature_snapshot_id:"old"}),/无法核对/);
  assert.equal(read({factor_id:"spread_bps"}),null);
});

test("reviewed momentum uses the signed past window, scale and original card",()=>{
  const source=require("node:fs").readFileSync(require.resolve("../../web/results.js"),"utf8");
  const ctx={p:x=>x,box:(...x)=>x,table:(_,rows)=>rows,node:(_,x)=>x,hm:t=>new Date(t).toISOString().slice(11,19),num:x=>x};
  vm.runInNewContext(source.slice(source.indexOf("function momentumReadings("),source.indexOf("function verifiedIssue(")),ctx);
  const day="2026-03-31",end=day+"T14:00:00Z",start=day+"T13:55:00Z",active=day+"T13:30:00Z";
  const factor_id="momentum_5m",link={slot_end:end,feature_snapshot_id:"fixed",prior_card_id:"card"};
  const forecast={...link,contributions:[{factor_id,contribution_bps:-1.5}]};
  const value={transform:"WINSOR_Z",z:-0.5,raw:1.25};
  const bar={factor_id,source_bar_end:end,effective_from:end,value};
  const features={...link,slot_minutes:2,target_session:day,instrument_id:"AA",factors:[bar]};
  const scale={factor_id,instrument_id:"AA",reference_ref:"s",minutes:5,start,slot_end:end,available_at:active,sigma_bps:2};
  const entry={forecast,day,symbol:"AA",slot:14,end,features,proof:{approved_refs:["s"]},momentum:[scale]};
  const result=ctx.momentumReadings(entry);
  assert.deepEqual(Array.from(result[2][0]),["5 分钟","13:55:00",2.5,2,1.25,-0.5,-1.5]);
  for(const changes of [{minutes:15},{sigma_bps:null},{sigma_bps:0},{reference_ref:"old"},
      {start:active},{slot_end:start},{available_at:end},{instrument_id:"BB"}]){
    assert.match(ctx.momentumReadings({...entry,momentum:[{...scale,...changes}]}),/暂不展示/);
  }
  for(const delta of [{proof:null},{momentum:null},{features:{...features,prior_card_id:"old"}},
    {features:{...features,factors:[{...bar,value:{...value,raw:null}}]}}]){
    assert.match(ctx.momentumReadings({...entry,...delta}),/暂不展示/);
  }
});

test("volume ratio keeps zero prints, same slot dates and individual review",()=>{
  const source=require("node:fs").readFileSync(require.resolve("../../web/results.js"),"utf8");
  const ctx={p:x=>x,box:(...x)=>x,table:(_,rows)=>rows,node:(_,x)=>x,hm:t=>new Date(t).toISOString().slice(11,19),
    num:x=>x,details:(_,v)=>v,stats:x=>x};
  vm.runInNewContext(source.slice(source.indexOf("function volumeReadings("),source.indexOf("function verifiedIssue(")),ctx);
  const day="2026-03-31",end=day+"T13:32:00Z",symbol="AA",slot=0,factor_id="volume_ratio";
  const link={slot_end:end,feature_snapshot_id:"fixed",prior_card_id:"card"};
  const forecast={...link,contributions:[{factor_id,contribution_bps:0.4}]};
  const bar={factor_id,source_bar_end:end,effective_from:end,value:{transform:"WINSOR_Z",z:0.25,raw:0}};
  const features={...link,slot_minutes:2,target_session:day,instrument_id:symbol,factors:[bar]};
  const days=Array.from({length:20},(_,i)=>"2026-03-"+String(1+i).padStart(2,"0"));
  const values=[...Array(19).fill(100),0];
  const baseline={day,symbol,slot,end,prior_card_id:"card",feed:{source_ref:"s",adjustment_version:"v"},
    basis:"same-slot-volume/1",days,values};
  const volume={baseline,reference:"r",inputs:["a","b"],volume:0,mean:95,ratio:0};
  const anchors={equity:{symbol,bar_hash:"b",source:"s",adjustment_version:"v"}};
  const entry={forecast,features,anchors,day,symbol,slot,end,volume,proof:{approved_refs:["r"]}};
  const result=ctx.volumeReadings(entry);
  assert.equal(result[2][2][1],"0 倍");
  assert.equal(result[3][2].length,20);
  assert.equal(result[3][2][19][1],0);
  for(const change of [{slot:15},{days:days.slice(1)},{values:[...values.slice(1),null]},
    {days:[days[1],...days.slice(1)]},{values:Array(20).fill(0)}]){
    assert.match(ctx.volumeReadings({...entry,volume:{...volume,baseline:{...baseline,...change}}}),/暂不展示/);
  }
  for(const delta of [{reference:"absent"},{mean:0},{ratio:null},{volume:null},{inputs:["a","other"]}]){
    assert.match(ctx.volumeReadings({...entry,volume:{...volume,...delta}}),/暂不展示/);
  }
});
test("opening decisions show only the independently confirmed phase of that exact slot",()=>{
  const source=require("node:fs").readFileSync(require.resolve("../../web/results.js"),"utf8");
  const ctx={p:x=>x,box:(...x)=>({append:(...items)=>x.push(...items),x}),table:(_,rows)=>rows,
    node:(_,x)=>x,hm:t=>new Date(t).toISOString().slice(11,19),short:x=>x,details:(_,v)=>v,view:v=>v};
  vm.runInNewContext(source.slice(source.indexOf("function openingUse("),source.indexOf("function verifiedIssue(")),ctx);
  const end="2026-03-31T13:32:00Z",d={opening_plan:{method:"reviewed-opening-drift/1",starts:{x:0,y:2},first_factor_slot:2}};
  const link={slot_end:end,prior_card_id:"C",feature_snapshot_id:"B"};
  const x={factor_id:"x",value:{transform:"WINSOR_Z"}};
  const y={factor_id:"y",source_bar_end:end,effective_from:end,value:{transform:"MISSING",reason:"RT18_CLOCK_WARMUP"}};
  const r={slot:0,features:{...link,factors:[x,y]},forecast:{...link,drift_bps:1,r_hat_bps:1,contributions:[],cost:{outcome:"UNKNOWN",direction:"NONE"}},
    proof:{approved_refs:["first"]},application:{reference:"first",first_factor_slot:2,plan_digest:"model",waiting:["y"],model_used:"WARMUP_DRIFT"}};
  const shown=ctx.openingUse(r,d);
  const known={outcome:"COVERED",direction:"NONE",opening_ref:"first",restriction:"WARMUP_DRIFT"};
  const priced=cost=>ctx.openingUse({...r,forecast:{...r.forecast,cost}},d);
  assert.equal(priced(known).warm,true);
  for(const delta of [{direction:"UP"},{opening_ref:"older"},{restriction:null}])assert.throws(()=>priced({...known,...delta}));
  assert.equal(shown.warm,true);
  assert.match(shown.info.x[2],/13:36:00/);
  for(const changed of [{slot:2},{proof:{approved_refs:["later"]}},{forecast:{...r.forecast,r_hat_bps:2}},
     {features:{...r.features,factors:[x,x]}},{application:{...r.application,waiting:[]}}]){
    assert.throws(()=>ctx.openingUse({...r,...changed},d));
  }
  assert.throws(()=>ctx.openingUse(r,{}));
  assert.equal(ctx.openingUse({},{}),null);
  const active={...r,slot:2,application:{...r.application,model_used:"VALIDATED",waiting:[]},
    features:{...r.features,factors:[x,{...x,factor_id:"y"}]},
    forecast:{...r.forecast,contributions:[{factor_id:"y"},{factor_id:"x"}]}};
  assert.equal(ctx.openingUse(active,d).warm,false);
});

test("residual breakdown requires the signed weekly estimate and each original price",()=>{
  const source=require("node:fs").readFileSync(require.resolve("../../web/results.js"),"utf8");
  const ctx={p:x=>x,box:(...x)=>x,table:(_,rows)=>rows,node:(_,x)=>x,hm:t=>new Date(t).toISOString().slice(11,19),
    short:x=>x,num:x=>x,details:(_,v)=>v,stats:x=>x,view:v=>v};
  vm.runInNewContext(source.slice(source.indexOf("function residualReadings("),source.indexOf("function openingUse(")),ctx);
  const day="2026-03-31",end=day+"T13:32:00Z",symbol="AA",slot=0,factor_id="residual_bps";
  const start=day+"T13:30:00Z",prior_card_id="card",baseline_id="week",method="cohort-overnight-residual/1";
  const base={baseline_id,beta_market:{estimate:1.2},beta_sector:{estimate:-0.5}};
  const legs={},anchors={},moves={},mapping={};
  for(const [role,ticker,close] of [["equity","AA",99],["market","M",101],["sector","S",102]]){
    legs[role]={start:100,close,start_hash:"first"+role,stop_hash:"last"+role};
    anchors[role]={end,close,symbol:ticker,bar_hash:"last"+role};
    moves[role]=10000*Math.log(close/100);
    mapping[role]={instrument_id:ticker,kind:role+"_index",price_basis:"index_points"};
  }
  const raw=moves.equity-1.2*moves.market+0.5*moves.sector;
  const sourcePin={snapshot_hash:"original"};
  const daily={source:{baseline:sourcePin},weekly:{baseline:base},weekly_receipt:"signed",
    prior:{prior_card_id,baseline_id},residual_basis:{method,prior_card_id,...base,source:sourcePin,weekly_receipt:"signed",mapping}};
  const info={symbol,day,slot,end,start,start_kind:"open",reset:0,method,prior_card_id,baseline_id,
    legs,moves,residual_bps:raw,reference:"proof"};
  const entry={symbol,day,slot,anchors,residual:info,proof:{approved_refs:["proof"]},
    features:{slot_end:end,factors:[{factor_id,value:{transform:"WINSOR_Z",raw,z:-0.31},source_bar_end:end,effective_from:end}]},
    forecast:{slot_end:end,prior_card_id,contributions:[{factor_id,contribution_bps:0}]}};
  const shown=ctx.residualReadings(entry,daily);
  assert.equal(shown[2][0][1],raw+" bp");
  assert.equal(shown[3][2][5],0.5*moves.sector);
  for(const patch of [{start_kind:"close"},{slot:1},{reference:"older"},{residual_bps:0},{moves:{...moves,market:0}}]){
    assert.match(ctx.residualReadings({...entry,residual:{...info,...patch}},daily),/暂不展示/);
  }
  assert.match(ctx.residualReadings(entry,{...daily,weekly_receipt:"newer"}),/暂不展示/);
  assert.match(ctx.residualReadings(entry,{...daily,weekly:{baseline:{...base,beta_market:{estimate:1}}}}),/暂不展示/);
});
test("the trade column requires the primary tape and never substitutes the quote control",()=>{
  const source=require("node:fs").readFileSync(require.resolve("../../web/results.js"),"utf8");
  const ctx={p:x=>x,box:(...x)=>x,table:(_,rows)=>rows,node:(_,x)=>x,hm:t=>new Date(t).toISOString().slice(11,19),
    num:x=>x,short:x=>x,details:(_,v)=>v,stats:x=>x,view:v=>v};
  vm.runInNewContext(source.slice(source.indexOf("function tradeReadings("),source.indexOf("function candleReadings(")),ctx);
  const day="2026-03-31",symbol="AA",slot=1,factor_id="signed_volume",mode="SIGNED_VOLUME_PROXY";
  const at=x=>day+"T13:"+x+"Z",end=at("34:00"),sampled_at=at("34:05");
  const q={schema:"reviewed-flow-factor/1",purpose:"M3_FACTOR",complete:true,slot,symbol,day,opening_pin:"open",
    series_ref:"ticks",reviewer:"outside",verified_at:at("34:03")};
  const o={factor_id,method:"reviewed-tick-rule/1",slot,symbol,day,mode,proof:q,volume:15,raw:-5,minute:"m",series:"ticks",
    panel:"p",profile:"profile",reference:"checked",tape:"t",count:3,trades:2,anchor:"tick",valid_from:at("30:00"),
    anchor_at:at("31:59"),start:at("32:00"),last_at:at("33:22"),end,received_at:at("34:02"),provider_at:end,sampled_at};
  const features={instrument_id:symbol,target_session:day,slot_minutes:2,slot_end:end,feature_snapshot_id:"s",
    order_flow_quality_ref:"checked",received_at:sampled_at,available_at:sampled_at,ofi_mode:mode,
    factors:[{factor_id,effective_from:end,source_bar_end:end,value:{raw:-5,z:-.1,reference_ref:"ticks",transform:"WINSOR_Z"}}]};
  const r={symbol,slot,day,end,features,primary_flow:o,proof:{approved_refs:["checked"],opening_pin:"open",reviewer:"outside"},
    anchors:{equity:{bar_hash:"m"}},forecast:{ofi_mode:mode,feature_snapshot_id:"s",slot_end:end,issued_at:at("34:08"),
      contributions:[{factor_id,contribution_bps:-.2}]}};
  assert.ok(ctx.tradeReadings(r).body);
  for(const delta of [{count:2},{anchor_at:at("32:00")},{minute:"other"},{mode:"TRUE_OFI"},{raw:5},{series:"quoted"},
      {received_at:at("34:07")},{proof:{...q,schema:"reviewed-control/1"}}]){
    assert.ok(ctx.tradeReadings({...r,primary_flow:{...o,...delta}}).error);
  }
  assert.ok(ctx.tradeReadings({...r,primary_flow:null,ofi_control:o}).error);
  const oq={...o,method:"reviewed-best-quotes/1",mode:"TRUE_OFI",factor_id:"primary_ofi",
    updates:2,prior_quote:"p",last_quote:"l",prior_at:o.anchor_at};
  delete oq.trades;
  delete oq.volume;
  const quoteDay={primary_series:{profile:oq.profile,method:oq.method,factor_id:oq.factor_id,series_ref:oq.series}};
  const book={...r,primary_flow:oq,features:{...features,ofi_mode:oq.mode,
    factors:[{...features.factors[0],factor_id:oq.factor_id}]},
    forecast:{...r.forecast,ofi_mode:oq.mode,contributions:[{factor_id:oq.factor_id,contribution_bps:-.2}]}};
  assert.ok(ctx.tradeReadings(book,quoteDay).body);
  assert.ok(ctx.tradeReadings(book).error);
  for(const delta of [{prior_at:at("32:00")},{updates:3},{trades:2},{prior_quote:null},{series:"independent"},
     {proof:{...q,purpose:"CONTROL"}},{factor_id:"ofi"},{mode:"SIGNED_VOLUME_PROXY"},{method:"reviewed-tick-rule/1"}]){
    assert.ok(ctx.tradeReadings({...book,primary_flow:{...oq,...delta}},quoteDay).error);
  }
  assert.ok(ctx.tradeReadings({...book,primary_flow:null,ofi_control:oq},quoteDay).error);
});

test("a reversal is bound to the formation, next close, current use and signed evidence",()=>{
  const source=require("node:fs").readFileSync(require.resolve("../../web/results.js"),"utf8");
  const ctx={p:x=>x,box:(...x)=>x,table:(_,rows)=>rows,node:(_,x)=>x,details:(...x)=>x,
    hm:t=>new Date(t).toISOString().slice(11,19),num:x=>x,view:x=>x};
  vm.runInNewContext(source.slice(source.indexOf("function candleReadings("),source.indexOf("function momentumReadings(")),ctx);
  const day="2026-03-31",end=day+"T14:04:00Z",prior_card_id="card",stamp=day+"T14:02:00Z";
  const key="c2_confirmed_flag_hammer",method="reviewed-reversals/1";
  const d={reversal_profile:{method,decision:"S29",weak_scale:0.25,factors:[key],periods:[2]}};
  const o={method,key,symbol:"AA",day,prior_card_id,period:2,pattern:"hammer",phase:"confirmation",
    direction:1,multiplier:1,reset:0,formed_at:day+"T14:00:00Z",source_bar_end:stamp,effective_from:end,
    active:true,due:true,boundary:97.32,confirmation_close:97.5,history:"panel",original:"minute",prefix:"bars",reference:"proof"};
  const row={factor_id:key,value:{raw:true,centered:.51,transform:"CENTER_BINARY",reference_ref:"s"},
    source_bar_end:stamp,effective_from:end};
  const common={slot_end:end,prior_card_id,feature_snapshot_id:"f"};
  const forecast={...common,contributions:[{factor_id:key,contribution_bps:.51}]};
  const features={...common,instrument_id:"AA",target_session:day,slot_minutes:2,factors:[row]};
  const r={day,end,symbol:"AA",slot:16,features,forecast,proof:{approved_refs:["proof"]},reversals:{[key]:o}};
  const actual=ctx.reversalReadings(r,d);
  assert.equal(actual.body[0],"block used-reversals");
  assert.deepEqual(Array.from(actual.body[2][0]),["2 分钟 · 锤子","14:00:00","14:02:00","14:04:00","突破确认"]);
  assert.equal(ctx.candleReadings(r),null);
  for(const change of [{active:false},{formed_at:stamp},{symbol:"BB"},{multiplier:.25},{history:null},
      {confirmation_close:97.32},{direction:-1},{reference:"wrong"},{period:6},{reset:1},{pattern:"evening_star"}]){
    assert.match(ctx.reversalReadings({...r,reversals:{[key]:{...o,...change}}},d).error,/无法对应/);
  }
  assert.match(ctx.reversalReadings({...r,reversals:null},d).error,/无法对应/);
  assert.match(ctx.reversalReadings(r,{}).error,/无法对应/);
});

test("approved night separates a frozen proposal, unused days and the incumbent",()=>{
  const source=require("node:fs").readFileSync(require.resolve("../../web/results.js"),"utf8");
  const ctx={p:x=>x,box:(...x)=>({x,append(...y){this.x.push(...y)}}),node:(_,x)=>x,num:(x,n)=>x.toFixed(n),
    short:x=>x,local:x=>x,view:x=>x,details:x=>x};
  vm.runInNewContext(source.slice(source.indexOf("function candidatePanel("),source.indexOf("function shadowReview(")),ctx);
  const card={candidate_id:"gate_lookup",rule_key:"key",source:{verified_ref:"seen",work:"work",year:2025,chapter_or_page:"1"}};
  const state={status:"PENDING",registered_at:"now",series:"A",registered_model:"old",after_day:"2025-12-24",
    parameters:{gate_pseudocount:4},origin:{card_ref:"a",card},fresh_sessions:30,required:60,reasons:[]};
  const render=x=>ctx.candidatePanel({conditional_candidate:x},x=>x.join(","));
  assert.match(render(state).x.join("/"),/待检验.*30 \/ 60/);
  assert.match(render({...state,status:"REVIEW_REQUIRED"}),/无法核对/);
  const ready={...state,status:"REVIEW_REQUIRED",last_test:{common:60,sessions:60,through:state.after_day},
    submission:"id",comparison_ref:"approved-gate/1/id",table_ref:"t",fitted:252,valid_from:"2026-01-05"};
  assert.match(render(ready).x.join("/"),/待独立复核.*送审包 id/);
  assert.match(render({...ready,comparison_ref:"trial"}),/无法核对/);
  assert.match(render({...ready,status:"REJECTED"}).x.join("/"),/未通过/);
  ctx.table=(_,rows)=>rows.map(r=>r.join("|")).join("/");
  const comparison=(x,checks)=>ctx.candidatePanel({conditional_candidate:x,trials:{gate_lookup:{comparisons:checks}}},r=>r.join(",")).x.join("/");
  const ok={paired_sessions:60,status:"MEASURED",mean:6.3,t:3,passed:true};
  const result=comparison(ready,{net:ok,net_increment:ok,ofi:{...ok,t:1,passed:false},zero:ok});
  assert.match(result,/净额\|60\|6\.30000\|基点/);
  assert.match(result,/独立盘口\|60\|6\.30000\|对数得分差\|1\.000\|未通过/);
  const waiting={...ready,status:"WAITING",last_test:{...ready.last_test,common:0},reasons:["ZERO_S34_SHORT"]};
  const none=comparison(waiting,{net:{...ok,paired_sessions:59},zero:{status:"UNAVAILABLE",mean:null,paired_sessions:0}});
  assert.match(none,/零收益样本不足/);
  assert.match(none,/零收益\|0\|—\|对数得分差\|—\|未测/);
  assert.doesNotMatch(none,/未通过|S34_SHORT/);
  assert.match(render({...ready,status:"WITHDRAWN"}).x.join("/"),/仅历史/);
});

test("the conditional gate shows the approved multiplier and rejects inconsistent priors",()=>{
  const source=require("node:fs").readFileSync(require.resolve("../../web/results.js"),"utf8");
  const ctx={p:x=>x,box:(...x)=>x.join("|"),node:(_,x)=>x,num:(x,n)=>x.toFixed(n),
    pct:(x,n)=>(100*x).toFixed(n)+"%",details:x=>x,view:x=>x};
  vm.runInNewContext(source.slice(source.indexOf("function conditionalReading("),source.indexOf("function verifiedIssue(")),ctx);
  const table={trend_strong:1.5,extreme_trend_strong:1.5*.8,event:.6};
  const d={prior:{q_sigma:.9,prior_card_id:"p"},conditional:{table,grant:{
    mode:"LOOKUP",table_version:"conditional-lookup/1",table_ref:"t",validation_ref:"v"}}};
  const f={prior_card_id:"p",g:1.5*.8,g_branch:"extreme_trend_strong"};
  assert.match(ctx.conditionalReading(f,d,false).body,/高波动[\s\S]*1\.200000/);
  assert.match(ctx.conditionalReading(f,d,true).body,/只用漂移/);
  assert.match(ctx.conditionalReading({...f,g:.6,g_branch:"event"},d).body,/事件优先/);
  assert.equal(ctx.conditionalReading(f,{}),null);
  for(const change of [{g:1},{g:1.5,g_branch:"trend_strong"},{g_branch:"extreme"},{g_branch:8},{prior_card_id:"x"}]){
    assert.ok(ctx.conditionalReading({...f,...change},d).error);
  }
  assert.ok(ctx.conditionalReading(f,{...d,prior:{...d.prior,q_sigma:.89}}).error);
});

test("the historical slot binds the seven-second decision and the first issue separately",()=>{
  const source=require("node:fs").readFileSync(require.resolve("../../web/results.js"),"utf8");
  const ctx={p:x=>x,box:(...x)=>({x,append(){}}),table:(_,rows)=>rows,node:(_,x)=>x,details:(...x)=>x,
    hm:t=>new Date(t).toISOString().slice(11,19),num:x=>x,view:x=>x,short:x=>x,local:x=>x,shadowReasons:{},tr:x=>x};
  const part=(a,b)=>source.slice(source.indexOf("function "+a+"("),source.indexOf("function "+b+"("));
  vm.runInNewContext(part("flowSelection","verifiedIssue")+part("firstUse","approvedResult"),ctx);
  const day="2026-03-31",t=s=>day+"T13:34:0"+s+"Z",prior="card",base={day,symbol:"AA",slot:1};
  const policy={method:"quote-first/1",deadline_ms:7000,digest:"paired",primary:"book",proxy:"trades",review_ref:"approved"};
  const quote="primary_ofi",proxy="signed_volume";
  const q={...base,policy:policy.digest,minute:"bar",arrival:t(2),flow_review:t(3),approved:t(5),
    witness:"proof",binding:"p",payload:"source",series:"series",at:t(7),branch:proxy,model:policy.proxy};
  const c={...base,method:policy.method,at:t("7.100000"),gate:t(7),branch:proxy,degraded:true,prior,model:policy.proxy,
    policy:policy.digest,qualified:{[quote]:null,[proxy]:q},gaps:{[quote]:"missing"}};
  const issue={...base,end:t(0),at:t(9),input_cutoff:t(8),flow_choice:c,proof:{payload:q.payload,verified_at:q.approved},
   forecast:{kind:"PREDICTION",issued_at:t(9),prior_card_id:prior,ofi_mode:"SIGNED_VOLUME_PROXY"},
   primary_flow:{minute:q.minute,series:q.series,received_at:t(2),proof:{verified_at:t(3)},mode:"SIGNED_VOLUME_PROXY",factor_id:proxy}};
  const d={flow_policy:policy,model_digest:policy.proxy,prior:{prior_card_id:prior}};
  assert.ok(ctx.flowSelection(issue,d).body);
  const pair={...q,branch:quote,model:policy.primary};
  for(const change of [{qualified:{...c.qualified,[quote]:pair},gaps:{}},{qualified:{...c.qualified,[proxy]:{...q,at:t("7.000001")}}},
    {policy:"other"},{degraded:false},{model:policy.primary},{gate:t(6)},{at:t("8.000001")},{prior:"another"},
    {qualified:{...c.qualified,[proxy]:{...q,arrival:t(1)}}},{qualified:{...c.qualified,[proxy]:{...q,flow_review:t(4)}}}]){
    assert.ok(ctx.flowSelection({...issue,flow_choice:{...c,...change}},d).error);
  }
  const expired={...pair,at:t(6),valid_until:t(7),factor_pin:"primary",panel_pin:"history"};
  const veto={...c,excluded:{[quote]:expired},gaps:{[quote]:"R09_GATE_EXPIRED"}};
  assert.ok(ctx.flowSelection({...issue,flow_choice:veto},d).body);
  assert.ok(ctx.flowSelection({...issue,flow_choice:{...veto,at:t(7),gaps:{[quote]:"R09_GATE_WITHDRAWN"},
    excluded:{[quote]:{...expired,valid_until:t(9)}}}},d).body);
  for(const change of [{gaps:{}},{gaps:{[quote]:"R09_GATE_UNCERTAIN"}},{excluded:{[proxy]:expired}},
    {excluded:{[quote]:{...expired,valid_until:t("7.000001")}}},
    {qualified:{[quote]:null,[proxy]:{...q,valid_until:t(7),factor_pin:"f",panel_pin:"p"}}}]){
    assert.ok(ctx.flowSelection({...issue,flow_choice:{...veto,...change}},d).error);
  }
  assert.ok(ctx.flowSelection({...issue,flow_choice:null},d).error);
  const first={slot:0,model_used:"WARMUP_DRIFT",flow_branch:null,end:t(0),model_digest:"book",forecast_id:"first",
    prior_card_id:prior,flow_policy_ref:policy.digest};
  const x={slot:1,daily:d,first_issue:first,uses:2,first:first.end};
  assert.ok(ctx.firstUse(x));
  for(const change of [{flow_branch:proxy},{model_digest:"trades"},{flow_policy_ref:"new"},{prior_card_id:"other"}]){
    assert.throws(()=>ctx.firstUse({...x,first_issue:{...first,...change}}));
  }
  const active={...first,slot:1,flow_branch:proxy,model_digest:"trades",model_used:"VALIDATED"};
  assert.ok(ctx.firstUse({...x,daily:{...d,model_digest:"book"},first_issue:active}));
  assert.throws(()=>ctx.firstUse({...x,first_issue:{...active,model_digest:"book"}}));
});

test("a reviewed gate load and its first eligible use require the same branch, card, table and time",()=>{
  const source=require("node:fs").readFileSync(require.resolve("../../web/results.js"),"utf8");
  const ctx={p:x=>x,box:(...x)=>({x,append(...y){this.x.push(...y)}}),node:(_,x)=>x,num:(x,n)=>x.toFixed(n),
    short:x=>x,local:x=>x,view:x=>x,details:x=>x,button:x=>x};
  vm.runInNewContext(source.slice(source.indexOf("function gateUse("),source.indexOf("function candidatePanel(")),ctx);
  const a={submission:"id",origin:"o",comparison_ref:"approved-gate/1/id",table_ref:"t",prior_card_id:"p",model_digest:"m",
    training:"tr",model_review:"review",day:"2026-03-31",opening_pin:"pin",submitted_at:"2026-03-28T03:59:00Z",
    fit_at:"2026-03-31T09:00:00Z",reviewed_at:"2026-03-31T12:30:00Z",approved_at:"2026-03-31T12:45:00Z",
    loaded_at:"2026-03-31T13:00:00Z",first:null};
  const f={model_used:"VALIDATED",slot:1,prior_card_id:"p",model_digest:"m",forecast_id:"x",submission:"id",table_ref:"t",
    g:.8,g_branch:"range_bound",end:"2026-03-31T13:34:00Z",issued_at:"2026-03-31T13:34:08Z"};
  const show=(r,opts={})=>ctx.gateUse(r,{submission:"id",prior:"p",until:"2026-03-31T13:34:08Z",...opts});
  assert.match(show(a).x.join("/"),/尚无适用预测/);
  assert.match(show({...a,first:f}).x.join("/"),/实际采用.*0.800000.*查看首次/);
  for(const changed of [{model_digest:"m2"},{model_used:"WARMUP_DRIFT"},{table_ref:"v2"},{prior_card_id:"new"},
      {issued_at:"2026-03-31T13:34:09Z"},{submission:"other"}]){
    assert.match(show({...a,first:{...f,...changed}}),/无法/);
  }
  assert.match(show(a,{tableRef:"other"}),/无法/);
});

test("four independent denominators and missing controls stay visible",()=>{
  const src=require("node:fs").readFileSync(require.resolve("../../web/results.js"),"utf8");
  const same=value=>value??"—",list=(...args)=>args;
  const cx={box:list,panel:list,table:list,p:list,details:list,pct:same,short:same,local:same,num:same,bp:same};
  vm.runInNewContext(src,cx);
  const empty={days:0,n:0,delta:null,se:null};
  const day={planned:10,issued:9,labeled:8,paired:7,model:{n:8},pairs:{},common_deltas:{}};
  const minute={...day,planned:194,issued:3,labeled:2,model:{n:1},paired:0,pairs:{ofi:empty},common_deltas:{ofi:empty},slices:{},warmup:1,warmup_labeled:1};
  const data={daily:[],close:day,up:day,heat:{...day,issued:0,labeled:0,model:{n:0},paired:0},six_minutes:minute};
  let text=cx.accuracyPanel({accuracy:data}).flat(Infinity).join(" ");
  assert.match(text,/次日放量 10 0 0 0 0/);
  assert.match(text,/未来六分钟 194 3 2 1 0/);
  assert.match(text,/没有共同样本/);
  assert.match(text,/真实订单流 0 0 — —/);
  assert.doesNotMatch(cx.accuracyPanel({accuracy:data,initialization:{price_study:{}}}).flat(Infinity).join(" "),/未来六分钟 194/);
  assert.doesNotMatch(cx.accuracyPanel({}).join(" "),/次日收盘/);
  assert.doesNotMatch(text,/残差候选/);
  day.residual_comparison={planned:10,issued:3,labeled:2,model:{hits:1,votes:2},version:"day-residual/1",
    probability:{model:{n:2,brier:.24},pairs:{original:{n:2,days:2,delta:.01,se:.002}}}};
  minute.residual_comparison={...day.residual_comparison,version:"SV133-R1",gated:0};
  const changed=cx.accuracyPanel({accuracy:data}).flat(Infinity).join(" ");
  assert.match(changed,/启用门控格数/);
  assert.match(changed,/六分钟 SV133-R1 10 3 2 1 \/ 2 2 0.24 0/);
  assert.match(changed,/次日 day-residual\/1 10 3 2 1 \/ 2 2 0.24/);
  assert.match(changed,/次日 原模型 2 2 0.01 0.002/);
  const paired={planned:10,original_issued:4,previous_issued:4,issued:2,labeled:1,votes:1,
    hits:{model:1,residual:0,alternative:1},always_down:0,probability_n:1,brier:{model:.2,residual:.3,alternative:.1}};
  minute.window_comparison={...paired,version:"SV136-W6",gated:0,flat:0,neutral:0,probability_days:1,
    days:[{...paired,day:"2026-11-27",gaps:{SHORT_WINDOW:2}}]};
  const joined=cx.accuracyPanel({accuracy:data}).flat(Infinity).join(" ");
  assert.match(joined,/SV136-W6.*4 \/ 4 \/ 2.*1 \/ 0 \/ 1.*0\.2 \/ 0\.3 \/ 0\.1/);
  assert.match(joined,/闭合历史不足六分钟 2/);
  data.daily=[{day:"2026-11-27",gap:"CLOSE_ANCHOR_MISMATCH",actual_price:678.90}];
  const revised=cx.accuracyPanel({accuracy:data}).flat(Infinity).join(" ");
  assert.match(revised,/前收不一致，未计分/);
  assert.doesNotMatch(revised,/678.9/);
});
test("residual receipts are scoped to the prior, decision time, horizon and research mode",()=>{
  const src=require("node:fs").readFileSync(require.resolve("../../web/results.js"),"utf8");
  const same=value=>value??"—",list=(...args)=>args;
  const cx={box:list,p:list,details:list,table:list,local:same,pct:same,num:same,bp:same,money:same};
  vm.runInNewContext(src,cx);
  const point={available:true,mean_bps:2,p_up:.62,sigma_bps:5};
  const row={card_version:"A",mode:"replay",slot:0,issued_at:"tick",points:[{target:"six_minutes",actual_bps:null,model:point}],
    residual_comparison:{forecast:point,issued_at:"tick",risk:"unknown",phase:"open",fraction:.0625,card_version:"A",version:"SV133-R1"}};
  const text=r=>cx.residualComparison(r).flat(Infinity).join(" ");
  assert.match(text(row),/未来六分钟残差候选.*SV133-R1.*波动分位未知/);
  for(const change of [{mode:"local"},{slot:null},{issued_at:"late"},{card_version:"B"}])
    assert.doesNotMatch(text({...row,...change}),/SV133/);
  const day={...row,slot:null,points:[{target:"close",actual_bps:3,model:point}],
    residual_comparison:{...row.residual_comparison,version:"day-residual\/1",event:"missing_or_partial",price:12,damping:1}};
  assert.match(text(day),/次日收盘残差候选.*事件材料不完整.*候选收盘价 12/);
  const scored={...point,error_bps:678,hit:true,log_score:345};
  const mature={...day,points:[{target:"close",actual_bps:789,model:scored}],
    residual_comparison:{...day.residual_comparison,forecast:scored}};
  assert.match(text(mature),/789 678 命中 345/);
  const mismatch=text({...mature,close_gap:"CLOSE_ANCHOR_MISMATCH"});
  assert.match(mismatch,/候选收盘价 12.*前收不一致.*原预测.*残差候选/);
  assert.doesNotMatch(mismatch,/789|678|命中|345/);
});
test("new trials need the same activation, time, six closed minutes and label scope",()=>{
  const src=require("node:fs").readFileSync(require.resolve("../../web/results.js"),"utf8");
  const same=value=>value??"—",list=(...args)=>args;
  const cx={box:list,p:list,details:list,table:list,local:same,hm:same,pct:same,num:same,bp:same,money:same};
  vm.runInNewContext(src,cx);
  const start="2026-11-27T09:36:00-05:00",end="2026-11-27T09:42:00-05:00";
  const point={available:true,mean_bps:2,p_up:.62,sigma_bps:5,hit:true,error_bps:987};
  const alt={forecast:{...point,method:"window",p_up:.611},version:"SV136-W6",issued_at:"tick",card_version:"A",
    window_start:"2026-11-27T09:30:00-05:00",window_end:start,horizon_end:end,window_bps:4,slots:3};
  const r={slot:2,mode:"fixture",issued_at:"tick",start,end,card_version:"A",
    points:[{target:"six_minutes",actual_bps:null,model:point}]};
  const x={forecast:point,issued_at:"tick",card_version:"A",version:"SV133-R1",phase:"open",risk:"unknown"};
  const text=(a,info=r,prior=x)=>cx.residualComparison({...info,residual_comparison:{...prior,alternative:a}}).flat(Infinity).join(" ");
  assert.match(text(alt),/SV136-W6.*六分钟均值.*0\.611/);
  assert.doesNotMatch(text(alt),/987|命中/);
  for(const change of [{card_version:"B"},{issued_at:"late"},{window_start:start},{horizon_end:start},{window_end:end}])
    assert.doesNotMatch(text({...alt,...change}),/SV136-W6|0\.611/);
  assert.match(text({...alt,gap:"SHORT_WINDOW",forecast:null}),/闭合历史不足六分钟/);
  const daily={...r,slot:null,activated_at:"tick",points:[{target:"close",actual_bps:1,model:point}]};
  const next={...alt,version:"day-segments/1",event:"missing_or_partial",forecast:{...alt.forecast,method:"segments"}};
  const first={...x,version:"day-residual/1",event:next.event};
  assert.match(text(next,daily,first),/事件材料不完整.*分时段收缩.*0\.611.*987/);
  assert.doesNotMatch(text(next,{...daily,close_gap:"CLOSE_ANCHOR_MISMATCH"},first),/987|命中/);
  assert.doesNotMatch(text(next,{...daily,activated_at:"later"},first),/0\.611/);
  assert.doesNotMatch(text(next,{...daily,mode:"local"},first),/0\.611/);
});
test("a day poll refreshes the active issue and withdraws it or its cost at the actual deadline",()=>{
  for(const edge of ["prediction","cost"]){
    const d={mode:"local",selection:{symbol:"AAA"},day:"2026-11-27",as_of:"2026-11-27T09:30:00-05:00",
      market:{phase:"during",refresh_at:"2026-11-27T13:00:00-05:00"}};
    let now=Date.parse(d.as_of),cleared=0,reloaded=0;
    const ctx=vm.createContext({page:"day",mode:"",state:d,reading:0,lastSeen:now,
      Date:class extends Date{static now(){return now;}},
      refreshTrial(){ctx.lastSeen=now;return false;},resetPast(){},forgetPoint(){},
      screen(){cleared++;},empty(){},reload(){reloaded++;}});
    vm.runInContext(code.slice(code.indexOf("function dayFresh("),code.indexOf("function refreshTrial("))+
      code.slice(code.indexOf("function checkClock("),code.indexOf("function companySelection(")),ctx);
    const before=ctx.frontVersion(d);
    d.as_of="2026-11-27T09:32:08-05:00";
    d.live={valid:true,prediction:{expires_at:"2026-11-27T09:34:00-05:00"}};
    const issued=ctx.frontVersion(d);
    assert.notEqual(issued,before);
    if(edge==="cost"){
      d.live.quality={cost_receipt:{valid_until:"2026-11-27T09:33:10-05:00"}};
      assert.notEqual(issued,ctx.frontVersion(d));
    }
    now=Date.parse(d.live.quality?.cost_receipt.valid_until||d.live.prediction.expires_at)-1;
    assert.equal(ctx.checkClock(),false);
    now++;
    assert.equal(ctx.checkClock(),true);
    assert.deepEqual([cleared,reloaded],[1,1]);
  }
});
test("a late desk and rebuilding the daily canvas cannot restore a denied display sale",async()=>{
  const tape=require("node:fs").readFileSync(require.resolve("../../web/day-tape.js"),"utf8");
  for(const status of [403,409,200]){
    const nodes={},timers=[];
    const createElement=()=>({replaceChildren(){}});
    const document={hidden:false,createElement,getElementById:id=>nodes[id]??=createElement()};
    const day="2026-11-27",time=s=>day+"T09:34:"+s+"-05:00";
    const d={token:"a",selection_revision:"v1",mode:"fixture",service:{day_tape:true}};
    const quote={state:"trade",poll:true,price:75.5,sequence:3,source:"fixture",
      observed:time("07"),received:time("08"),until:time("22")};
    const chart={opening:day+"T09:30:00-05:00",closing:day+"T13:00:00-05:00",day,
      cutoff:time("08"),symbol:"AAA",phase:"during",today:quote,daily:{prices:[]}};
    const ctx={window:{},document,DayCanvas:{mount:()=>({update(){},destroy(){}})},AbortController,
      setTimeout(fn,ms){timers.push({fn,ms});return timers.length},clearTimeout(){},
      fetch:async()=>({status,ok:status===200,json:async()=>({day,mode:d.mode,symbol:"AAA",as_of:time("09"),
        selection_revision:d.selection_revision,quote:{state:"permission"}})})};
    vm.runInNewContext(tape,ctx);
    const sale=ctx.window.DayTape,mount=()=>sale.mount({price:x=>x??"—",duration:String,dateTime:String});
    const view=mount(),held={...chart,cutoff:time("10")};
    sale.bind(chart,sale.begin());view.show(d,chart);
    assert.equal(nodes.lastPrice.textContent,75.5);
    sale.bind(held,sale.begin());
    timers.find(t=>t.ms===1000).fn();
    await flush();
    assert.equal(nodes.lastPrice.textContent,"—");
    view.show(d,held);
    assert.equal(nodes.lastPrice.textContent,"—");
    view.destroy();
    const remounted=mount();
    remounted.show(d,chart);
    assert.equal(nodes.lastPrice.textContent,"—");
    const renewed={...held,cutoff:time("11")};
    sale.bind(renewed,sale.begin());
    remounted.show(d,renewed);
    assert.equal(nodes.lastPrice.textContent,status===200?75.5:"—");
    remounted.show({...d,selection_revision:"v2"},renewed);
    assert.equal(nodes.lastPrice.textContent,75.5);
  }
});

test("one issued slot binds the clock, selection, verified digest, window and daily card",()=>{
  let now=Date.parse("2026-11-27T09:36:09-05:00");
  const ctx=vm.createContext({page:"day",study:()=>null,separateDayTrial:()=>null,tr:x=>x,
    Date:class extends Date{static now(){return now;}}});
  vm.runInContext(code.slice(code.indexOf("function currentLocal("),code.indexOf("function dayFresh("))+
      code.slice(code.indexOf("function boardContext("),code.indexOf("function showBoard(")),ctx);
  const day="2026-11-27",symbol="AAA",slot=2,end=day+"T09:36:00-05:00",at=day+"T09:36:08-05:00";
  const prediction={day,slot,slot_end:end,issued_at:at,horizon_end:day+"T09:42:00-05:00",expires_at:day+"T09:38:00-05:00",
    digest:"receipt",model_version:"frozen",card_version:"prior",mean_bps:-.2,p_up:.49};
  const issue={day,symbol,slot,at,end,valid:true,prediction};
  const slot_status={day,symbol,slot,state:"ISSUED",end,issue_ref:prediction.digest,next_due:day+"T09:38:08-05:00"};
  const d={mode:"local",day,as_of:at,selection:{symbol},activated:true,chart:{phase:"during"},
    card:{target:day,symbol,version:"prior"},live:issue,slot_status};
  assert.equal(ctx.boardContext(d).prediction,prediction);
  for(const alt of [{slot:1},{symbol:"ZZZ"},{issue_ref:null},{issue_ref:"old"},{state:"STOPPED"},{day:"2026-11-25"}])
    assert.equal(ctx.boardContext({...d,slot_status:{...slot_status,...alt}}).prediction,null);
  for(const alt of [{card_version:"old"},{horizon_end:end},{issued_at:end},{model_version:null}])
    assert.equal(ctx.boardContext({...d,live:{...issue,prediction:{...prediction,...alt}}}).prediction,null);
  assert.equal(ctx.boardContext({...d,selection:{symbol:"ZZZ"}}).prediction,null);
  now=Date.parse(prediction.expires_at);
  assert.equal(ctx.boardContext(d).prediction,null);
});

test("both panels retire the last slot on the selected cadence even on an early close",()=>{
  const day="2026-11-27",symbol="AAA",end=day+"T12:54:00-05:00";
  let now=Date.parse(end);
  const ctx=vm.createContext({page:"live",mode:"",study:()=>null,separateDayTrial:()=>null,tr:x=>x,
    Date:class extends Date{static now(){return now;}},previousIssue:()=>null,hm:x=>x,window:{},
    panel:t=>({lines:[t],classList:{add(){}},append(x){this.lines.push(x);}}),p:x=>x,gaps:x=>x});
  const part=(a,b)=>code.slice(code.indexOf(a),code.indexOf(b));
  vm.runInContext(part("function currentLocal(","function dayFresh(")+part("function boardContext(","function showBoard(")+
    part("function slotMessage(","function minuteText("),ctx);
  const selection={symbol,minutes:2},status={symbol,slot:101,day,end,state:"STOPPED",next_end:null,next_due:null};
  const live={day,symbol,slot:101,end,at:day+"T12:54:08-05:00",prediction:{status:"NO_PREDICTION",gaps:["MARKET_NO_MINUTES"]}};
  const d={mode:"local",day,selection,slot_status:status,market:{phase:"during"},live};
  const line=()=>ctx.slotNotice(d,selection,live.prediction).lines.join(" ");
  now=Date.parse(end)+119999;
  assert.match(ctx.boardContext(d).reason,/本格停报/);assert.doesNotMatch(line(),/已结束/);
  now++;
  assert.match(ctx.boardContext(d).reason,/当日预测窗口已结束.*仅结算.*末格停报.*MARKET_NO_MINUTES/);
  assert.match(line(),/当日预测窗口已结束.*只结算到期结果/);
  assert.equal(ctx.boardContext(d).prediction,null);
  for(const patch of [{mode:"replay"},{chart:{historical:true}},{selection:{symbol,minutes:3}},
    {slot_status:{...status,next_due:day+"T12:56:08-05:00"}},{slot_status:{...status,symbol:"ZZZ"}}]){
    assert.doesNotMatch(ctx.boardContext({...d,...patch}).reason,/当日预测窗口已结束/);
  }
  assert.match(ctx.boardContext({...d,market:{phase:"after"}}).reason,/已收盘/);
  for(const state of ["FAULT","NO_RECEIPT"]){
    const message=ctx.boardContext({...d,slot_status:{...status,state}}).reason;
    assert.match(message,/末格.*运行记录/);assert.doesNotMatch(message,/MARKET_NO_MINUTES/);
  }
  const expired={...live,prediction:{mean_bps:.2,expires_at:day+"T12:56:00-05:00"}};
  const past={...d,live:expired,slot_status:{...status,state:"ISSUED"}};
  assert.match(ctx.boardContext(past).reason,/末格记录请在历史区查阅/);
  assert.doesNotMatch(ctx.slotNotice(past,selection,expired.prediction).lines.join(" "),/等待下一格/);
});

test("a visible desk reads the existing slot at its due time and retires old selections",()=>{
  const now=Date.parse("2026-11-27T09:36:04-05:00");
  let timer=null, n=0;
  const ctx=vm.createContext({mode:"",epoch:7,reading:0,postingRefresh:false,
    location:{hash:"#day"},document:{hidden:false},Date:{now:()=>now,parse:Date.parse},
    clearTimeout(){timer=null;},setTimeout(fn,delay){timer={fn,delay};return 9;},
    reload(quiet){assert(quiet);n++}});
  vm.runInContext(code.slice(code.indexOf("let nextSlotTimer;"),code.indexOf("function boardContext(")),ctx);
  const d={mode:"local",chart:{phase:"during"},selection:{symbol:"AAA"},
    slot_status:{symbol:"AAA",state:"ISSUED",next_due:"2026-11-27T09:36:08-05:00"}};
  ctx.armNextSlot(d);
  assert.equal(timer.delay,4180);
  timer.fn();assert.equal(n,1);
  ctx.epoch++;timer.fn();assert.equal(n,1);
  ctx.armNextSlot({...d,slot_status:{symbol:"AAA",state:"PROCESSING"}});
  assert.equal(timer.delay,550);
  ctx.reading=9;timer.fn();assert.equal(n,1);
  ctx.reading=0;ctx.document.hidden=true;timer.fn();assert.equal(n,1);
  for(const v of [{run:"replay"},{mode:"fixture"},{selection:{symbol:"BBB"}},
    {chart:{phase:"after"}},{chart:{phase:"during",historical:true}},{slot_status:null}]){
    ctx.armNextSlot({...d,...v});assert.equal(timer,null);
  }
});

test("sealed reports preserve the simulated clock when selected automatically and switching targets",async()=>{
  const model={n:3,bins:[]},group={model,paired:{}};
  const bar={sources:[{symbol:"AAA",kind:"minute",digest:"v",received:"later"}]};
  const report={run:"only",initialization:{bar_study:bar},counts:{sessions:1,planned:102,issued:6,labeled:3},days:[],intraday:group,close:group,six_minutes:group};
  const body={rows:[],replaceChildren(...r){this.rows=r},prepend(x){this.rows.unshift(x)}};
  let selector;
  const pass=x=>x, empty=()=>{}, join=(...x)=>x.flat(10).join(" ");
  const ctx={body,URLSearchParams,AbortSignal,fetch:async()=>({ok:true,json:async()=>({report})}),
    screen:x=>body.replaceChildren(x),selectOptions:empty,node:()=>selector={setAttribute:empty},empty:pass,
    tr:pass,metric:"six_minutes",num:pass,pct:pass,bp:pass,ret:pass,short:pass,local:pass,
    button:pass,box:join,p:pass,stats:join,details:join,title:join,table:join,view:empty,panel:join,gaps:empty,accuracyPanel:empty};
  vm.runInNewContext(code.slice(code.indexOf("function assessment("),code.indexOf("function forwardView("))+
    code.slice(code.indexOf("async function soleStudy("),code.indexOf("async function reload(")),ctx);
  for(const d of [{runs:["only"]},{report}]){
    await ctx.soleStudy(d);ctx.assessment(d);
    assert.match(body.rows.join(""),/闭合后 1 秒模拟可见，实际收件较晚/);
    selector.value="close";selector.onchange();
    assert.match(body.rows.join(""),/闭合后 1 秒模拟可见，实际收件较晚/);
  }
  const wrong={runs:["only","two"],archived_default:true};
  await ctx.soleStudy(wrong);
  assert.equal(wrong.report_error,"REPORT_UNVERIFIED");
  assert.equal(wrong.report,undefined);
});

test("archived historical inputs wait for an explicit read and stale replies cannot restore them",async()=>{
  const source=require("node:fs").readFileSync(require.resolve("../../web/results.js"),"utf8");
  const calls=[],buttons=[],blocks=[];
  const make=()=>{const node={children:[],append(...items){this.children.push(...items);},
    replaceChildren(...items){this.children=items;}};blocks.push(node);return node;};
  const ctx=vm.createContext({URLSearchParams,AbortController,AbortSignal,clearTimeout,box:make,p:v=>v,panel:make,
    button:(label,fire)=>{buttons.push([label,fire]);return label;},
    fetch:(url,opt)=>new Promise(resolve=>calls.push({url,opt,resolve}))});
  vm.runInContext(source.slice(source.indexOf("const pointKey="),source.indexOf("const localChoices=")),ctx);
  const first=ctx.historyPoint(null,true);
  assert.equal(ctx.historyPoint(null,true),first);
  assert.equal(calls.length,0);
  assert.equal(buttons[0][0],"取回历史样本");
  const pending=buttons[0][1]();
  assert.equal(calls.length,1);
  assert.equal(calls[0].url,"/api/history-point?");
  ctx.forgetPoint(true);
  assert.ok(calls[0].opt.signal.aborted);
  const second=ctx.historyPoint(null,true);
  assert.notEqual(second,first);
  calls[0].resolve({ok:false});
  await pending;
  assert.equal(calls.length,1);
  assert.equal(buttons.length,2);
  assert.equal(blocks[2].children.at(-1),"取回历史样本");
});

test("daily can open a company's named study without a default report and never auto-selects a different stock",()=>{
  const replay=require("node:fs").readFileSync(require.resolve("../../web/replay-dialog.js"),"utf8");
  const section=code.slice(code.indexOf("function daily(d)"),code.indexOf("function draw("));
  const noop=()=>null;
  let screen=[],calls=0;
  const ctx=vm.createContext({
    mode:"",pendingView:d=>d,study:noop,priorDrafts:noop,shadowArea:noop,studyPanel:noop,journalPicker:noop,
    title:noop,empty:noop,dailyEvidence:noop,eventLedger:noop,p:noop,selectOptions:noop,screen:s=>{screen=s.nodes;},
    fetch:()=>{calls++;},node:()=>({setAttribute(){}}),button:label=>label,
    box:()=>({nodes:[],append(...items){this.nodes.push(...items);}})
  });
  vm.runInContext(replay.slice(replay.indexOf("function companyDays("))+section,ctx);
  const d={mode:"local",selection:{symbol:"AAA"},day:"2026-01-14",research:{},
    studies:[{symbol:"AAA",run:"example",last:"2026-01-12",bar_study:true}]};
  const text=()=>JSON.stringify(screen);
  ctx.daily(d);
  assert.match(text(),/按日期核对 AAA 的结果/);
  ctx.daily({...d,selection:{symbol:"BBB"},archived_default:true});
  assert.doesNotMatch(text(),/按日期核对/);
  ctx.daily({...d,studies:[]});
  assert.doesNotMatch(text(),/按日期核对/);
  assert.equal(calls,0);
});

test("a legacy Friday prior and an independent day forecast stay separate until preparation",()=>{
  const ctx=vm.createContext({page:"live"});
  const slice=(first,last)=>code.slice(code.indexOf(first),code.indexOf(last));
  vm.runInContext(slice("function study(","function marketBlock(")+slice("function boardContext(","function showBoard("),ctx);
  const day="2026-01-11",target="2026-01-12";
  const card={symbol:"AAA",target,version:"older",sigma_day:90,mu_close:8,implied_close:41,
    at:"2026-01-09T23:59:00-05:00"};
  const draft={...card,version:"fresh",mu_close:6,implied_close:40.9,at:day+"T04:10:00-05:00",window_end:"2026-01-09",
    day_slot:{target,through:"2026-01-09",parameters:{ref:"preset"},status:"ready",p_up:.527,
      heat:{status:"ready",probability:.14},contribution_bps:-2}};
  const d={mode:"local",market:{next_market:target,phase:"closed"},day,as_of:day+"T06:00:00-05:00",
    selection:{symbol:"AAA"},prepared:{target,revision:"friday",card,holds:[]},provisional:draft};
  const original=JSON.stringify(d);
  const board=ctx.boardContext(d);
  assert.equal(board.card,card);
  assert.equal(board.label,"周五预估");
  assert.equal(board.trial,draft);
  assert.equal(board.prediction,null);
  assert.equal(JSON.stringify(d),original);
  for(const fields of [{at:day+"T06:00:01-05:00"},{at:card.at},{symbol:"BBB"},
      {day_slot:{...draft.day_slot,through:target}},{day_slot:{...draft.day_slot,target:"2026-01-13"}}]){
    const unsafe={...d,provisional:{...draft,...fields},provisional_basis:{id:"private"}};
    const safe=ctx.pendingView(unsafe);
    assert.equal(safe.provisional,null);
    assert.equal(safe.provisional_basis,null);
    assert.equal(ctx.study(safe).card,card);
  }
  for(const patch of [{mode:"replay"},{mode:"fixture"},{run:"old"},{selection:{symbol:"BBB"}},
    {market:{...d.market,phase:"during"}},{provisional_holds:["PRIOR_INPUTS_UNAVAILABLE"]},
    {prepared:{...d.prepared,holds:["INACTIVE_MEMBER"]}},
    {prepared:{...d.prepared,revision:"v2"}},{prepared:{...d.prepared,card:{...card,day_slot:draft.day_slot}}},
    ...[{target:day},{at:day+"T07:00:00-05:00"},{at:card.at},{version:card.version},{symbol:"BBB"},
      {day_slot:null},{day_slot:{...draft.day_slot,target:day}},{day_slot:{...draft.day_slot,status:"lagged"}}]
    .map(fields=>({provisional:{...draft,...fields}}))]){
    assert.equal(ctx.boardContext({...d,...patch}).trial,null,JSON.stringify(patch));
  }
  const only=ctx.boardContext({...d,prepared:null});
  assert.equal(only.card,draft);
  assert.equal(only.trial,null);
});

test("a ready service cannot acknowledge a pending preview or a different stock",()=>{
  const calls=[],nodes={refresh:{},settings:{}},notes=[];
  const ctx={page:"day",mode:"", $:k=>nodes[k],message:x=>notes.push(x),updateTimer:0,reload(){},
    clearTimeout(){},setTimeout(fn,ms){calls.push(ms);return calls.length;}};
  vm.runInNewContext(code.slice(code.indexOf("let awaitingRefresh="),code.indexOf("function priceStudyLine(")),ctx);
  const at="2026-11-27T09:36:00-05:00",d={selection_revision:"r2",mode:"local",selection:{symbol:"BBB"},
    service:{status:"ready",refreshed_at:at},research:{updates_pending:true}};
  ctx.trackRefresh({requested_at:at,selection_revision:"r2"},"");
  ctx.progressRefresh(d);
  assert.equal(nodes.refresh.disabled,true);
  ctx.progressRefresh({...d,research:{symbol:"AAA",at}});
  assert.deepEqual(calls,[100,200]);
  assert.equal(nodes.refresh.disabled,true);
  ctx.progressRefresh({...d,research:{symbol:"BBB",at}});
  assert.equal(nodes.refresh.disabled,false);
  assert.match(notes.at(-1),/已读取/);
  ctx.trackRefresh({requested_at:at,selection_revision:"r2"},"");
  ctx.progressRefresh({...d,selection_revision:"r3",selection:{symbol:"CCC"}});
  assert.equal(nodes.refresh.disabled,false);
  assert.equal(calls.length,2);
});

test("a successful fetch of old bars still reports a missing close",()=>{
  const notes=[],ctx={page:"day",mode:"", $:()=>({}),message:x=>notes.push(x),
    updateTimer:0,reload(){},clearTimeout(){}};
  vm.runInNewContext(code.slice(code.indexOf("let awaitingRefresh="),code.indexOf("function priceStudyLine(")),ctx);
  const at="2026-11-27T16:00:19-05:00",service={automatic_daily:true,status:"ready",refreshed_at:at};
  const market={last_close:"2026-11-27",complete:0,instruments:[{state:"late",as_of:"2026-11-25"}]};
  function show(current=market){
    ctx.trackRefresh({requested_at:at},"");
    ctx.progressRefresh({service,market:current,daily_refresh:{gaps:[]}});
    return notes.at(-1);
  }
  assert.match(show(null),/缺少日线核对结果/);
  assert.match(show({...market,complete:undefined}),/缺少日线核对结果/);
  assert.match(show({...market,complete:2}),/缺少日线核对结果/);
  assert.match(show(),/尚缺 2026-11-27 的可用日线/);
  market.complete=1;market.instruments[0].state="current";
  assert.match(show(),/核对完成/);
});

test("the day view separates a covered event window from a missing receipt and rejects stale scope",()=>{
  const src=require("node:fs").readFileSync(require.resolve("../../web/research-evidence.js"),"utf8");
  const ctx={p:v=>v,local:v=>v,tr:v=>v},r={symbol:"AAA",version:"v1"};
  vm.runInNewContext(src.slice(src.indexOf("function eventProgress("),src.indexOf("function eventLedger(")),ctx);
  function lines(fields,patch={}){
    const notes=[];
    ctx.eventProgress({...r,...patch},{...r,state:"no_known",routes:[],work:[],reviewed:1,...fields},
      {append:x=>notes.push(x)});
    return notes.join(" ");
  }
  assert.match(lines({}),/无已知事件.*本窗已核/);
  assert.equal(lines({symbol:"BBB"}),"");
  assert.equal(lines({version:"old"}),"");
  const gap=lines({state:"uncovered",reviewed:0,routes:[{stage:"source",channel:"Web Search",missing:2}],
    work:[{disclosure:true,stage:"awaiting_source",count:1,reason:"SOURCE_MATERIAL_REQUIRED",at:"09:00"}]},
    {quality:{failures:[{reason:"SOURCE_CONFIG_INVALID"}]}});
  assert.match(gap,/覆盖不足.*Web Search 缺 2 个主题正文.*公告索引收件受阻.*尚未收到公告原件.*09:00/);
  assert.doesNotMatch(gap,/无已知事件/);
  const mixed=lines({state:"uncovered",routes:[{stage:"symbol",channel:"Web Search"}]});
  assert.match(mixed,/覆盖不足.*Web Search 没有关联到本股的已核正文/);
  assert.doesNotMatch(mixed,/无已知事件/);
});

test("daily card and results explain a lag in common history without guessing the missing feed",()=>{
  const fs=require("node:fs"),results=fs.readFileSync(require.resolve("../../web/results.js"),"utf8");
  const board=fs.readFileSync(require.resolve("../../web/price-board.js"),"utf8");
  const box=(tag,...children)=>({tag,children,dataset:{},append(...xs){children.push(...xs);},
    get firstElementChild(){return children[0];},setAttribute(){},replaceChildren(...xs){children.splice(0,children.length,...xs);}});
  const right=box("right"),ctx={document:{getElementById:id=>id==="modelPair"?right:null,createElement:box},
    box,node:box,p:x=>x,pill:x=>x,short:x=>x,local:x=>x,window:{}};
  vm.runInNewContext(results.slice(results.indexOf("function dayHistoryGap("),results.indexOf("function minuteCandleView(")),ctx);
  vm.runInNewContext(board.slice(0,board.indexOf("  function hide()"))+"return {modelPair};})();",ctx);
  const day="2026-01-14",at="2026-01-13T23:59:00-05:00";
  const slot={status:"lagged",parameters:{ref:"test"},target:day,through:"2026-01-12"};
  const card={version:"test-v1",symbol:"AAA",target:day,at,mu_close:2.5,day_slot:slot};
  ctx.window.PriceBoard.modelPair({day,chart:{phase:"before",daily:{close:123.45}},as_of:day+"T08:00:00-05:00"},
    {card,label:"诊断卡",symbol:card.symbol});
  const detail=JSON.stringify(ctx.dayCandleView(slot,null,card.mu_close,card.version));
  const pane=JSON.stringify(right.children[1]);
  for(const text of [pane,detail]){
    assert.match(text,/制卡时.*个股、市场和板块日线未齐.*共同历史截至 2026-01-12.*收盘价、上涨概率和放量概率.*收益仅供诊断/);
    assert.doesNotMatch(text,/缺上一交易日行情|缺前收|123\.45|2026-01-14T08/);
  }
  assert.ok(pane.includes("生成于 "+at+" ET"));
  assert.match(pane,/预期收益 \+2\.50 bp/);
  const metrics=right.children[1].children.find(row=>row.className==="modelMetrics");
  assert.deepEqual(metrics.children.map(row=>row.children[1].textContent),["—","—","—"]);
  assert.equal(card.day_slot,slot);
  // A peer-only gap can be inherited from the weekly baseline while the
  // selected stock, market and sector have all arrived for the day card.
  vm.runInNewContext(code.slice(code.indexOf("const words="),code.indexOf("function stats(")),ctx);
  assert.equal(ctx.tr("LAGGED_DAILY"),"部分日线历史未齐");
  const current={...card,gaps:["LAGGED_DAILY"],version:"peer-gap",implied_close:76.5,
    day_slot:{...slot,through:"2026-01-13",status:"ready",p_up:.49,heat:{status:"ready",probability:.2}}};
  ctx.window.PriceBoard.modelPair({day,as_of:at,chart:{phase:"before"}},
    {card:current,label:"诊断卡",symbol:current.symbol});
  const ready=JSON.stringify(right.children[1]);
  assert.doesNotMatch(ready,/日线未齐|仅供诊断/);
  assert.match(ready,/76\.50.*49\.0%.*20\.0%/);
});
