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

// No private input. Arithmetic fixtures exercise stage boundaries and unequal denominators.
assert.equal(find("tab").length,4);
document.createElementNS = () => new Element();
const blank = {phase:"warmup",issued:0,scored:0,hits:0,votes:0,mae:null,rmse:null,zero_mae:null,
  zero_rmse:null,gain:null,version:null,through:null,updated:null,unavailable:0,pre:null,p80:null,p90:null,high:null};
const scored = {...blank,phase:"development",issued:1,scored:1,hits:1,votes:1,mae:1,rmse:1,
  zero_mae:2,zero_rmse:2,gain:0.2,version:"a".repeat(12),updated:"b".repeat(12),through:"2001-01-02"};
const report = {schema:"HIST-03",run_at:at,eligible:false,day_credit:0,daily:[
  {...blank,day:"2001-01-02"},
  {...scored,day:"2001-01-03",pre:321,p80:1,p90:1,high:0},
  {...scored,day:"2001-01-04",pre:0,issued:4,scored:3,votes:3,mae:3,rmse:3,gain:-0.4,updated:"c".repeat(12)},
  {...blank,day:"2001-01-05",phase:"missing",unavailable:4}
],minute:[
  {...scored,day:"2001-02-01",unavailable:17},
  {...blank,day:"2001-02-02",phase:"embargo"},
  {...scored,day:"2001-02-05",phase:"frozen",version:"d".repeat(12),updated:null,mae:7,rmse:7,gain:0,votes:0,hits:0}
]};
function mountReport(data) {
  let removed = false;
  document.querySelector = key => {
    assert.equal(key,"template#replay-data");
    if (removed) return null;
    return {content:{textContent:typeof data === "string" ? data : JSON.stringify(data)},remove(){removed = true;}};
  };
  root.replaceChildren(layout);
  mount(root,layout,{companies,runtime},() => {},() => active);
  assert.equal(removed,true);
}
active = true;
for (const invalid of ["{", {...report,minute:[{...report.minute[0],pre:22}]}, {...report,eligible:true},{...report,day_credit:1},
  {...report,daily:[report.daily[2],report.daily[1]]},
  {...report,daily:[{...report.daily[1],through:"2001-01-03"}]},
  {...report,daily:[{...report.daily[1],votes:2}]},
  {...report,daily:[{...report.daily[1],gain:null}]}]) {
  mountReport(invalid);
  assert.equal(find("tab").length,4);
}
mountReport(report);
assert.equal(find("tab").length,5);
select(3);
assert.equal(layout.hidden,false);
select(4);
assert.equal(layout.hidden,true);
assert.match(get("view").textContent,/不晋级.*不计真实影子日/);
assert.equal(get("date").textContent,"2001-01-05");
assert.match(get("stage-note").textContent,/缺数据.*截至 2001-01-04/);
const totals = () => find("strip")[1].textContent;
assert.match(totals(),/50.0%2 \/ 4.*2.50.*差 \+0.50.*2.65.*-0.1000/);
assert.equal(find("strip")[0].textContent.includes("—"),true);
assert.equal(get("plot").children[1].children.length,5);
find("step")[1].onclick();
assert.match(get("coverage").textContent,/4 \/ 3 \/ 1.*0 \/ 330 分钟.*321 \/ 660 分钟/);
assert.equal(get("date").textContent,"2001-01-04");
const move = index => { get("cursor").value = String(index); get("cursor").oninput(); };
move(1);
assert.match(totals(),/100.0%.*差 -1.00.*\+0.2000/);
assert.doesNotMatch(get("view").textContent,/2001-01-04|2001-01-05|cccccccccccc|冻结验证累计/);
assert.equal(get("plot").children[1].children.length,4);
assert.match(get("coverage").textContent,/0 \/ 1.*1 \/ 1.*321 \/ 330 分钟/);
find("step")[0].onclick();
assert.equal(find("strip").length,0);
assert.doesNotMatch(get("view").textContent,/aaaaaaaaaaaa|2001-01-03/);
find("toggle")[1].onclick();
assert.match(get("progress").textContent,/2001-02-05冻结验证/);
assert.match(totals(),/冻结验证累计1 条已核.*无非零结果.*7.00.*0.0000/);
assert.doesNotMatch(get("view").textContent,/开发回放累计|aaaaaa|2001-02-01/);
find("toggle")[3].onclick();
assert.match(get("chart").textContent,/暂无可绘制/);
move(1);
assert.match(get("phase").textContent,/隔离/);
assert.doesNotMatch(get("view").textContent,/dddddddddddd|2001-02-05/);
move(0);
assert.match(get("coverage").textContent,/17.*无同期/);
assert.doesNotMatch(get("coverage").textContent,/ETF/);
const held = root.textContent;
active = false;
move(2);
find("step")[3].onclick();
find("toggle")[0].onclick();
find("toggle")[4].onclick();
select(3);
assert.equal(root.textContent,held);

// Optional third track, with synthetic counts and dates unrelated to the private sample.
active = true;
const dayAt = i => new Date(Date.UTC(2002,0,i+1)).toISOString().slice(0,10);
const midpoint = Array.from({length:225},(_,i) => {
  const day = dayAt(i);
  if (i<60) return {...blank,day};
  if (i===60 || i===164) return {...blank,day,phase:"embargo"};
  if (i<164) return {...scored,day,p80:0,p90:0,through:dayAt(i-2)};
  const frozen = {...blank,day,phase:"frozen",version:"e".repeat(12),through:dayAt(163)};
  if (i===165) return {...frozen,unavailable:177};
  if (i===224) return {...scored,...frozen,issued:4,scored:3,hits:2,votes:3,
    mae:3,rmse:3,zero_mae:2,zero_rmse:2,gain:-0.4,p80:1,p90:2};
  return {...scored,day,phase:"frozen",version:frozen.version,through:frozen.through,updated:null,p80:1,p90:1};
});
const third = {...report,midpoint,midpoint_quality:"S57",midpoint_at:"2003-01-02T12:00:03.234567-05:00"};
const trackNames = () => get("tracks").children.map(b => b.textContent);
const change = (i,values) => midpoint.map((r,j) => i===j ? {...r,...values} : r);
for (const problem of [
  {midpoint_quality:null}, {midpoint_quality:"S58"}, {midpoint_at:"2003-01-02T12:00:00"},
  {midpoint_at:"2003-02-30T12:00:00Z"}, {midpoint_at:"2003-07-01T12:00:00-05:00"},
  {midpoint:midpoint.slice(0,-1)}, {midpoint:change(0,{day:"2002-13-01"})},
  {midpoint:change(59,{phase:"development"})}, {midpoint:change(60,{phase:"warmup"})},
  {midpoint:change(164,{phase:"frozen"})}, {midpoint:change(165,{phase:"development"})},
  {midpoint:change(61,{through:dayAt(60)})}, {midpoint:change(61,{issued:178})},
  {midpoint:change(164,{updated:"a".repeat(12)})}, {midpoint:change(165,{p80:0,p90:0})},
  {midpoint:change(224,{p90:null})}, {midpoint:change(224,{p80:3})},
  {midpoint:change(224,{p90:4})}, {midpoint:change(224,{updated:"b".repeat(12)})},
  {midpoint:change(224,{version:"a".repeat(12)})}, {midpoint:change(224,{through:dayAt(161)})}
]) {
  mountReport({...third,...problem});
  select(4);
  assert.deepEqual(trackNames(),["日线","分钟"]);
  assert.equal(find("quality").length,0);
}
mountReport(third);
select(4);
assert.deepEqual(trackNames(),["日线","分钟","市场中间价"]);
find("toggle")[2].onclick();
assert.equal(get("time").title,third.midpoint_at);
assert.equal(get("date").textContent,dayAt(224));
assert.match(get("scope").textContent,/中间价.*实际成交价/);
assert.match(get("quality").textContent,/S57.*已查看.*隔离.*重跑.*不能作为独立验证/);
assert.match(get("view").textContent,/不适用 β/);
assert.match(get("phase").textContent,/冻结复核/);
assert.match(find("strip")[0].textContent,/预测 4 · 已核 3.*66.7%.*差 \+1.00/);
assert.match(totals(),/冻结复核累计预测 62 · 已核 61.*60 \/ 61/);
assert.match(get("coverage").textContent,/1 \/ 3.*2 \/ 3.*96.7%.*98.4%.*高斯区间.*未使用 ACI/);
assert.doesNotMatch(get("coverage").textContent,/ETF|高波动/);
move(165);
assert.match(get("coverage").textContent,/177.*—.*—/);
assert.doesNotMatch(get("coverage").textContent,/96.7%|NaN|Infinity/);
move(61);
assert.match(totals(),/开发回放累计预测 1 · 已核 1/);
assert.match(get("coverage").textContent,/0.0%.*0.0%/);
assert.doesNotMatch(get("view").textContent,/eeeeeeeeeeee|冻结复核累计/);
find("toggle")[0].onclick();
assert.equal(get("time").title,report.run_at);
assert.doesNotMatch(get("view").textContent,/中间价方案封存|S57|冻结复核累计/);
assert.match(totals(),/50.0%2 \/ 4/);
find("toggle")[1].onclick();
assert.equal(get("date").textContent,"2001-02-05");
assert.match(totals(),/冻结验证累计1 条已核/);
active = false;
find("toggle")[2].onclick();
assert.equal(get("date").textContent,"2001-02-05");

