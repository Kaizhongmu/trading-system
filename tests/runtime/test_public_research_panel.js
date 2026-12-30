"use strict";
const test=require("node:test"), assert=require("node:assert/strict"), vm=require("node:vm");
const read=name=>require("node:fs").readFileSync(require.resolve("../../web/"+name+".js"),"utf8");
const consoleScript=read("console");
const at="2026-01-05T14:00:00Z",ref=i=>String(i).repeat(64);
function boot(){
  const env={window:{},ResearchRank:require("../../web/rank.js"),document:{createElement(tag){
    return {tag,dataset:{},isConnected:true,textContent:"",children:[],
      append(...rows){this.children.push(...rows)},setAttribute(k,v){this[k]=v},addEventListener(k,f){this[k]=f},
      get all(){return [this,...this.children.flatMap(x=>x.all)]},
      get text(){return this.all.map(x=>x.textContent).join(" ")},
      get inputs(){return this.all.filter(x=>x.type==="checkbox")},
      get save(){return this.all.find(x=>x.tag==="button")}};
  }}};
  vm.runInNewContext(consoleScript.slice(0,consoleScript.indexOf("const words="))+
    consoleScript.split("\n").filter(line=>/^function (button|details)\(/.test(line)).join("\n")+read("public-research"),env);
  const e={observed_at:at,stage:"采购承诺",fact:"某机构的合同",url:"https://www.usaspending.gov/award/CONT_AWD_TEST"};
  const r={status:"ready",next_at:"2026-01-26T14:00:00Z",choice_basis:"supplier-name/1",
    matched:1,pending_count:0,pending_companies:[],proposal:{at,version:ref(1),directions:[
    {ref:ref(2),sector:"部门",segment:"服务",demand:"多方承诺",evidence:[e],counterevidence:[{...e,url:e.url+"?private=1"}]}]},
    handoff:{at,version:ref(3),proposal:ref(1)},census:{at,version:ref(4),proposal:ref(1),companies:[
      {symbol:"EX",name:"示例",directions:[ref(2)],scores:{growth:0},
        evidence:[{...e,direction:ref(2),match:"supplier_name",parent:null,supplier:"示例"}]}]}};
  return {env,d:{as_of:at,mode:"fixture",owner_flow:{public_research:r}},r,panel:env.window.PublicResearch.panel};
}
function toggle(input){input.checked=!input.checked;input.onchange();}
function pending(symbol="PX"){
  return {symbol,name:"待核示例",scores:{growth:5},evidence:[{observed_at:at,direction:ref(2),
    supplier:"独立承约单位",parent:"上级名称示例",match:"parent_name",fact:"仅采购记录",
    url:"https://www.usaspending.gov/award/CONT_AWD_PARENT_EXAMPLE"}]};
}
test("only direct names are selectable, even with a previously saved parent and overlapping evidence",async()=>{
  const {panel,r,d}=boot(), calls=[];
  r.pending_companies=[pending(),pending("EX")];r.pending_count=2;
  r.preference={at,census:r.census.version,version:ref(6),symbols:["PX"]};
  const before=JSON.stringify(r),page=panel(d,body=>calls.push(JSON.parse(JSON.stringify(body))));
  assert.match(page.text,/可选 1 家.*历史已存、现待核 · PX.*母公司关系待核 · 2 家/);
  assert.match(page.text,/采购记录不足以确认集团归属.*独立承约单位.*仅采购记录.*上级名称示例/);
  assert.doesNotMatch(page.text,/本版已保存 · PX|增速 5/);
  assert.equal(page.all.filter(x=>x.href?.endsWith("PARENT_EXAMPLE")).length,2);
  assert.equal(page.inputs.length,1);assert.equal(page.inputs[0].checked,false);
  toggle(page.inputs[0]);await page.save.click();
  assert.deepEqual(calls,[{public_census:ref(4),previous:ref(6),symbols:["EX"]}]);
  assert.equal(JSON.stringify(r),before);
  r.preference={...r.preference,version:ref(7),symbols:["EX","PX"]};
  const mixed=panel(d);
  assert.equal(mixed.inputs[0].checked,true);
  assert.match(mixed.text,/历史已存、现待核 · PX.*本版已保存 · EX ·/);
  assert.doesNotMatch(mixed.text,/本版已保存 · EX、PX/);
});
test("an entirely unconfirmed set remains visible but read-only and rejects late records",()=>{
  const {panel,r,d}=boot();
  r.census.companies=[];r.matched=0;r.pending_companies=[pending()];r.pending_count=1;
  r.preference={at,census:r.census.version,version:ref(6),symbols:["PX"]};
  const page=panel(d);
  assert.match(page.text,/历史已存、现待核.*暂无可直接匹配.*独立承约单位/);
  assert.doesNotMatch(page.text,/五分制|保存研究意向/);
  assert.equal(page.inputs.length,0);assert.equal(page.save,undefined);
  r.pending_companies[0].evidence[0].observed_at=r.next_at;
  assert.doesNotMatch(panel(d).text,/独立承约单位/);
});
test("eligibility change invalidates the open draft and stale displays cannot save",async()=>{
  const {panel,r,d}=boot(), calls=[],save=body=>calls.push(body);
  const old=panel(d,save);toggle(old.inputs[0]);
  r.census.companies=[{...r.census.companies[0],symbol:"EY"}];
  r.pending_companies=[pending("EX")];r.pending_count=1;
  const next=panel(d,save);
  assert.equal(next.inputs[0].checked,false);
  await old.save.click();assert.equal(calls.length,0);
  toggle(next.inputs[0]);delete r.choice_basis;
  assert.equal(panel(d,save).inputs.length,0);assert.match(panel(d,save).text,/未区分直接承约方/);
  await next.save.click();assert.equal(calls.length,0);
  r.choice_basis="supplier-name/1";r.matched=2;
  assert.equal(panel(d,save).inputs.length,0);
  r.matched=1;
  const e=r.census.companies[0].evidence[0];
  e.match="parent_name";assert.equal(panel(d,save).inputs.length,0);
  e.match="supplier_name";e.parent="无证据";assert.equal(panel(d,save).inputs.length,0);
  e.parent=null;delete e.match;assert.equal(panel(d,save).inputs.length,0);
});
test("blocked directory shows source and retry clocks, never a new company choice",()=>{
  const {panel,r,d}=boot();
  delete r.census;
  Object.assign(r,{status:"blocked",reason:"交易所目录超出时效。",retry_at:"2026-01-05T15:00:00Z",
    directory_check:{version:ref(7),files:[
      {kind:"listed",generated_at:"2026-01-04T21:31:00-05:00",observed_at:at,error:"DIRECTORY_PREVIOUS_DAY"},
      {kind:"other",observed_at:at,error:"HTTP"}]}});
  const view=panel(d);
  assert.match(view.text,/超出时效.*沿用原交接.*重取目录/);
  assert.match(view.text,/Nasdaq.*非当日目录.*生成.*21:31.*实收.*其他交易所.*HTTP 请求失败.*时间待核/);
  assert.equal(view.inputs.length,0);
  delete r.directory_check;
  assert.doesNotMatch(panel(d).text,/非当日目录|目录核对|HTTP/);
  r.handoff.proposal=ref(8);
  assert.doesNotMatch(panel(d).text,/重取目录/);
});
test("owner action pins census and prior preference, no default, duplicate or stale send",async()=>{
  const {panel,r,d}=boot(), calls=[],save=body=>calls.push(JSON.parse(JSON.stringify(body)));
  const page=panel(d,save);
  assert.match(page.text,/多方承诺.*增速 0.*盈利能力 待核/);
  assert.equal(page.all.filter(x=>x.tag==="a").length,2);
  assert.equal(page.inputs[0].checked,false);
  assert.ok(page.save.disabled);toggle(page.inputs[0]);
  await Promise.all([page.save.click(),page.save.click()]);
  assert.deepEqual(calls,[{public_census:ref(4),previous:null,symbols:["EX"]}]);
  r.census.companies.push({...r.census.companies[0],symbol:"EY"});
  r.matched=r.census.companies.length;
  r.preference={at,census:ref(4),version:ref(5),symbols:["EX"]};
  const second=panel(d,save);
  toggle(second.inputs[1]);await second.save.click();
  assert.deepEqual(calls[1],{public_census:ref(4),previous:ref(5),symbols:["EX","EY"]});
  r.preference=null;r.census.version=ref(6);
  assert.equal(panel(d,save).inputs.some(x=>x.checked),false);
  await second.save.click();assert.equal(calls.length,2);
});
test("mismatched, late, expired and replay projections never enable a choice",()=>{
  const {panel,r,d}=boot();
  assert.equal(panel({...d,run:"archive"}),null);
  assert.equal(panel({...d,mode:"replay"}),null);
  assert.equal(panel({...d,as_of:r.next_at}).inputs.length,0);
  r.handoff.proposal=ref(8);assert.equal(panel(d).inputs.length,0);
  r.handoff.proposal=ref(1);r.census.proposal=ref(8);assert.equal(panel(d).inputs.length,0);
  r.census.proposal=ref(1);r.proposal.directions[0].evidence[0].observed_at=r.next_at;
  assert.equal(panel(d).inputs.length,0);
});
test("maximum 50, rejected save stays unconfirmed and retries do not imply success",async()=>{
  const {panel,r,d}=boot(), rows=r.census.companies;
  for(let i=1;i<=50;i++)rows.push({...rows[0],symbol:"EX"+i});
  r.matched=rows.length;
  const page=panel(d,async()=>{throw Error("changed")});
  const inputs=page.inputs;
  for(const input of inputs.slice(0,50))toggle(input);
  assert.ok(inputs[50].disabled);await page.save.click();
  assert.match(page.text,/尚未确认保存/);assert.equal(page.save.disabled,false);
});
function newsFixture(){
  const env=boot(),r=env.r;
  r.buyer_news={version:ref(7),observed_at:at,indexed:4,opened:3,accepted:1,observations:1,
    duplicates:1,unconfirmed:1,unknown_supplier:1,gaps:["有一份公告未披露供应商"]};
  const e={origin:"buyer_news",ref:ref(8),buyer:"示例需求方",supplier:null,title:"公告标题",fact:"项目投入使用",
    stage:"已上线",url:"https://www.gov.uk/government/news/test-1",publisher:"示例机构",
    published_at:"2026-01-04T12:00:00Z",observed_at:at};
  const t={ref:ref(9),origin:"buyer_news",sector:"公共服务",segment:"样例项目",demand:"单项目观察",evidence:[e]};
  r.proposal.directions.push(t);
  return {...env,e,t};
}
test("buyer coverage remains visible without a proposal and keeps news separate from contracts",()=>{
  const {r,d,panel}=newsFixture();
  const page=panel(d);
  assert.match(page.text,/GOV.UK.*Open Government Licence.*读取正文 3 篇.*有一份公告未披露供应商/);
  assert.match(page.text,/1 份合同.*样例项目 · 需求方新闻 · 1 项观察.*单项目观察.*公告标题.*项目投入使用/);
  assert.match(page.text,/供应商未知，不匹配证券.*示例机构.*发布.*实收/);
  assert.equal(page.all.filter(x=>x.href==="https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/").length,1);
  assert.equal(page.all.filter(x=>x.href==="https://www.gov.uk/government/news/test-1").length,1);
  assert.equal(page.inputs.length,1);
  delete r.proposal;delete r.handoff;delete r.census;r.status="blocked";
  assert.match(panel(d).text,/需求方新闻.*未注明供应商 1 项/);
  r.buyer_news.observed_at=r.next_at;
  assert.doesNotMatch(panel(d).text,/有一份公告/);
});
test("news results count only the same direction and supplier in a company card",()=>{
  const {r,d,panel,e,t}=newsFixture();
  r.news_review=[{direction:ref(2),suppliers:1,matched:["EX"],unknown:0}];
  assert.match(panel(d).text,/暂无本方向的公司核对回执/);
  r.news_review=[{direction:t.ref,suppliers:0,matched:["EX"],unknown:1}];
  assert.match(panel(d).text,/缺供应商 1 项.*暂无同版公司匹配/);
  const row=r.census.companies[0];
  row.directions.push(t.ref);
  assert.equal(panel(d).inputs.length,0);
  e.supplier="示例";
  row.evidence.push({...e,direction:t.ref,match:"supplier_name",parent:null});
  Object.assign(r.news_review[0],{suppliers:1,unknown:0});
  assert.match(panel(d).text,/公司卡同版匹配 EX/);
  row.evidence[1].ref=ref(1);
  assert.equal(panel(d).inputs.length,0);
});
test("only exact GOV.UK news links are clickable and future publications are hidden",()=>{
  const {d,panel,e}=newsFixture();
  for(const url of [e.url+"?bad=1",e.url+"/extra",e.url+"X",e.url.replace("www.gov.uk","example.org")]){
    e.url=url;
    assert.equal(panel(d).all.some(x=>x.href===url),false);
    assert.match(panel(d).text,/原始链接待核/);
  }
  e.published_at="2026-01-07T00:00:00Z";
  assert.doesNotMatch(panel(d).text,/项目投入使用/);
});
test("revision after receipt and mixed news editions withdraw the cards",()=>{
  const {r,d,panel,e}=newsFixture();
  r.proposal.buyer_news={version:ref(8)};
  assert.equal(panel(d).inputs.length,0);
  r.proposal.buyer_news.version=r.buyer_news.version;
  e.updated_at="2026-01-05T10:30:00Z";
  assert.match(panel(d).text,/发布.*修订.*实收/);
  e.updated_at="2026-01-05T14:00:01Z";
  assert.equal(panel(d).inputs.length,0);
});
test("a news-only lookup with one failed federal read shows the source gap, receipt and retry",()=>{
  const {r,d,panel,t}=newsFixture();
  delete r.census;r.status="blocked";r.proposal.directions=[t];
  r.proposal.gaps=["asc/SOURCE_TRANSPORT","NO_CROSS_BUYER_EVIDENCE"];
  r.news_checked=ref(1);r.checked_census=ref(2);r.directory_at=at;
  r.news_review=[{direction:t.ref,suppliers:0,matched:[],unknown:1}];
  const page=panel(d);
  assert.match(page.text,/核对版.*未产生可选公司.*下次公开检索最早时间/);
  assert.match(page.text,/由低到高抽样未收齐/);
  assert.doesNotMatch(page.text,/未达到两个独立采购机关/);
  assert.equal(page.inputs.length,0);
});
test("early collection leaves the current census, unsaved selection and original deadline intact",async()=>{
  const {panel,r,d}=boot(),calls=[],submit=x=>calls.push(x);
  Object.assign(r,{version:ref(5),at,refresh_at:"2026-01-06T14:00:00Z"});
  const page=panel(d,submit);
  assert.match(page.text,/当前版有效至 .*26.*提前收件最早/);
  assert.doesNotMatch(page.text,/等待空闲|正在检索/);
  toggle(page.inputs[0]);
  d.as_of=r.refresh_at;
  assert.match(panel(d,submit).text,/已到时间，等待空闲时段/);
  const f=r.refresh={version:ref(7),at:d.as_of,status:"running-agent1"};
  assert.match(panel(d,submit).text,/新一轮 777777777777.*等待实际启动回执/);
  f.active_since=r.next_at;
  assert.doesNotMatch(panel(d,submit).text,/正在检索/);
  f.active_since=f.at;
  assert.match(panel(d,submit).text,/Agent 1 正在检索/);
  f.status="waiting";
  assert.doesNotMatch(panel(d,submit).text,/正在检索/);
  f.status="running-agent2";
  f.news={version:ref(8),observed_at:r.next_at,opened:1,accepted:1};
  assert.doesNotMatch(panel(d,submit).text,/本轮 GOV.UK 核对/);
  f.news.observed_at=f.at;
  const next=panel(d,submit);
  assert.match(next.text,/Agent 2 正在核对.*本轮 GOV.UK 核对.*读取正文 1 篇，采纳 1 项，未用于当前版.*可选 1 家/);
  assert.equal(next.inputs[0].checked,true);
  await next.save.click();
  assert.equal(calls[0].public_census,r.census.version);
  d.as_of=r.next_at;
  assert.equal(panel(d,submit).inputs.length,0);
});
test("the log and research page distinguish a failed later attempt from the original result",()=>{
  const {env,panel,r,d}=boot();
  Object.assign(r,{at,version:ref(5),refresh_at:at,refresh:{version:ref(6),at,status:"blocked",
    reason:"目录样例未取得",retry_at:"2026-01-06T14:00:00Z"}});
  const root=env.document.createElement("div");
  root.replaceChildren=(...rows)=>{root.children=rows};
  Object.assign(env,{navigator:{onLine:true},Date:class extends Date{static now(){return Date.parse(at)}},
    setTimeout(){},clearTimeout(){}});
  Object.assign(env.window,{location:{hash:"#log"},addEventListener(){}});
  Object.assign(env.document,{getElementById:()=>root,addEventListener(){},
    createDocumentFragment:()=>env.document.createElement("fragment")});
  Object.assign(d,{mode:"local",service:{public_research:true},agent_flow:{mode:"local",symbol:null,
    version:"agent-flow/1",as_of:at,current:true,selection_revision:null,run:null,events:[],edges:[],
    nodes:[{id:"agent1",scope:"全局",state:"waiting"}]}});
  vm.runInNewContext(read("agent-flow"),env);
  env.window.AgentFlow.show(d,true);
  assert.match(root.text,/当前版 1 家公司候选.*当前版有效至.*提前收件 · 本轮启动.*新一轮.*受阻.*目录样例未取得.*最早重试/);
  assert.match(panel(d).text,/新一轮.*受阻.*目录样例未取得.*最早重试.*可选 1 家/);
  delete r.refresh.retry_at;
  assert.doesNotMatch(panel(d).text,/重试|提前收件最早|等待空闲/);
  r.refresh.at=r.next_at;
  assert.doesNotMatch(panel(d).text,/目录样例未取得/);
  r.refresh.at=at;r.refresh.version=r.version;
  assert.match(panel(d).text,/新一轮回执待核.*可选 1 家/);
});
test("initial buyer catchup has no invented time; refresh failure locks old and new controls",async()=>{
  const {d,r,panel}=boot(),calls=[],submit=x=>calls.push(x);
  r.refresh_due=true;
  const page=panel(d,submit);
  assert.match(page.text,/等待首次空闲时段补收/);
  assert.doesNotMatch(page.text,/提前收件最早|正在检索/);
  toggle(page.inputs[0]);
  r.refresh_error=true;
  const locked=panel(d,submit);
  assert.match(locked.text,/暂停保存研究意向.*可选 1 家/);
  assert.ok(locked.inputs[0].checked&&locked.inputs[0].disabled&&locked.save.disabled);
  await page.save.click();await locked.save.click();
  assert.equal(calls.length,0);
  delete r.refresh_error;
  const resumed=panel(d,submit);
  assert.equal(resumed.inputs[0].checked,true);
  assert.equal(resumed.save.disabled,false);
  r.census.version=ref(9);
  assert.equal(panel(d,submit).inputs[0].checked,false);
  await resumed.save.click();assert.equal(calls.length,0);
});
