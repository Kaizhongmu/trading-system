"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const path = require("node:path");
const source = fs.readFileSync(path.resolve(__dirname, "../../web/agent-flow.js"),"utf8");

function fixture() {
  const timers = new Map(), events = {}, root = element();
  function element() {
    return {
      dataset:{}, children:[],
      append(child){ this.children.push(child); },
      replaceChildren(...children){ this.children=children; },
      setAttribute(k,v){ this[k]=v; },
      get text(){ return [this.textContent, ...this.children.map(x=>x.text)].filter(Boolean).join(" "); }
    };
  }
  const ctx = {
    window:{location:{hash:"#live"},addEventListener:(name,fn)=>{events[name]=fn;}},
    document:{getElementById:()=>root,createDocumentFragment:element,createElement:element,addEventListener(name,fn){events[name]=fn;}},
    navigator:{onLine:true}, Date:class extends Date { static now(){ return ctx.now || 123; } },
    setTimeout:(fn,ms)=>{timers.set(fn,ms);return fn;},clearTimeout:fn=>timers.delete(fn)
  };
  vm.runInNewContext(source,ctx);
  const day = "2026-12-28", at = day+"T09:32:08-05:00";
  const d = {mode:"fixture",token:"sample",selection:{symbol:"AAA"},selection_revision:"1",day,as_of:at};
  d.agent_flow = {version:"agent-flow/1",mode:"fixture",mode_label:"隔离样例",selection_revision:"1",
    symbol:"AAA",day,run:null,current:true,as_of:at,updated_at:at,headline:"已收件",hint:"等待复核",
    nodes:[{id:"agent3",scope:"AAA",state:"review",label:"Agent 3",at}],
    edges:[],events:[{node:"agent3",at,text:"核对事件",scope:"AAA"}]};
  return {root,d,timers,events,flow:ctx.window.AgentFlow,ctx};
}

test("a different cursor or future receipt withdraws the old details",()=>{
  for (const bad of [{day:"2026-12-29"},{symbol:"BBB"},{selection_revision:"2"},{mode:"replay"},
      {run:"foreign"},{current:false},{version:"old"},{as_of:"2026-12-28T09:38:00-05:00"},
      {events:[{node:"agent3",scope:"BBB",at:"2026-12-28T09:32:00-05:00"}]},
      {updated_at:"2026-12-28T09:33:00-05:00"},
      {edges:[{from:"agent3",to:"agent3",state:"delivered"}]}]){
    const {d,flow,root}=fixture();
    flow.show(d,true);
    assert.match(root.text,/已收件/);
    flow.show({...d,agent_flow:{...d.agent_flow,...bad}},true);
    assert.equal(root.dataset.status,"offline");
    assert.doesNotMatch(root.text,/已收件|核对事件/);
  }
});

test("a finite running lease, network loss and page retirement remove activity",()=>{
  const {d,flow,root,timers,events}=fixture();
  d.agent_flow.nodes[0].state="running";
  d.agent_flow.headline="运行中";
  flow.show(d,true);
  assert.doesNotMatch(root.text,/运行中/);
  d.agent_flow.nodes[0].started_at=d.as_of;
  d.agent_flow.expires_at="2026-12-28T09:32:10-05:00";
  flow.show(d,true);
  assert.match(root.text,/运行中/);
  assert.deepEqual([...timers.values()],[2000]);
  [...timers.keys()][0]();
  assert.match(root.text,/状态已过期/);
  assert.doesNotMatch(root.text,/运行中/);
  flow.show(d,true);
  events.offline();
  assert.match(root.text,/连接中断.*最后确认/);
  assert.doesNotMatch(root.text,/运行中/);
  events.pagehide();
  assert.equal(root.text,"");
  assert.equal(timers.size,0);
});

test("a background tab withdraws running work on return before delayed timers fire",()=>{
  const {d,flow,root,events,ctx}=fixture();
  Object.assign(d.agent_flow.nodes[0],{state:"running",started_at:d.as_of});
  d.agent_flow.headline="运行中";
  d.agent_flow.expires_at="2026-12-28T09:32:20-05:00";
  flow.show(d,true);
  ctx.now=12122;
  events.visibilitychange();
  assert.match(root.text,/运行中/);
  ctx.now++;
  events.visibilitychange();
  assert.match(root.text,/状态已过期/);
  assert.doesNotMatch(root.text,/运行中/);
});

