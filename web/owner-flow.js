"use strict";
// Read only the desk projection. A local draft never grants downstream permission.
(() => {
  const stages = {
    "awaiting-evidence":"Agent 1 等待可交叉核验的新闻与趋势",
    "awaiting-owner-selection":"旧版提案等待下一轮重新核验",
    "awaiting-directory":"Agent 2 等待可核对的公司目录",
    "awaiting-profiles":"Agent 2 等待公司资料与复核",
    "awaiting-company-selection":"请确认跟踪公司",
    tracking:"Agent 3 按冻结名单跟踪",
    expired:"研究批次已过期或资料不全，请重新核对",
    withdrawn:"本轮提案已撤回"
  };
  const version=v=>typeof v==="string"&&/^[a-f0-9]{64}$/i.test(v);
  const waiting=f=>f.status==="awaiting-company-selection";
  function validBatch(f,now){
    if(f.status==="awaiting-owner-selection"||f.automatic){
      if(!version(f.proposal)||!f.directions?.length||
        !(Date.parse(f.proposed_at)<=now&&now<Date.parse(f.expires_at)))return false;
    }
    if(f.automatic){
      const refs=new Set(f.directions.map(t=>t.ref));
      if(!version(f.handoff)||f.choice!==f.handoff||refs.size!==f.directions.length||
        !Array.isArray(f.selected)||f.selected.length!==refs.size||
        new Set(f.selected).size!==refs.size||!f.selected.every(ref=>refs.has(ref)))return false;
      if(waiting(f)&&(!f.groups||f.groups.length!==refs.size||
        !f.groups.every(g=>refs.delete(g.trend_ref))))return false;
    }
    if(!waiting(f))return true;
    if(!version(f.census)||!f.groups?.length||!f.eligible?.length)return false;
    if(f.census_expires_at&&!(now<Date.parse(f.census_expires_at)))return false;
    const included=new Set();
    for(const g of f.groups){
      if(g.gaps?.length||g.denominator==null||g.included.length+g.excluded.length!==g.denominator||
        g.valid_until&&!(now<Date.parse(g.valid_until)))return false;
      for(const symbol of g.included)included.add(symbol);
    }
    return new Set(f.eligible).size===f.eligible.length&&f.eligible.every(s=>included.has(s));
  }
  function current(d){
    const f=d?.owner_flow;
    if(!["fixture","local"].includes(d?.mode)||"run" in d||!f||!Object.hasOwn(stages,f.status))return null;
    const now=d.mode==="local"?Date.now():Date.parse(d.as_of);
    if(!validBatch(f,now))return {...f,status:"expired"};
    return f;
  }
  function notice(d){
    const f=current(d),r=f?.public_research;
    const now=d?.mode==="fixture"?Date.parse(d.as_of):Date.now();
    if(r?.status==="ready"&&r.choice_basis==="supplier-name/1"&&now<Date.parse(r.next_at)&&!waiting(f)&&
       Number.isInteger(r.matched)&&r.matched>=0&&Number.isInteger(r.pending_count)&&r.pending_count>=0&&
       (r.matched||r.pending_count)){
      const link=node("a","公开研究 · "+(r.matched?"可选 "+r.matched+" 家（与承约方同名）　查看与选择 →":
        "母公司关系待核　查看依据 →"),"owner-notice");
      link.href="#research";
      return link;
    }
    if(!f||!waiting(f))return null;
    const link=node("a",stages[f.status]+"　查看依据与选择 →","owner-notice");
    link.href="#research";
    return link;
  }
  function note(d){
    const f=current(d);
    if(!f)return null;
    const awaiting=f.status==="awaiting-evidence"&&f.pending?.some(b=>b.packet);
    const out=box("owner-note",node("strong",awaiting?"Agent 1 已送审，等待独立复核":stages[f.status]),
      p("方向研究每 "+f.weeks+" 周 · "+(f.next_at?"本轮到期 "+local(f.next_at)+" ET":"下次时间待定")+
        (d.mode==="local"&&d.service?.subscription===false?" · 自动订阅检索未开启":""),"note"),
      p(f.roster?"冻结名单 "+short(f.roster)+"　"+f.members.join(" · "):"尚无本人确认的跟踪名单。"));
    if(f.automatic&&!(["expired","withdrawn"].includes(f.status))){
      out.append(p("Agent 1 → Agent 2 · 已自动交接全部 "+f.selected.length+" 个合格方向 · 版本 "+short(f.handoff),"owner-handoff"));
    }else if(f.choice&&!f.automatic){
      out.append(p("沿用历史方向选择 · 版本 "+short(f.choice),"note"));
    }else if(f.status==="awaiting-evidence"){
      out.append(p("方向通过独立复核后自动交给 Agent 2 普查，最终跟踪公司由你确认。","note"));
    }
    const missingSettings=f.roster&&!d.selection;
    if(missingSettings)out.append(p("已保存名单，待配置单股与基准。","warn"));
    const night=f.last_night, blocked=night?.status==="ROSTER_SETTINGS_REQUIRED";
    if(night)out.append(p("Agent 3 最近记录　"+local(night.at)+" ET · 名单 "+short(night.roster)+
      " · "+(night.symbols||[]).join("、")+" · "+tr(night.status)+" · 事件 "+(blocked?"未知":night.events??"未知")+
      (night.delivered?" · 已交接":" · 未确认交接")+(night.roster!==f.roster?"（其他版本）":""),"note"));
    else out.append(p("Agent 3 尚无夜间回执。","note"));
    if(missingSettings||blocked)out.append(p("请在选股与设置补单股、市场和板块基准。","warn"));
    if(night?.gaps?.length)out.append(gaps(night.gaps));
    if(f.gaps?.length)out.append(gaps(f.gaps));
    return out;
  }
  function coverage(c){
    const labels={unobserved:"未观察",reviewed:"已核",body:"已读待核",lead:"仅线索",failed:"失败",
      not_requested:"未查",index:"有索引",empty:"无命中",blocked:"受阻",unreadable:"不可解析",
      NO_BODY:"未读正文",NO_REVIEWED_BODY:"缺已核正文",APPLE_READING_FAILED:"读取失败",
      PUBLICATION_REQUIRED:"缺首发时刻"};
    const describe=v=>Object.hasOwn(labels,v)?labels[v]:tr(v);
    const out=box("owner-coverage",node("h4","新闻覆盖 · "+local(c.start)+" 至 "+local(c.at)+" ET"),
      p("登记 "+(c.registered??"—")+" 条 · 另收原件 "+(c.received_originals??"—")+" 份 · 已核正文 "+c.reviewed+
        " 份。登记包括检索线索，收到原件仍须复核。同一事件的转载不能互证。","note"));
    for(const [name,rows] of [["Apple News 七刊",c.apple],["Web Search",c.web]]){
      const count=key=>rows.filter(r=>r[key]>0).length;
      const info=rows.length?"有正文 "+rows.filter(r=>r.bodies||r.originals).length+" / "+rows.length+" · 有已核正文 "+count("reviewed")+" / "+rows.length:"缺覆盖记录";
      out.append(details(name+" · "+info,table(["来源或检索主题","状态","线索","另收原件","登记正文","已核","最近观察 ET","缺口"],
        rows.map(r=>[r.source,describe(r.status),r.leads,r.originals??"—",r.bodies,r.reviewed,local(r.observed_at),
          (r.gaps||[]).map(describe).join(" · ")||"—"]))));
    }
    return out;
  }
  function hypotheses(f,d){
    const section=box("owner-pending");
    for(const batch of f.pending||[]){
      if(batch.status!=="unreviewed"||!(Date.parse(batch.at)<=Date.parse(d.as_of)))continue;
      const [safe]=safeNotes([batch]);
      const out=box("owner-draft");
      section.append(batch.packet?out:details("仅有检索线索 · 展开查看缺项",out));
      out.append(node("h4","待审 · 尚未交接　"+local(batch.at)+" ET"+(batch.packet?" · "+short(batch.packet):""),"warn"));
      if(safe.restricted_count){
        out.append(p("含受限出处，暂不展示这批研判。","warn"));
        continue;
      }
      if(batch.overview)out.append(p(batch.overview));
      if(batch.packet&&Number.isInteger(batch.origin_count))
        out.append(p(batch.items.length+" 份出处 · 合并同源与同一事件后 "+batch.origin_count+" 组证据（待核）","note"));
      for(const t of batch.trends||[]){
        const refs=[...new Set(t.sources||[])];
        const matched=refs.length&&refs.every(i=>Number.isInteger(i)&&i>=0&&batch.items?.[i]);
        const head=t.sector+" → "+t.subsector+" · "+t.category;
        if(!matched){out.append(p(head+" · 引用不全，暂不展示推断。","warn"));continue;}
        out.append(box("owner-hypothesis",node("strong",head),
          p((t.duration==="structural"?"结构需求":"短期热度")+" · "+t.expected_window+" · 置信度 "+pct(t.confidence),"note"),
          p("需求推断　"+t.logic),p("需求规模　"+t.demand_scale),
          p("驱动　"+(t.drivers?.join("、")||"待核")),
          p("证伪条件　"+(t.falsifiers?.join("、")||"待核")),
          p("对应本批线索　"+refs.map(i=>"#"+(i+1)).join(" · "),"note")));
      }
      for(const [i,item] of (batch.items||[]).entries()){
        const link=referenceLink({url:item.url,host:new URL(item.url).host});
        const entry=box("lead-note",node("b","#"+(i+1)+"　"+item.title),
          p(item.publisher+(item.edition?" · 首发 "+local(item.date)+" ET":" · 来源日期 "+(item.date||"待核")),"note"),
          p("待核摘要　"+(item.finding||"未提供")),p("限制　"+(item.limitation||"尚未核对原件"),"note"));
        if(item.edition)entry.append(p("本机首见 "+local(item.first_seen)+" ET · 原件收取 "+
          local(item.body_seen)+" ET · 版本 "+short(item.edition),"note"));
        if(item.original_publisher&&item.original_publisher!==item.publisher)
          entry.append(p("原始披露方　"+item.original_publisher,"note"));
        if(item.source_event)entry.append(p("对应事件　"+item.source_event,"note"));
        for(const v of item.opinions||[])entry.append(p("原文观点 · "+v.speaker+"　"+v.opinion));
        if(link)entry.append(link);
        out.append(entry);
      }
      if(batch.gaps?.length)out.append(gaps(batch.gaps));
    }
    return section;
  }
  function direction(t,sources){
    const body=box("block",p(t.logic),p("需求规模　"+t.demand_scale+" · 可用 "+local(t.available_at)+" ET","note"),
      node("h4","主要驱动"),view(t.drivers),node("h4","失效条件"),view(t.falsifiers),
      node("h4","Skill1 报道与首次可知时间"));
    for(const key of t.article_refs||[]){
      const a=sources.get(key);
      body.append(a?reportItem(a):p("本快照缺少对应原件 "+short(key),"warn"));
    }
    body.append(details("研判版本与引用",view(t)));
    return details(t.sector+" → "+t.subsector+" · "+(t.duration==="structural"?"结构性":"短期")+" · "+t.expected_window,
      body,"影响 "+num(t.impact)+" · 主观概率 "+pct(t.probability)+" · 置信度 "+pct(t.confidence)+
      " · "+t.publisher_count+" 个独立来源");
  }
  function ranking(rows){
    const original=rows[0].weights||ResearchRank.defaults, inputs={}, form=box("owner-weights"), result=box("");
    const candidates=rows.filter(c=>c.status==="active"&&!c.start&&c.rank!=null);
    function render(){
      const w=Object.fromEntries(weightKeys.map(k=>[k,inputs[k].valueAsNumber]));
      const raw=weightKeys.every(k=>w[k]===original[k]);
      try{
        // Keep the actual snapshot, including ties and exact totals, on load/reset.
        const ranked=raw?candidates:ResearchRank.preview(candidates.map(c=>({
          instrument_id:c.symbol,membership:"regular",scores:c.scores
        })),w).ranked;
        result.replaceChildren(p(raw?"原始排名 · 分项及贡献见下方公司资料":"试算排名 · 不改变原评分和跟踪名单","note"),
          table(["名次","代码","加权分",...dims],ranked.map(c=>{
            const symbol=c.symbol||c.instrument_id;
            return [c.rank,symbol,c.total,...weightKeys.map(k=>bySymbol.get(symbol).scores[k])];
          })));
      }catch{result.replaceChildren(p("六项权重须为 0 至 100 的数字，合计 100%。","warn"));}
    }
    const bySymbol=new Map(candidates.map(c=>[c.symbol,c]));
    if(!candidates.length)return p("本组暂无六项完整且可排名的公司。","note");
    weightKeys.forEach((k,i)=>{
      const label=node("label",dims[i]+" %"), input=inputs[k]=node("input");
      input.type="number";input.min=0;input.max=100;input.step="any";input.value=original[k];
      input.oninput=render;
      label.append(input);form.append(label);
    });
    render();
    return box("",result,details("试调六项权重",box("",form,button("恢复原排名",()=>{
      for(const k of weightKeys)inputs[k].value=original[k];
      render();
    }))));
  }
  function trendLabel(t){
    return [t.category,t.subsector,t.duration==="structural"?"结构性":"短期",t.expected_window,short(t.ref)]
      .filter(Boolean).join(" · ");
  }
  function groupLabel(g,directions){
    const t=g.trend_ref&&directions?.find(x=>x.ref===g.trend_ref);
    return t?trendLabel(t):g.category;
  }
  function censusGroup(g,d){
    const rows=g.companies||[], marks=g.benchmarks||[];
    const out=box("owner-group",node("h4",groupLabel(g,d.owner_flow?.directions)),
      p("纳入标准　"+(g.criteria||"待核对")),
      p("目录 "+(g.denominator??"未知")+" · 纳入 "+g.included.length+" · 排除 "+g.excluded.length,"note"));
    if(g.gaps?.length)out.append(gaps(g.gaps));
    if(g.excluded.length)out.append(details("排除依据",table(["代码","原因"],g.excluded.map(x=>[x.symbol,x.reason]))));
    if(g.included.length)out.append(details("纳入范围与依据",table(["代码","纳入依据","来源版本"],
      g.included.map(symbol=>{
        const entry=g.classification?.[symbol];
        return [symbol,entry?.reason,short(entry?.source_ref)];
      }))));
    if(g.directory_ref)out.append(details("目录版本与时点",view({审核: g.reviewed_at,生效:g.effective_at,
      有效期:g.valid_until,目录:g.directory_ref,原件:g.manifest_ref,方向:g.trend_ref})));
    out.append(rows.length?ranking(rows):p("本组尚无公司资料。","note"));
    function profile(c){
      const q=c.detail?.quarters?.length||0, bounds=c.provisional_interval;
      const title=(c.symbol||c.detail?.name||"标杆")+" · "+(c.start?"start":tr(c.status))+
        (bounds?" · 暂定 "+bounds.lower+" – "+bounds.upper:"");
      const body=box("",p("资料 "+short(c.source_version)+" · 评分 "+short(c.score_version),"note"));
      if(q<4)body.append(p("四季财务未齐 · 已列 "+q+" 季","warn"));
      if(c.detail&&c.weights&&c.scores&&c.contributions)
        body.append(reviewedCompany(c,c.score_at,[...(d.owner_flow?.news||[]),...(d.research?.news||[])]));
      else body.append(p("等待完整资料与评分。"),gaps(c.gaps));
      return details(title,body);
    }
    for(const row of rows)out.append(profile(row));
    if(marks.length)out.append(node("h4","未上市标杆 · 不参与排名和选择"),...marks.map(profile));
    return out;
  }

  function profileChoices(groups,directions){
    const options=new Map(), valid=v=>version(v)&&v===v.toLowerCase();
    for(const g of groups)for(const c of g.companies||[]){
      const id=c.score_version??c.source_version;
      if(c.status!=="active"||c.start!==false||!valid(c.source_version)||!valid(id))continue;
      if(!options.has(c.symbol))options.set(c.symbol,new Map());
      options.get(c.symbol).set(id,(groupLabel(g,directions)||c.category)+" · 评分 "+short(id));
    }
    return new Map([...options].filter(([,rows])=>rows.size>1));
  }

  // Persist only positions in a canonical order under the immutable batch version.
  // Polls and navigation retain edits. A new batch starts without a selection.
  let draft=null, busy=null;
  function actions(d,f,submit){
    const selecting=waiting(f);
    if(d.owner_flow.status!==f.status)return p("请刷新以读取最新研究状态。","warn");
    const id=selecting?f.census:f.revision;
    const abandoned=["awaiting-directory","awaiting-profiles"].includes(f.status);
    const choices=selecting?(f.eligible||[]).map(s=>[s,s]):[];
    if(!version(id)||waiting(f)&&!choices.length||typeof submit!=="function")
      return p("等待可核对的完整版本。","note");
    const key=["owner",d.mode,f.status,id].join(".");
    const keys=choices.map(([v])=>v).sort();
    const variants=profileChoices(selecting?f.groups:[],f.directions);
    const versions=k=>[...(variants.get(k)?.keys()||[])].sort();
    if(draft?.key!==key){
      let bits="", positions=[];
      try{
        if(draft)sessionStorage.removeItem(draft.key);
        [bits,...positions]=(sessionStorage.getItem(key)||"").split(":");
      }catch{/* Private browsing may disable tab storage. */}
      const selected=new Set(keys.filter((_,i)=>bits.length===keys.length&&bits[i]==="1"));
      const profiles=new Map();
      keys.forEach((k,i)=>{
        const v=versions(k)[Number(positions[i])-1];
        if(v&&selected.has(k))profiles.set(k,v);
      });
      draft={key,selected,profiles};
    }
    const edit=draft, inputs=[], selectors=new Map(), message=p("","note");
    const missing=()=>keys.filter(k=>edit.selected.has(k)&&variants.has(k)&&!variants.get(k).has(edit.profiles.get(k)));
    function saveDraft(){
      const bits=keys.map(k=>edit.selected.has(k)?"1":"0").join("");
      const positions=variants.size?keys.map(k=>versions(k).indexOf(edit.profiles.get(k))+1):[];
      try{sessionStorage.setItem(key,[bits,...positions].join(":"));}catch{/* Keep in-memory draft. */}
      sync();
    }
    message.setAttribute("role","status");
    const list=box("owner-options");
    const label=selecting?"确认公司，冻结跟踪名单":"重新研究方向";
    const send=button(label,async()=>{
      if(edit!==draft||busy||edit.done||!send.isConnected)return;
      if(!waiting(f)&&!window.confirm((abandoned?"将放弃本轮未完成的公司普查。":"")+
        "重新研究方向会保留冻结名单和盘中标的。确定继续？"))return;
      const fresh=current(d);
      if(!fresh||fresh.status!==f.status||(selecting?fresh.census:fresh.revision)!==id||navigator.onLine===false){
        message.textContent="本轮已失效或连接中断，请重新核对。";return;
      }
      const values=keys.filter(k=>edit.selected.has(k));
      if(waiting(f)&&(!values.length||missing().length))return;
      const body=selecting?{census:id,symbols:values}:{restart:id};
      const ambiguous=values.filter(k=>variants.has(k));
      if(ambiguous.length)body.profiles=Object.fromEntries(ambiguous.map(k=>[k,edit.profiles.get(k)]));
      busy=edit;edit.error=false;sync();
      try{
        await submit(body);
        edit.done=true;
        try{sessionStorage.removeItem(key);}catch{/* Tab storage unavailable. */}
      }catch{edit.error=true;}
      finally{busy=null;draft?.sync?.();}
    });
    function sync(){
      const locked=Boolean(busy||edit.done);
      for(const input of inputs)input.disabled=locked;
      for(const [k,select] of selectors)select.disabled=locked||!edit.selected.has(k);
      const needed=missing();
      send.disabled=locked||waiting(f)&&(!edit.selected.size||needed.length>0);
      message.textContent=edit.error?"尚未确认保存，请核对最新状态后重试。":
        edit.done?"已提交，等待读取新状态。":busy?"正在提交…":
        needed.length?"请为 "+needed.join("、")+" 选择一个评分版本。":waiting(f)?"已勾选 "+edit.selected.size+" 项，尚未提交。":"";
    }
    for(const [value,name] of choices){
      const input=node("input"), row=node("label");
      input.type="checkbox";input.checked=edit.selected.has(value);
      input.onchange=()=>{
        if(edit!==draft||busy||edit.done)return;
        if(input.checked)edit.selected.add(value);
        else{
          edit.selected.delete(value);edit.profiles.delete(value);
          if(selectors.has(value))selectors.get(value).value="";
        }
        saveDraft();
      };
      inputs.push(input);row.append(input,node("span",name));
      const options=variants.get(value);
      if(!options){list.append(row);continue;}
      const select=node("select");
      select.setAttribute("data-profile",value);
      select.setAttribute("aria-label",name+" 评分版本");
      for(const [v,title] of [["","请选择评分版本"],...options]){
        const option=node("option",title);option.value=v;select.append(option);
      }
      select.value=edit.profiles.get(value)||"";
      select.onchange=()=>{
        if(edit!==draft||busy||edit.done||!edit.selected.has(value))return;
        if(options.has(select.value))edit.profiles.set(value,select.value);
        else edit.profiles.delete(value);
        saveDraft();
      };
      selectors.set(value,select);
      list.append(box("owner-profile-choice",row,select));
    }
    edit.sync=sync;sync();
    return box("owner-confirm",p(selecting?"可多选。确认后在下一合法周期使用新名单，盘中标的不变。":
      "重新研究保留冻结名单。合格方向自动交接，新的跟踪公司由你确认。","note"),
      list,box("row",send,message));
  }
  function savedDrafts(d){
    const body=box(""), section=details("查看另存的隔离研究稿 · 只读",body);
    section.addEventListener("toggle",async()=>{
      if(!section.open||!section.isConnected||body.childElementCount)return;
      body.replaceChildren(p("正在核对独立研究稿与原件版本…","note"));
      try{
        const res=await fetch("/api/discovery-preview",{cache:"no-store",signal:AbortSignal.timeout(10000)});
        if(!res.ok)throw Error();
        const data=await res.json();
        if(!section.isConnected)return;
        if(data.read_only!==true||!(Date.parse(data.as_of)<=Date.parse(d.as_of))||
           !data.pending?.length||!data.pending.every(p=>version(p.packet)))throw Error();
        body.replaceChildren(
          p("隔离研究 · 截至 "+local(data.as_of)+" ET。以下稿件仅供阅读，未计入本机覆盖、已交接方向或跟踪名单。","warn"),
          hypotheses(data,{as_of:data.as_of}));
      }catch{
        body.replaceChildren(p("隔离稿已过期、复核状态已变或原件无法核对。请重新读取。","warn"));
      }
    });
    return section;
  }
  function panelFor(d,submit){
    const f=current(d);
    if(!f)return null;
    const out=box("panel owner-panel",node("h3","方向与跟踪名单"));
    const research=globalThis.PublicResearch?.panel(d,submit);
    if(research)out.append(research,node("h4","正式资料与跟踪名单"));
    out.append(note(d));
    if(d.mode==="local"&&f.saved_drafts)out.append(savedDrafts(d));
    if(!["expired","withdrawn"].includes(f.status)){
      if(f.proposal)out.append(p("提案 "+short(f.proposal)+" · "+local(f.proposed_at)+" ET","note"));
      const news=new Map((f.news??d.research?.news??[]).map(a=>[a.ref,a]));
      for(const t of f.directions||[]){
        const chosen=f.selected?.includes(t.ref);
        const prefix=chosen?(f.automatic?"已自动交接 · ":"历史已选 · "):f.choice?"历史未选 · ":"待核验 · ";
        out.append(node("h4",prefix+trendLabel(t),"owner-direction"),direction(t,news));
      }
      if(f.census)out.append(p("公司普查版 "+short(f.census),"note"));
      if(f.needed?.length)out.append(p("待补资料　"+f.needed.join(" · "),"warn"));
      for(const g of f.groups||[])out.append(censusGroup(g,d));
    }
    if(waiting(f))out.append(actions(d,f,submit));
    if(f.coverage){
      out.append(coverage(f.coverage));
      if(d.selection&&location.hash!=="#news"){
        const more=node("a","查看本轮新闻档案与线索 →","reference");
        more.href="#news";out.append(more);
      }
    }
    if(f.pending?.length)out.append(hypotheses(f,d));
    if(!waiting(f)&&f.status!=="awaiting-owner-selection")out.append(actions(d,f,submit));
    return out;
  }
  window.OwnerFlow=Object.freeze({notice,note,panel:panelFor});
})();
