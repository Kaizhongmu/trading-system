// Isolated #log route. No fetch, timers or provider in this VM.
"use strict";
const {test}=require("node:test"),assert=require("node:assert/strict"),vm=require("node:vm");
const code=require("node:fs").readFileSync(require.resolve("../../web/console.js"),"utf8");
const slice=(a,b)=>code.slice(code.indexOf(a),code.indexOf(b));
const script=new vm.Script([
  slice("const node=","const empty="),code.match(/^const local=.*;$/m)[0],
  slice("function table(","function text("),slice("function notificationPanel(","const expertFields="),
  slice("function render(poll","function retryDay(")
].join("\n"));
class Element {
  constructor(){this.children=[];}
  find(cls){
    return [this,...this.children.filter(v=>v instanceof Element).flatMap(v=>v.find(cls))]
      .filter(el=>el.className===cls);
  }
  append(...items){this.children.push(...items);}
  add(){const cell=new Element();this.append(cell);return cell;}
  createTHead(){return this.add();}
  createTBody(){return this.add();}
  insertRow(){return this.add();}
  insertCell(){return this.add();}
  get text(){return [this.textContent,...this.children.map(v=>v.text??v)].join(" ");}
}
const at="2026-12-28T04:53:00Z";
const event=(n,changes={})=>({id:n.toString(16).padStart(64,"0"),at,kind:"agent",label:"Agent 1",
  state:"started",reason:null,delivery:"unavailable",attempts:0,channel:"unavailable",...changes});