test("historical mode requires the exact study and carries no live timer",()=>{
  const {d,flow,root,timers}=fixture();
  Object.assign(d,{mode:"replay",study_key:"a",run:"example"});
  Object.assign(d.agent_flow,{mode:"replay",mode_label:"历史回放",current:false,run:"a"});
  flow.show(d,false);
  assert.equal(root.dataset.status,"history");
  assert.equal(timers.size,0);
  d.study_key="b";
  flow.show(d,false);
  assert.equal(root.dataset.status,"offline");
});

function evening(){
  const f=fixture(), {d,ctx}=f;
  ctx.window.location.hash="#log";
  d.as_of="2026-12-27T21:17:00-05:00";
  d.mode="local"; d.day="2026-12-27"; ctx.now=Date.parse(d.as_of);
  Object.assign(d.agent_flow,{mode:d.mode,mode_label:"本机研究",as_of:d.as_of,day:d.day,
    updated_at:null,headline:"等待输入",events:[],nodes:[{id:"agent3",scope:"AAA",state:"waiting",label:"Agent 3"}]});
  d.service={status:"ready",job:"intake",next:"2026-12-27T23:50:00-05:00",
    reader:true,automatic_daily:true,public_filings:false,subscription:false};
  return f;
}

test("local queue is a plan, not a subscription start or a receipt",()=>{
  const {root,d,flow}=evening();
  flow.show(d,true);
  assert.match(root.text,/23:50:00 ET.*总控.*收件/);
  assert.match(root.text,/已存题卡.*日线.*待核/);
  assert.match(root.text,/订阅研究未开启.*Agent 1.*Agent 2.*Agent 3.*Learning/);
  assert.doesNotMatch(root.text,/运行中|已启动|已交接/);
  assert.deepEqual(d.agent_flow.events,[]);
  Object.assign(d.service,{job:"prepare",next:"2026-12-27T23:59:00-05:00",subscription:true});
  flow.show(d,true);
  assert.match(root.text,/23:59:00 ET.*Part 1.*日卡/);
  assert.match(root.text,/20:00.*23:00.*额度/);
  assert.doesNotMatch(root.text,/23:50|运行中|已启动/);
});

test("a stockless calendar still reports news intake and an unmet benchmark requirement",()=>{
  const {root,d,flow}=evening();
  d.selection=null;d.agent_flow.symbol=null;d.agent_flow.nodes[0].scope="全局";
  Object.assign(d.service,{status:"select"});
  flow.show(d,true);
  assert.match(root.text,/23:50:00 ET.*总控.*收件/);
  assert.doesNotMatch(root.text,/日线|已启动/);
  d.owner_flow={roster:"frozen"};
  Object.assign(d.service,{job:"agent3",next:"2026-12-27T23:59:00-05:00"});
  flow.show(d,true);
  assert.match(root.text,/23:59:00 ET.*名单.*需补单股.*基准/);
});

test("busy dispatch, old deadlines and replay cannot pair a role with a stale due time",()=>{
  const {root,d,ctx,flow,events}=evening();
  d.provider_block={reason:"old failure"};
  for(const service of [{status:"working",job:"agent1"},{status:"fault"},{status:"refresh"},
    {job:"agent1"},{next:"2026-12-26T23:50:00-05:00"}]){
    flow.show({...d,service:{...d.service,...service}},true);
    assert.doesNotMatch(root.text,/23:50|运行中|old failure/);
  }
  d.service.subscription_error="SUBSCRIPTION_HOLD";
  flow.show(d,true);
  assert.match(root.text,/额度.*停/);
  ctx.window.location.hash="#day";
  flow.show(d,true);
  assert.match(root.text,/23:50:00 ET/);
  events.offline();
  assert.doesNotMatch(root.text,/23:50/);
  const history={...d,mode:"replay",study_key:"historic",run:"sample",
    agent_flow:{...d.agent_flow,mode:"replay",mode_label:"历史回放",current:false,run:"historic"}};
  ctx.window.location.hash="#log";
  flow.show(history,false);
  assert.equal(root.dataset.status,"history");
  assert.doesNotMatch(root.text,/23:50|订阅研究|额度/);
});