// Keep the calibration denominator and the narrower factor contrast independent.
active = true;
const depth = Array.from({length:414},(_,i) => {
  const r = {...blank,day:dayAt(i),intervals:0,depth_gain:null,base_only:0,train_days:0,short:false};
  return i < 412 ? r : {...r,...scored,version:"f".repeat(12),updated:null,day:dayAt(i),
    train_days:120,through:dayAt(i-2),depth_gain:i === 412 ? -0.3 : 0.1,intervals:i-412,
    p80:i === 412 ? null : 0,p90:i === 412 ? null : 1,issued:3,scored:2};
});
const fourth = {...third,depth,depth_at:"2004-06-15T14:30:00Z"};
for (const patch of [{intervals:3},{train_days:59},{depth_gain:null},{through:dayAt(412)},
                      {short:true},{p80:2},{p90:null},{version:null},{updated:"d".repeat(12)}]) {
  mountReport({...fourth,depth:[...depth.slice(0,-1),{...depth.at(-1),...patch}]});
  select(4);
  assert.deepEqual(trackNames(),["日线","分钟","市场中间价"]);
}
mountReport(fourth);
select(4);
assert.deepEqual(trackNames(),["日线","分钟","市场中间价","挂量校准"]);
find("toggle")[3].onclick();
assert.match(get("coverage").textContent,/累计加入挂量的对数分差-0.100000/);
assert.match(get("coverage").textContent,/累计 80% \/ 90% 覆盖率0.0% · 100.0%/);
assert.equal(get("time").title,fourth.depth_at);
move(412);
assert.match(get("coverage").textContent,/累计 80% \/ 90% 覆盖率— · —/);
assert.doesNotMatch(get("view").textContent,/NaN|Infinity/);
mountReport({...fourth,midpoint:null});
select(4);
assert.deepEqual(trackNames(),["日线","分钟","挂量校准"]);
find("toggle")[2].onclick();
assert.match(get("coverage").textContent,/已校准格/);

// A date-aligned filing note is supplemental. No new model, shared denominator or score.
const filings = [
  {day:"2001-01-03",checks:2,with_evidence:0,new_facts:0,total_facts:0,
    cycle_at:"2001-01-02T23:59:00-05:00",components:0},
  {day:"2001-01-04",checks:4,with_evidence:3,new_facts:5,total_facts:5,
    cycle_at:null,components:null},
  {day:"2001-01-05",checks:3,with_evidence:1,new_facts:0,total_facts:5,
    cycle_at:"2001-01-04T23:59:00.123456-05:00",components:2}
];
const mountFilings = data => { mountReport(data); select(4); };
const invalidEntry = patch => [...filings.slice(0,-1),{...filings.at(-1),...patch}];
for (const bad of [null,[],{},[null],filings.slice(0,2),[filings[0],filings[2]],
  [{...filings[0],total_facts:1},...filings.slice(1)],
  ...[{checks:0},{checks:true},{checks:0.5},{with_evidence:4},{with_evidence:-1},
     {new_facts:-1},{total_facts:6},{day:undefined},{day:"2001-01-04"},{extra:1},
     {components:null},{components:-1},{components:0.25},{cycle_at:null},{cycle_at:undefined},
     {cycle_at:"2001-01-04T15:23:00Z"},{cycle_at:"2001-01-04T12:00:00-04:00"},
     {cycle_at:"2001-01-05T00:00:00-05:00"},{cycle_at:"2001-01-04T15:23-05:00"},
     {cycle_at:"2000-02-30T23:59:00-05:00"}].map(invalidEntry)]) {
  mountFilings({...fourth,filings:bad});
  assert.deepEqual(trackNames(),["日线","分钟","市场中间价","挂量校准"]);
  assert.equal(find("filings").length,0);
  assert.match(totals(),/50.0%2 \/ 4/);
}
mountFilings({...third,filings});
assert.equal(find("filings").length,0);
mountFilings({...fourth,depth:null,filings});
assert.equal(find("filings").length,0);
mountFilings({...fourth,filings});
assert.deepEqual(trackNames(),["日线","分钟","市场中间价","挂量校准"]);
assert.equal(get("filings")["data-day"],get("date").textContent);
assert.match(get("filings").textContent,/发行人档案回放 · 独立研究.*第三方归档时间近似，未进模型与真实影子/);
assert.match(get("filing-stats").textContent,/3 次.*1 个.*0 项.*5 项/);
assert.match(get("filing-cycle").textContent,/三周更新日 2001-01-04 ET.*当期可核的 Rule of 40 分项 · 2 项/);
assert.match(totals(),/50.0%2 \/ 4/);
move(2);
assert.match(get("filing-cycle").textContent,/未到三周更新周期/);
assert.doesNotMatch(get("filing-cycle").textContent,/0 项|0 分|2001-01-04|2 项/);
move(1);
assert.match(get("filing-stats").textContent,/2 次.*0 个.*0 项.*0 项/);
assert.match(get("filing-cycle").textContent,/2001-01-02 ET.*0 项/);
assert.doesNotMatch(get("filings").textContent,/2001-01-04|5 项/);
move(0);
assert.equal(find("filings").length,0);
move(3);
for (const i of [1,2,3]) {
  find("toggle")[i].onclick();
  assert.equal(find("filings").length,0);
}
find("toggle")[0].onclick();
assert.equal(find("filings").length,1);
active = false;
move(0);
assert.equal(get("filings")["data-day"],"2001-01-05");

// Risk is a daily supplement to the existing fourth track. The denominator includes base-only slots.
active = true;
const riskDepth = depth.map((r,i) => {
  if (i === 409) return {...r,short:true};
  if (i === 410 || i === 411) return {...depth[412],day:r.day,through:dayAt(i-2),issued:i-410,scored:0,
    hits:0,votes:0,mae:null,rmse:null,zero_mae:null,zero_rmse:null,gain:null,depth_gain:null};
  return i === 413 ? {...r,base_only:3} : r;
});
const risk = riskDepth.map((d,i) => {
  const active = i >= 410 && i !== 412;
  const r = {day:d.day,version:active ? "9".repeat(12) : null,active,issued:d.issued+d.base_only,
    n:d.scored,band_n:0,gain_old:null,gain_zero:null,gain_same:null,abs80:0,abs90:0,norm80:0,norm90:0};
  if (i === 412) return {...r,gain_old:0,gain_zero:-0.1,gain_same:-0.1};
  if (i === 413) return {...r,n:5,band_n:4,gain_old:0.003,gain_zero:-0.005,gain_same:-1e-8,
    abs80:2,abs90:3,norm80:0,norm90:4};
  return r;
});
const riskPacket = {...fourth,filings,depth:riskDepth,risk};
const badRisk = (patch,index=413) => risk.map((r,i) => index === i ? {...r,...patch} : r);
const openDepth = () => get("tracks").children.at(-1).onclick();
for (const bad of [undefined,null,{},[],risk.slice(1),[...risk.slice(0,-1),null],
  badRisk({gain_old:1},412),badRisk({version:"a".repeat(12)},412),badRisk({gain_same:0},411),
  badRisk({abs80:1,abs90:1},411),badRisk({active:true,version:"9".repeat(12)},409),
  ...[{version:null},{version:"INVALID"},{day:dayAt(412)},{active:1},{issued:5},{n:1},{n:6},
      {band_n:6},{gain_old:null},{gain_same:undefined},{gain_zero:"0"},{abs80:4},{norm90:5},
      {norm80:2,norm90:1},{abs80:-1},{abs90:2.5},{extra:0}].map(x => badRisk(x))]) {
  mountFilings({...riskPacket,risk:bad});
  assert.deepEqual(trackNames(),["日线","分钟","市场中间价","挂量校准"]);
  assert.equal(find("filings").length,1);
  openDepth();
  assert.equal(find("risk").length,0);
  assert.match(get("coverage").textContent,/累计加入挂量的对数分差-0.100000/);
}
mountFilings(riskPacket);
assert.equal(find("filings").length,1);
assert.equal(find("risk").length,0);
openDepth();
assert.equal(get("risk")["data-day"],get("date").textContent);
assert.equal(get("time").title,fourth.depth_at);
assert.match(get("risk").textContent,/六分钟波动率校准.*仅研究.*不晋级.*预测 6 格.*已核 5 格/);
assert.match(get("risk-version").textContent,/9{12}/);
assert.match(get("risk-gains").textContent,/\+0.003000新尺度较好.*-1.00e-8零均值较好.*-0.005000原零预测较好/);
assert.match(get("risk-bands").textContent,/共同已核 4 格.*50.0%2 \/ 4.*75.0%3 \/ 4.*0.0%0 \/ 4.*100.0%4 \/ 4/);
assert.match(get("coverage").textContent,/累计 80% \/ 90% 覆盖率0.0% · 100.0%/);
move(412);
assert.match(get("risk-version").textContent,/回退/);
assert.match(get("risk-gains").textContent,/0.000000持平/);
assert.doesNotMatch(get("risk").textContent,/9{12}|NaN|Infinity|0 \/ 0/);
assert.match(get("risk-bands").textContent,/绝对误差——标准化误差——/);
move(411);
assert.match(get("risk-meta").textContent,/预测 1 格.*已核 0 格/);
assert.equal((get("risk-gains").textContent.match(/暂无可核结果/g) || []).length,3);
move(410);
assert.match(get("risk-meta").textContent,/预测 0 格.*已核 0 格.*拟合版本/);
move(409);
assert.match(get("risk-version").textContent,/短市/);
move(0);
assert.match(get("risk-version").textContent,/热身/);
for (const i of [0,1,2]) {
  get("tracks").children[i].onclick();
  assert.equal(find("risk").length,0);
}
mountFilings({...riskPacket,midpoint:null});
openDepth();
assert.equal(find("risk").length,1);
active = false;
move(412);
assert.equal(get("risk")["data-day"],dayAt(413));