function boot(channel,rows){
  const noop=()=>{},widgets={};
  let panel;
  const state={mode:"local",view:"current",selection:null,days:[],service:{},tasks:[],usage:[],counts:{},
    as_of:at,notifications:{channel,total:rows.length,rows,counts:{}}};
  const ctx={state,mode:"",page:"",location:{hash:"#log",search:""},Node:Element,
    document:{createElement:()=>new Element(),querySelectorAll:selector=>selector.includes("project-detail")&&panel?
      panel.find("project-detail").filter(el=>el.open):[]},$:key=>widgets[key]??={},tr:String,
    ownerNotice:noop,progressRefresh:noop,resetPast:noop,forgetPoint:noop,studySelect:noop,
    selectOptions:noop,showBoard:noop,clearTimeout:noop,expiryTimer:null,barNotice:noop,
    title:noop,stats:noop,forwardView:noop,recoveryPanel:noop,details:noop,gaps:noop,minutePanel:noop,
    view:noop,safeNotes:noop,research:noop,daily:noop,assessment:noop,beforeSelection:()=>{panel=null;},
    screen:root=>{panel=root.children.find(el=>el?.className==="panel notification-panel");}};
  script.runInNewContext(ctx);
  return {state,ctx,read(){ctx.render(true);return panel?.text??"";},details:()=>panel.find("project-detail"),
    publicText:()=>panel.find("project-public").map(el=>el.text).join(" ")};
}
test("current log before stock selection, service lifecycle and no historical catch-up",()=>{
  const service={kind:"stage",label:"工作台服务"};
  const {read}=boot("unavailable",[event(1,{...service,reason:"服务已就绪"}),
    event(2,{...service,state:"completed",reason:"服务已正常停止"}),
    event(3,{...service,state:"interrupted",reason:"上次运行缺少结束回执"})]);
  const text=read();
  assert.match(text,/运行通知.*短信 · 未接入.*Slack · #general 自动投递未接通.*不会自动补发.*时间（美东）.*23:53:00.*工作台服务.*开始.*服务已就绪/);
  assert.match(text,/需要各角色独立机器人完成安装和授权，频道自动投递未接通。频道只允许状态与公开简报，详细报告仅在本机/);
  assert.doesNotMatch(text,/已送达|已收到|已安装/);
  assert.match(text,/完成.*服务已正常停止.*上次运行缺少正常停止回执.*未发送/);
  assert.doesNotMatch(text,/关机|送达未证实/);
});
test("simulated acceptance stays simulated after the current channel changes",()=>{
  const {read,state}=boot("test",[event(1,{channel:"test",delivery:"accepted",state:"waiting",reason:"等待本人确认"})]);
  assert.match(read(),/隔离测试.*不会发送真实短信.*等待本人确认.*模拟受理/);
  state.notifications.channel="connected";
  assert.match(read(),/通道已连接.*模拟受理/);
  assert.doesNotMatch(read().split("投递状态").at(-1),/通道已受理|完成/);
});
test("rerender reads receipts without mutation and separates work from transport",()=>{
  const row=event(1,{channel:"connected",delivery:"queued",state:"paused"});
  const {read,state}=boot("connected",[row]);
  assert.match(read(),/暂停.*排队中/);
  Object.assign(row,{delivery:"sending"});
  assert.match(read(),/暂停.*发送中/);
  Object.assign(row,{delivery:"accepted"});
  const before=JSON.stringify(state);
  assert.match(read(),/暂停.*通道已受理 · 送达未证实/);
  assert.equal(read(),read());
  assert.equal(JSON.stringify(state),before);
  state.notifications.rows.push(event(2,{channel:"connected",delivery:"failed",attempts:2,state:"failed"}),
    event(3,{channel:"connected",delivery:"uncertain",state:"interrupted"}));
  state.notifications.total=3;
  assert.match(read(),/执行失败.*发送失败.*尝试 2 次.*中断.*投递结果待核实/);
  assert.doesNotMatch(read().split("投递状态").at(-1),/完成|已送达/);
});
test("no identifiers, unknown values, duplicate ids or future transitions",()=>{
  const row=event(1,{label:"/tmp/private",reason:"1234567890"});
  const {read}=boot("unavailable",[row,event(1),event(2,{at:"2026-12-28T04:53:01Z"}),
    event(3,{label:"<script>",reason:"私人资料"}),event(4,{state:"constructor"}),event(5,{delivery:"__proto__"})]);
  const text=read();
  assert.match(text,/运行角色/);
  assert.doesNotMatch(text,/private|1234567890|私人资料|script|Agent 1|00000000|constructor|proto/);
});
test("unavailable on replay, other views, nonlocal and older servers",()=>{
  const {ctx,state,read}=boot("unavailable",[]);
  assert.match(read(),/尚无运行通知/);
  ctx.state={...state,notifications:null};
  assert.match(read(),/暂时无法核对通知记录/);
  ctx.state=state;
  state.selection={symbol:"AAA"};
  ctx.mode="replay";assert.equal(read(),"");ctx.mode="";
  for(const patch of [{run:"replay"},{mode:"fixture"},{report:{}},{view:"report"},{notifications:undefined}]){
    ctx.state={...state,...patch};
    assert.equal(read(),"");
  }
});
function reported(n,options={}){
  const row=event(n,{state:"completed"});
  row.project_report={id:row.id,version:"b".repeat(64),title:"Agent 1 运行完成",summary:"已整理研究资料。",
    detail:"任务已结束。\n等待后续核对。",delivery:"unavailable",...options};
  return row;
}
test("project report stays open only for the same transition and verified revision",()=>{
  const row=reported(1);
  const {state,read,details}=boot("unavailable",[row]);
  const n=state.notifications;
  n.project_channel="unavailable";
  assert.match(read(),/Agent 1 运行完成.*已整理研究资料。.*详细报告.*任务已结束。\n等待后续核对。.*Slack · 未接入 · 未发送/);
  assert.equal(details().length,1);
  details()[0].open=true;
  n.rows.unshift(reported(2));
  n.total=2;
  read();
  assert.deepEqual(details().map(v=>v.open),[false,true]);
  row.project_report.version="c".repeat(64);
  read();
  assert.deepEqual(details().map(v=>v.open),[false,false]);
});
test("public channel test receipts never imply a real Slack message, including partial delivery",()=>{
  const row=reported(3,{title:"Agent 1 开始工作",summary:"核对来源。",delivery:"accepted",detail:null});
  row.state="started";
  const {state,read,details}=boot("unavailable",[row]);
  state.notifications.project_channel="test";
  assert.match(read(),/Slack · #general 隔离测试.*不会向频道发消息.*Agent 1 开始工作.*短信 · 未接入.*Slack · 模拟受理/);
  assert.equal(details().length,0);
  for(const [value,phrase] of [["partial","部分受理"],["blocked","已阻止投递"],["failed","发送失败"],["uncertain","投递结果待核实"]]){
    row.project_report.delivery=value;
    assert.ok(read().includes("Slack · 模拟 · "+phrase));
  }
});
test("bad report references and private strings are not rendered; degraded logs remain explicit",()=>{
  for(const change of [{id:event(9).id},{version:"wrong"},{delivery:"constructor"},
    {title:"<img>"},{detail:"internal@example.invalid"},{summary:"01234567890"},{detail:"/tmp/private"}]){
    const {state,read,details}=boot("unavailable",[reported(4,change)]);
    Object.assign(state.notifications,{project_channel:"unavailable",degraded:true});
    const txt=read();
    assert.match(txt,/通知日志有缺口.*报告待核实/);
    assert.doesNotMatch(txt.split("投递状态").at(-1),/运行完成|已整理研究资料|详细报告|internal|img|01234567890/);
    assert.equal(details().length,0);
  }
});
test("#general preview never borrows private text and excludes identifiers",()=>{
  const row=reported(6,{public_summary:"Communicate 已完成交接。",title:"Communicate｜完工",
    detail:"仅本机信息。\n记录版本　abcdef-123abc"});
  row.label="Communicate";
  const {state,read,publicText}=boot("unavailable",[row]);
  state.notifications.project_channel="unavailable";
  const text=read();
  assert.match(text,/公开简报预览 · Communicate 已完成交接。.*本机摘要 · 已整理研究资料。.*详细报告（仅本机）.*仅本机信息/);
  assert.doesNotMatch(text,/abcdef-123abc/);
  assert.doesNotMatch(publicText(),/已整理研究资料|仅本机信息/);
  for(const invalid of [undefined,"第一行\n第二行",event(9).id,"CXYZ1234567","@someone","/tmp/secret"]){
    row.project_report.public_summary=invalid;
    assert.match(read(),/暂无可核实的公开简报.*本机摘要/);
    assert.equal(publicText().trim(),"暂无可核实的公开简报");
  }
  state.notifications.project_channel="connected";
  assert.match(read(),/自动投递未接通.*报告待核实/);
  assert.equal(publicText(),"");
});
