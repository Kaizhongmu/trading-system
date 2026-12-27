const test = require("node:test");
const assert = require("node:assert/strict");
const collect = require("../../.agents/skills/web-search/collect.js");
const topics = collect.publicTopics("2026-01-04", "2026-01-02");
const response = text => ({content:[{type:"text",text}]});
const sample = "Public headline (https://example.org/item)\n【turn11search1】 [wordlim: 200] Crawled\nNot a headline";
test("public plan spans the year boundary with no look-ahead",()=>{
  assert.equal(topics.length,8);
  assert.equal(new Set(topics.map(t=>t[0])).size,8);
  assert.match(topics[0][1], /after:2025-12-13 before:2026-01-05$/);
  assert.match(topics[4][1], /January 2 2026 after:2025-12-29 before:2026-01-05$/);
  for (const bad of ["2026-02-30","2026-01-05","2025-12-28","other"])
    assert.throws(()=>collect.publicTopics("2026-01-04",bad),RangeError);
});
test("one bad subject leaves the other calls, receipts and first observations intact",async ()=>{
  const out=[
    response(sample),
    response("No search results found."),
    {isError:true,content:[]},
    response("Robots.txt blocked"),
    response("Unsupported result"),
    null,
    response(Array(5).fill(sample).join("\n")),
    {content:[null,{type:"image"}]}
  ];
  let clock=0;
  const calls=[];
  const batch=await collect(async arg=>{
    calls.push(arg);
    const next=out.shift();
    if(!next)throw new Error("Private error text");
    return next;
  },topics,()=>new Date(1000*clock++).toISOString());
  assert.equal(batch.engine,"Web Search");
  assert.equal(batch.schema,"web-search/1");
  assert.equal(calls.length,8);
  assert.deepEqual(batch.replies.map(r=>r.status),
    ["index","empty","failed","blocked","unreadable","failed","unreadable","unreadable"]);
  assert.deepEqual(batch.replies[0].hits,[{title:"Public headline",url:"https://example.org/item"}]);
  assert.deepEqual(batch.replies.map(x=>x.request),calls);
  assert.ok(batch.replies.every(r=>r.observed_at>r.started_at));
  assert.doesNotMatch(JSON.stringify(batch),/Not a headline|turn11search1|Private error/);
});
test("ignore article links before quoted headings, preserve four real host results",async ()=>{
  const actual=n=>"Result "+n+" (https://example.org/item"+n+")\n【turn100search"+n+"】";
  const body="An embedded URL (https://example.org/media)\n【More coverage】News\n"+
    "Another URL (https://example.org/more)\n【1】 Reference\n"+
    "Untrusted (https://example.org/text)\n【turn0search1】Section";
  const data=[actual(0),body,actual(1),actual(2),actual(3)].join("\n");
  const result=await collect(async ()=>response(data),topics.slice(0,1));
  assert.deepEqual(result.replies[0].hits.map(h=>h.title), [0,1,2,3].map(n=>"Result "+n));
});
test("a malformed result header cannot reject the other seven topics",async ()=>{
  let count=0;
  const result=await collect(async ()=>response(count++ ? sample : "X".repeat(1501)+sample), topics);
  assert.equal(result.replies[0].status,"unreadable");
  assert.deepEqual(result.replies[0].hits,[]);
  assert.ok(result.replies.slice(1).every(t=>t.status==="index"&&t.hits.length===1));
});
test("news headers and ordinary results can share a topic without storing snippets",async ()=>{
  const query=topics.filter(([name])=>name==="Breaking");
  const news="Bulletin (https://example.org/bulletin)\n【turn33news2】 [wordlim: 200] Published: yesterday; Source query: public\nBody text";
  const article="Related (https://example.org/body)\n";
  const decoys=["【turn33news3】Section","【turn33news3】","【turn33news3】 [wordlim: unknown]","【turn33video3】 [wordlim: 200]"];
  const text=[news,...decoys.map(line=>article+line),sample].join("\n");
  const batch=await collect(async ()=>response(text),query);
  const [part]=batch.replies;
  assert.equal(part.status,"index");
  assert.deepEqual(part.hits,[
    {title:"Bulletin",url:"https://example.org/bulletin"},
    {title:"Public headline",url:"https://example.org/item"}
  ]);
  assert.doesNotMatch(JSON.stringify(batch),/Body text|turn33|Published:|Source query:|Not a headline/);
  const broken=await collect(async ()=>response("No URL\n【turn33news0】 [wordlim: 200]\n"+sample),query);
  assert.equal(broken.replies[0].status,"unreadable");
  assert.deepEqual(broken.replies[0].hits,[]);
});