// Anonymous arithmetic rows. The upstream projector checks the official calendar and receipt chain.
active = true;
const emptyTick = day => ({day,meeting:false,issued:0,n:0,gain:null,advance_n:0,advance_gain:null,
  boundary_n:0,boundary_gain:null});
const fullTick = day => ({day,meeting:true,issued:3,n:3,gain:0.1,advance_n:2,advance_gain:0.2,
  boundary_n:1,boundary_gain:-0.1});
const schedule = risk.map((r,i) => i === 413 ? fullTick(r.day) : emptyTick(r.day));
const weekdays = (year,n) => Array.from({length:366},(_,i) => new Date(Date.UTC(year,0,i+1)))
  .filter(d => d.getUTCFullYear() === year && ![0,6].includes(d.getUTCDay()))
  .filter(d => d.getUTCMonth() || d.getUTCDate() > 1)
  .map(d => d.toISOString().slice(0,10)).slice(-n);
const dates = [...weekdays(2023,250),...weekdays(2024,252)];
const early = dates.map((day,i) => {
  const scored = [249,250,500,501].includes(i);
  const x = {...risk[0],day};
  if (scored) Object.assign(x,{...risk[413],day,issued:5,gain_zero:i===249 ? 9 : i===250 ? -0.2 : 0.1,
    gain_same:i===249 ? 8 : i===250 ? -0.4 : 0.5});
  if (i === 500) Object.assign(x,{n:1,issued:2,band_n:0,abs80:0,abs90:0,norm80:0,norm90:0});
  const source_gap = i===500 ? "TIME_DISCONTINUITY" : scored ? null : "NO_ARCHIVE";
  return {day,role:i<250 ? "warmup" : "stress",model:i>=249 ? "e".repeat(12) : null,
    model_through:i>=249 ? dates[247] : null,refit:i===249,train_days:i>=249 ? 70 : 0,source_gap,
    paired:x.n,hits:i===500 ? 0 : x.n,votes:x.n,abs_sum:i===500 ? 12 : x.n,zero_abs_sum:2*x.n,
    log_score:scored ? (i===249 ? -18 : -3) : null,risk:x,schedule:i===501 ? fullTick(day) : emptyTick(day)};
});
const historical = {...riskPacket,schedule,early,early_at:"2025-01-10T18:00:00-05:00"};
const openEarly = () => get("tracks").children[4].onclick();
mountFilings(historical);
assert.equal(document.querySelector("template#replay-data"),null);
assert.deepEqual(trackNames(),["日线","分钟","市场中间价","挂量校准","早期市场"]);
get("tracks").children[3].onclick();
assert.equal(get("schedule")["data-day"],dayAt(413));
assert.match(get("schedule").textContent,/严格提前.*整点.*预定日.*\+0.100000.*\+0.200000.*-0.100000/);
assert.doesNotMatch(get("schedule").textContent,/年内/);
move(412);
assert.match(get("schedule").textContent,/同钟普通日.*—/);
openEarly();
assert.equal(get("time").title,historical.early_at);
assert.equal(get("cursor").max,"501");
assert.match(get("phase").textContent,/压力复算/);
assert.match(get("scorecard").textContent,/2024 年.*3 个已核.*年内累计已核 11 格.*90.9%.*2.0000.*-3.00000.*对零 0.000000.*同尺度对零\+0.200000/);
assert.match(get("schedule").textContent,/年内 · 预定日共 1 日.*不足 10 个/);
assert.match(find("risk-bands").at(-1).textContent,/年内共同已核 8 格.*50.0%.*75.0%.*0.0%.*100.0%/);
assert.match(get("coverage").textContent,/年内拟合次数 \/ 模型版本数0 \/ 1/);
assert.doesNotMatch(get("view").textContent,/NaN|Infinity|18\.00000/);
find("tracks")[1].children[1].onclick();
assert.match(get("plot").textContent,/0\.5000/);
move(500);
assert.match(get("coverage").textContent,/行情时钟中断.*2 \/ 1 \/ 1/);
assert.doesNotMatch(get("view").textContent,/2024-12-31|\+0\.200000/);
move(250);
assert.match(get("scorecard").textContent,/年内累计已核 5 格.*对零 -0.200000.*-0.400000/);
move(249);
assert.equal(get("phase").textContent,"预热反馈");
assert.match(get("scorecard").textContent,/2023 年.*年内累计已核 5 格.*-18.00000.*\+9.000000/);
assert.doesNotMatch(get("view").textContent,/2024 年|压力复算|\+0\.500000/);
move(0);
assert.match(get("coverage").textContent,/无档案/);
assert.doesNotMatch(get("view").textContent,/eeeeeeeeeeee|NaN|Infinity|18\.00000/);
active = false;
move(501);
assert.equal(get("date").textContent,dates[0]);
active = true;
const lastEarly = early.at(-1);
for (const patch of [{early:early.slice(1)},{early_at:"2025-01-10T18:00:00-04:00"},
  ...[{day:dates[500]},{role:"warmup"},{model_through:dates[500]},{train_days:253},{source_gap:"UNKNOWN"},
    {source_gap:"SHORT_SESSION_EXCLUDED"},{paired:6},{votes:6},{abs_sum:-1},{zero_abs_sum:null},{log_score:null},
    {hits:undefined},{symbol:"PRIVATE"},{risk:{...lastEarly.risk,abs90:5}},{schedule:{...lastEarly.schedule,gain:0}}]
    .map(p => ({early:[...early.slice(0,-1),{...lastEarly,...p}]}))]) {
  mountFilings({...historical,...patch});
  assert.equal(trackNames().length,4);
  assert.equal(find("filings").length,1);
  openDepth();
  assert.equal(find("schedule").length,1);
}
for (const bad of [schedule.slice(1),...[{day:dayAt(412)},{meeting:false},{issued:7},{n:0},{advance_n:3},
  {advance_gain:null},{boundary_gain:undefined},{private:true}].map(p => [...schedule.slice(0,-1),{...schedule.at(-1),...p}])]) {
  mountFilings({...historical,schedule:bad});
  get("tracks").children[3].onclick();
  assert.equal(find("schedule").length,0);
  assert.equal(find("risk").length,1);
  openEarly();
  assert.equal(find("schedule").length,1);
}

// Same-day and same-year parameter comparisons. No additional track or live data.
const tuning = early.map((r,i) => {
  const x = r.risk, base = r.log_score;
  return {day:r.day,n:x.n,band_n:x.band_n,base_log:base,base80:x.norm80,base90:x.norm90,
    scale_log:x.n ? base+0.1 : null,match_log:x.n ? base-0.25 : null,
    joint_log:x.n ? base+({249:4,250:0.3,500:-0.3,501:0.6})[i] : null,
    joint_abs:({249:20,250:2,500:3,501:6})[i] ?? 0,
    joint80:x.band_n ? (i===501 ? 3 : 2) : 0,joint90:x.band_n ? (i===501 ? 4 : 3) : 0};
});
const tuned = {...historical,tuning,tuned_at:"2025-01-11T10:01:02.123456-05:00"};
const withTune = (patch,index=501) => tuning.map((r,i) => i===index ? {...r,...patch} : r);
function showTune(data) {
  mountFilings(data);
  assert.equal(find("tuning").length,0);
  assert.equal(trackNames().length,5);
  openEarly();
}
showTune(historical);
assert.equal(find("tuning").length,0);
showTune(tuned);
assert.equal(get("tuning")["data-day"],dates[501]);
assert.match(get("tuning").textContent,/调参前后对照.*方向未变.*未晋级.*10:01:02 ET/);
assert.match(get("tune-day").textContent,/组合较原方案\+0\.600000.*已核 5 格.*原方案-3\.000000.*仅调波动-2\.900000.*组合-2\.400000.*同尺度零-3\.250000/);
assert.match(get("tune-year").textContent,/2024 年内累计.*\+0\.200000.*已核 11 格.*ACI 8 格.*改善 2 \/ 3 个已核日/);
assert.match(get("tune-year").textContent,/MAE · bp2\.00001\.0000.*ACI 80%0\.0%62\.5%.*ACI 90%100\.0%87\.5%/);
assert.match(get("tune-year").textContent,/组合对仅调波动 \+0\.100000.*对同尺度零 \+0\.450000/);
move(500);
assert.match(get("tune-day").textContent,/组合较原方案-0\.300000.*ACI 0 格.*ACI 80%——.*ACI 90%——/);
const prefixText = get("view").textContent;
showTune({...tuned,tuning:withTune({joint_log:76,joint_abs:71,joint80:0,joint90:0})});
move(500);
assert.equal(get("view").textContent,prefixText);
move(251);
assert.match(get("tune-day").textContent,/组合较原方案—.*MAE · bp——/);
assert.match(get("tune-year").textContent,/\+0\.300000.*已核 5 格.*改善 1 \/ 1 个已核日/);
move(250);
assert.doesNotMatch(get("tuning").textContent,/2023 年|76\.000000|4\.000000/);
move(249);
assert.match(get("tune-year").textContent,/2023 年内累计.*\+4\.000000.*改善 1 \/ 1/);
move(0);
assert.match(get("tune-year").textContent,/暂无已核日/);
assert.doesNotMatch(get("tuning").textContent,/0 \/ 0|NaN|Infinity|0\.0000/);
get("tracks").children[3].onclick();
assert.equal(find("tuning").length,0);
assert.equal(find("schedule").length,1);
showTune({...tuned,tuning:withTune({base_log:-3+5e-10,joint_log:-3+1.05e-8})});
assert.match(get("tune-day").textContent,/组合较原方案\+1\.00e-8/);
assert.equal(find("tuning").length,1);
for (const patch of [{tuned_at:null},{tuned_at:"2025-01-11T10:00:00-04:00"},{tuning:null},
  {tuning:tuning.slice(1)},{tuning:withTune({joint_abs:1},0)},{tuning:withTune({match_log:0},0)},
  ...[{day:dates[500]},{n:4},{band_n:3},{base_log:-3+2e-9},{base80:1},{base90:3},{joint80:-1},
    {joint90:5},{joint80:3.5},{joint90:2},{joint_abs:-1},{joint_abs:true},{match_log:null},
    {joint_log:"1"},{scale_log:undefined},{private_field:"PRIVATE"}].map(p => ({tuning:withTune(p)}))]) {
  showTune({...tuned,...patch});
  assert.equal(find("tuning").length,0);
  assert.equal(get("scorecard")["data-day"],dates[501]);
  assert.equal(find("schedule").length,1);
  assert.equal(get("view").textContent.includes("PRIVATE"),false);
}
mountFilings({...tuned,early:null});
assert.equal(trackNames().length,4);
assert.equal(find("tuning").length,0);
showTune(tuned);
active = false;
move(249);
assert.equal(get("tuning")["data-day"],dates[501]);

