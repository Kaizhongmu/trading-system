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
        location.hash="training";
        target();
      };
      window.addEventListener("hashchange",target);
    } catch {
      el("empty").hidden=false;
      el("empty").querySelector("p").textContent="研究数据未通过加载检查。请检查本机版本和有效期后刷新。";
    }
  }
  let checking=false;
  async function refresh() {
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
  window.addEventListener("pageshow",event=>{if(event.persisted) location.reload();});
  document.addEventListener("visibilitychange",refresh);
  setInterval(refresh,15000);
  refresh();
  load();
})();
