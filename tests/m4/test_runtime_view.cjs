// Offline synthetic UI regression. No approval, evidence, packet file or connection.
"use strict";
const {readFileSync} = require("node:fs");
const {resolve} = require("node:path");
const {runInNewContext} = require("node:vm");
const assert = require("node:assert/strict");

class Element {
  children = [];
  text = ""; value = "";
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; this.text = ""; }
  set textContent(v) { this.children = []; this.text = String(v); }
  get textContent() { return this.text + this.children.map(n=>n.textContent).join(""); }
  setAttribute(k,v) { this[k] = v; }
  addEventListener() {}
  all() { return [this,...this.children.flatMap(n=>n.all())]; }
}
const dom = {};
const context = {
  document:{
    querySelector:id=>dom[id] ??= new Element(),
    createElement:()=>new Element(),createElementNS:()=>new Element(),
    createTextNode:text=>Object.assign(new Element(),{text}),addEventListener(){}
  },
  addEventListener(){},setTimeout(){},clearTimeout(){},AbortController,URL
};
context.window = context;
for (const file of ["web/rank.js","desktop/review.js"]) {
  runInNewContext(readFileSync(resolve(__dirname,"../..",file),"utf8"),context);
}
const at = "2024-03-05T23:00:00Z";
const empty = {daily:[],adjusted:false,observed_at:null,observations:[],model:null,forecast:null,issues:[],news:[]};
const row = {...empty,observed_at:at,daily:["2024-03-04","2024-03-05"].map((date,i)=>
  ({date,open:1,high:2,low:1,close:i+1,volume:100})),
  forecast:{kind:"NO_PREDICTION",slot_end:at,reason_codes:["MISSING"]},
  observations:[{trading_date:"2024-03-05",volume_ratio:null,return_bps:0,gap_bps:null,
    open_position:0,close_position:1,after_hours_bps:null,ma_distance_sigma:null,pattern_text:null,
    snapshot_ref:"PRIVATE_REF",missing_fields:["gap_bps"]}],
  model:{mean_bps:1,sigma_bps:2,effective_sessions:7,weight:0.4,beta_market:1,beta_sector:null,
    status:"degraded",reason:"RAW_CLOSE",warnings:["RAW_CLOSE"]},
  news:[{title:"<img>",url:"https://example.invalid/a",source:"test",observed_at:at}]};
const data = {schema:1,purpose:"candidate_review",batch:"test",topic:"test",as_of:at,
  valid_until:"2099-01-01T00:00:00Z",companies:["AAA","BBB"].map(symbol=>({
    symbol,name:"test",category:"test",observation_at:at,facts:["fact"],management:[],assessment:["assessment"],
    risks:[],watch:[],gaps:[],scores:Array(6).fill({value:null,reason:"test"}),
    sources:[{id:"A1",publisher:"test",title:"test",url:"https://example.invalid",date:"2024-03-05",
      seen_at:at,locator:"test",accepted_at:null,checked_at:at,index_url:null}]
  }))};
const load = d=>context.CandidateDesk.accept(JSON.stringify(d));
const root = dom["#workspace"], find = name=>root.all().filter(n=>n.className===name);
const tabs = ()=>find("switch")[0].children;
assert.ok(load(data));
assert.equal(tabs().length,4);
data.runtime = {run_id:"test",as_of:at,version:"v1",mode:"shadow",effective_sessions:0,required_sessions:10,
  source:"test",notices:[],companies:{AAA:row,BBB:empty}};
assert.ok(load(data));
assert.equal(tabs()[4]["aria-pressed"],"true");
assert.equal(find("day-chart").length,1);
assert.match(root.textContent,/0 \/ 10/);
assert.doesNotMatch(root.textContent,/PRIVATE_REF|NaN|undefined/);
tabs()[5].onclick();
assert.match(root.textContent,/MISSING/);
assert.match(root.textContent,/RAW_CLOSE/);
find("company")[1].onclick();
assert.doesNotMatch(root.textContent,/MISSING|RAW_CLOSE/);
tabs()[4].onclick();
assert.equal(find("day-chart").length,0);
function checkRun(change, expected) {
  const copy = structuredClone(data);
  change(copy.runtime.companies.AAA,copy.runtime);
  assert.ok(load(data));
  assert.equal(load(copy),expected);
  if (!expected) assert.equal(root.textContent,"");
}
for (const setTime of [
  (r,t)=>r.observed_at=t, (r,t)=>r.news[0].observed_at=t, (r,t)=>r.forecast.slot_end=t
]) {
  for (const t of [at,"2024-03-05T18:00:00.000000-05:00","2024-03-06T04:30:00.0+05:30"])
    checkRun(r=>setTime(r,t),true);
  for (const t of ["2024-03-05T23:00:00.000001Z","2024-03-05T18:00:00.000001-05:00",
    "2024-02-30T23:00:00Z","2024-03-04T24:00:00Z","2024-03-05T22:00:00",
    "2024-03-05T22:00:00.1234567Z","2024-03-05T22:00:00+00:60","2024-03-05T22:00:00+24:00"])
    checkRun(r=>setTime(r,t),false);
  for (const [suffix,ok] of [["123455",true],["123456",true],["123457",false]])
    checkRun((r,run)=>{
      run.as_of="2024-03-05T23:00:00.123456Z";
      setTime(r,"2024-03-05T18:00:00."+suffix+"-05:00");
    },ok);
}
checkRun((r,run)=>run.as_of="2024-04-31T23:00:00Z",false);
checkRun((r,run)=>{
  run.companies.AAA = empty;
  run.as_of = "2024-03-05T22:59:59.999999Z";
},false);
checkRun(r=>r.observed_at="2024-03-05T14:05:00Z",false);
checkRun(r=>{
  r.observed_at="2024-03-05T14:05:00Z";
  r.daily.pop();
  r.observations[0].trading_date="2024-03-04";
},true);
for (const [date,before,close] of [
  ["2024-03-05","20:59:59.999999","21:00:00"],
  ["2024-03-11","19:59:59.999999","20:00:00"]
]) {
  for (const [hour,ok] of [[before,false],[close,true]]) {
    for (const series of ["daily","observations","both"]) checkRun((r,run)=>{
      run.as_of=date+"T23:00:00Z";
      r.observed_at=date+"T"+hour+"Z";
      r.daily[1].date=date;
      r.observations[0].trading_date=date;
      if (series !== "both") r[series]=[];
    },ok);
  }
}
checkRun(r=>r.observed_at="2024-03-06T01:00:00+04:00",true);
checkRun(r=>r.observed_at="2024-03-06T00:59:59.999999+04:00",false);
for (const mutate of [
  r=>r.daily.reverse(),r=>r.daily[0].close="1",r=>r.forecast.kind="SIGNAL",r=>r.model.weight=2,
  r=>r.news[0].url="file:///test",r=>r.observed_at="2099-01-01T00:00:00Z",
  r=>r.observations[0].close_position=3,r=>r.secret=true
]) {
  const bad = structuredClone(data);
  mutate(bad.runtime.companies.AAA);
  assert.ok(load(data));
  assert.equal(load(bad),false);
  assert.equal(root.textContent,"");
}
assert.equal(context.CandidateDesk.accept(JSON.stringify(data).replace('"close":1','"close":1e999')),false);
delete data.runtime;
assert.ok(load(data));
assert.equal(tabs().length,4);
console.log("runtime view passed");