// Calendar boundaries, purely arithmetic fixtures. Never embed issued market data.
active = true;
const clockDays = (first,last,n) => {
  const list = [];
  for (let d=new Date(first); d<=new Date(last); d.setUTCDate(d.getUTCDate()+1))
    if (![0,6].includes(d.getUTCDay())) list.push(d.toISOString().slice(0,10));
  return [list[0],...list.slice(-(n-1))];
};
const s19days = [...clockDays("2020-01-02","2020-12-31",253),...clockDays("2021-01-04","2021-12-31",252)];
const d19days = [...clockDays("2025-01-02","2025-12-31",250),...clockDays("2026-01-02","2026-08-27",164)];
function studySample(list,i,company) {
  const active = i>=(company?23:200);
  const n = active ? 4 : 0, band = i > 200 ? n : 0;
  const row = {day:list[i],n,through:i>1 ? list[i-2] : null,version:active ? scored.version : null,
    hits:active?1:0,votes:n,band_n:band,base80:band,base90:band,joint80:band,joint90:band,
    abs_sum:n,joint_abs:n/2,zero_abs:2*n,base_log:active?-2:null,scale_log:active?-1.9:null,
    joint_log:active?(i===list.length-1?-1:-1.5):null,match_log:active?-1.6:null,zero_log:active?-2.2:null};
  return company ? {...row,trained:i>53,slope:!n?null:i>53?.5:1,beta_log:active?-1.7:null,
    beta_match_log:active?-1.2:null,native_n:band,native80:band,native90:band} : {...row,refit:active,gap:null,issued:n};
}
const transfers = s19days.map((d,i)=>studySample(s19days,i,false));
const issuers = d19days.map((d,i)=>studySample(d19days,i,true));
const d19base = issuers.map(r=>r.n?{...scored,day:r.day,through:r.through,votes:4,scored:4,issued:4,
  p80:r.native80,p90:r.native90}:{...blank,day:r.day});
const studyPacket = {...report,daily:d19base,transfer:transfers,issuer:issuers,
  transfer_at:"2026-12-22T15:00:00-05:00",issuer_at:"2026-12-22T16:00:00-05:00"};
const goStudy = (d,j) => {mountFilings(d);get("tracks").children[j].onclick();};
for(const [title,k,list,split,tab] of [["跨期复验","transfer",transfers,253,2],["日频调参","issuer",issuers,250,3]]) {
  goStudy(studyPacket,tab);
  assert.equal(trackNames()[tab],title);
  assert.equal(get("tuning")["data-day"],list[list.length-1].day);
  assert.match(get("tune-day").textContent,/组合较原方案\+1\.000000/);
  move(split);
  assert.match(get("tune-year").textContent,/改善 1 \/ 1 个已核日/);
  const prior = get("view").textContent;
  function change(x) {return {...studyPacket,[k]:[...list.slice(0,-1),{...list.at(-1),...x}]};}
  goStudy(change({joint_log:120}),tab);
  move(split);
  assert.equal(get("view").textContent,prior);
  move(0);
  assert.match(get("tuning").textContent,/暂无已核日/);
  assert.doesNotMatch(get("tuning").textContent,/NaN|Infinity|120\.00000/);
  for (const x of [{joint80:7},{through:list.at(-2).day},{private_data:"DO_NOT_SHARE"},
                   {hits:8},{day:list.at(-2).day},{joint_log:"1"},
                   k==="issuer"?{native90:3}:{gap:"NO_ARCHIVE"}]) {
    mountFilings(change(x));
    assert.equal(trackNames().includes(title),false);
    assert.equal(trackNames().length,3);
    assert.doesNotMatch(get("view").textContent,/DO_NOT_SHARE/);
  }
}

// Independent arithmetic fixtures for the two optional paired studies. No market observations.
const flowDays = [...clockDays("2017-01-03","2017-12-29",251),...clockDays("2018-01-02","2018-12-31",251),
  ...clockDays("2019-01-02","2019-12-31",252)];
const tailDays = [...s19days,...clockDays("2022-01-03","2022-12-30",251),
  ...clockDays("2023-01-03","2023-12-29",250),...clockDays("2024-01-02","2024-12-31",252)];
function sums(n,improve=1,error=1) {
  const intervals = Math.floor(n/2);
  return {n,log:n*(-3+improve),control:-3*n,matched:-4*n,zero:-5*n,
    absolute:n*error,square:n*error*error,votes:n,hits:Math.floor(n/2),
    g80:Math.floor(n/2),g90:n,intervals,h80:Math.floor(intervals/2),h90:intervals};
}
function pairedSamples(days,late) {
  const limit = late ? 13 : 177;
  return days.map((day,i) => {
    const active = i>=125, n = active ? limit : 0;
    return {day,cutoff:i<2 ? null : days[i-2],regular:true,reason:active ? null : "BASE_WARMUP",
      base_version:active ? "1".repeat(12) : null,version:active ? "2".repeat(12) : null,
      train_days:active ? 60 : 0,slope:active ? .01 : null,base_refit:i===125,refit:i===125,change:false,
      base_issued:active ? 177 : 0,issued:n,missing:0,base:{...sums(active?177:0,0),control:active?-5*177:0},
      all:sums(n),six:sums(active ? (late?5:59) : 0,.5)};
  });
}
const pairFixture = {...studyPacket,flow:pairedSamples(flowDays,false),late:pairedSamples(tailDays,true),
  flow_at:"2026-04-15T11:22:33-04:00",late_at:"2026-04-16T01:02:03Z"};
const pairMode = n => get("paired-modes").children[n].onclick();
for (const [k,label,tab,startIndex] of [["flow","成交方向",4,502],["late","尾盘增量",5,505]]) {
  const list = pairFixture[k], late = k === "late";
  function withChange(i,patch) {
    const copy = list.slice();
    copy[i] = {...copy[i],...patch};
    return {...pairFixture,[k]:copy};
  }
  goStudy(pairFixture,tab);
  assert.deepEqual(trackNames(),["日线","分钟","跨期复验","日频调参","成交方向","尾盘增量"]);
  assert.equal(get("tuning")["data-day"],list.at(-1).day);
  assert.equal(get("tuning")["data-paired"],k);
  assert.match(get("view").textContent,/不作独立盲测.*不计真实影子日/);
  move(startIndex);
  assert.equal(get("phase").textContent,"主检验");
  assert.match(get("tune-year").textContent,/改善 1 \/ 1 个已核日/);
  assert.match(get("tune-head").textContent,/加入候选 − 去掉候选\+1\.000000/);
  const text = get("view").textContent;
  goStudy(withChange(list.length-1,{all:sums(list.at(-1).all.n,99)}),tab);
  move(startIndex);
  assert.equal(get("view").textContent,text);
  pairMode(0);
  assert.equal(get("tuning")["data-mode"],"base");
  assert.match(get("tune-head").textContent,/价格组合 − 原价格方案\+2\.000000/);
  assert.match(get("tune-day").textContent,/同尺度零-4\.000000\+1\.000000原尺度零-5\.000000\+2\.000000/);
  pairMode(2);
  assert.equal(get("date").textContent,list[startIndex].day);
  assert.match(get("tune-head").textContent,/\+0\.500000/);
  assert.match(get("tune-day").textContent,late ? /已核 5 格/ : /已核 59 格/);
  assert.doesNotMatch(get("tune-day").textContent,/发出/);
  move(0);
  assert.match(get("tune-year").textContent,/暂无已核日/);
  assert.doesNotMatch(get("view").textContent,/NaN|Infinity|undefined/);
  assert.match(get("tune-day").textContent,/高斯——ACI——/);
  const n = list[startIndex].issued;
  const partial = late ? {base_issued:168,base:sums(165),issued:4,missing:3,six:sums(1,-.5,3),
    reason:"INTERRUPTED"} : {issued:1,six:sums(0),reason:"FLOW_OR_HISTORY_GAP"};
  goStudy(withChange(startIndex+1,{...partial,all:sums(1,-.5,3)}),tab);
  move(startIndex+1);
  const yearPanel = get("tune-year").textContent;
  assert.match(yearPanel,/\+0\.250000.*改善 1 \/ 2 个已核日/);
  assert.ok(yearPanel.includes("MAE "+((n+3)/(n+1)).toFixed(3)));
  assert.ok(yearPanel.includes("RMSE "+Math.sqrt((n+9)/(n+1)).toFixed(3)));
  assert.match(get("tune-day").textContent,/ACI——/);
  goStudy(withChange(startIndex,{slope:0,change:true,refit:true,version:"3".repeat(12),
    all:sums(n,0),six:sums(late?5:59,0)}),tab);
  move(startIndex);
  assert.match(get("view").textContent,/零权重沿用底模点预测.*0 · 点预测不变.*年内候选系数变化1 次/);
  const final = list.at(-1);
  for (const data of [{...pairFixture,[k]:list.slice(1)},{...pairFixture,[k+"_at"]:"2025-04-15T08:00:00-05:00"},
    ...[{private:"DO_NOT_SHARE"},{cutoff:list.at(-2).day},{change:true},{regular:false},{train_days:253},
        {slope:0},{six:sums(0)},{reason:"BAD"},{all:{...final.all,votes:n+1}},{six:{...final.six,h90:100}},
        {six:{...sums(0),absolute:3}},{base:{...final.base,log:"11"}}].map(x => withChange(list.length-1,x))]) {
    mountFilings(data);
    assert.ok(!trackNames().includes(label));
    assert.equal(trackNames().length,5);
    assert.doesNotMatch(get("view").textContent,/DO_NOT_SHARE/);
  }
}
goStudy(pairFixture,5);
active = false;
const pairedExpired = get("view").textContent;
pairMode(0);
move(0);
assert.equal(get("view").textContent,pairedExpired);

