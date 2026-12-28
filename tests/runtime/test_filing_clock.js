// Exercise only the filing status on the existing .56 research page.
"use strict";
const test=require("node:test"),assert=require("node:assert/strict"),vm=require("node:vm");
const code=require("node:fs").readFileSync(require.resolve("../../web/console.js"),"utf8");
test("a night cutoff is not a credential fault, and a missed receipt remains missed",()=>{
  const element=(name,...kids)=>({append(...more){kids.push(...more);},
    get text(){return kids.map(k=>k?.text??k).join(" ");}});
  const ctx={node:(tag,v)=>v,p:v=>v,local:String,box:element,panel:element};
  vm.runInNewContext(code.slice(code.indexOf("function pendingResearch("),code.indexOf("function webIndex(")),ctx);
  const receipt=(reason,status="unavailable")=>ctx.pendingResearch({financial_intake:[
    {symbol:"UNIT",finished:"2026-12-28T23:58:59-05:00",status,reason}
  ]}).text;
  const late=receipt("SOURCE_CLOCK_WINDOW");
  assert.match(late,/SOURCE_CLOCK_WINDOW.*夜间.*下次定时收件/);
  assert.doesNotMatch(late,/联系标识|配置|收件失败/);
  assert.match(receipt("SEC_CONTACT_REQUIRED"),/联系标识/);
  assert.match(receipt("DEADLINE","missed"),/漏收.*不补采/);
});
