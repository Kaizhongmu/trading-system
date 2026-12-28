// Exercise the read-only #log route and the matching scheduling note without network access.
"use strict";
const test=require("node:test"),assert=require("node:assert/strict"),vm=require("node:vm");
const read=file=>require("node:fs").readFileSync(require.resolve("../../web/"+file),"utf8");
const code=read("console.js"),agent=read("agent-flow.js");
const slice=(start,end)=>code.slice(code.indexOf(start),code.indexOf(end));
const program=new vm.Script(slice("function networkPanel(","const expertFields=")+
  slice("function pendingResearch(","function webIndex(")+
  slice("function render(poll","function retryDay(")+
  agent.slice(agent.indexOf("function planFor("),agent.indexOf("let frame =")));
function boot(){
  const rows=[
    {key:"agent1",label:"Agent 1 订阅检索",enabled:true,state:"waiting",reason:"等待夜间窗口",flag:"--no-agent1-search"},
    {key:"external",label:"外部逐题搜索",enabled:false,state:"off",reason:"已单独关闭",flag:null},
    {key:"filings",label:"公开公告",enabled:true,state:"blocked",reason:"缺少来源授权",flag:"--no-filings"},
    {key:"daily",label:"日线行情",enabled:true,state:"ready",reason:"等待收件",flag:"--no-daily"}
  ];
  const service={network:rows,status:"ready",subscription:true,search_roles:["agent1","learning"],
    next:"2026-12-28T23:50:00-05:00",job:"intake",public_filings:true};
  const state={days:[],selection:null,mode:"local",view:"current",counts:{},tasks:[],usage:[],
    service,agent_flow:{current:true}};
  const noop=()=>{},location={hash:"#log",search:""};
  const element=(cls,...kids)=>({cls,kids,append(...next){kids.push(...next)},
    get text(){return kids.map(v=>v?.text??v).join(" ");}});
  let result;
  const ctx={state,mode:"",page:"",location,window:{location},document:{querySelectorAll:()=>[]},$:()=>({}),
    ownerNotice:noop,progressRefresh:noop,resetPast:noop,forgetPoint:noop,studySelect:noop,
    selectOptions:noop,showBoard:noop,clearTimeout:noop,expiryTimer:null,barNotice:noop,
    title:noop,stats:noop,forwardView:noop,recoveryPanel:noop,details:noop,gaps:noop,minutePanel:noop,
    view:noop,safeNotes:noop,research:noop,daily:noop,assessment:noop,table:noop,beforeSelection:()=>{result="setup";},
    tr:String,time:String,local:String,node:(tag,v)=>v,box:element,p:v=>v,pill:v=>v,panel:element,screen:v=>{result=v.text;}};
  program.runInNewContext(ctx);
  return {ctx,service,rows,state,render(){ctx.render(true);return result;},
    plan(){return ctx.planFor(state,Date.parse("2026-12-28T21:30:00-05:00"));}};
}
test("a night cutoff is not a credential fault, and a missed receipt remains missed",()=>{
  const {ctx}=boot();
  const receipt=(reason,status="unavailable")=>ctx.pendingResearch({financial_intake:[
    {symbol:"UNIT",finished:"2026-12-28T23:58:59-05:00",status,reason}
  ]}).text;
  const late=receipt("SOURCE_CLOCK_WINDOW");
  assert.match(late,/SOURCE_CLOCK_WINDOW.*夜间.*下次定时收件/);
  assert.doesNotMatch(late,/联系标识|配置|收件失败/);
  assert.match(receipt("SEC_CONTACT_REQUIRED"),/联系标识/);
  assert.match(receipt("DEADLINE","missed"),/漏收.*不补采/);
});
test("stockless current log exposes each setting, dependency and disable flag without claiming success",()=>{
  const {rows,render}=boot();
  const text=render();
  assert.match(text,/只读联网设置.*订阅检索与外部逐题搜索分别运行/);
  assert.match(text,/Agent 1 订阅检索.*开 · 等待条件.*等待夜间窗口.*--no-agent1-search/);
  assert.match(text,/外部逐题搜索.*已关闭.*公开公告.*开 · 运行受阻.*缺少来源授权/);
  assert.match(text,/日线行情.*已开启.*等待收件/);
  assert.doesNotMatch(text,/接源成功|已接入|SEC 与公司公告 开/);
  rows[0].flag="--bad /tmp/test";
  rows[1].state="unexpected";
  assert.doesNotMatch(render(),/bad|tmp|unexpected|已单独关闭/);
  assert.match(render(),/此项联网设置待核实/);
});
test("legacy, historical, fixture and replay logs never show the current network projection",()=>{
  const {state,ctx,render}=boot();
  state.selection={symbol:"AAA"};
  for(const patch of [{run:"archived"},{mode:"fixture"},{view:"report"},{report:{}}]){
    ctx.state={...state,...patch};
    assert.doesNotMatch(render(),/只读联网设置|--no-agent1-search|缺少来源授权/);
  }
  ctx.state=state;
  ctx.mode="replay";
  assert.doesNotMatch(render(),/只读联网设置|--no-agent1-search|订阅研究已开启|SEC 与公司公告/);
  ctx.mode="";
  delete state.service.network;
  assert.match(render(),/SEC 与公司公告 开.*订阅研究已开启/);
});
test("only ready filings join intake, and only configured roles are eligible at dispatch time",()=>{
  const {plan,rows,service}=boot();
  assert.doesNotMatch(plan().route,/获准公告/);
  assert.match(plan().research,/Agent 1、Learning.*20:00.*上游资料.*实际启动看回执/);
  assert.match(plan().research,/未选股时只核对 Agent 1/);
  assert.doesNotMatch(plan().research,/Agent 2|Agent 3|运行中/);
  rows[2].state="ready";service.public_filings=false;
  assert.match(plan().route,/获准公告/);
  rows[2].state="waiting";service.search_roles=[];
  assert.doesNotMatch(plan().route,/获准公告/);
  assert.match(plan().research,/未设置可用/);
  service.search_roles=["agent3","unknown"];
  assert.match(plan().research,/Agent 3.*需先选股/);
  assert.doesNotMatch(plan().research,/Agent 1|unknown/);
  service.subscription_error="SUBSCRIPTION_HOLD";
  assert.match(plan().research,/额度限制，已停派/);
  delete service.network;service.public_filings=true;
  assert.match(plan().route,/获准公告/);
});