// HIST-20 arithmetic only. The mean stays unchanged, the matched zero has a new sigma.
active = true;
const bandsDays = [...flowDays,...tailDays,...d19days];
const first26 = bandsDays.indexOf("2026-01-02");
assert.equal(first26,2262);
const scaleSums = n => ({...sums(n,.25),matched:-3.75*n});
const bandList = bandsDays.map((day,i) => {
  const trained = i >= 61, used = Math.min(60,Math.max(0,i-62)), enabled = used >= 30;
  const base = trained ? 177 : 0, n = enabled ? 177 : 0;
  const change = i === first26;
  return {day,cutoff:i < 2 ? null : bandsDays[i-2],regular:true,train_days:used,
    base_version:trained ? "1".repeat(12) : null,version:enabled ? i.toString(16).padStart(12,"0") : null,
    reason:enabled ? null : trained ? "SCALE_WARMUP" : "BASE_WARMUP",
    slope:null,multipliers:enabled ? [i<first26?.85:.75,1,1.5] : null,groups:enabled ? [40,100,37] : [0,0,0],
    base_refit:i===61,refit:enabled,change,base_issued:base,issued:n,missing:0,
    base:{...sums(base,0),control:-4*base},all:scaleSums(n),six:scaleSums(n/3)};
});
const bandsPacket = {...pairFixture,bands:bandList,bands_at:"2026-09-02T14:00:00-04:00"};
function bandChange(i,change) {
  const bands = bandList.slice();
  bands[i] = {...bands[i],...change};
  return {...bandsPacket,bands};
}
goStudy(bandsPacket,6);
assert.equal(trackNames().at(-1),"风险校准");
assert.equal(get("tuning")["data-paired"],"bands");
assert.equal(get("tuning")["data-day"],"2026-08-27");
assert.equal(get("tuning")["data-mode"],"all");
assert.match(get("phase").textContent,/已阅开发期至 8 月/);
assert.match(get("view").textContent,/方向、MAE 和 RMSE 不随校准改变/);
assert.doesNotMatch(get("view").textContent,/权重为零|加入与去掉候选|成交方向 · 同格/);
move(first26);
assert.match(get("tune-year").textContent,/对数分提高 1 \/ 1 个已核日/);
assert.match(get("tune-day").textContent,/分组校准 − 原价格组合\+0\.250000.*同尺度零-3\.750000\+1\.000000/);
assert.match(get("coverage").textContent,/重估并改变倍率.*年内倍率变化1 次/);
assert.match(get("band-group").textContent,/× 0\.75000.*当日 40 格 · 年内 40 格/);
assert.match(get("band-coverage").textContent,/2026-01-02.*80% 区间覆盖 50\.0%.*90% 区间覆盖 100\.0%/);
assert.doesNotMatch(get("band-coverage").textContent,/2025|2026-08/);
const bandPrefix = get("view").textContent;
get("band-picker").value = "2019";
get("band-picker").onchange();
assert.equal(get("date").textContent,"2019-12-31");
assert.equal(get("phase").textContent,"历史诊断");
assert.match(get("counts").textContent,/本年 252 个交易日/);
get("band-picker").value = "2026";
get("band-picker").onchange();
assert.equal(get("date").textContent,"2026-08-27");
const finalBand = bandList.at(-1);
goStudy(bandChange(bandList.length-1,{all:{...finalBand.all,log:100}}),6);
move(first26);
assert.equal(get("view").textContent,bandPrefix);
move(first26+1);
assert.match(get("coverage").textContent,/已重估.*年内底模 \/ 校准重估0 次 \/ 2 次.*年内倍率变化1 次/);
pairMode(2);
assert.equal(get("tuning")["data-mode"],"six");
assert.match(get("tune-year").textContent,/已核 118 格/);
assert.match(get("band-strip").textContent,/年内 80 格/);
pairMode(0);
assert.equal(find("band-strip").length,0);
assert.match(get("tune-day").textContent,/价格组合 − 原价格方案\+1\.000000/);
pairMode(1);
move(91);
assert.match(get("coverage").textContent,/分组预热.*29 日 · 至少 30 日/);
assert.match(get("band-strip").textContent,/未启用/);
assert.match(get("band-coverage").textContent,/尚无可核区间/);
assert.match(get("tune-year").textContent,/暂无已核日/);
move(92);
assert.match(get("coverage").textContent,/30 日 · 至少 30 日/);
assert.equal(get("phase").textContent,"历史诊断");
const lastBandIndex = bandList.length-1;
const interruptedBand = {base_issued:8,issued:8,missing:3,groups:[3,4,1],base:sums(5,0),
  all:scaleSums(5),six:scaleSums(2),reason:"TIME_DISCONTINUITY"};
goStudy(bandChange(lastBandIndex,interruptedBand),6);
assert.match(get("coverage").textContent,/行情时钟中断.*3 \/ 3 格/);
assert.match(get("tune-day").textContent,/发出 8 格 · 已核 5 格/);
goStudy(bandChange(lastBandIndex,{regular:false,reason:"SHORT_SESSION_EXCLUDED",base_issued:0,
  issued:0,base:sums(0),all:sums(0),six:sums(0),groups:[0,0,0]}),6);
assert.match(get("coverage").textContent,/短市单列/);
assert.match(get("tune-day").textContent,/高斯——ACI——/);
for (const patch of [{multipliers:[.74,1,1]},{multipliers:[1,1]},{multipliers:[.8,1,1.5],change:false},
  {change:true},{groups:[20,20,20]},{groups:[1,175.5,.5]},{reason:"FLOW_OR_HISTORY_GAP"},
  {train_days:61},{train_days:29},{version:null},{slope:0},{private:"PRIVATE"},
  {all:{...finalBand.all,hits:12}},{all:{...finalBand.all,absolute:1}},
  {all:{...finalBand.all,control:-1}},{all:{...finalBand.all,zero:-1}}]) {
  mountFilings(bandChange(lastBandIndex,patch));
  assert.deepEqual(trackNames(),["日线","分钟","跨期复验","日频调参","成交方向","尾盘增量"]);
}
for (const bad of [{bands_at:"2026-08-27T15:59:00-04:00"},{bands:bandList.slice(0,-1)}]) {
  mountFilings({...bandsPacket,...bad});
  assert.equal(trackNames().includes("风险校准"),false);
}
for (const key of ["late","flow"]) {
  const old = pairFixture[key].slice();
  old[0] = {...old[0],reason:"TIME_DISCONTINUITY"};
  mountFilings({...bandsPacket,[key]:old});
  assert.equal(trackNames().includes(key==="late"?"尾盘增量":"成交方向"),false);
  assert.equal(trackNames().at(-1),"风险校准");
}
goStudy(bandsPacket,6);
active = false;
const oldBandView = get("view").textContent;
get("band-picker").value = "2018";
get("band-picker").onchange();
pairMode(2);
move(0);
assert.equal(get("view").textContent,oldBandView);

// HIST-21. Arithmetic display fixtures only. No issuer observations or production forecasts.
active = true;
const poolRows = issuers.map((r,i) => {
  const n = r.n, trained = i>=54, count = Math.min(120,Math.max(0,i-24));
  const score = (log,mae,votes=n,hits=votes?1:0) =>
    ({log_sum:n*log,abs_sum:n*mae,square_sum:n*mae**2,votes,hits});
  const joint = score(r.joint_log,.5), band = {n:r.band_n,h80:r.joint80,h90:r.joint90};
  const params = {n:count,active:trained,weights:{matched:.25,matched_beta:.25,joint:.25,drift:.25},
    drift:trained ? (i%2?.05:-.05) : 0};
  return {day:r.day,n,trained,params,through:r.through,version:(trained?i:count).toString(16).padStart(12,"0"),
    side:{base:score(r.base_log,1),matched:score(r.match_log,2,0),matched_beta:score(r.beta_match_log,1),
      zero:score(r.zero_log,2,0),beta:score(r.beta_log,1),joint,drift:score(-1,1),fixed:score(-2,1),
      mix:trained ? score(i===250 ? -1.7 : -1.4,1,i===250?0:4) : {...joint}},
    bands:{joint:band,mix:{...band,h80:r.band_n/2}}};
});
const poolPacket = {...studyPacket,pool:poolRows,pool_at:"2026-12-23T12:00:00.123456-05:00"};
const poolFull = {...tuned,...bandsPacket,...poolPacket};
goStudy(poolFull,10);
assert.deepEqual(trackNames(),["日线","分钟","市场中间价","挂量校准","早期市场","跨期复验","日频调参",
  "成交方向","尾盘增量","风险校准","日频组合"]);
