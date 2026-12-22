// Offline DOM fixture exercising only the projection after review validation.
"use strict";
const assert = require("node:assert/strict");
class Element {
  children = [];
  value = "";
  text = "";
  append(...nodes) { this.children.push(...nodes); }
  insertBefore(n,ref) { this.children.splice(this.children.indexOf(ref),0,n); }
  replaceChildren(...nodes) { this.children = nodes; }
  setAttribute(k,v) { this[k] = v; }
  set textContent(v) { this.text = String(v); }
  get textContent() { return this.text + this.children.map(n => n.textContent).join(""); }
  get valueAsNumber() { return this.value === "" ? NaN : Number(this.value); }
  all() { return [this,...this.children.flatMap(n => n.all())]; }
}
globalThis.document = {createElement:()=>new Element()};
require("../../web/rank.js");
require("../../desktop/overview.js");
const {mount} = globalThis.ResearchOverview;
const root = new Element(), layout = new Element();
root.append(layout);
mount(root,layout,{});
assert.deepEqual(root.children,[layout]);
const companies = ["AAA","BBB"].map((symbol,i) => ({
  symbol,category:"group"+i,name:"name"+i,assessment:["RESEARCH"],
  scores:[null,4,4,4,4,4].map(value => ({value})),sources:[{}]
}));
const empty = {forecast:null,observations:[],news:[],issues:[],observed_at:null};
const at = "2024-03-05T23:00:00Z";
const row = {...empty,observed_at:at,forecast:{kind:"NO_PREDICTION",reason_codes:["NO_FREE_MINUTE_SOURCE","NO_REVIEWED_PRIOR","NO_VALIDATED_SLOT_MODEL",
  "DAILY_GAP","OBSERVED_AFTER_TIMEOUT","NO_FEED"],slot_end:at},
  observations:["2024-03-04","2024-03-05"].map(trading_date => ({
    trading_date,return_bps:0,snapshot_ref:"PRIVATE",missing_fields:["after_hours_bps"]
  })),issues:["ROW_ISSUE"],news:[{title:"<img>",observed_at:at,source:"test"}]};
const runtime = {effective_sessions:0,required_sessions:10,as_of:"2024-03-10T07:00:03.999999Z",source:"test",companies:{BBB:empty,AAA:row}};
const before = JSON.stringify({companies,runtime});
let selected, active = true;
mount(root,layout,{companies,runtime},(symbol,group) => {
  assert.equal(layout.hidden,false);
  selected = [symbol,group];
}, () => active);
const find = cls => root.all().filter(n => n.className === "ov-"+cls);
const get = cls => find(cls)[0];
const select = i => find("tab")[i].onclick();
assert.equal(layout.hidden,true);
assert.match(get("view").textContent,/研究试算 · 暂不排名.*样本不足/);
assert.match(get("time").textContent,/03:00:03 ET/);
assert.equal(get("time").title,runtime.as_of);
assert.match(get("total").textContent,/3.25 – 4.25覆盖 75%/);
assert.equal(find("na").length,2);
get("weight").value = "";
get("weight").oninput();
assert.doesNotMatch(get("view").textContent,/3.25/);
get("weight").value = "20";
find("weight")[1].value = "20";
get("weight").oninput();
assert.match(get("total").textContent,/覆盖 80%/);
select(1);
assert.equal(find("metric").length,12);
assert.equal(find("weight").length,0);
assert.match(get("total").textContent,/3.25 – 4.25覆盖 75%/);
assert.match(get("view").textContent,/默认权重.*采集于 .*18:00:00 ET/);
select(0);
get("weight").value = "";
get("weight").oninput();
get("reset").onclick();
assert.match(get("total").textContent,/覆盖 75%/);
get("category").value = "group1";
get("category").onchange();
assert.equal(get("company").textContent,"BBB");
get("search").value = "aaa";
get("search").oninput();
assert.equal(find("card").length,0);
get("category").value = "";
get("category").onchange();
get("evidence").onclick();
assert.deepEqual(selected,["AAA",3]);
select(1);
assert.equal(get("track").textContent,"AAA");
assert.match(get("view").textContent,/2024-03-042024-03-05.*待核新闻.*<img>.*ROW_ISSUE/);
assert.doesNotMatch(get("view").textContent,/PRIVATE|RESEARCH|NO_FEED/);
get("track").onclick();
assert.deepEqual(selected,["AAA",4]);
select(2);
assert.match(get("view").textContent,/时段截止.*NO_PREDICTION.*NO_FEED.*BBB本轮未附记录/);
assert.doesNotMatch(get("view").textContent,/RESEARCH|ROW_ISSUE|<img>|2024-03-04|试算/);
assert.equal(JSON.stringify({companies,runtime}),before);

assert.match(get("reasons").textContent,/未生成预测.*免费分钟行情源.*先验.*时段模型.*日线.*20 秒.*未映射/);
assert.match(get("codes").textContent,/NO_FREE_MINUTE_SOURCE.*NO_FEED/);
assert.match(get("stop").textContent,/18:00:00 ET/);
select(0);
active = false;
const snapshot = root.textContent;
get("search").value = "unmatched";
get("search").oninput();
get("company").onclick();
select(1);
assert.equal(root.textContent,snapshot);
assert.deepEqual(selected,["AAA",4]);
assert.equal(layout.hidden,true);
