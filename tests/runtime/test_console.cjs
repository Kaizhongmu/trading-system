// Run with node --test tests/runtime/test_console.cjs. No service or real data.
"use strict";
const {test}=require("node:test"),assert=require("node:assert/strict"),vm=require("node:vm");
const code=require("node:fs").readFileSync(require.resolve("../../web/console.js"),"utf8");
const fragment=code.slice(code.indexOf("let pastPanel="),code.indexOf("let awaitingRefresh="));
const flush=()=>new Promise(resolve=>setImmediate(resolve));
function boot(){
  let time=10000,requests=0;
  const context={
    Date:{now:()=>time,parse:Date.parse},AbortSignal,
    fetch:async()=>{requests++;return {ok:true,json:async()=>({
      status:"verified",history_only:true,as_of:new Date(1000),checked_at:new Date(9000),
      valid_until:new Date(120000),day_credit:0,orders:false,production:false
    })}},
    box:()=>({replaceChildren(...v){this.values=v;}}),panel:()=>"absent",
    setTimeout:()=>1,clearTimeout(){},p:()=>"",button:()=>"",reload(){}
  };
  vm.runInNewContext(fragment+'\nshowPast=()=>"visible";',context);
  return {view:now=>{time=now;return context.historyPanel();},requests:()=>requests,reset:()=>context.resetPast()};
}
for(const time of [120000,121000,15000]){
  test("remove old output when wall time moves from 20000 to "+time+" without timer",async()=>{
    const check=boot(),first=check.view(10000);
    await flush();
    assert.equal(first.values[0],"visible");
    assert.equal(check.view(20000),first);
    const second=check.view(time);
    assert.notEqual(second,first);
    assert.equal(first.values.length,0);
    assert.equal(check.requests(),2);
    await flush();
    if(time>=120000)assert.equal(second.values[0],"absent");
  });
}
test("a pending response cannot restore a panel after leaving it",async()=>{
  const check=boot(),pending=check.view(10000);
  check.reset();
  await flush();
  assert.equal(pending.values.length,0);
});
