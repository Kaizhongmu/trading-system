"use strict";
const test=require("node:test"), assert=require("node:assert/strict"), vm=require("node:vm");
const read=name=>require("node:fs").readFileSync(require.resolve("../../web/"+name+".js"),"utf8");
const consoleScript=read("console");
const at="2026-01-05T14:00:00Z",ref=i=>String(i).repeat(64);
function boot(){
  const env={window:{},ResearchRank:require("../../web/rank.js"),document:{createElement(tag){
    return {tag,isConnected:true,textContent:"",children:[],
      append(...rows){this.children.push(...rows)},setAttribute(k,v){this[k]=v},addEventListener(k,f){this[k]=f},
      get all(){return [this,...this.children.flatMap(x=>x.all)]},
      get text(){return this.all.map(x=>x.textContent).join(" ")},
      get inputs(){return this.all.filter(x=>x.type==="checkbox")},
      get save(){return this.all.find(x=>x.tag==="button")}};
  }}};
  vm.runInNewContext(consoleScript.slice(0,consoleScript.indexOf("const words="))+
    consoleScript.split("\n").filter(line=>/^function (button|details)\(/.test(line)).join("\n")+read("public-research"),env);
  const e={observed_at:at,stage:"采购承诺",fact:"某机构的合同",url:"https://www.usaspending.gov/award/CONT_AWD_TEST"};
  const r={status:"ready",next_at:"2026-01-26T14:00:00Z",proposal:{at,version:ref(1),directions:[
    {ref:ref(2),sector:"部门",segment:"服务",demand:"多方承诺",evidence:[e],counterevidence:[{...e,url:e.url+"?private=1"}]}]},
    handoff:{at,version:ref(3),proposal:ref(1)},census:{at,version:ref(4),proposal:ref(1),companies:[
      {symbol:"EX",name:"示例",directions:[ref(2)],scores:{growth:0},evidence:[e]}]}};
  return {d:{as_of:at,mode:"fixture",owner_flow:{public_research:r}},r,panel:env.window.PublicResearch.panel};
}
function toggle(input){input.checked=!input.checked;input.onchange();}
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
  const page=panel(d,async()=>{throw Error("changed")});
  const inputs=page.inputs;
  for(const input of inputs.slice(0,50))toggle(input);
  assert.ok(inputs[50].disabled);await page.save.click();
  assert.match(page.text,/尚未确认保存/);assert.equal(page.save.disabled,false);
});
