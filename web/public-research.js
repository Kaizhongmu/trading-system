"use strict";
// Read the versioned desk projection. No fetch, ticker selection or roster mutation here.
(() => {
  const statuses={
    "running-agent1":"Agent 1 正在检索公开需求依据",
    "running-agent2":"Agent 2 正在核对证券目录",
    ready:"本轮研究候选",blocked:"本轮受阻",waiting:"等待下一次收件",
    expired:"本轮已过期",disabled:"公开研究未启用"
  };
  const valid=v=>typeof v==="string"&&/^[a-f0-9]{64}$/.test(v);
  const award=/^https:\/\/www\.usaspending\.gov\/award\/CONT_AWD_[a-zA-Z0-9._-]{1,200}$/;
  const directory=/^https:\/\/(?:www\.)?nasdaqtrader\.com\/dynamic\/SymDir\/(?:nasdaqlisted|otherlisted)\.txt$/;
  const time=at=>at?local(at)+" ET":"时间待核";
  function source(url,label,allowed){
    if(typeof url!=="string"||!allowed.test(url))return node("span","原始链接待核");
    const a=node("a",label,"reference");
    a.href=url;a.target="_blank";a.rel="noopener noreferrer";
    return a;
  }
  const newsUrl=/^https:\/\/www\.gov\.uk\/government\/news\/[a-z0-9-]+$/;
  function newsCoverage(n,at){
    if(!valid(n.version)||!(Date.parse(n.observed_at)<=Date.parse(at)))
      return p("需求方新闻版本或实收时间待核。","warn");
    const credit=p("来源 · GOV.UK 跨部门政府新闻 · 英国政府版权所有（© Crown copyright） · ");
    const licence=node("a","Open Government Licence v3.0 ↗","reference");
    licence.href="https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/";
    licence.target="_blank";licence.rel="noopener noreferrer";credit.append(licence);
    const stats=box("",p("实收 "+time(n.observed_at)+" · 版本 "+short(n.version)),
      p("索引 "+(n.indexed??"—")+" 条 · 读取正文 "+(n.opened??"—")+" 篇 · 采纳 "+(n.accepted??"—")+" 项"),
      p("重复 "+(n.duplicates??"—")+" 项 · 未确认 "+(n.unconfirmed??"—")+" 项 · 未注明供应商 "+(n.unknown_supplier??"—")+" 项"),
      p("仅覆盖本次取得的政府新闻，不计入七刊正文。单项目观察不能代表全行业。"),
      ...(n.gaps||[]).map(g=>p(g,"warn")));
    return box("",credit,details("需求方新闻 · "+(n.observations??"—")+" 项观察",stats));
  }
  function newsObservation(e){
    const revision=Date.parse(e.updated_at)>Date.parse(e.published_at)?" · 修订 "+time(e.updated_at):"";
    const line=p((e.publisher||"GOV.UK")+" · 发布 "+time(e.published_at)+revision+" · 实收 "+time(e.observed_at)+" · ");
    line.append(source(e.url,"查看新闻原文 ↗",newsUrl));
    return box("public-observation",p(e.title),p(e.fact),
      p((e.stage||"阶段待核")+" · 需求方 "+e.buyer+" · "+
        (e.supplier?"供应商 "+e.supplier:"供应商未知，不匹配证券")),line);
  }
  function sameSupplier(t,e){
    return e.origin==="buyer_news"&&e.direction===t.ref&&e.supplier&&newsUrl.test(e.url)&&
      t.evidence.some(a=>a.supplier===e.supplier&&a.url===e.url&&a.ref===e.ref);
  }
  function newsLinked(a,c,n){
    const dirs=a.directions.filter(t=>t.origin==="buyer_news");
    if(!dirs.length)return true;
    if(!valid(n?.version)||!(Date.parse(n.observed_at)<=Date.parse(a.at))||
       (a.buyer_news&&a.buyer_news.version!==n.version))return false;
    if(!dirs.every(t=>[...t.evidence,...(t.counterevidence||[])].every(e=>
      e.origin==="buyer_news"&&Date.parse(e.published_at)<=Date.parse(e.updated_at||e.published_at)&&
      Date.parse(e.updated_at||e.published_at)<=Date.parse(e.observed_at))))return false;
    return !c||c.companies?.every(row=>dirs.every(t=>!row.directions?.includes(t.ref)||
      row.evidence?.some(e=>sameSupplier(t,e))));
  }
  function newsReview(t,r){
    const rows=(r.news_review||[]).filter(x=>x.direction===t.ref);
    if(rows.length!==1||!Array.isArray(rows[0].matched)||!r.handoff)
      return p("Agent 2 · 暂无本方向的公司核对回执。","note");
    const row=rows[0];
    const names=row.matched.filter(s=>r.census?.companies.some(c=>c.symbol===s&&c.directions.includes(t.ref)&&
      c.evidence.some(e=>sameSupplier(t,e))));
    const result=names.length?"公司卡同版匹配 "+names.join("、"):"暂无同版公司匹配";
    return p("Agent 2 · 已注明供应商 "+row.suppliers+" 家 · 缺供应商 "+row.unknown+" 项 · "+result+
      (names.length<row.matched.length?" · 部分核对结果缺同版公司依据":""));
  }
  function observation(e){
    if(e.origin==="buyer_news")return newsObservation(e);
    const body=box("public-observation",p(e.fact||[e.buyer,e.supplier].join(" → ")));
    if(e.parent)body.append(p("采购记录所列上级单位 · "+e.parent+"（关系待核）"));
    const line=p((e.stage||"阶段待核")+" · 实收 "+time(e.observed_at)+" · ");
    line.append(source(e.url,"查看合同 ↗",award));body.append(line);
    return body;
  }
  function trend(t,r){
    const cuts=t.counterevidence||[];
    const news=t.origin==="buyer_news";
    const label=news?"需求方新闻 · "+t.evidence.length+" 项观察 · "+cuts.length+" 条反证":
      t.evidence.length+" 份合同 · "+cuts.length+" 条撤减";
    return details(t.sector+" / "+t.segment+" · "+label,
      box("",...(news?[newsReview(t,r)]:[]),p(t.demand),p("短期 · "+t.short_term),p("下季度 · "+t.quarter),
        p("把握 · "+t.confidence),p("失效条件 · "+t.invalidation),
        ...cuts.map(observation),...t.evidence.map(observation)));
  }
  function retry(r){
    const when=Date.parse(r.retry_at);
    if(r.status!=="blocked"||!Number.isFinite(when)||!r.handoff)return null;
    const out=box("",p("沿用原交接，最早于 "+time(r.retry_at)+" 在空闲时重取目录。"));
    const check=r.directory_check;
    if(!valid(check?.version))return out;
    const issues={TLS:"证书核验失败",HTTP:"HTTP 请求失败",TRANSPORT:"连接未完成",SIZE:"文件大小不符",
      CACHE:"原件未通过核对",DIRECTORY_FORMAT:"文件格式不符",DIRECTORY_FOOTER:"页尾时间缺失或格式不符",
      DIRECTORY_ROW:"目录行有误",DIRECTORY_FUTURE:"生成时间晚于收件",DIRECTORY_PREVIOUS_DAY:"非当日目录",
      DIRECTORY_STALE:"已超过两小时"};
    const rows=box("");
    for(const f of check.files){
      const name=f.kind==="listed"?"Nasdaq":"其他交易所";
      const result=f.error?(issues[f.error]||"待核"):"单份时效通过";
      rows.append(p(name+" · "+result+" · 生成 "+time(f.generated_at)+
        (f.error&&!f.generated_at?" · 检查 ":" · 实收 ")+time(f.observed_at)));
    }
    out.append(details("目录核对 · "+short(check.version),rows));
    return out;
  }
  function coverage(proposal,census){
    const a=proposal.coverage||{},b=census?.coverage;
    const out=box("",p((a.start||"—")+" 至 "+(a.end||"—")+" · 收到 "+(a.received??"—")+" 笔交易 · "+
      "重复 "+(a.duplicates??"—")+" 笔 · 冲突 "+(a.conflicts??"—")+" 份合同 · 撤减 "+(a.reductions??"—")+" 份"));
    if(b){
      out.append(p("目录证券 "+(b.securities??"—")+" 条 · 筛选保留 "+(b.screened??"—")+" 条 · "+
        (proposal.buyer_news?"未匹配线索 ":"未匹配合同 ")+(b.unmatched??"—")+" 份 · 待查母公司 "+(b.parent_deferred??"—")+" 家"));
      const codes={TEST_ISSUE:"测试证券",TYPE_UNRESOLVED:"类型待核",UNKNOWN_FLAGS:"标记不明",
        FINANCIAL_FLAG:"财务标记",UNKNOWN_MARKET:"市场不明",VENUE_REVIEW:"交易所待核",
        SPECIAL_TYPE_REVIEW:"特殊证券",SYMBOL_REVIEW:"代码待核",SYMBOL_COLLISION:"代码冲突"};
      const excluded=Object.entries(b.excluded||{}).map(([k,n])=>(codes[k]||k)+" "+n);
      if(excluded.length)out.append(p("排除项 · "+excluded.join(" / ")));
      for(const s of census.sources||[]){
        if(!directory.test(s.url))continue;
        const line=p((s.error?"目录获取失败 · 检查 "+time(s.observed_at):"生成 "+time(s.generated_at)+" · 实收 "+time(s.observed_at))+" · ");
        line.append(source(s.url,s.url.endsWith("nasdaqlisted.txt")?"Nasdaq 最新目录 ↗":"其他交易所最新目录 ↗",directory));
        out.append(line);
      }
    }
    const failures=(proposal.gaps||[]).filter(g=>/^(asc|desc)\//.test(g));
    for(const gap of [...(proposal.gaps||[]),...(census?.gaps||[])]){
      if(failures.includes(gap)){
        const side=gap.startsWith("asc/")?"由低到高":"由高到低";
        out.append(p("联邦合同"+side+"抽样未收齐，本轮不据此判断方向。"+gap.split("/")[1],"warn"));
      }else if(gap!=="NO_CROSS_BUYER_EVIDENCE")out.append(p(gap,"warn"));
      else if(!failures.length)out.append(p("联邦合同未达到两个独立采购机关的要求。","warn"));
    }
    return details("抽样范围、目录版本与缺项",out);
  }

  function pendingPanel(rows,byRef){
    const list=box("public-companies");
    for(const row of rows){
      const card=box("public-pending",p(row.symbol+" · "+row.name));
      for(const e of row.evidence){
        const t=byRef.get(e.direction);
        card.append(details("承约方 · "+(e.supplier||"待核")+" · "+t.segment,observation(e)));
      }
      list.append(card);
    }
    return box("",node("h4","母公司关系待核 · "+rows.length+" 家"),
      p("采购记录不足以确认集团归属。需另核发行人披露，本栏线索不计分、不可勾选。","warn"),list);
  }

  // Only the same version, policy and eligible set may reuse an unsaved edit.
  let draft=null;
  const fresh=(d,r)=>d.mode==="fixture"?Date.parse(d.as_of)<Date.parse(r.next_at):Date.now()<Date.parse(r.next_at);
  function chooser(d,r,submit,byRef,eligible){
    const c=r.census,pref=r.preference;
    const key=JSON.stringify([d.mode,c.version,pref?.version,r.choice_basis,[...eligible].sort()]);
    const saved=new Set((pref?.symbols||[]).filter(s=>eligible.has(s)));
    if(draft?.key!==key)draft={key,picks:new Set(saved)};
    const edit=draft, inputs=[],list=box("public-companies"), message=p("");
    edit.readOnly=!!r.refresh_error;
    message.setAttribute("role","status");
    const send=button("保存研究意向",async()=>{
      if(draft!==edit||edit.readOnly||!send.isConnected||send.disabled||edit.busy||edit.done)return;
      if(!fresh(d,r)){message.textContent="本轮已过期，请读取新一批候选。";send.disabled=true;return;}
      const symbols=[...edit.picks].sort();
      if(!symbols.length||symbols.length>50||!symbols.every(s=>eligible.has(s)))return;
      edit.busy=true;edit.error=false;sync();
      try{await submit({public_census:c.version,previous:pref?.version??null,symbols});edit.done=true;}
      catch{edit.error=true;}
      finally{edit.busy=false;edit.sync();}
    });
    send.className="primary";
    function sync(){
      const locked=edit.readOnly||edit.busy||edit.done||typeof submit!=="function";
      const n=edit.picks.size, unchanged=n===saved.size&&[...saved].every(x=>edit.picks.has(x));
      for(const input of inputs)input.disabled=!!locked||(!input.checked&&n>=50);
      send.disabled=!!locked||!n||n>50||unchanged;
      message.textContent=edit.error?"尚未确认保存，请重新读取本批次。":
        edit.busy?"正在提交…":edit.done?"已提交，等待读取回执。":
        "勾选 "+n+" / 50 家"+(unchanged&&n?" · 已保存":"");
    }
    for(const row of c.companies){
      const check=node("input"),label=node("label");
      check.type="checkbox";check.checked=edit.picks.has(row.symbol);
      check.onchange=()=>{
        if(draft!==edit||edit.readOnly||edit.busy||edit.done)return;
        if(check.checked&&edit.picks.size<50)edit.picks.add(row.symbol);
        else{check.checked=false;edit.picks.delete(row.symbol);}
        sync();
      };
      label.append(check,node("strong",row.symbol),node("span",row.name));
      const body=box("public-company",label);
      for(const ref of row.directions){
        const t=byRef.get(ref);
        body.append(p(t.sector+" / "+t.segment),p(t.demand));
      }
      const scores=weightKeys.map((key,i)=>dims[i]+" "+(row.scores?.[key]??"待核"));
      const evidence=box("",p("五分制 · "+scores.join(" / ")),p("资料版 "+short(row.source_version)));
      for(const item of Object.values(row.reasons||{}))if(item.reason)evidence.append(p(item.reason));
      for(const item of row.gaps||[])evidence.append(p(item));
      for(const item of row.evidence)evidence.append(observation(item));
      const basis=row.evidence.every(e=>e.origin==="buyer_news")?"供应商同名":"承约方同名";
      body.append(details(basis+" · 依据与六项初评",evidence));
      list.append(body);inputs.push(check);
    }
    edit.sync=sync;sync();
    const out=box("",list,p("仅保存在本机，正式跟踪名单和盘中标的保持不变。"),box("buttons",send,message));
    if(saved.size)out.append(p("本版已保存 · "+[...saved].join("、")+" · "+time(pref.at)));
    return out;
  }
  function linked(d,r){
    const {proposal:a,handoff:h,census:c,preference:pref}=r;
    const limit=Date.parse(d.as_of);
    if(!a||!valid(a.version)||!(Date.parse(a.at)<=limit)||!Array.isArray(a.directions))return false;
    if(!newsLinked(a,c,r.buyer_news))return false;
    const refs=new Set(a.directions.map(t=>t.ref));
    if(refs.size!==a.directions.length||a.directions.some(t=>!t.evidence?.length||
       [...t.evidence,...(t.counterevidence||[])].some(e=>!(Date.parse(e.observed_at)<=Date.parse(a.at)))))return false;
    if(h&&(!valid(h.version)||h.proposal!==a.version||
       !(Date.parse(a.at)<=Date.parse(h.at)&&Date.parse(h.at)<=limit)))return false;
    if(r.status==="ready"&&(!c||!fresh(d,r)))return false;
    if(!c)return !pref;
    if(r.status!=="ready"||!h||!valid(c.version)||c.proposal!==a.version||!Array.isArray(c.companies)||
       r.choice_basis!=="supplier-name/1"||r.matched!==c.companies.length||
       !Array.isArray(r.pending_companies)||r.pending_count!==r.pending_companies.length||
       !(Date.parse(h.at)<=Date.parse(c.at)&&Date.parse(c.at)<=limit))return false;
    const symbols=new Set(c.companies.map(row=>row.symbol));
    const pending=new Set(r.pending_companies.map(row=>row.symbol));
    if(pref&&(pref.census!==c.version||!valid(pref.version)||!Array.isArray(pref.symbols)||
       !(Date.parse(c.at)<=Date.parse(pref.at)&&Date.parse(pref.at)<=limit)||
       !pref.symbols.every(s=>symbols.has(s)||pending.has(s))))return false;
    const visible=e=>refs.has(e.direction)&&Date.parse(e.observed_at)<=Date.parse(c.at);
    if(pending.size!==r.pending_count||!r.pending_companies.every(row=>
       row.evidence?.length&&row.evidence.every(visible)))return false;
    return symbols.size===c.companies.length&&c.companies.every(row=>
      row.directions?.length&&row.directions.every(k=>refs.has(k))&&row.evidence?.length&&
      row.evidence.every(e=>visible(e)&&row.directions.includes(e.direction)&&
        e.match==="supplier_name"&&e.parent===null));
  }
  function statusText(r,at){
    if(["running-agent1","running-agent2"].includes(r.status)&&
       !(Date.parse(r.at)<=Date.parse(r.active_since)&&Date.parse(r.active_since)<=Date.parse(at)))
      return "等待实际启动回执";
    return statuses[r.status]||"状态待核";
  }
  function refreshNote(d){
    const r=d.owner_flow?.public_research;
    if(r?.status!=="ready"||!fresh(d,r)||(!r.refresh&&!r.refresh_at&&!r.refresh_due&&!r.refresh_error))return "";
    const at=Date.parse(d.as_of),due=Date.parse(r.refresh_at),f=r.refresh;
    const lines=["当前版有效至 "+time(r.next_at)];
    if(r.refresh_error)return lines.concat("提前收件状态异常，当前版仅供查看，暂停保存研究意向。").join(" · ");
    if(!f){
      if(Number.isFinite(due))lines.push("提前收件最早 "+time(r.refresh_at));
      if(r.refresh_due)lines.push("当前版未覆盖需求方新闻，等待首次空闲时段补收。");
      else if(due<=at)lines.push("已到时间，等待空闲时段");
    }else if(!valid(f.version)||f.version===r.version||
             !(Date.parse(r.at)<=Date.parse(f.at)&&Date.parse(f.at)<=at)||
             !["running-agent1","running-agent2","blocked","waiting"].includes(f.status)){
      lines.push("新一轮回执待核");
    }else{
      if(due<=at)lines.push("提前收件 · 本轮启动 "+time(r.refresh_at));
      lines.push("新一轮 "+short(f.version)+" · "+time(f.at)+" · "+statusText(f,d.as_of));
      const n=f.news,observed=Date.parse(n?.observed_at);
      if(n&&valid(n.version)&&due<=observed&&observed<=Date.parse(f.at)&&
         [n.opened,n.accepted].every(x=>Number.isInteger(x)&&x>=0))
        lines.push("本轮 GOV.UK 核对 "+time(n.observed_at)+"，读取正文 "+n.opened+" 篇，采纳 "+n.accepted+" 项，未用于当前版");
      if(f.reason)lines.push(f.reason);
      const retry=Date.parse(f.retry_at);
      if(Number.isFinite(retry))lines.push(retry<=at?"已到重试时间，等待空闲时段":"最早重试 "+time(f.retry_at));
    }
    return lines.join(" · ");
  }
  function panel(d,submit){
    const r=d?.owner_flow?.public_research;
    if(!r||!["local","fixture"].includes(d.mode)||"run" in d){draft=null;return null;}
    const {proposal:a,handoff:h,census:c}=r;
    const out=box("public-research",node("h4",(r.buyer_news?"公开需求":"公开采购")+" · "+statusText(r,d.as_of)));
    if(r.reason)out.append(p(r.reason,"warn"));
    if(r.buyer_news)out.append(newsCoverage(r.buyer_news,d.as_of));
    if(r.headlines){
      const h=r.headlines, sources=h.coverage?.sources||[];
      const stats=box("",p("公开索引只提供标题线索，不计入采购证据或已读正文。"));
      for(const s of sources)stats.append(p(s.publisher+" · "+time(s.observed_at)+" · "+
        (s.status==="index"?"可用 "+s.leads+" 条":s.status==="NO_ELIGIBLE_LINKS"?"未找到符合要求的链接":
          s.status==="NO_HITS"?"索引为空":"未取得可用索引")));
      out.append(details("新闻索引 · 新增 "+h.inserted+" 条线索 · "+sources.length+" 家媒体",stats));
    }
    if(r.status!=="ready"||!c?.companies?.length)draft=null;
    if(!["ready","running-agent2","blocked"].includes(r.status)||(!a&&r.status!=="ready")){
      if(r.next_at)out.append(p("下次检查 · "+time(r.next_at)));
      return out;
    }
    if(r.status==="ready"&&r.choice_basis!=="supplier-name/1"){
      draft=null;return p("当前版本未区分直接承约方和待核线索，请更新后再保存研究意向。","warn");
    }
    if(!linked(d,r)){
      draft=null;return p("公开采购研究已过期或版本无法对应，请重新读取。","warn");
    }
    const note=refreshNote(d);
    if(note)out.append(p(note,r.refresh_error?"warn":"note"));
    const pending=retry(r);
    if(pending)out.append(pending);
    const byRef=new Map(a.directions.map(t=>[t.ref,t]));
    out.append(p("Agent 1 · "+byRef.size+" 个方向"+(h?" → 已自动交接":" · 尚无交接回执")+
      (c?" → Agent 2 · 可选 "+r.matched+" 家（与承约方同名）":"")+" · "+time(c?.at||h?.at||a.at)),
      p((r.buyer_news?"需求方新闻和美国联邦采购分别核对。":"仅抽样美国联邦采购。")+
        "承诺金额不代表公司收入。交易资格与财务资料待核，缺分不排名。","note"));
    if(c){
      const eligible=new Set(c.companies.map(row=>row.symbol));
      const held=(r.preference?.symbols||[]).filter(s=>!eligible.has(s));
      if(held.length)out.append(p("历史已存、现待核 · "+held.join("、")+" · "+time(r.preference.at)+
        "。这些代码不会随新选择提交。","warn"));
      if(eligible.size)out.append(chooser(d,r,submit,byRef,eligible));
      else out.append(p("本轮暂无可直接匹配的承约方。"));
      if(r.pending_count)out.append(pendingPanel(r.pending_companies,byRef));
    }
    if(!c&&valid(r.news_checked)&&valid(r.checked_census))out.append(
      p("Agent 2 核对版 "+short(r.checked_census)+" · 目录生成 "+time(r.directory_at)+" · 未产生可选公司。"),
      p(r.source_retry_at?"已到重新检索时间 · "+time(r.source_retry_at)+" · 等待空闲时段":
        "下次公开检索最早时间 · "+time(r.next_at)));
    out.append(node("h4","方向依据与反证"),...a.directions.map(t=>trend(t,r)),
      p("方向版 "+short(a.version)+" · 交接版 "+short(h?.version)+" · 公司版 "+short(c?.version)+
        (r.status==="ready"&&!note?" · 有效至 "+time(r.next_at):"")),
      coverage(a,c));
    return out;
  }
  window.PublicResearch=Object.freeze({panel,refreshNote});
})();
