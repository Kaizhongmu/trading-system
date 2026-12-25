(() => {
  "use strict";
  const el = id => document.getElementById(id);
  const label = {
    NO_FREE_MINUTE_SOURCE: "缺少可用的同步分钟行情",
    NO_REVIEWED_PRIOR: "缺少已复核的先验卡",
    NO_VALIDATED_SLOT_MODEL: "盘中模型尚未通过验证"
  };
  const tabs = ["overview","daily","stops","company","training"];
  function target() {
    if (location.hash==="#sessions") return;
    const amplitude = location.hash==="#amplitude";
    const index = amplitude ? 4 : Math.max(0,tabs.indexOf(location.hash.slice(1)));
    const list = document.querySelectorAll(".ov-tab");
    if (!list[index]) return;
    list[index].click();
    if (amplitude) {
      const choice=Array.from(document.querySelectorAll(".ov-tracks button"))
        .find(button=>button.textContent==="幅度校准");
      if (choice) {
        choice.click();
        history.replaceState(null,"","#amplitude");
      }
    }
  }
  async function load() {
    try {
      const r = await fetch("/research.json", {cache:"no-store"});
      if (!r.ok || !globalThis.CandidateDesk.accept(await r.text())) throw Error();
      document.querySelectorAll(".ov-tab").forEach((tab,i) => tab.addEventListener("click", () => {
        history.replaceState(null,"","#"+tabs[i]);
      }));
      if (location.hash) target();
      el("history-link").onclick = event => {
        event.preventDefault();
        location.hash="#training";
        target();
      };
      window.addEventListener("hashchange",target);
    } catch {
      el("empty").hidden=false;
      el("empty").querySelector("p").textContent="研究数据未通过加载检查。请检查本机版本和有效期后刷新。";
    }
  }
  function openSessions() {
    checkSessions();
    const box=el("sessions");
    if (location.hash==="#sessions" && !box.hidden) {
      box.open=true;
      box.scrollIntoView({block:"start"});
    }
  }
  function presentSessions(d) {
    const require = ok => { if (!ok) throw Error(); };
    const keys = (v,names) => v && Object.keys(v).length===names.length && names.every(k=>Object.hasOwn(v,k));
    const count = n => Number.isSafeInteger(n) && n>=0;
    const day = s => typeof s==="string" && /^\d{4}-\d\d-\d\d$/u.test(s) && new Date(s).toISOString().slice(0,10)===s;
    const et = new Intl.DateTimeFormat("en-CA",{timeZone:"America/New_York",year:"numeric",month:"2-digit",
      day:"2-digit",hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"});
    function clock(s) {
      const m=typeof s==="string" && /^(\d{4}-\d\d-\d\d)T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.(\d{1,6}))?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/u.exec(s);
      require(m && day(m[1]));
      const ms=Date.parse(s.replace(/\.\d+/u,""));
      const us=ms*1000+Number((m[2]||"").padEnd(6,"0"));
      require(Number.isSafeInteger(us));
      const t=Object.fromEntries(et.formatToParts(ms).map(x=>[x.type,x.value]));
      const date=[t.year,t.month,t.day].join("-");
      return {us,date,text:date+" "+[t.hour,t.minute,t.second].join(":")+" ET"};
    }
    require(keys(d,["as_of","target","latest_received","received","expected","directory","days","prior_revision","credit"]) &&
      day(d.target) && count(d.received) && count(d.expected) && d.expected>0 && d.received<=d.expected &&
      ["screened","unknown"].includes(d.directory) && d.credit===0 && Array.isArray(d.days) && d.days.length);
    const asof=clock(d.as_of), received=clock(d.latest_received), rev=d.prior_revision;
    const columns={open:"开盘价",high:"最高价",low:"最低价",close:"收盘价",volume:"成交量",
      vwap:"成交量加权均价",trade_count:"成交笔数",timestamp:"时间戳"};
    require(received.us<=asof.us && d.target<=received.date &&
      keys(rev,["date","volume_only","affected","fields"]) && day(rev.date) && rev.date<=d.target &&
      count(rev.volume_only) && count(rev.affected) && rev.volume_only<=rev.affected &&
      Array.isArray(rev.fields) && rev.fields.length<=Object.keys(columns).length &&
      (rev.fields.length>0)===(rev.affected>0) &&
      rev.fields.every((k,i)=>typeof k==="string" && Object.hasOwn(columns,k) && (!i || rev.fields[i-1]<k)) &&
      (!rev.volume_only || (rev.fields.includes("volume") && (rev.volume_only<rev.affected || rev.fields.length===1))));
    const labels={regular:"常规市",early:"早收市",closed:"休市"};
    const node=(tag,text,css="")=>{
      const n=document.createElement(tag);
      n.className=css;
      n.textContent=text;
      return n;
    };
    let previous="",held=0,missing=0,latest="",start="";
    const rows=d.days.map((r,i)=>{
      require(keys(r,["date","type","slots","expected","withheld","missing","issued","close_witness"]) &&
        day(r.date) && (!i || Date.parse(r.date)-Date.parse(previous)===86400000) && r.date<=asof.date && typeof r.type==="string" && Object.hasOwn(labels,r.type) &&
        [r.slots,r.expected,r.withheld,r.missing].every(count) && r.withheld+r.missing===r.expected &&
        r.issued===0 && r.close_witness===(i===0));
      previous=r.date;
      const line=node("div","","session-day"), title=node("div","");
      title.append(node("strong",r.date),node("span",labels[r.type],"session-kind"));
      line.append(title);
      if (r.type==="closed") {
        require(i>0 && !r.slots && !r.expected);
        line.append(node("span","无交易时格"));
      } else {
        require(r.slots>0 && r.expected>0 && r.expected%r.slots===0);
        latest=r.date;
        if (i && !start) start=r.date;
        held+=r.withheld;
        missing+=r.missing;
        const numbers=node("div","","session-counts");
        numbers.append(node("span",r.slots+" 格 × "+(r.expected/r.slots)+" 个对象 = "+r.expected+" 条"),
          node("span","停报 "+r.withheld+" 条"),node("span","未观察 "+r.missing+" 条",r.missing?"session-gap":""));
        if (r.close_witness) {
          const witness=node("div","","session-start");
          witness.append(node("strong","启动观察 · 已核收盘回执"),node("span","仅核对原价，不计正式影子日"));
          line.append(witness,numbers);
        } else {
          line.append(node("span","缺收盘见证","session-gap"),numbers);
        }
      }
      return line;
    });
    require(previous===asof.date && latest===d.target && start===rev.date && count(held+missing));
    el("session-range").textContent="统计区间 "+d.days[0].date+" 至 "+previous;
    el("session-target").textContent="日线截至 "+d.target+" · 已收 "+d.received+" / "+d.expected+" 项";
    el("session-received").textContent="最新实收 "+received.text;
    el("session-totals").textContent="累计停报 "+held+" 条　·　未观察 "+missing+" 条";
    el("session-scope").textContent=(d.directory==="screened"?"目录已筛查":"目录未核验")+"　·　无预测　·　有效影子日 0";
    el("session-asof").textContent="快照核对 "+asof.text;
    el("session-days").replaceChildren(...rows);
    const changed=Object.keys(columns).filter(k=>rev.fields.includes(k));
    const prices=changed.some(k=>["open","high","low","close"].includes(k));
    el("session-revision").textContent="预登记目标日 "+rev.date+"。"+
      (changed.length ? "前一交易日的原始数据发生修订，受影响的 "+rev.affected+" 项不计分。"+
        "变动列包括"+changed.map(k=>columns[k]).join("、")+"。"+
        (prices ? "开高低收有变动。" : "开高低收均未改变。")+
        "按完整原行核对，变动限于成交量的有 "+rev.volume_only+" 项。" : "未发现变动列。");
    return asof.us;
  }
  // A single immutable snapshot. Timeout and expiry revoke it even if abort is ignored.
  let checkSessions=()=>{};
  async function sessions() {
    const box=el("sessions"), control=new AbortController();
    const elapsed=()=>globalThis.performance?.now() ?? Date.now();
    const started=Date.now(), timeout=started+10000, limit=elapsed()+10000;
    let expires=Infinity, asOf=null, timer, stopped=false;
    function stop(expired=false) {
      if (stopped) return;
      stopped=true;
      clearTimeout(timer);
      control.abort();
      box.dataset.mode="off";
      el("session-body").hidden=true;
      for (const k of ["range","target","received","scope","asof","revision","days"]) el("session-"+k).replaceChildren();
      el("session-totals").textContent=expired?"收盘快照已过期，请刷新。":"收盘记录不可用，请刷新后重试。";
      box.hidden=false;
      box.open=false;
    }
    function valid() {
      if (stopped) return false;
      const now=Date.now(), pending=asOf===null;
      const remaining=pending ? Math.min(timeout-now,limit-elapsed()) : Infinity;
      if (!Number.isSafeInteger(now) || now>=expires ||
          (pending ? now<started || remaining<=0 : now*1000<asOf)) {
        stop(now>=expires);
        return false;
      }
      clearTimeout(timer);
      timer=setTimeout(valid,Math.ceil(Math.min(2147483647,remaining,expires-now)));
      return true;
    }
    checkSessions=valid;
    if (!valid()) return;
    try {
      const response=await fetch("/sessions.json",{cache:"no-store",mode:"same-origin",redirect:"error",signal:control.signal});
      if (!valid()) return;
      if (response.status===404) {
        stopped=true;
        clearTimeout(timer);
        return;
      }
      if (!response.ok) throw Error();
      const raw=response.headers.get("X-Session-Expires-Ms");
      if (typeof raw!=="string" || !/^[1-9]\d{0,15}$/u.test(raw) || !Number.isSafeInteger(Number(raw))) throw Error();
      expires=Number(raw);
      if (!Number.isFinite(new Date(expires).getTime())) throw Error();
      if (!valid()) return;
      const data=await response.json();
      if (!valid()) return;
      const stamp=presentSessions(data);
      if (!valid()) return;
      asOf=stamp;
      if (!valid()) return;
      el("session-body").hidden=false;
      box.hidden=false;
      openSessions();
    } catch {
      stop();
    }
  }
  window.addEventListener("focus",()=>checkSessions());
  window.addEventListener("hashchange",openSessions);
  sessions();
  let checking=false;
  async function refresh() {
    checkSessions();
    if (checking || document.hidden) return;
    checking=true;
    const controller=new AbortController(), alarm=setTimeout(() => controller.abort(),5000);
    try {
      const r=await fetch("/clock.json",{cache:"no-store",signal:controller.signal});
      if (!r.ok) throw Error();
      const d=await r.json();
      const state={active:"实钟观察 · 停报",gap:"实钟观察 · 本格缺失",late:"记录已过期",closed:"本日观察结束",waiting:"等待开盘"};
      el("desk-clock").dataset.mode=d.state;
      el("desk-badge").textContent=state[d.state];
      el("desk-time").textContent=d.session+(d.slot?"  "+d.slot.slice(11,16)+" ET":" ET");
      el("desk-metrics").textContent="已核 "+d.checked+" / "+d.planned+" 格　·　停报 "+d.held+" 条　·　预测 "+d.issued+" 条";
      el("desk-reasons").textContent=d.reasons.length?"已记录的停报原因　"+d.reasons.map(k=>label[k]).join("，"):"尚无可核实的预测。";
      el("desk-latency").textContent="未观察 "+d.missing+" 格，超过 10 秒 "+d.over10+" 格，超过 20 秒 "+d.over20+" 格。";
    } catch {
      el("desk-clock").dataset.mode="off";
      el("desk-badge").textContent="实钟不可用";
      el("desk-time").textContent=el("desk-metrics").textContent=el("desk-latency").textContent="";
      el("desk-reasons").textContent="本机服务或记录核验未通过。此页没有可用的实时预测。";
    } finally {
      clearTimeout(alarm); checking=false;
    }
  }
  window.addEventListener("pageshow",event=>{checkSessions(); if(event.persisted) location.reload();});
  document.addEventListener("visibilitychange",refresh);
  setInterval(refresh,15000);
  refresh();
  load();
})();
