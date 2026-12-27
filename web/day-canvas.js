"use strict";
// A mount owns one symbol and one historical cursor. Only its unfinished bar changes.
window.DayCanvas=(()=>{
  const up="#60dab3",down="#fa817b",ink="#e4ebf0",gold="#eeb966",dim="#9aa6b4",grid="#33383f";
  const prices=new Intl.NumberFormat("zh-CN",{minimumFractionDigits:2,maximumFractionDigits:4});
  const volumes=new Intl.NumberFormat("zh-CN",{maximumFractionDigits:0});
  const valid=a=>a&&typeof a.day==="string"&&[a.open,a.high,a.low,a.close].every(Number.isFinite)&&
    0<a.low&&a.low<=Math.min(a.open,a.close)&&Math.max(a.open,a.close)<=a.high;
  const color=a=>a.forming?gold:a.close>a.open?up:a.close<a.open?down:ink;
  function line(c,x,y,u,v,tint,dash=[]){
    c.strokeStyle=tint;c.setLineDash(dash);c.beginPath();
    c.moveTo(x,y);c.lineTo(u,v);c.stroke();c.setLineDash([]);
  }
  function candle(c,a,g){
    const x=g.x(a.i),y=g.y,tint=color(a),bw=g.bw;
    line(c,x,y(a.low),x,y(a.high),tint);
    const top=Math.min(y(a.open),y(a.close)),height=Math.max(1,Math.abs(y(a.open)-y(a.close)));
    c.fillStyle=tint;
    if(a.forming)c.strokeRect(x-bw/2,top,bw,height);
    else c.fillRect(x-bw/2,top,bw,height);
    if(a.volume>0){
      const vh=Math.max(.75,a.volume/g.maxVol*(g.base-g.bottom-27));
      c.globalAlpha=.43;c.fillRect(x-bw/2,g.base-vh,bw,vh);c.globalAlpha=1;
    }
  }
  function mount(pane,symbol,history){
    const past=history.map((a,i)=>valid(a)?{...a,i,forming:false}:null).filter(Boolean);
    const canvas=document.createElement("canvas"),cache=document.createElement("canvas");
    const ctx=canvas.getContext("2d"),base=cache.getContext("2d");
    const reading=document.createElement("p"),empty=document.createElement("p");
    reading.className="barReading";empty.className="plotEmpty";
    empty.textContent="当前可见时点还没有合格的日线。";
    canvas.className="priceCanvas";canvas.tabIndex=0;canvas.setAttribute("role","img");
    canvas.setAttribute("aria-label",symbol+" 日 K 线与成交量，可用左右方向键查看，Esc 返回最新");
    let live=null,rows=past,selected=null,layout=null,damage=null,frame=0,disposed=false;
    function read(){
      const a=rows[selected??rows.length-1];
      if(!a)return;
      const p=v=>prices.format(v),v=Number.isFinite(a.volume)?volumes.format(a.volume):"—";
      const text=a.day+(a.forming?" 未闭":"")+"　开 "+p(a.open)+"　高 "+p(a.high)+
        "　低 "+p(a.low)+(a.forming?"　现 ":"　收 ")+p(a.close)+"　量 "+v;
      if(reading.textContent!==text){
        reading.textContent=text;canvas.setAttribute("aria-description",text);
      }
    }
    function background(w,h,dpr){
      const W=Math.round(w*dpr),H=Math.round(h*dpr);
      for(const layer of [canvas,cache]){
        if(layer.width!==W)layer.width=W;
        if(layer.height!==H)layer.height=H;
      }
      const low=Math.min(...rows.map(a=>a.low)),high=Math.max(...rows.map(a=>a.high));
      const span=Math.max(high-low,high*.002,.01),min=(low+high)/2-span*.61,max=min+1.22*span;
      const maxVol=Math.max(...rows.map(a=>a.volume||0),1)*1.15;
      const right=w-69,bottom=h*.696,top=14,foot=h-25;
      const count=history.length+Number(!!live),step=(right-9)/count;
      const x=i=>9+(i+.5)*step,y=v=>bottom-(v-min)*(bottom-top)/(max-min);
      const g={w,h,dpr,sx:W/w,sy:H/h,x,y,top,right,bottom,base:foot,min,max,maxVol,
        bw:Math.max(.6,Math.min(18,step*.68)),ticks:[]};
      base.setTransform(g.sx,0,0,g.sy,0,0);base.clearRect(0,0,w,h);
      base.font="11px -apple-system, BlinkMacSystemFont, sans-serif";
      base.textBaseline="middle";base.textAlign="left";base.fillStyle=dim;
      for(let i=0;i<5;i++){
        const v=min+(max-min)*i/4;
        line(base,9,y(v),right,y(v),grid);
        g.ticks.push([y(v),prices.format(+v.toFixed(span>.4?2:4))]);
      }
      line(base,9,foot,right,foot,grid);base.fillText("成交量",9,bottom+16);
      for(const a of past)candle(base,a,g);
      base.textAlign="center";
      const n=Math.min(count,w>550?5:3,Math.max(1,Math.floor(right/52)));
      for(let j=0;j<n;j++){
        const i=n===1?count-1:Math.round((count-1)*j/(n-1));
        const day=i===history.length?live.day:history[i]?.day;
        base.fillStyle=i===history.length?gold:dim;
        if(day)base.fillText(day.slice(5),Math.max(21,Math.min(right-9,x(i))),h-10);
      }
      return g;
    }
    function paint(){
      frame=0;
      if(disposed||!canvas.isConnected||!rows.length)return;
      const {width:w,height:h}=canvas.getBoundingClientRect(),dpr=Math.min(3,window.devicePixelRatio||1);
      if(w<96||h<100)return;
      const last=rows.at(-1);
      if(!layout||layout.w!==w||layout.h!==h||layout.dpr!==dpr||
         last.high>layout.max||last.low<layout.min||last.volume>layout.maxVol){
        layout=background(w,h,dpr);damage=null;
      }
      const {x,y,right,top,base:foot,sx,sy,bw,ticks}=layout;
      // Restore only the strips under the previous overlays, in whole device pixels.
      function restore(left,upper,r,b){
        const u=Math.max(0,Math.floor(left*sx)),v=Math.max(0,Math.floor(upper*sy));
        const dx=Math.min(canvas.width,Math.ceil(r*sx))-u,dy=Math.min(canvas.height,Math.ceil(b*sy))-v;
        ctx.clearRect(u,v,dx,dy);ctx.drawImage(cache,u,v,dx,dy,u,v,dx,dy);
      }
      if(!damage)restore(0,0,w,h);
      else{
        restore(0,damage.mark-2,right+1,damage.mark+2);
        restore(right-1,0,w,foot);
        if(live)restore(x(last.i)-bw/2-2,0,x(last.i)+bw/2+2,foot+1);
        if(damage.cursor!==null)restore(damage.cursor-2,0,damage.cursor+2,foot+1);
      }
      ctx.save();ctx.scale(sx,sy);
      if(live)candle(ctx,live,layout);
      const mark=y(last.close),tint=color(last),cursor=selected===null?null:x(rows[selected].i);
      ctx.font="11px -apple-system, BlinkMacSystemFont, sans-serif";
      ctx.textBaseline="middle";ctx.fillStyle=dim;
      for(const [Y,text] of ticks)if(Math.abs(Y-mark)>16)ctx.fillText(text,right+5,Y,61);
      line(ctx,9,mark,right,mark,tint,[4,4]);
      ctx.fillStyle=tint;ctx.fillRect(right,mark-10,65,20);
      ctx.fillStyle="#101416";ctx.fillText(prices.format(last.close),right+4,mark,57);
      if(cursor!==null)line(ctx,cursor,top,cursor,foot,ink,[3,3]);
      ctx.restore();damage={mark,cursor};
    }
    function queue(){
      if(!disposed&&!frame&&rows.length)frame=requestAnimationFrame(paint);
    }
    function pick(index){
      if(index===selected)return;
      selected=index;read();queue();
    }
    canvas.onpointermove=e=>{
      if(!layout||!rows.length)return;
      const goal=e.clientX-canvas.getBoundingClientRect().left;
      const distance=a=>Math.abs(goal-layout.x(a.i));
      let nearest=0;
      for(let i=1;i<rows.length;i++)if(distance(rows[i])<distance(rows[nearest]))nearest=i;
      pick(nearest);
    };
    canvas.onpointerleave=()=>pick(null);
    canvas.onkeydown=e=>{
      if(e.key==="Escape"){pick(null);return;}
      if(!["Home","End","ArrowLeft","ArrowRight"].includes(e.key))return;
      e.preventDefault();
      const last=rows.length-1,i=(selected??last)+(e.key==="ArrowLeft"?-1:1);
      pick(e.key==="Home"?0:e.key==="End"?last:Math.max(0,Math.min(last,i)));
    };
    const observer=new ResizeObserver(queue);
    function show(){
      if(!rows.length){observer.disconnect();pane.replaceChildren(empty);return;}
      if(canvas.parentNode!==pane){pane.replaceChildren(reading,canvas);observer.observe(canvas);}
      read();queue();
    }
    function update(bar){
      if(disposed)return;
      const next=valid(bar)&&bar.forming===true&&(!history.length||bar.day>history.at(-1).day)?
        {...bar,i:history.length}:null;
      if(!next&&!live||next&&live&&["day","open","high","low","close","volume"].every(k=>next[k]===live[k]))return;
      if(next?.day!==live?.day){
        layout=null;
        if(selected===past.length)selected=null;
      }
      live=next;rows=live?[...past,live]:past;
      show();
    }
    function destroy(){
      disposed=true;observer.disconnect();cancelAnimationFrame(frame);
      canvas.onpointermove=canvas.onpointerleave=canvas.onkeydown=null;
      canvas.remove();reading.remove();empty.remove();
    }
    show();return {update,destroy};
  }
  return {mount};
})();
