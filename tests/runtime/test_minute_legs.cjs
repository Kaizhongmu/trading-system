"use strict";
// node --test tests/runtime/test_minute_legs.cjs
const {test}=require("node:test"),assert=require("node:assert/strict"),vm=require("node:vm");
const source=require("node:fs").readFileSync(require.resolve("../../web/price-board.js"),"utf8");
const ctx={document:{getElementById:()=>({})},window:{}};
vm.runInNewContext(source,ctx);
const {minuteLegs}=ctx.window.PriceBoard;
const day="2026-11-27",et=t=>day+"T09:"+t+"-05:00",settings={symbol:"AAA",market:"BBB",sector:"CCC"};
function desk(){
  const slot={day,symbol:"AAA",slot:2,end:et("36:00")};
  const feed={end:slot.end,available_at:et("36:04"),source:"fixture",bars:6};
  const market={...feed,basis:["index_points","index_points","v","all","market_index"]};
  return {day,selection:settings,as_of:et("36:08"),slot_status:{...slot,state:"STOPPED",opening:et("30:00")},
    live:{...slot,at:et("36:08"),prediction:{gaps:[]},quality:{feeds:{market,symbol:feed,sector:feed}}}};
}
test("only identified indexes get the index label, no borrowing a chart or another slot",()=>{
  const d=desk(),shown=minuteLegs(d,settings);
  assert.equal(shown.rows[1][0],"市场指数 · BBB");
  assert.equal(shown.rows[2][0],"板块 · CCC");
  assert.equal(shown.rows[2][1],"已核 6 根");
  assert.equal(shown.hint,"");
  assert.equal(minuteLegs(d,{...settings,market:"OTHER"}),null);
  assert.equal(minuteLegs(d,{...settings,symbol:"NEW"}),null);
  d.slot_status.slot=3;
  assert.equal(minuteLegs(d,settings),null);
});
test("each leg retains its own clock and rejection reason, even with a newer chart",()=>{
  const d=desk();
  d.chart={minute:{observed:et("37:00")}};
  d.live.prediction.gaps=["MARKET_NO_MINUTES","SECTOR_MINUTE_LATE","SYMBOL_MISSING_OR_DUPLICATE_MINUTE","HOLD_ALL"];
  d.live.minute_observations={symbol:{symbol:"AAA",end:et("34:00"),known:et("34:02")},
    sector:{symbol:"CCC",end:et("36:00"),known:et("36:02"),index:true}};
  const {rows,hint}=minuteLegs(d,settings);
  assert.equal(rows[0][1],"缺柱或重复");
  assert.equal(rows[0][2],"09:34:00");
  assert.equal(rows[1][1],"未收到");
  assert.equal(rows[1][2],"—");
  assert.equal(rows[2][1],"含迟到柱");
  assert.equal(rows[2][2],"09:36:00");
  assert.equal(rows[2][3],"—");
  assert.match(hint,/独立复核.*不补发/);
  d.live.minute_observations.symbol.known=et("36:09");
  d.live.minute_observations.sector.symbol="OTHER";
  assert.ok(minuteLegs(d,settings).rows.every(r=>r[2]==="—"));
});
test("closed, preopen, first slot and a pending selection cannot reuse old observations",()=>{
  const d=desk();
  for(const phase of ["after","before","closed"]){
    d.market={phase};
    assert.equal(minuteLegs(d,settings),null);
  }
  d.market.phase="during";
  for(const state of ["CLOSED","BEFORE","FIRST_SLOT","PROCESSING","NO_RECEIPT"]){
    d.slot_status.state=state;
    assert.equal(minuteLegs(d,settings),null);
  }
  d.slot_status.state="STOPPED";
  d.active_settings=settings;d.selection={...settings,symbol:"NEXT"};
  assert.equal(minuteLegs(d,settings),null);
  assert.equal(minuteLegs(d,d.selection),null);
});
test("only the two largest signed issued terms appear, never a feature or a missing value",()=>{
  const read=vm.runInNewContext(source.slice(source.indexOf("  function drivers("),
    source.indexOf("  function probability("))+"\ndrivers",{candidateName:key=>key});
  const raw={drift:.5,candle_bps:-1,contributions:{x:.25,y:2,z:null},features:{a:1000}};
  assert.deepEqual(Array.from(read(raw),item=>[item.name,item.value]),[["y",2],["分钟蜡烛",-1]]);
  assert.deepEqual(Array.from(read({drift:0,candle_bps:NaN,contributions:{a:Infinity,b:"1"}})),[]);
  assert.equal(read({drift:-.1})[0].name,"日卡漂移");
});