assert.equal(get("time").title,poolPacket.pool_at);
assert.equal(get("tuning")["data-day"],poolRows.at(-1).day);
assert.match(get("view").textContent,/原价.*不晋级.*不计真实影子日/);
assert.match(get("tune-day").textContent,/同尺度零\+0\.200000.*同尺度 β.*原联合.*四路等权.*历史漂移/);
assert.match(get("tune-year").textContent,/已核 164 日 · 656 项 · ACI 656 项/);
assert.match(get("pool-weights").textContent,/市场 β25\.00%/);
move(0);
assert.match(get("tuning").textContent,/预热.*暂无已核结果/);
assert.doesNotMatch(get("view").textContent,/NaN|Infinity|2026-08-27|25\.00%/);
move(53);
assert.match(get("view").textContent,/沿用原联合.*29 \/ 120/);
move(54);
assert.match(get("view").textContent,/组合生效.*30 \/ 120.*1 日 \/ 0 次/);
move(250);
assert.match(get("tune-year").textContent,/2026 年内累计.*-0\.100000.*已核 1 日 · 4 项.*ACI 80%50\.0%100\.0%/);
assert.match(get("tune-day").textContent,/方向命中—25\.0%.*暂无可判断方向/);
assert.match(get("coverage").textContent,/1 日 \/ 1 次/);
const poolPick = i => find("tracks")[1].children[i].onclick();
poolPick(4);
assert.match(get("plot").textContent,/暂无可绘制/);
move(251);
for (const [i,expected] of ["+0.2000","-0.2000","0.1000","-1.4000","25%","1.00","50%","100%"].entries()) {
  poolPick(i);
  assert.ok(get("plot").textContent.includes(expected.replace("+","")));
}
function changedPool(f) {
  const pool = poolRows.slice();
  pool[413] = JSON.parse(JSON.stringify(pool[413]));
  f(pool[413]);
  return {...poolPacket,pool};
}
goStudy(poolPacket,4);
move(251);
const poolPrefix = get("view").textContent;
goStudy(changedPool(r => {r.side.mix.log_sum=99;}),4);
move(251);
assert.equal(get("view").textContent,poolPrefix);
move(413);
assert.match(get("tune-day").textContent,/24\.750000/);
for (const bad of [{...poolPacket,pool_at:"2026-12-23T12:00:00.123456-04:00"},
  {...poolPacket,pool_at:"2026-08-27T15:59:59.999999-04:00"},{...poolPacket,pool:poolRows.slice(1)},
  ...[r=>r.params.n--,r=>r.params.weights.joint=0,r=>r.params.active=false,r=>r.params.drift=.11,
    r=>r.side.mix.private="NOT_FOR_DISPLAY",r=>r.side.mix.hits=5,r=>r.side.fixed.abs_sum=-1,
    r=>r.side.zero.votes=1,r=>r.side.matched_beta.log_sum++,r=>r.side.joint.abs_sum++,
    r=>r.bands.mix.n--,r=>r.bands.joint.h80--,r=>r.bands.mix.h90=0,r=>r.through=r.day,
    r=>r.version=null,r=>r.n=3].map(changedPool)]) {
  mountFilings(bad);
  assert.deepEqual(trackNames(),["日线","分钟","跨期复验","日频调参"]);
  assert.doesNotMatch(get("view").textContent,/NOT_FOR_DISPLAY/);
}
mountFilings({...poolPacket,issuer:null});
assert.deepEqual(trackNames(),["日线","分钟","跨期复验"]);
const poolPremature = poolRows.slice();
poolPremature[53] = {...poolRows[53],trained:true,params:{...poolRows[53].params,active:true}};
mountFilings({...poolPacket,pool:poolPremature});
assert.ok(!trackNames().includes("日频组合"));
goStudy(poolPacket,4);
active = false;
const stoppedPool = get("view").textContent;
poolPick(2);
move(0);
assert.equal(get("view").textContent,stoppedPool);

// HIST-22/23. Arithmetic projection only, including deliberately artificial event spacing.
active = true;
const eventIndexes = new Set([2,...Array.from({length:75},(_,i)=>100+30*i)]);
const policyRows = [];
for (const [i,r] of bandList.entries()) {
  const status = r.day==="2020-03-18" ? "quarantine" : eventIndexes.has(i) ? "scheduled" : "ordinary";
  const history = policyRows.slice(0,-1).filter(v=>v.status==="scheduled" && v.complete).length;
  const enabled = history>=15, event = status==="scheduled", complete = r.reason===null;
  const n = complete ? 3 : 0, control = n?-4:null, fixed = n&&event?-3.5:control;
  policyRows.push({day:r.day,status,complete,history,n:Math.min(60,history),active:enabled,
    issued:n,scored:n,control,fixed,adaptive:event&&enabled?-3:fixed,scale:enabled?2:1.5,
    interval:history>=40 && event ? {n,baseline:{h80:1,h90:2,w80:3,w90:4,s80:5,s90:7},
      candidate:{h80:2,h90:3,w80:4,w90:5,s80:5,s90:5}} : null});
}
const policyPacket = {...poolFull,policy:policyRows,policy_at:"2026-12-23T01:02:03.123456-05:00"};
const policyTab = d => goStudy(d,11);
const policyMode = i => get("policy-modes").children[i].onclick();
policyTab(policyPacket);
assert.equal(trackNames().length,12);
assert.equal(trackNames().at(-1),"政策窗口");
assert.equal(get("time").title,policyPacket.policy_at);
assert.equal(get("cursor").max,"75");
assert.equal(get("tuning")["data-day"],policyRows[2320].day);
assert.match(get("policy-gates").textContent,/60 \/ 60 日.*仅满足日数.*35 \/ 60 日.*还差 25 日/);
assert.match(get("tune-day").textContent,/固定减原风险\+0.50000.*90% 覆盖66.7%100.0%.*90% 宽度4.0005.000.*普通减条件 \+2.0000/);
assert.match(get("tune-year").textContent,/75 日 \/ 225 格.*35 日 \/ 105 格/);
move(0);
assert.match(get("tuning").textContent,/未预测.*未应用.*还需 40 次/);
assert.doesNotMatch(get("view").textContent,/NaN|Infinity|2026-08-27/);
move(15);
assert.match(get("policy-facts").textContent,/14 次.*回退 1.5×/);
assert.match(get("policy-gates").textContent,/学习已启用且可核 0 \/ 60 日/);
move(16);
assert.match(get("policy-facts").textContent,/15 次.*2.0000×/);
move(40);
assert.match(get("policy-facts").textContent,/还需 1 次/);
move(41);
assert.match(get("policy-facts").textContent,/40 次.*已配对 3 格/);
assert.match(get("policy-gates").textContent,/条件区间可配对 1 \/ 60 日/);
const policyPrefix = get("view").textContent;
policyMode(1);
assert.equal(get("cursor").max,"2425");
assert.equal(get("date").textContent,policyRows[1300].day);
move(1301);
assert.match(get("tuning").textContent,/同钟普通日.*40 次/);
move(1302);
assert.match(get("policy-facts").textContent,/41 次/);
move(bandsDays.indexOf("2020-03-18"));
assert.match(get("tuning").textContent,/已隔离/);
assert.match(get("tune-day").textContent,/对数分 0 日/);
function changePolicy(i,f) {
  const policy = policyRows.slice();
  policy[i] = JSON.parse(JSON.stringify(policy[i]));
  f(policy[i]);
  return {...policyPacket,policy};
}
policyTab(changePolicy(2320,r => {r.interval.baseline.s90=11;}));
move(41);
assert.equal(get("view").textContent,policyPrefix);
move(75);
assert.match(get("tune-day").textContent,/普通减条件 \+6.0000/);
const policyOnly = {daily:report.daily,minute:report.minute,bands:bandList,bands_at:bandsPacket.bands_at};
for (const bad of [{...policyPacket,policy_at:"2026-12-23T01:02:03.123456-04:00"},
    {...policyPacket,policy:policyRows.slice(1)},changePolicy(1301,r=>r.history++),
    changePolicy(100,r=>r.adaptive++),changePolicy(2,r=>r.issued=1),
    changePolicy(1302,r=>r.interval=policyRows[1300].interval),
    ...[r=>r.complete=false,r=>r.issued=2,r=>r.scored=2,r=>r.active=false,r=>r.scale=4,
      r=>r.interval=null,r=>r.interval.n=0,r=>r.interval.candidate.h90=0,
      r=>r.interval.baseline.s80=-1,r=>r.interval.candidate.s90++,
      r=>r.interval.private="DO_NOT_SHOW"].map(f=>changePolicy(2320,f))]) {
  mountFilings({...report,...policyOnly,policy:bad.policy,policy_at:bad.policy_at});
  assert.deepEqual(trackNames(),["日线","分钟","风险校准"]);
}
// Incomplete events never replenish the history, even when some labels can be scored.
function truncatedPolicy(scored) {
  const bands = bandList.slice(), policy = policyRows.slice();
  const i = 2320, m = scored+117;
  bands[i] = {...bands[i],reason:"SOURCE_TRUNCATED",issued:m+3,base_issued:m+3,
    groups:[m+3,0,0],missing:3,base:sums(m,0),all:scaleSums(m),six:scaleSums(Math.ceil(m/3))};
  const side = {h80:0,h90:1,w80:2,w90:3,s80:4,s90:3};
  policy[i] = {...policy[i],complete:false,scored,interval:scored?{n:scored,baseline:side,candidate:side}:null};
  if (!scored) policy[i] = {...policy[i],control:null,fixed:null,adaptive:null};
  for (let j=i+2; j<policy.length; j++) policy[j] = {...policy[j],history:policy[j].history-1};
  return {...policyPacket,bands,policy};
}
policyTab(truncatedPolicy(1));
assert.match(get("tuning").textContent,/不纳入学习.*3 \/ 1 格/);
assert.match(get("policy-gates").textContent,/60 \/ 60 日/);
policyTab(truncatedPolicy(0));
assert.equal(get("date").textContent,policyRows[2290].day);
move(75);
assert.match(get("tuning").textContent,/缺少结果/);
assert.match(get("policy-gates").textContent,/59 \/ 60 日，还差 1 日/);
policyTab(policyPacket);
active = false;
const finalPolicyView = get("view").textContent;
policyMode(1);
move(1);
assert.equal(get("view").textContent,finalPolicyView);

