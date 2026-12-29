"use strict";
const test=require("node:test"), assert=require("node:assert/strict"), vm=require("node:vm");
const source=require("node:fs").readFileSync(require.resolve("../../web/owner-flow.js"),"utf8");
const consoleCode=require("node:fs").readFileSync(require.resolve("../../web/console.js"),"utf8");
const ResearchRank=require("../../web/rank.js");
const proposal="1".repeat(64), revision="2".repeat(64), census="3".repeat(64);
function node(tag,textContent=""){
  return {tag,textContent,children:[],isConnected:true,
    append(...args){this.children.push(...args)},replaceChildren(...args){this.children=args},
    setAttribute(k,v){this[k]=v},get valueAsNumber(){return Number(this.value)},
    get text(){return [this.textContent,...this.children.map(x=>x.text)].join(" ")},
    get all(){return [this,...this.children.flatMap(c=>c.all)]},
    get checks(){return this.all.filter(x=>x.type==="checkbox")},
    get send(){return this.all.filter(x=>x.tag==="button").at(-1)}};
}
function box(cls,...children){const el=node("div");el.append(...children);return el;}
function boot(store=new Map()){
  const p=t=>node("p",t), navigator={onLine:true};
  const env={URL,window:{confirm:()=>true},node,box,p,navigator,tr:String,num:String,pct:String,local:String,short:v=>v?.slice(0,12),
    dims:ResearchRank.keys,weightKeys:ResearchRank.keys,ResearchRank,
    sessionStorage:{setItem:(k,v)=>store.set(k,v),getItem:k=>store.get(k),removeItem:k=>store.delete(k)},
    table:(cols,rows)=>p(JSON.stringify(rows)),view:v=>p(JSON.stringify(v)),gaps:p,
    reviewedCompany:c=>p(c.detail.name),reportItem:a=>p(a.title),details:(label,child)=>box("",p(label),child),
    button:(label,click)=>Object.assign(node("button",label),{click})};
  vm.runInNewContext(consoleCode.slice(consoleCode.indexOf("function publicReference("),
    consoleCode.indexOf("function restrictedLead("))+source,env);
  const directions=["a","b"].map(ref=>({ref,sector:"技术",category:ref,subsector:"应用",duration:"short_term",
    article_refs:["exact","absent"],drivers:["需求"],falsifiers:["收缩"],expected_window:"两周"}));
  const f={status:"awaiting-owner-selection",proposal,revision,weeks:3,proposed_at:"2026-12-01T10:00:00Z",
    expires_at:"2026-12-22T10:00:00Z",directions,roster:"0".repeat(64),members:["OLD"]};
  const d={mode:"fixture",owner_flow:f,as_of:f.proposed_at,research:{news:[
    {ref:"exact",title:"同版资料"},{ref:"other",title:"另一版资料"}]}};
  return {d,f,navigator,window:env.window,...env.window.OwnerFlow};
}
function tick(input){input.checked=true;input.onchange();}
test("compact public notice counts only direct choices and labels a pending-only result",()=>{
  const {d,f,notice}=boot();
  f.public_research={status:"ready",next_at:f.expires_at,matched:2,pending_count:4};
  assert.equal(notice(d),null);
  f.public_research.choice_basis="supplier-name/1";
  assert.match(notice(d).text,/可选 2 家.*与承约方同名/);
  assert.equal(notice(d).href,"#research");
  f.public_research.matched=0;
  assert.match(notice(d).text,/关系待核/);assert.doesNotMatch(notice(d).text,/选择/);
  assert.equal(notice({...d,mode:"replay"}),null);
  assert.equal(notice({...d,as_of:f.expires_at}),null);
  f.public_research.pending_count=0;assert.equal(notice(d),null);
});
test("legacy pending directions are read-only until rechecked; replay and expiry are suppressed",()=>{
  const {d,f,panel,notice,note}=boot();
  for(const v of [{...d,mode:"replay"},{...d,run:"archive"},{...d,owner_flow:null}])
    for(const fn of [panel,notice,note])assert.equal(fn(v),null);
  const page=panel(d,()=>assert.fail("unexpected submission"));
  assert.equal(notice(d),null);
  assert.match(page.text,/下一轮重新核验.*同版资料.*缺少对应原件.*收缩/);
  assert.doesNotMatch(page.text,/另一版资料|确认方向/);
  assert.equal(page.checks.length,0);
  assert.equal(page.send,undefined);
  d.as_of=f.expires_at;
  assert.doesNotMatch(panel(d,()=>{}).text,/同版资料/);
  assert.match(note(d).text,/过期.*OLD/);
});
test("all reviewed directions transfer automatically, only the company roster can be submitted",async()=>{
  const store=new Map([["owner.fixture.awaiting-owner-selection."+proposal,"10"]]), calls=[];
  const {d,f,panel,notice,navigator}=boot(store);
  const groups=f.directions.map(t=>({category:t.category,trend_ref:t.ref,included:["AAA","BBB"],
    excluded:[],denominator:2,companies:[]}));
  Object.assign(f,{status:"awaiting-directory",automatic:true,handoff:revision,choice:revision,selected:["a","b"]});
  const first=panel(d,()=>assert.fail("no direction request"));
  assert.equal(first.checks.length,0);
  assert.match(first.text,/已自动交接全部 2 个合格方向.*已自动交接 · a.*已自动交接 · b/);
  assert.equal(notice(d),null);
  Object.assign(f,{status:"awaiting-company-selection",groups,census,eligible:["AAA","BBB"]});
  assert.equal(notice(d).href,"#research");
  let release;
  const submit=async payload=>{calls.push(payload);await new Promise(resolve=>{release=resolve;})};
  const page=panel(d,submit);
  assert.ok(page.send.disabled);
  assert.ok(page.checks.every(c=>!c.checked));
  tick(page.checks[0]);navigator.onLine=false;
  await page.send.click();navigator.onLine=true;
  assert.equal(calls.length,0);
  f.eligible.reverse();
  const refreshed=boot(store).panel(d,submit);
  assert.deepEqual(refreshed.checks.map(c=>c.checked),[false,true]);
  tick(refreshed.checks[0]);const pending=refreshed.send.click();
  await refreshed.send.click();release();await pending;
  await refreshed.send.click();
  assert.deepEqual(JSON.parse(JSON.stringify(calls)),[{census,symbols:["AAA","BBB"]}]);
  for(const patch of [{selected:["a"]},{groups:[groups[0]]},{handoff:proposal},{selected:["a","a"]}]){
    const bad={...d,owner_flow:{...f,...patch}};
    assert.equal(panel(bad,submit).checks.length,0);assert.equal(notice(bad),null);
    assert.doesNotMatch(panel(bad,submit).text,/已自动交接/);
  }
});
test("census gates eligibility, trial ranking preserves original snapshots, no implicit choice",async()=>{
  const {d,f,panel,notice,note}=boot(), calls=[];
  const scores=Object.fromEntries(ResearchRank.keys.map(k=>[k,2]));
  const rows=["AAA","BBB"].map((symbol,i)=>({symbol,rank:i+1,status:"active",total:i?2.45:2.75,
    weights:ResearchRank.defaults,detail:{name:symbol},contributions:{},scores:{...scores,[i?"growth":"barrier"]:5}}));
  const g={category:"a",included:["AAA","BBB"],excluded:[{symbol:"CCC",reason:"不属本类"}],denominator:3,
    companies:rows,benchmarks:[{detail:{name:"样例标杆"}}]};
  Object.assign(f,{groups:[g],choice:revision,selected:["a"],status:"awaiting-profiles"});
  assert.equal(panel(d,()=>{}).checks.length,0);assert.equal(notice(d),null);
  assert.match(panel(d,()=>{}).text,/沿用历史方向选择.*历史已选 · a.*历史未选 · b/);
  Object.assign(f,{status:"awaiting-company-selection",census,eligible:g.included});
  const raw=JSON.stringify(d), page=panel(d,x=>calls.push(x));
  assert.match(notice(d).text,/跟踪公司/);
  assert.match(page.text,/不属本类.*四季财务未齐.*样例标杆/);
  assert.equal(page.checks.length,2);assert.ok(page.send.disabled);
  const weights=page.all.filter(x=>x.type==="number");
  weights[0].value=15;weights[0].oninput();assert.match(page.text,/合计 100/);
  weights[1].value=25;weights[1].oninput();
  assert.match(page.text,/试算排名.*\[1,"BBB",2.75/);
  assert.equal(JSON.stringify(d),raw);
  page.all.find(x=>x.textContent==="恢复原排名").click();
  assert.match(page.text,/原始排名.*\[1,"AAA",2.75/);
  assert.ok(page.checks.every(c=>!c.checked));
  tick(page.checks[1]);await page.send.click();
  assert.deepEqual(JSON.parse(JSON.stringify(calls)),[{census,symbols:["BBB"]}]);
  Object.assign(f,{status:"tracking",last_night:{at:d.as_of,roster:census,events:0,delivered:false}});
  assert.match(note(d).text,/OLD.*事件 0.*未确认交接.*其他版本/);
  await panel(d,x=>calls.push(x)).send.click();
  assert.equal(calls[1].restart,revision);
});
test("restarting an incomplete census requires confirmation; a failed save can be retried",async()=>{
  for(const status of ["awaiting-directory","awaiting-profiles"]){
    const {d,f,panel,window}=boot();
    f.status=status;
    let calls=0;
    const page=panel(d,body=>{
      assert.equal(body.restart,revision);
      if(++calls===1)throw Error("offline");
    });
    window.confirm=text=>{assert.match(text,/放弃.*保留冻结名单/);return false;};
    await page.send.click();assert.equal(calls,0);
    window.confirm=()=>true;
    await page.send.click();assert.match(page.text,/重试/);
    await page.send.click();assert.equal(calls,2);assert.match(page.text,/OLD/);
  }
});
test("same-name directions expose duration and exact versions at company selection",()=>{
  const {d,f,panel}=boot();
  f.directions.forEach((trend,i)=>Object.assign(trend,{category:"同类",duration:i?"short_term":"structural",
    ref:(i?"e":"d").repeat(64)}));
  const labels=panel(d,()=>{}).all.filter(n=>n.tag==="h4"&&n.text.includes("同类")).map(n=>n.text);
  assert.equal(labels.length,2);
  assert.match(labels[0],/同类.*应用.*结构性.*dddddddddddd/);
  assert.match(labels[1],/同类.*应用.*短期.*eeeeeeeeeeee/);
  f.groups=f.directions.map(t=>({trend_ref:t.ref,category:t.category,companies:[{symbol:"AAA",
    status:"active",start:false,source_version:t.ref}],included:["AAA"],excluded:[],denominator:1}));
  Object.assign(f,{status:"awaiting-company-selection",census,eligible:["AAA"]});
  const versions=panel(d,()=>{}).all.filter(n=>n.tag==="option").map(n=>n.text);
  assert.match(versions[1],/结构性.*dddddddddddd/);
  assert.match(versions[2],/短期.*eeeeeeeeeeee/);
});
test("incomplete, expired or inconsistent directories cannot offer a choice",()=>{
  const {d,f,panel,notice}=boot();
  const group={included:["AAA"],excluded:[],denominator:1,companies:[]};
  Object.assign(f,{status:"awaiting-company-selection",census,eligible:["AAA"]});
  for(const patch of [{denominator:null},{denominator:2},{gaps:["missing"]},{valid_until:d.as_of},
    {included:[],excluded:[{symbol:"AAA",reason:"not eligible"}]}]){
    f.groups=[{...group,...patch}];
    assert.equal(notice(d),null);
    assert.equal(panel(d,()=>{}).checks.length,0);
  }
});
test("broad discovery without a ticker separates checked sources from read-only hypotheses",()=>{
  const {d,f,panel,notice}=boot();
  const item={title:"节水订单",publisher:"案例公告",url:"https://example.org/water",date:"2026-11-30",
    finding:"新增项目",limitation:"需核验合同"};
  const trend={sector:"公共设施",subsector:"水务",category:"漏损监测",duration:"structural",expected_window:"一季度",
    confidence:.65,logic:"替换老化设备",demand_scale:"未披露",drivers:["管网改造"],falsifiers:["预算撤销"],sources:[0]};
  const pending={at:d.as_of,status:"unreviewed",items:[item],overview:"需独立复核",trends:[trend],gaps:["缺全文"]};
  const row={source:"示例",bodies:0,reviewed:0,status:"unobserved",gaps:["NO_BODY"]};
  Object.assign(f,{status:"awaiting-evidence",directions:[],proposal:null,news:[],
    pending:[pending],coverage:{apple:[row],web:[{...row,bodies:1,status:"index"}],start:d.as_of,at:d.as_of}});
  const page=panel(d,()=>{});
  assert.equal(page.checks.length,0);
  assert.equal(notice(d),null);
  assert.match(page.text,/Apple News 七刊.*正文 0 \/ 1.*未读正文.*Web Search.*正文 1 \/ 1/);
  assert.match(page.text,/待审.*尚未交接.*公共设施.*水务.*一季度.*替换老化设备.*预算撤销.*#1.*节水订单.*2026-11-30.*缺全文/);
  assert.equal(page.all.find(x=>x.tag==="a").href,item.url);
  f.pending=[{...pending,packet:"b".repeat(64),origin_count:1,items:[item,item]}];
  assert.match(panel(d,()=>{}).text,/2 份出处.*1 组证据（待核）/);
  for(const url of ["http://example.org/a","javascript:alert(1)","https://example.org/login"]){
    f.pending=[{...pending,items:[{...item,url}]}];
    const masked=panel(d,()=>{});
    assert.doesNotMatch(masked.text,/节水订单|水务|替换老化设备/);
    assert.ok(!masked.all.some(x=>x.tag==="a"));
  }
  f.pending=[{...pending,trends:[{...trend,sources:[1]}]}];
  assert.doesNotMatch(panel(d,()=>{}).text,/替换老化设备/);
  for(const diff of [{status:"rejected"},{at:"2026-12-01T10:00:01Z"}]){
    f.pending=[{...pending,...diff}];
    assert.doesNotMatch(panel(d,()=>{}).text,/节水订单/);
  }
});
test("reviewed direction resolves against its own register before any stock snapshot",()=>{
  const {d,f,panel}=boot();
  f.news=[{ref:"exact",title:"全域登记原件"}];
  const page=panel(d,()=>{});
  assert.match(page.text,/全域登记原件/);
  assert.doesNotMatch(page.text,/同版资料/);
  assert.equal(page.checks.length,0);
});
test("desk routing allows discovery and news before selection, leaving live and legacy setup intact",()=>{
  const {d,window}=boot();
  Object.assign(d,{selection:null,days:[],service:{}});
  const widgets={};
  let result;
  const noop=()=>{};
  const env={state:d,mode:"",page:"",location:{hash:"",search:""},OwnerFlow:window.OwnerFlow,
    document:{querySelectorAll:()=>[]},$:key=>widgets[key]??={},local:String,tr:String,
    ownerNotice:noop,progressRefresh:noop,resetPast:noop,forgetPoint:noop,studySelect:noop,
    selectOptions:noop,showBoard:noop,clearTimeout:noop,expiryTimer:null,
    title:(a,b,c)=>node("h2",b+" "+c),box,node,webIndex:()=>node("div"),sources:r=>node("p",r.news[0]?.title),
    daily:noop,assessment:noop,logPage:()=>{result="log"},screen:view=>{result=view.text},
    beforeSelection:()=>{result="setup"}};
  vm.runInNewContext(consoleCode.slice(consoleCode.indexOf("function research(d)"),consoleCode.indexOf("function daily(d)"))+
    consoleCode.slice(consoleCode.indexOf("function render(poll"),consoleCode.indexOf("function retryDay(")),env);
  for(const hash of ["","#research","#news"]){
    env.location.hash=hash;env.render();
    assert.match(result,/无需先设置股票.*下一轮重新核验.*同版资料/);
  }
  env.location.hash="#log";env.render();assert.equal(result,"log");
  env.location.hash="#live";env.render();assert.equal(result,"setup");
  env.location.hash="#research";delete d.owner_flow;env.render();assert.equal(result,"setup");
});
test("quiet refresh notices independent coverage, pending, register and selection changes",()=>{
  const {d,f}=boot(),env={page:"research"};
  vm.runInNewContext(consoleCode.slice(consoleCode.indexOf("function dayVersion("),
    consoleCode.indexOf("function refreshTrial(")),env);
  f.coverage={apple:[],web:[],at:d.as_of};f.news=[];f.pending=[];
  let signature=env.frontVersion(d);
  f.coverage.at="2026-12-01T10:00:01Z";
  assert.equal(env.frontVersion(d),signature);
  for(const mutate of [()=>f.coverage.web.push({bodies:1}),()=>f.pending.push({at:d.as_of}),
    ()=>f.news.push({ref:"new"}),()=>d.selection_revision="new"]){
    mutate();assert.notEqual(env.frontVersion(d),signature);signature=env.frontVersion(d);
  }
});
test("owner chooses a distinct eligible score, independent of screen, row order and ranking",async()=>{
  const store=new Map(),{d,f,panel}=boot(store),calls=[];
  d.selection={symbol:"AAA",category:"a"};
  const a="a".repeat(64),b="b".repeat(64);
  const row=(symbol,v)=>({symbol,status:"active",start:false,source_version:v,score_version:v});
  const groups=["a","b"].map((category,i)=>({category,denominator:2,included:["AAA","BBB"],excluded:[],
    companies:[row("AAA",i?b:a),row("BBB",a)]}));
  groups.push({...groups[0],category:"c",companies:[{...row("AAA",census),start:true},
    {...row("BBB",b),status:"provisional"}]});
  for(const patch of [{start:null},{score_version:""},{source_version:"X".repeat(64)}])
    groups.push({...groups[0],companies:[{...row("AAA",census),...patch},row("BBB",a)]});
  Object.assign(f,{status:"awaiting-company-selection",census,groups,eligible:["AAA","BBB"]});
  const picker=page=>page.all.find(x=>x["data-profile"]==="AAA");
  const page=panel(d,x=>calls.push(x));
  assert.equal(page.all.filter(x=>x.tag==="select").length,1);
  const select=picker(page);
  assert.equal(select.value,"");assert.ok(select.disabled);
  assert.deepEqual(select.children.map(x=>x.value),["",a,b]);
  tick(page.checks[0]);tick(page.checks[1]);
  assert.ok(!select.disabled);assert.match(page.text,/请为 AAA 选择一个评分版本/);
  assert.ok(page.send.disabled);await page.send.click();assert.equal(calls.length,0);
  select.value=b;select.onchange();assert.ok(!page.send.disabled);
  groups.reverse();f.eligible.reverse();
  let release;
  const refreshed=boot(store).panel(d,async x=>{calls.push(x);await new Promise(r=>{release=r;});});
  assert.equal(picker(refreshed).value,b);
  const pending=refreshed.send.click();
  assert.ok(picker(refreshed).disabled);
  await refreshed.send.click();release();await pending;
  assert.deepEqual(JSON.parse(JSON.stringify(calls)),[{census,symbols:["AAA","BBB"],profiles:{AAA:b}}]);
  assert.equal(store.size,0);
});
test("deselection drops the score, changed or expired census cannot reuse a profile",async()=>{
  const {d,f,panel}=boot(),calls=[];
  const groups=["a","b"].map(category=>({category,denominator:2,included:["AAA","BBB"],excluded:[],
    companies:["AAA","BBB"].map(symbol=>({symbol,status:"active",start:false,
      source_version:symbol==="AAA"?category.repeat(64):revision}))}));
  Object.assign(f,{status:"awaiting-company-selection",census,groups,eligible:["AAA","BBB"]});
  const page=panel(d,x=>calls.push(x)),select=page.all.find(x=>x.tag==="select");
  tick(page.checks[0]);tick(page.checks[1]);select.value="a".repeat(64);select.onchange();
  page.checks[0].checked=false;page.checks[0].onchange();
  assert.equal(select.value,"");assert.ok(select.disabled);
  await page.send.click();
  assert.deepEqual(JSON.parse(JSON.stringify(calls)),[{census,symbols:["BBB"]}]);
  f.census=proposal;
  const next=panel(d,x=>calls.push(x));
  assert.ok(next.checks.every(c=>!c.checked));
  tick(next.checks[0]);
  const choice=next.all.find(x=>x.tag==="select");choice.value="b".repeat(64);choice.onchange();
  f.census_expires_at=d.as_of;
  await next.send.click();assert.equal(calls.length,1);
  assert.equal(panel(d,()=>{}).checks.length,0);
});
test("a missing roster configuration does not imply zero events",()=>{
  const {d,f,note}=boot();
  f.status="tracking";
  assert.match(note(d).text,/已保存名单.*待配置单股与基准/);
  d.selection={symbol:"OLD"};
  f.last_night={status:"ROSTER_SETTINGS_REQUIRED",roster:f.roster,at:d.as_of,events:0};
  assert.match(note(d).text,/事件 未知.*请在选股与设置补单股、市场和板块基准。/);
  assert.doesNotMatch(note(d).text,/事件 0/);
});
