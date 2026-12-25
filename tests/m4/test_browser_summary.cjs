// No server or native app. All counts and clocks are arithmetic fixtures.
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const source = name => fs.readFileSync(path.join(__dirname,"../../desktop",name),"utf8");
const script = new vm.Script(source("browser.js"));
const html = source("browser_bar.html");
const ids = [...html.matchAll(/id="([^"]+)"/g)].map(x=>x[1]);
assert.equal(new Set(ids).size,ids.length);
assert.match(html,/<details[^>]+id="sessions" hidden>/);
assert.match(source("browser.css"),/@media\(max-width:800px\)[^{]*\{\s*#sessions/);
class Element {
  children=[]; dataset={}; text=""; hidden=false; open=false; clicks=0;
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children=nodes; this.text=""; }
  set textContent(v) { this.replaceChildren(); this.text=String(v); }
  get textContent() { return this.text+this.children.map(n=>n.textContent).join(""); }
  scrollIntoView() { this.scrolled=true; }
  addEventListener(kind,listener) { this[kind+"Handler"]=listener; }
  click() { this.clicks++; this.clickHandler?.(); }
}
function fixture() {
  const day = (date,type,slots,held) => ({date,type,slots,expected:slots*2,withheld:held,
    missing:slots*2-held,issued:0,close_witness:false});
  return {as_of:"2025-07-04T10:00:00.000001-04:00",target:"2025-07-03",
    latest_received:"2025-07-04T03:10:12Z",received:2,expected:3,directory:"unknown",
    days:[{...day("2025-07-02","regular",5,6),close_witness:true},day("2025-07-03","early",3,0),day("2025-07-04","closed",0,0)],
    prior_revision:{date:"2025-07-03",affected:2,volume_only:0,fields:["trade_count","volume","vwap"]},credit:0};
}
const NOW=Date.parse("2025-07-04T14:00:00.001Z");
const flush=()=>new Promise(resolve=>setImmediate(resolve));
async function page({status=200,hash="#sessions",data=fixture(),failure,invalidResearch=false,
                     expiry=String(NOW+60000),pending,now=NOW}={}) {
  const timers=new Map();
  class Clock extends Date { static now() { return now; } }
  let next=0,unblock,elapsed=0;
  const delayed=()=>new Promise(resolve=>{unblock=resolve;});
  const schedule=(fn,ms)=>{
    assert.ok(ms>0 && ms<=2147483647);
    timers.set(++next,{fn,ms});
    return next;
  };
  const nodes = Object.fromEntries([...ids,"history-link","empty","message"].map(k=>[k,new Element()]));
  nodes.sessions.hidden=nodes["session-body"].hidden=nodes.empty.hidden=true;
  nodes.empty.querySelector=()=>nodes.message;
  if (failure && failure!==404) {
    for (const k of ["days","target","range","asof","received","scope","revision"])
      nodes["session-"+k].textContent="stale";
  }
  const tabs=Array.from({length:5},()=>new Element()), choice=new Element();
  choice.textContent="幅度校准";
  const events={},listeners={},requests=[],location={hash,reload(){ this.reloaded=true; }},callbacks=[];
  const document={getElementById:k=>nodes[k],createElement:()=>new Element(),
    querySelectorAll:q=>q===".ov-tab"?tabs:[choice],addEventListener:(k,f)=>{events[k]=f;}};
  const window={addEventListener:(k,f)=>(listeners[k]??=[]).push(f)};
  const fetch=async (url,options)=>{
    requests.push({url,options});
    if (url==="/research.json") return {ok:!invalidResearch,text:async()=>"local"};
    if (url==="/clock.json") return {ok:true,json:async()=>({state:"closed",session:"2025-07-02",
      checked:2,planned:2,held:4,issued:0,missing:0,over10:0,over20:0,reasons:[]})};
    assert.equal(url,"/sessions.json");
    if (failure==="network") throw Error("sensitive");
    if (pending==="fetch") await delayed();
    return {status,ok:status===200,headers:{get:key=>{
      assert.equal(key,"X-Session-Expires-Ms");
      return expiry;
    }},json:async()=>{
      if (pending==="json") await delayed();
      if (failure==="decode") throw Error("sensitive");
      return data;
    }};
  };
  script.runInNewContext({window,document,location,fetch,CandidateDesk:{accept:()=>true},
    Date:Clock,performance:{now:()=>elapsed},AbortController,setTimeout:schedule,clearTimeout:key=>timers.delete(key),setInterval:f=>callbacks.push(f),
    history:{replaceState:(_,unused,route)=>{location.hash=route;}}});
  await flush();
  return {nodes,tabs,choice,requests,callbacks,events,location,timers,
    set(t) { now=t; },
    elapse(t) { elapsed=t; },
    fire() {
      assert.equal(timers.size,1);
      const [[id,alarm]]=timers;
      timers.delete(id);
      alarm.fn();
    },
    dispatch(k,e={}) { for (const listener of listeners[k]) listener(e); },
    async complete() { unblock(); await flush(); },
    route(h) {
    location.hash=h;
    for (const listener of listeners.hashchange) listener();
  }};
}

(async()=>{
  const view=await page(), n=view.nodes;
  assert.ok(!n.sessions.hidden && n.sessions.open && n.sessions.scrolled && !n["session-body"].hidden);
  assert.ok(view.tabs.every(t=>!t.clicks));
  assert.match(n["desk-time"].textContent,/2025-07-02/);
  assert.match(n["session-target"].textContent,/2025-07-03.*2 \/ 3/);
  assert.match(n["session-received"].textContent,/2025-07-03 23:10:12 ET/);
  assert.match(n["session-range"].textContent,/2025-07-02 至 2025-07-04/);
  assert.match(n["session-totals"].textContent,/停报 6 条.*未观察 10 条/);
  assert.match(n["session-scope"].textContent,/目录未核验.*无预测.*影子日 0/);
  assert.match(n["session-revision"].textContent,/2025-07-03.*前一交易日.*2 项不计分.*成交量、成交量加权均价、成交笔数.*开高低收均未改变.*完整原行.*限于成交量的有 0 项/);
  const rows=n["session-days"].children;
  assert.match(rows[0].textContent,/常规市.*启动观察 · 已核收盘回执.*仅核对原价，不计正式影子日.*5 格 × 2 个对象 = 10 条/);
  assert.match(rows[1].textContent,/早收市.*缺收盘见证.*停报 0 条.*未观察 6 条/);
  assert.match(rows[2].textContent,/休市.*无交易时格/);
  assert.doesNotMatch(rows[2].textContent,/缺收盘见证/);
  await view.callbacks[0]();
  await view.events.visibilitychange();
  view.route("#training");
  view.route("#sessions");
  assert.equal(view.tabs[4].clicks,1);
  assert.equal(view.tabs[0].clicks,0);
  view.tabs[4].click();
  assert.equal(view.location.hash,"#training");
  view.tabs[1].click();
  assert.equal(view.location.hash,"#daily");
  view.route("#sessions");
  assert.ok(n.sessions.open);
  n["history-link"].onclick({preventDefault(){}});
  assert.equal(view.location.hash,"#training");
  assert.equal(view.tabs[4].clicks,3);
  const calls=view.requests.filter(x=>x.url==="/sessions.json");
  assert.equal(calls.length,1);
  assert.equal(calls[0].options.mode,"same-origin");
  assert.equal(calls[0].options.cache,"no-store");
  const old=await page({status:404,hash:"#amplitude"});
  assert.ok(old.nodes.sessions.hidden && !old.nodes.sessions.open);
  assert.equal(old.tabs[4].clicks,1);
  assert.equal(old.choice.clicks,1);
  assert.equal(old.timers.size,0);
  function cleared(v) {
    const node=v.nodes;
    assert.equal(node.sessions.dataset.mode,"off");
    assert.ok(node["session-body"].hidden && !node.sessions.hidden);
    assert.match(node["session-totals"].textContent,/过期|不可用/);
    for (const id of ["days","target","range","asof","received","scope","revision"])
      assert.equal(node["session-"+id].textContent,"");
    assert.equal(v.timers.size,0);
    assert.equal(v.requests.filter(r=>r.url==="/sessions.json").length,1);
    assert.match(node["desk-badge"].textContent,/观察结束/);
  }
  for (const expiry of [null,"","+123"," 123","1e13","9999999999999.0","9007199254740992","9007199254740991",
                         String(NOW-1),String(NOW)]) cleared(await page({expiry}));
  const long=await page({expiry:String(NOW+2147483647+53)});
  assert.equal([...long.timers.values()][0].ms,2147483647);
  long.set(NOW+2147483647);
  long.fire();
  assert.equal([...long.timers.values()][0].ms,53);
  long.set(NOW+2147483647+52);
  long.fire();
  assert.equal([...long.timers.values()][0].ms,1);
  assert.equal(long.nodes["session-days"].children.length,3);
  long.set(NOW+2147483647+53);
  long.fire();
  cleared(long);
  for (const pending of ["fetch","json"]) {
    for (const timerFired of [true,false]) {
      const late=await page({pending});
      late.set(NOW+10000);
      if (timerFired) {
        late.fire();
        cleared(late);
      }
      await late.complete();
      cleared(late);
    }
    const skew=await page({pending});
    skew.set(NOW+1000);
    skew.elapse(10001);
    await skew.complete();
    cleared(skew);
    const stale=await page({pending,expiry:String(NOW+200)});
    stale.set(NOW+200);
    await stale.complete();
    cleared(stale);
  }
  for (const event of ["visibilitychange","focus","pageshow","tick"]) {
    const asleep=await page();
    asleep.set(NOW+60001);
    if (event==="visibilitychange") await asleep.events.visibilitychange();
    else if (event==="tick") await asleep.callbacks[0]();
    else asleep.dispatch(event,{persisted:true});
    if (event==="pageshow") assert.equal(asleep.location.reloaded,true);
    cleared(asleep);
    asleep.set(NOW);
    asleep.dispatch("focus");
    cleared(asleep);
  }
  cleared(await page({now:NOW-1}));
  const rollback=await page();
  rollback.set(NOW-1);
  rollback.dispatch("focus");
  cleared(rollback);
  const zero=fixture();
  zero.days[0].withheld=0;
  zero.days[0].missing=zero.days[0].expected;
  zero.prior_revision.affected=zero.prior_revision.volume_only=0;
  zero.prior_revision.fields=[];
  zero.latest_received="2025-07-04T14:00:00.000001Z";
  const quiet=await page({data:zero,hash:""});
  assert.ok(!quiet.nodes.sessions.hidden && !quiet.nodes.sessions.open);
  assert.match(quiet.nodes["session-totals"].textContent,/停报 0 条.*未观察 16 条/);
  assert.match(quiet.nodes["session-revision"].textContent,/未发现变动列/);
  const weekend=fixture();
  weekend.days[0].date="2025-06-27";
  weekend.days.splice(1,0,...["2025-06-28","2025-06-29"].map(date=>({...weekend.days[2],date})),
    ...["2025-06-30","2025-07-01","2025-07-02"].map(date=>({...weekend.days[0],date,close_witness:false})));
  weekend.prior_revision.date="2025-06-30";
  const spanning=await page({data:weekend});
  assert.match(spanning.nodes["session-range"].textContent,/2025-06-27 至 2025-07-04/);
  assert.match(spanning.nodes["session-totals"].textContent,/停报 24 条.*未观察 22 条/);
  weekend.prior_revision.date="2025-07-03";
  assert.equal((await page({data:weekend})).nodes.sessions.dataset.mode,"off");
  const mixed=fixture();
  mixed.prior_revision.fields=["close","high","low","open","timestamp","volume"];
  mixed.prior_revision.volume_only=1;
  const revised=await page({data:mixed});
  assert.match(revised.nodes["session-revision"].textContent,
    /开盘价、最高价、最低价、收盘价、成交量、时间戳.*开高低收有变动.*限于成交量的有 1 项/);
  const detached=await page({invalidResearch:true,hash:"#daily",data:{...fixture(),directory:"screened"}});
  detached.route("#sessions");
  assert.ok(detached.nodes.sessions.open && !detached.nodes.empty.hidden);
  assert.match(detached.nodes["session-scope"].textContent,/目录已筛查/);
  const blocked=[["volume","volume"],["vwap","volume"],["__proto__"],["constructor"],["symbol_id"],
    ["private"],["<script>"],[["volume"]],[null],[],null,{},undefined].map(fields=>d=>d.prior_revision.fields=fields);
  for (const edit of [...blocked,d=>d.prior_revision.volume_only=2,d=>d.credit=1,d=>d.days[1].issued=1,d=>d.days[1].withheld=3,
    d=>d.days[0].close_witness=false,d=>d.days[0].close_witness=1,d=>d.days[2].close_witness=true,
    d=>d.prior_revision.date=d.days[0].date,d=>d.days.pop(),d=>d.days[0].date="2025-06-30",
    d=>d.days[1].close_witness=true,d=>d.days[2].slots=1,d=>d.days.reverse(),
    d=>d.target="2025-07-04",d=>d.days[0].type="private",d=>d.received=true,d=>d.received=4,
    d=>d.latest_received="2025-07-04T14:00:00.000002Z",d=>d.as_of="2025-07-04T10:00:00",
    d=>d.prior_revision.volume_only=3,d=>d.prior_revision.date="2025-07-04",d=>d.directory="private",
    "network","decode",503]) {
    const data=fixture();
    if (typeof edit==="function") edit(data);
    const bad=await page({data,failure:edit,status:typeof edit==="number"?edit:200});
    assert.equal(bad.nodes.sessions.dataset.mode,"off");
    assert.ok(bad.nodes["session-body"].hidden);
    assert.match(bad.nodes["session-totals"].textContent,/不可用/);
    for (const field of ["days","target","range","asof","received","scope","revision"])
      assert.equal(bad.nodes["session-"+field].textContent,"");
    assert.match(bad.nodes["desk-badge"].textContent,/观察结束/);
  }
})().catch(e=>{console.error(e);process.exitCode=1;});