// HIST-24. Compact test values exercise arithmetic and UI boundaries only.
active = true;
function centerGrid(n,improvement,intervals=true) {
  const hits = Math.floor(n/2), bands = intervals?n:0;
  function arm(x) {
    return [(-3.75+x)*n,n*.5,hits,n,n,hits,hits,bands,Math.floor(.8*bands),Math.floor(.9*bands)];
  }
  return [n,n*2,[-4*n,n,hits,n],[-3.75*n,n*2,0,0],arm(improvement),arm(improvement+.25)];
}
const centerRows = bandList.map((r,i)=>{
  const n = Math.min(252,Math.max(0,i-93));
  return {day:r.day,n,version:n>=60?i.toString(16).padStart(12,"0"):null,
    all:n>=60?centerGrid(177,.5,i>=274):null,six:n>=60?centerGrid(59,.125,i>=274):null};
});
const centerPacket = {...policyPacket,center_at:"2026-12-23T05:00:01.123456-05:00",center:centerRows};
const centerTab = d => goStudy(d,12);
centerTab(centerPacket);
assert.equal(trackNames().length,13);
assert.equal(trackNames().at(-1),"均值校准");
assert.equal(get("time").title,centerPacket.center_at);
assert.equal(get("tuning")["data-center"],"all");
assert.match(get("tune-year").textContent,/164 日 \/ 29028 格.*主方案减原预测 -0\.500000.*时段增量 \+0\.250000/);
assert.match(get("tune-day").textContent,/主方案减零\+0\.500000.*同尺度零.*原预测.*仅斜率.*仅漂移.*加时段/);
assert.match(get("tune-day").textContent,/共同非零格177177.*ACI 有效格177177.*80% 覆盖79\.7%.*90% 覆盖89\.8%/);
assert.match(get("view").textContent,/无净收益证据.*不晋级.*不计真实影子日/);
move(first26);
assert.match(get("tune-year").textContent,/1 日 \/ 177 格/);
assert.match(get("coverage").textContent,/1 日 \/ 1 次/);
const centerPrefix = get("view").textContent;
policyMode(1);
assert.equal(get("tuning")["data-center"],"six");
assert.equal(get("tuning")["data-day"],bandsDays[first26]);
assert.match(get("tune-year").textContent,/主方案减零\+0\.125000.*1 日 \/ 59 格/);
assert.match(get("coverage").textContent,/59 \/ 0 格/);
find("tracks")[1].children[2].onclick();
assert.match(get("plot").textContent,/0\.2500/);
get("band-picker").value="2025";
get("band-picker").onchange();
assert.equal(get("date").textContent,"2025-12-31");
move(152);
assert.match(get("tuning").textContent,/成熟日不足 60.*尚无已核配对/);
assert.doesNotMatch(get("view").textContent,/NaN|Infinity|2026-08-27/);
move(153);
assert.match(get("tuning").textContent,/1 日 \/ 59 格.*ACI 有效格00.*80% 覆盖——/);
function centerChange(i,f) {
  const center = centerRows.slice();
  center[i] = JSON.parse(JSON.stringify(center[i]));
  f(center[i]);
  return {...centerPacket,center};
}
centerTab(centerChange(lastBandIndex,r=>r.all[4][0]=99));
move(first26);
assert.equal(get("view").textContent,centerPrefix);
move(lastBandIndex);
assert.match(get("tune-day").textContent,/0\.55932/);
for (const broken of [{...centerPacket,center_at:"2026-12-23T05:00:01.123456-04:00"},
    {...centerPacket,center:centerRows.slice(1)},centerChange(152,r=>r.all=centerRows[153].all),
    ...[r=>r.n--,r=>r.version=null,r=>r.all[0]--,r=>r.all[1]=-1,r=>r.all[2].push(1),
        r=>r.all[4][4]--,r=>r.all[4][5]++,r=>r.all[4][6]++,r=>r.all[4][8]=177,
        r=>r.all[5][7]--,r=>r.six[1]=500,r=>r.six=null,r=>r.extra="PRIVATE"].map(f=>centerChange(lastBandIndex,f))]) {
  mountFilings({...report,bands:bandList,bands_at:bandsPacket.bands_at,center:broken.center,center_at:broken.center_at});
  assert.deepEqual(trackNames(),["日线","分钟","风险校准"]);
}
const gapCenter = centerRows.map((r,i)=>i===400 ? {...r,all:null,six:null} :
  i>=402 && i<654 ? {...r,n:r.n-1} : r);
const centerParent = bandList.slice();
centerParent[400] = {...bandList[400],reason:"NO_ARCHIVE",issued:0,base_issued:0,groups:[0,0,0],
  base:sums(0),all:sums(0),six:sums(0)};
goStudy({...report,bands:centerParent,bands_at:bandsPacket.bands_at,center:gapCenter,center_at:centerPacket.center_at},3);
move(400);
assert.match(get("coverage").textContent,/无档案.*成熟日252/);
assert.match(get("tune-day").textContent,/尚无已核配对/);
move(402);
assert.match(get("coverage").textContent,/成熟日251/);
move(654);
assert.match(get("coverage").textContent,/成熟日252/);
centerTab(centerPacket);
active = false;
const priorCenter = get("view").textContent;
get("band-picker").value="2019";
get("band-picker").onchange();
policyMode(1);
move(0);
assert.equal(get("view").textContent,priorCenter);

// Arithmetic fixtures only. Unequal sample counts separate equal-day and per-vote aggregation.
active = true;
function stockSample(n,gain,hits) {
  function side(log,width,error=1,votes=n) {
    return {log_score:log,mae:error,mse:error**2,rmse:error,hits:votes?hits:0,votes,
      hit_rate:votes?hits/votes:null,coverage80:.5,coverage90:1,width80:width,width90:width*1.25,
      score80:width+1,score90:width*1.25};
  }
  return {n,active_n:n,side:{primary:side(-3+gain,3),fast:side(-3+gain,3),slow:side(-3+gain,3),
    base:side(-3,2),base_beta:side(-2,2,2),matched_beta:side(-2,3,2),
    base_zero:side(-2,2,2,0),matched_zero:side(-2,3,2,0),zero_native:side(-2,4,2,0)}};
}
const stockDays = clockDays("2002-01-02","2002-08-30",127);
const stockMinute = stockDays.map((day,i) => i>=61 && i<100 ?
  {...scored,day,issued:12,scored:12,through:stockDays[i-2]} : {...blank,day});
const stockRows = stockDays.slice(61,100).map((day,i)=>({day,version:"e".repeat(12),through:stockDays[i+59],
  all:i===0 ? stockSample(2,1,0) : i===2 ? null : stockSample(6,0,6),
  fixed6:i===0 || i===2 ? null : stockSample(2,.25,2)}));
const stockPacket = {...centerPacket,minute:stockMinute,stock:stockRows,stock_at:"2026-12-23T05:00:01.123457-05:00"};
const stockTab = d => goStudy(d,13);
stockTab(stockPacket);
assert.equal(trackNames().at(-1),"个股波动");
assert.equal(get("time").title,stockPacket.stock_at);
assert.equal(get("cursor").max,"38");
assert.equal(get("tuning")["data-stock"],"all");
assert.match(get("view").textContent,/无 ACI/);
move(1);
const stockPrefix = get("view").textContent;
assert.match(get("tune-year").textContent,/\+0\.500000.*75\.0% \(8\)/);
assert.match(get("tune-day").textContent,/80% 覆盖50\.0%.*90% 宽度3\.750.*零预测2\.0000—/);
assert.ok(get("coverage").textContent.includes(stockRows[1].through));
policyMode(1);
assert.equal(get("tuning")["data-stock"],"fixed6");
assert.match(get("tune-year").textContent,/\+0\.250000.*100\.0% \(2\)/);
find("tracks")[1].children[2].onclick();
assert.match(get("graph").textContent,/主方案减同尺度市场 β/);
move(0);
assert.match(get("tune-year").textContent,/没有可核配对/);
move(2);
assert.match(get("tune-day").textContent,/没有可核配对/);
assert.doesNotMatch(get("view").textContent,/NaN|Infinity|undefined/);
function editStock(i,fn) {
  const stock = stockRows.slice();
  stock[i] = JSON.parse(JSON.stringify(stock[i]));
  fn(stock[i]);
  return stock;
}
stockTab({...stockPacket,stock:editStock(38,r=>r.all.side.primary.log_score=100)});
move(1);
assert.equal(get("view").textContent,stockPrefix);
for (const broken of [{stock_at:centerPacket.center_at},{stock:stockRows.slice(1)},
    ...[r=>r.version=null,r=>r.day=stockRows[0].day,r=>r.through=r.day,r=>r.extra=1,r=>r.all=null,
        r=>r.all.n=13,r=>r.all.active_n=0,r=>r.all.side.primary.mae=.1,r=>r.all.side.base.hits--,
        r=>r.all.side.fast.coverage80=.4,r=>r.all.side.matched_beta.width80=2,r=>r.fixed6.active_n=3,
        r=>r.fixed6.side.zero_native.votes=1,r=>r.fixed6.side.zero_native.score80=80,
        r=>r.fixed6.side.primary.hit_rate=null,r=>r.fixed6.side.slow.score90=0
       ].map(f=>({stock:editStock(1,f)}))]) {
  mountFilings({...report,minute:stockMinute,bands:bandList,bands_at:bandsPacket.bands_at,center:centerRows,
    center_at:centerPacket.center_at,stock:stockRows,stock_at:stockPacket.stock_at,...broken});
  assert.deepEqual(trackNames(),["日线","分钟","风险校准","均值校准"]);
}
stockTab(stockPacket);
active = false;
const priorStock = get("view").textContent;
policyMode(1);
find("tracks")[1].children[1].onclick();
move(0);
assert.equal(get("view").textContent,priorStock);

