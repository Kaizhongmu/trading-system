const test = require("node:test");
const assert = require("node:assert/strict");
const collect = require("../../.agents/skills/web-search/collect.js");
const topics = collect.publicTopics("2026-01-04", "2026-01-02");
const response = text => ({content:[{type:"text",text}]});
const sample = "Public headline (https://example.org/item)\n【index-id】\nNot a headline";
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
  assert.doesNotMatch(JSON.stringify(batch),/Not a headline|index-id|Private error/);
});