// HIST-27. Synthetic full-day counts only. First ten usable parent days establish the reference.
active = true;
function phaseGrid(n,gain) {
  return [n,-2.75+gain,-3,2,Math.floor(n*.8),Math.floor(n*.9),4,5,4.4,5.5,
    n,Math.floor(n*.7),Math.floor(n*.85),5,6];
}
const phaseRows = bandList.map((b,i) => {
  const n = Math.min(120,Math.max(0,i-104));
  const live = n>=60;
  return {day:b.day,n,version:live ? i.toString(16).padStart(12,"0") : null,update:i===first26,
    all:live ? phaseGrid(177,.5) : null,six:live ? phaseGrid(59,-.25) : null};
});
const phasePacket = {...stockPacket,phase:phaseRows,phase_at:"2026-12-23T05:00:01.123458-05:00"};
const phaseTab = d => goStudy(d,14);
phaseTab(phasePacket);
assert.equal(trackNames().length,15);
assert.equal(trackNames().at(-1),"分时风险");
assert.equal(get("time").title,phasePacket.phase_at);
assert.equal(get("tuning")["data-phase"],"all");
assert.match(get("tune-day").textContent,/主方案减原风险\+0\.500000.*同尺度零 \+0\.750000/);
assert.match(get("tune-year").textContent,/164 日 \/ 29028 格.*MAE.*方向命中.*主 ACI.*80% 覆盖.*90% 全宽5\.0005\.5006\.000/);
assert.match(get("view").textContent,/市场中间价/);
assert.match(get("view").textContent,/不晋级，不计真实影子日/);
assert.match(get("coverage").textContent,/联合版本变化164 次.*倍率表变化1 次/);
move(first26);
const beforePhase = get("view").textContent;
assert.match(get("tune-year").textContent,/1 日 \/ 177 格/);
policyMode(1);
assert.equal(get("tuning")["data-phase"],"six");
assert.match(get("tune-year").textContent,/主方案减原风险-0\.250000.*1 日 \/ 59 格/);
find("tracks")[1].children[1].onclick();
assert.match(get("plot").textContent,/0\.0000/);
get("band-picker").value="2025";
get("band-picker").onchange();
assert.equal(get("date").textContent,"2025-12-31");
move(163);
assert.match(get("tuning").textContent,/成熟日不足 60.*尚无已核配对/);
assert.match(get("coverage").textContent,/成熟日59/);
assert.doesNotMatch(get("view").textContent,/NaN|Infinity|undefined/);
move(164);
assert.match(get("coverage").textContent,/成熟日60/);
function editPhase(i,fn) {
  const phase = phaseRows.slice();
  phase[i] = JSON.parse(JSON.stringify(phase[i]));
  fn(phase[i]);
  return phase;
}
phaseTab({...phasePacket,phase:editPhase(lastBandIndex,r=>r.all[1]=1)});
move(first26);
assert.equal(get("view").textContent,beforePhase);
const phaseSlim = {...report,minute:stockMinute,bands:bandList,bands_at:bandsPacket.bands_at,center:centerRows,
  center_at:centerPacket.center_at,stock:stockRows,stock_at:stockPacket.stock_at,phase_at:phasePacket.phase_at};
for (const bad of [{phase_at:stockPacket.stock_at,phase:phaseRows},{phase:phaseRows.slice(1)},
    {phase:editPhase(163,r=>r.all=phaseGrid(177,0))},{phase:editPhase(164,r=>r.update=true)},
    ...[r=>r.day=phaseRows[200].day,r=>r.n--,r=>r.version=null,r=>r.extra=1,r=>r.six=null,
        r=>r.all[0]--,r=>r.all[9]=-1,r=>r.all[10]=0,r=>r.six[5]=60,r=>r.six[14]=90,
        r=>r.six[1]="PRIVATE"].map(fn=>({phase:editPhase(lastBandIndex,fn)}))]) {
  mountFilings({...phaseSlim,...bad});
  assert.deepEqual(trackNames(),["日线","分钟","风险校准","均值校准","个股波动"]);
}
goStudy({...phaseSlim,phase:editPhase(lastBandIndex,r=>{
  for (const v of [r.all,r.six]) v.splice(10,5,0,0,0,null,null);
})},5);
assert.match(get("tune-day").textContent,/有效格1771770.*90% 全宽5\.0005\.500—/);
active=false;
const expiredPhase = get("view").textContent;
policyMode(1);
find("tracks")[1].children[1].onclick();
move(0);
assert.equal(get("view").textContent,expiredPhase);

// HIST-28 arithmetic only. Day 164 first qualifies for delayed training, 225 first scores.
active = true;
function ampGrid(p,b,silent) {
  const n = p[0], log = silent ? p[2] : p[1]+.125;
  return [n,log,(silent ? 2 : 1.5)*n,silent ? 0 : b.hits,silent ? 0 : b.votes,
    p[4],p[5],0,0,0,p[1],p[2],p[4],p[5]];
}
const ampRows = phaseRows.map((p,i) => {
  const n = Math.min(252,Math.max(0,i-165)), live = n>=60, silent = i===first26;
  return {day:p.day,n,weight:live ? silent ? 0 : .2 : null,version:live ? (silent ? "a":"b").repeat(12) : null,
    alarm:{old:i===first26,zero:false},all:live ? ampGrid(p.all,bandList[i].all,silent) : null,
    six:live ? ampGrid(p.six,bandList[i].six,silent) : null};
});
const ampPacket = {...phasePacket,amplitude:ampRows,amplitude_at:"2026-12-23T05:00:01.123459-05:00"};
const ampTab = d => goStudy(d,15);
ampTab(ampPacket);
assert.equal(trackNames().length,16);
assert.equal(trackNames().at(-1),"幅度校准");
assert.equal(get("time").title,ampPacket.amplitude_at);
assert.equal(get("tuning")["data-amplitude"],"all");
assert.match(get("tune-day").textContent,/主方案减同尺度零\+0\.875000.*减原预测 \+0\.125000.*1\.500.*49\.7% \(177\)/);
assert.match(get("tune-year").textContent,/164 日 \/ 29028 格.*1\.503.*\(28851\)/);
assert.match(get("view").textContent,/不晋级，不计真实影子日/);
move(first26);
const ampPrefix = get("view").textContent;
assert.match(get("tuning").textContent,/零倍率，方向弃权.*1 日 \/ 177 格.*主方案-3\.0000002\.000—/);
assert.match(get("coverage").textContent,/年内零倍率1 日.*对原报警触发 \/ 年内 1 次/);
policyMode(1);
assert.equal(get("tuning")["data-amplitude"],"six");
assert.match(get("tune-year").textContent,/1 日 \/ 59 格/);
assert.match(get("coverage").textContent,/对原报警触发/);
find("tracks")[1].children[1].onclick();
assert.match(get("plot").textContent,/0\.0000/);
get("band-picker").value="2025";
get("band-picker").onchange();
assert.equal(get("date").textContent,"2025-12-31");
move(224);
assert.match(get("tuning").textContent,/未满 60.*尚无已核配对/);
assert.match(get("coverage").textContent,/成熟日59/);
assert.doesNotMatch(get("view").textContent,/NaN|Infinity|undefined/);
move(225);
assert.match(get("coverage").textContent,/成熟日60/);
function editAmp(i,fn) {
  const a = ampRows.slice();
  a[i] = JSON.parse(JSON.stringify(a[i]));
  fn(a[i]);
  return a;
}
ampTab({...ampPacket,amplitude:editAmp(lastBandIndex,r=>r.all[1]=1)});
move(first26);
assert.equal(get("view").textContent,ampPrefix);
for (const bad of [{amplitude_at:phasePacket.phase_at,amplitude:ampRows},{amplitude:ampRows.slice(1)},
    {amplitude:editAmp(224,r=>r.alarm.zero=true)},{amplitude:editAmp(first26,r=>r.all[4]=1)},
    ...[r=>r.n--,r=>r.weight=-1,r=>r.weight=1,r=>r.six=null,r=>r.all[10]++,r=>r.six[11]++,
        r=>r.all[3]--,r=>r.all[8]=1,r=>r.six[2]=500,r=>r.extra=1].map(fn=>({amplitude:editAmp(lastBandIndex,fn)}))]) {
  mountFilings({...phaseSlim,phase:phaseRows,amplitude_at:ampPacket.amplitude_at,...bad});
  assert.equal(trackNames().at(-1),"分时风险");
}
ampTab(ampPacket);
active=false;
const expiredAmp = get("view").textContent;
policyMode(1);
find("tracks")[1].children[1].onclick();
move(0);
assert.equal(get("view").textContent,expiredAmp);
