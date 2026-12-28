"use strict";
const $ = id=>document.getElementById(id);
const node=(tag,txt,cls)=>{
  const n=document.createElement(tag);
  if(txt!==undefined)n.textContent=String(txt);
  if(cls)n.className=cls;
  return n;
};
function box(cls,...children){const n=node("div",undefined,cls); n.append(...children); return n;}
const p=(txt,cls)=>node("p",txt,cls),pill=(txt,warn=false)=>node("span",txt,"pill"+(warn?" amber":""));
const panel=(title,...kids)=>box("panel",node("h3",title),...kids);
const empty=txt=>box("empty",txt);
const num=(v,dp=2)=>Number.isFinite(v)?v.toFixed(dp):"—";
const pct=(v,dp=1)=>Number.isFinite(v)?num(v*100,dp)+"%":"—";
const bp=v=>Number.isFinite(v)?num(v)+" bp":"—";
const ret=v=>Number.isFinite(v)?pct(Math.expm1(v/10000),3):"—";
const short=v=>v?String(v).slice(0,12):"—";
const local=t=>t?new Date(t).toLocaleString("zh-CN",{hour12:false,timeZone:"America/New_York"}):"—";
const hm=t=>t?new Date(t).toLocaleTimeString("zh-CN",{hour12:false,timeZone:"America/New_York"}):"—";
const title=(label,heading,detail)=>box("title",box("label",label),node("h2",heading),p(detail,"lead"));
const weightKeys=ResearchRank.keys;
const dims=["技术壁垒","增速","盈利能力","成熟度","需求契合","Rule of 40"];
const words={
  V1_NOT_ELIGIBLE:"原版 v1 未通过，不能单独启用 v2",V2_NOT_ELIGIBLE:"盘前版本不合格",REVISION_NEEDS_V1:"缺少匹配的原版 v1",
  SELECTION_FROZEN:"当天设置已锁定，变更留至下轮",REVISION_NEEDS_BASELINE:"缺少可沿用的原版基线",
  PRIOR_INPUTS_UNAVAILABLE:"日卡依据未能核实，请核对制卡时的原始收件和基线",
  CANDIDATE_EXPIRED_OR_FUTURE:"公司试阅已过期或尚未生效，需有效原件",
  REASSESS:"已申请公司重评",METRIC_MISSING:"待补失效指标",METRIC_WITHDRAWN:"当期指标依据失效",METRIC_CONFLICT:"同日指标冲突",SCHEDULE_CONFLICT:"日程声明有冲突",SCHEDULE_WITHDRAWN:"原日程依据失效，等待新公告",
  MARKET_HALT_STATUS:"市场指数出现交易中断",SECTOR_HALT_STATUS:"板块指数出现交易中断",SYMBOL_HALTED_OR_WARMUP:"个股停牌或复牌后预热",
  ready:"已就绪",working:"运行中",refresh:"正在读取",starting:"启动中",fault:"待排查",select:"待选股",
  degraded:"部分资料缺失",blocked:"已拦截",fixture:"隔离测试",local:"本机研究",replay:"隔离回放",
  "analyst.distribution":"缺同口径评级分布","analyst.average_target":"缺平均目标价",analyst:"分析师资料",
  "valuation.ps":"缺 P/S","valuation.pe":"缺 P/E","valuation.peg":"缺 PEG",valuation:"估值",
  active:"在列",preview:"仅预览",unverified:"待核实",unlisted:"未上市",halted:"停牌",expired:"过期",
  lead:"标题或线索",pending:"待复核",reviewed:"已核实",superseded:"旧版本",headline:"标题",body:"正文",
  full:"完整",partial:"部分",complete:"完整",title_or_snippet:"标题或导语",opinion:"观点",fact:"事实",
  MIXED:"混合",UNKNOWN:"不明",news:"新闻",facts:"事实",management:"公司说法",assessment:"第三方与研究判断",
  risks:"风险",watch:"验证指标",sources:"资料来源",reasons:"评分依据",detail:"公司深研",name:"名称",text:"内容",
  source:"来源",symbol:"代码",target:"目标日",growth:"增速",barrier:"技术壁垒",profitability:"盈利能力",
  maturity:"成熟度",demand_fit:"需求契合",rule40:"Rule of 40",rule40_pct:"Rule of 40（%）",at:"记录时间",
  direction:"方向分",intensity:"强度",credibility:"可信度",confidence:"置信度",sample_count:"历史样本",reason:"原因",
  mechanism:"机制",evidence:"依据",available_at:"可用时间",publisher:"发布方",category:"领域",summary:"摘要",
  published_at:"首发时间",observed_at:"观察时间",first_day:"首个影响日",reviewed_at:"复核时间",
  matched:"匹配",next_step:"下一步",invalidation:"失效条件",evidence_refs:"依据",date:"日期",title:"标题",
  days:"交易日",owner:"责任岗位",scope:"范围",action:"处理方式",status:"状态",tasks:"补件单",gaps:"缺口",
  estimate:"估计值",prior:"先验",posterior_variance:"后验方差",versions:"版本",parameters:"参数",forecast:"预测",
  zero:"零收益",market:"市场 β",yesterday:"昨日波动率",ofi:"仅真实 OFI",frozen:"冻结初始模型",unit_gate:"固定 g = 1",
  regular:"常规交易",early_close:"提前收盘",closed:"休市",UP:"向上",DOWN:"向下",NONE:"无方向建议",
  CANDLE:"漂移与蜡烛图",RESEARCH_CANDLE:"蜡烛图研究估计",DRIFT:"仅漂移",WARMUP_DRIFT:"开盘漂移预热",STUDY:"研究拟合",
  RESEARCH_DRIFT:"仅漂移诊断",RESEARCH_FIT:"研究拟合",VALIDATED_RESEARCH:"研究验证版",NO_PREDICTION:"停报",
  INACTIVE_MEMBER:"指定同业停牌、退市或资格失效，需有效复核后重新制卡",INACTIVE_TARGET:"目标股停牌或资格失效，需有效复核后重新制卡",
  DAY_INTERRUPTED:"当日窗口包含停复牌或资格中断，保留原预测，不计入误差",
  LIST_NOT_AVAILABLE_YET:"制卡时研究名单尚未核验，等待原名单生效后的下一次准备",LIST_EXPIRED:"研究名单已过期，需重新核验",
  ADJUSTMENT_VERSION_MISSING:"缺少复权版本，不能跨日计算",NO_CHECKPOINT:"缺少当日版本",NO_USABLE_PRIOR:"无可用先验卡",LAGGED_DAILY:"最新日线晚到",RAW_PRICES:"原价口径",
  SHORT_SIGMA_HISTORY:"波动分位样本不足",RANGE_PROXY:"高低价区间代理",RV_5MIN:"五分钟已实现方差",IV_OFF:"未用隐含波动率",
  AGENT3_INCOMPLETE:"事件或结构数据不全",SINGLE_PEER:"单一同业",SCORE_UNAVAILABLE:"评分缺失",NO_TREND_EVIDENCE:"暂无已核趋势",
  BASELINE_BLOCKED:"个股基线未通过",R02_WARMUP:"时段样本不足",S28_WARMUP:"缩尾窗口未满",
  NO_VALIDATED_MODEL:"无已验证因子版",NO_FITTED_TRUE_OFI:"缺少真实 OFI 估计",NO_COMPLETE_OUT_OF_SAMPLE:"样本外检验不足",
  calendar:"交易日历",intake:"收件",prepare:"夜间或盘前准备",activate:"锁定版本",slot:"盘中预测",settle:"标签成熟",review:"收盘复核",end:"日终结算",
  MISSED:"错过截止",FAULT:"运行故障",ESTIMATED:"已估计",NO_PRIOR:"无先验",RESEARCH:"研究诊断",NO_SAVED_CARDS:"近期无新存卡片",
  SHORT_EVENT_LIBRARY:"成熟事件不足",UNVERIFIED_LISTING:"交易资格未核验",NO_REVIEWED_COEFFICIENT_PRIORS:"缺已核文献系数",
  VOLUME_WINDOW_INCOMPLETE:"正盘量比缺同长交易日，未采用",PRE_VOLUME_WINDOW_INCOMPLETE:"盘前量比缺同源同时刻收件，未采用",
  NO_STOCK_PRE:"缺个股盘前价",NO_SECTOR_PRE:"缺板块盘前价",NO_MARKET_PRE:"缺市场盘前价",
  INSUFFICIENT_CALIBRATION_ID:"日内校准样本不足",INSUFFICIENT_CALIBRATION_ON:"隔夜校准样本不足",INSUFFICIENT_CALIBRATION_CLOSE:"收盘校准样本不足",
  INSUFFICIENT_ERROR_MONITOR:"误差监测样本不足",INSUFFICIENT_RESIDUAL_MONITOR:"残差监测样本不足",
  MARKET_MINUTE_GUARD:"旧收件记录含未解除的全局或指数停报",SYMBOL_MINUTE_GUARD:"旧收件记录中该股仍在停报",
  MARKET_MINUTE_CONFLICT:"同一时格出现冲突的分钟原件，已停止新预测，相关窗口暂停结算",
  MARKET_MINUTE_EVIDENCE:"无法核实三路分钟的原始收件决定，须核对该日许可、原件与回执",
  SYMBOL_NO_MINUTES:"缺个股分钟柱",MARKET_NO_MINUTES:"缺市场分钟柱",SECTOR_NO_MINUTES:"缺板块分钟柱",
  SLOT_DEADLINE:"已错过时格时限",LATE_COMPUTE:"计算超过格末十秒",ISSUE_INTERRUPTION:"签发时交易中断",SLOT_CANCEL:"本格已取消",
  SLOT_BINDING:"时格、输入、先验或模型版本不符",
  SOURCE_CLOCK_WINDOW:"临近夜间日卡准备，未启动来不及完成的公告请求",
  WAIT_NEW_SLOT:"原时格曾中断，等下一合格时格",HOLD_PART2:"盘中停报",HOLD_ALL:"全局停报",HOLD_PART1:"日频停报",PENDING_LABEL:"待标签成熟",LABEL_TIMESTAMP:"登记时刻与收件作业不符，未计误差",SOURCE_CONFIG_INVALID:"公告源配置无效",
  WAITING_REVIEW:"等待复核任务",NO_ELIGIBLE_TASK:"没有满足登记条件的改进任务",REGISTERED:"候选已登记",
  WAIT_NEXT_V1:"等待下一张首版卡",WAITING_DAILY_OUTCOME:"等待日频实际结果",ISOLATED_ERROR:"本次候选已隔离",
  candidate:"候选版本",parameter:"参数",registered_at:"登记时间",ready_for_trial:"可开始试验",training_days:"估计日数",oos_days:"样本外日数",
  live_streak:"连续实钟日",paired_days:"已配对日",issued_days:"已登记预测日",gap_counts:"缺口次数",old_value:"旧值",new_value:"候选值",
  NO_MEDIA_PROFILE:"未配置双加密介质",MEDIA_UNVERIFIED:"未能核实备份介质",INDEPENDENT_MEDIA_REQUIRED:"备份介质不独立",
  NO_APPROVED_MINUTE_SOURCE:"无核准的分钟输入",SUBSCRIPTION_HOLD:"订阅余量触发停派",
  attempts:"尝试次数",started_at:"开始时间",failed_attempts:"失败次数",without_body:"缺少正文",observations:"观察",
  usable:"可用",leads:"线索",bodies:"读到正文",failures:"缺口数",channel:"路径",effective_at:"生效时间",
  direct_transmission_conflict:"直接与传导来源待分辨",origin_clock_conflict:"首发时钟冲突",STALE_EVENT_ASSESSMENT:"旧投票或重复事件",EVENT_REPRINT_CONFLICT:"相同正文的事件归属或判断冲突，等待复核",
  CLOSE_ANCHOR_MISMATCH:"先验卡与结算的前收价不一致，隔夜和收盘方向不计分",
  DISPUTED_EVENT_LINK:"事件归因待复核",DISPUTED_OVERLAP:"同一收益段含争议事件",INVALID_EVENT_REPLACEMENT:"事件前版无法核实",relation:"影响方式",attributions:"分项来源",direct:"直接影响",transmitted:"间接传导",transmission:"传导说明",
  VERIFY_COMPANY_MEMBERSHIP:"待核公司业务方向与资格",delisted:"已退市",invalid:"资料冲突",
  DRAFT_SOURCE_CHANGED:"送审原件已变化，等待更新待审版本",
  BRIEF_PUBLICATION:"缺可核的首发时刻，或与原件、首次观察时间不符",
  SUBJECT_MISMATCH:"草稿涉及的公司或行业未获全部引用原件支持",
  RAW_CORPORATE_ACTION:"日线估计窗口包含公司行动，需要同版复权行情或新的完整可比窗口",
  NO_DIRECT_LINK:"部分索引未提供符合规则的公开直链",NO_HITS:"本题无命中",SEARCH_BLOCKED:"本题访问受阻",
  SEARCH_SITE_MISMATCH:"站点不符或网址不安全，已隔离",SEARCH_FAILED:"本题搜索失败",SEARCH_ID_CONFLICT:"原稿身份或版本有冲突，需核对原件",SEARCH_UNREADABLE:"无法解析本题索引",
  SEC_RELEASE_REQUIRED:"8-K 主文不能单独证明业绩或指引，等待公告原文。",SEC_FILING_REQUIRED:"未收到对应申报，财报事件待核。",
  SEC_MATERIAL_REQUIRED:"缺少申报主文或公告原件，财报事件未知。",SEC_ISSUER_UNLINKED:"未核实公司公告与披露附件的关系，等待可核对的原件。",
  SEC_EXHIBIT_UNLINKED:"主文未明确引用该业绩公告附件。",SEC_RELEASE_FACT_REQUIRED:"缺少公司正式公告中的具体事实，不能以观点代替。",
  SEC_GUIDANCE_UNVERIFIED:"公司指引尚未独立核实，单凭财报披露无法认定指引变化。",SEC_CONFLICTING_FILINGS:"申报对应关系不唯一，须核对主文与公告。",
  SEC_AMENDMENT_REVIEW:"8-K 修订件需另行复核，不能作为首次事件。",SEC_ITEM_202_REQUIRED:"缺少 8-K 第 2.02 项的确切标记。",
  SEC_TLS:"SEC 证书未通过校验，未接收本次资料",SEC_DOCUMENT:"该项申报的文件路径不合规，已跳过",
  SEC_SYMBOL_SCOPE:"缺少获准的公司申报映射。",SEC_SYMBOL_MISMATCH:"申报主体与研究标的不符。",SEC_RELEASE_CLOCK:"公告首发时间待核，不能采用 SEC 受理时间。",
  web_search:"Web Search 索引",SEARCH_NOT_CONNECTED:"本次读取未连接逐题搜索",subscription_web:"低频订阅检索",SOURCE_MATERIAL_REQUIRED:"待核原件",NO_CONTROL_REVIEW:"缺少独立复核件",
  SHADOW_CONTROL_REVIEW:"复核件已失效或与原件不符",FLOW_NO_ANCHOR:"本格没有开格前盘口",NO_FROZEN_MODEL:"无冻结模型",INCOMPLETE_FEATURES:"历史特征不全"
};
function tr(v){
  const ownerLabels={agent3:"Agent 3 · 跟踪增量",AGENT3_REVIEWED:"研究增量已复核",WAITING_OWNER:"等待本人确认",
    ROSTER_SETTINGS_REQUIRED:"等待设置单股及市场、板块基准",DISCOVERY_INTAKE:"新闻收件已检查",
    REVIEWED_DIRECTORY_MISSING:"缺少经复核的证券目录及本方向的逐项归类",DIRECTORY_CONFLICT:"同方向存在多份目录，待核对",
    CENSUS_RECHECK_REQUIRED:"目录、交易资格或研究范围发生变化，等待重新核对",
    DIRECTORY_ROSTER_CONFLICT:"各方向目录范围不同，需核对同一批目录",DIRECTORY_CLOCK:"目录已过期或时点不符",
    DIRECTORY_PAIR:"缺同批两份官方证券目录",DIRECTORY_SCOPE:"目录范围尚未核实",DIRECTORY_CRITERIA:"缺纳入标准",
    CLASSIFICATION_MISSING:"未归类",CLASSIFICATION_DUPLICATE:"归类重复",CLASSIFICATION_EVIDENCE:"分类依据不足",
    LISTING_UNKNOWN:"交易资格未知",LISTING_LINKED:"关联公司另列，待查交易资格",LISTING_EVIDENCE:"交易所与资格依据待核",
    MULTIPLE_SHARE_CLASSES:"同一发行人有多个证券，需核对代表证券",MIXED_COHORT:"跟踪名单可跨方向，当前日卡缺可比同类组",
    NO_FROZEN_ROSTER:"尚无本人确认的公司名单",OUTSIDE_FROZEN_ROSTER:"当前股票不在已确认名单内，等待切换",
    FROZEN_COMPANY_INACTIVE:"名单内公司交易资格或原件待核",FROZEN_RANK_CHANGED:"原评分或跟踪范围有变化",
    NO_AGENT3_HANDOFF:"尚未收到夜间复核交接",AGENT3_RELEASE:"交接版本或截止时点不符",AGENT3_BLOCKED:"夜间复核未通过"};
  if(Object.hasOwn(ownerLabels,v))return ownerLabels[v];
  if(typeof v==="string"&&v.includes(":")){
    const pos=v.lastIndexOf(":"), code=v.slice(pos+1);
    if(Object.hasOwn(ownerLabels,code))return v.slice(0,pos)+" · "+ownerLabels[code];
  }
  if(Object.hasOwn(words,v))return words[v];
  if(typeof v==="string"&&v.startsWith("MISSING_DAILY_SESSION:"))return "缺 "+v.split(":")[1]+" 日线";
  const issue=typeof v==="string"&&/^(SYMBOL|MARKET|SECTOR)_(MINUTE_BASIS|MINUTE_LATE|MISSING_OR_DUPLICATE_MINUTE|HALTED_OR_WARMUP|HALT_STATUS|OPEN_UNAVAILABLE|STALE)$/.exec(v);
  if(issue){
    const leg={SYMBOL:"个股",MARKET:"市场",SECTOR:"板块"}[issue[1]];
    const why={MINUTE_BASIS:"分钟来源或价格口径不一致，需核对连续的同版原件",MINUTE_LATE:"分钟行情迟到，已过格不补发",
      MISSING_OR_DUPLICATE_MINUTE:"分钟柱缺失或重复，需核对从开盘起的完整记录",HALTED_OR_WARMUP:"中断或复牌预热，需重新积累完整时格",
      HALT_STATUS:"交易状态中断，需核对停复牌凭据",OPEN_UNAVAILABLE:"缺有效开盘价，当日不能恢复",STALE:"分钟行情已过期，需同步最新闭合柱"};
    return leg+why[issue[2]];
  }
  if(typeof v==="string"&&v.startsWith("HOLD_"))return v.slice(5)+" 停报";
  return v;
}
function stats(rows){return box("stats",...rows.map(([lab,val,note])=>box("",node("small",lab),node("b",val??"—"),node("small",note||""))));}
function details(title,child,sub){let d=node("details");const s=node("summary",title);if(sub)s.append(node("small",sub));d.append(s,child);return d;}
function table(head,rows){
  const t=node("table"),th=t.createTHead().insertRow(),tb=t.createTBody();
  for(const k of head)th.append(node("th",k));
  for(const cells of rows){
    const r=tb.insertRow();
    for(const value of cells){
      let c=r.insertCell();
      if(value instanceof Node)c.append(value);
      else{ c.textContent=value??"—"; if(String(value).length>30)c.className="wrapcell"; }
    }
  }
  return box("scroll",t);
}
function text(v){
  if(v===null||v===undefined)return "—";
  if(typeof v==="boolean")return v?"是":"否";
  if(typeof v==="number")return Number.isInteger(v)?String(v):num(v,4);
  if(typeof v==="string"&&/^\d{4}-\d\d-\d\dT/.test(v))return local(v);
  return String(tr(v));
}
function view(v){
  if(Array.isArray(v)){if(!v.length)return p("无记录");let list=node("ul");for(let item of v){let li=node("li");li.append(view(item));list.append(li);}return list;}
  if(v&&typeof v==="object"){
    let out=box("fields");
    for(const [k,item] of Object.entries(v)){
      if(k==="id"||k.endsWith("_sha256"))continue;
      out.append(node("span",tr(k)),box("",view(item)));
    }
    return out;
  }
  return document.createTextNode(text(v));
}
function gaps(items){return p([...new Set(items||[])].map(tr).join(" · ")||"未记录缺口","note");}
function button(str,fn){const n=node("button",str);n.type="button";n.addEventListener("click",fn);return n;}
let state=null,mode="",day="",slot="",page="",epoch=0,reading=0,lastSeen=0,filter="",lane="",metric="intraday";
let expiryTimer,updateTimer;
let openingStudy=studyLocation(location.search),deskSearch=location.search;
const body=$("body");
function message(txt=""){$("notice").textContent=txt;$("notice").hidden=!txt;}
function screen(s,keepBoard=false){if(!keepBoard&&typeof PriceBoard!=="undefined")PriceBoard.hide();body.replaceChildren(s);}
function selectOptions(select,options,value){
  select.replaceChildren(...options.map(([v,t])=>new Option(t,v,false,v===value)));
}
function publicReference(ref){
  if(!ref||typeof ref.url!=="string")return null;
  try{
    const u=new URL(ref.url);
    if(u.protocol!=="https:"||u.search||u.hash||u.username||u.password||u.host!==ref.host||
      /(?:^|\/)(?:login|logout|signin|auth|token|password|account|private)(?:\/|$)/i.test(u.pathname)||
      /[%@;=]|\/\//.test(u.pathname))return null;
    return u;
  }catch{return null;}
}
function referenceLink(ref){
    const u=publicReference(ref);
    if(!u)return null;
    const a=node("a","查看来源 · "+u.host+" ↗","reference");
    a.href=u.href;a.target="_blank";a.rel="noopener noreferrer nofollow";a.referrerPolicy="no-referrer";
    return a;
}
function safeNotes(notes){
  return (notes||[]).map(note=>{
    const hidden=new Set();
    for(const [i,item] of (note.items||[]).entries()){
      try{if(publicReference({url:item.url,host:new URL(item.url).host}))continue;}catch{}
      hidden.add(i);
    }
    if(!hidden.size)return note;
    const mask=rows=>(rows||[]).map((v,i)=>hidden.has(i)?{status:"restricted"}:v);
    return {at:note.at,role:note.role,usable:note.usable,status:note.status,drafts:note.drafts,
      restricted_count:hidden.size,items:mask(note.items),checks:mask(note.checks)};
  });
}
function restrictedLead(a){
  return a.channel==="Web Search"&&a.status==="lead"&&["web_search","subscription_web","sec_submissions","issuer_feed"].includes(a.method)&&!publicReference(a.reference);
}
function pendingLeads(r,notes,queue){
  const pending=new Map(),records=new Map((r.news||[]).map(x=>[x.ref,x]));
  for(const note of notes||[]){
    if(note.usable!==false||note.status!=="awaiting_source_check"||!(Date.parse(note.at)<=Date.parse(r.at)))continue;
    for(const [i,review] of (note.checks||[]).entries()){
      const a=records.get(review.article_ref),it=note.items?.[i];
      if(!a||!it||a.usable!==false||!a.latest||a.status!=="lead"||a.method!=="subscription_web"||
         a.channel!=="Web Search"||a.title!==it.title||a.title!==review.title||a.publisher!==it.publisher||
         a.reference?.url!==it.url||Date.parse(a.first_seen_at)!==Date.parse(note.at)||review.at!==note.at||
         note.role!==review.role||review.status!=="awaiting_source_check")continue;
      const related=[...(queue?.rows||[]),...(queue?.linked||[])].filter(x=>(x.lead_refs||[]).includes(a.ref));
      if(related.some(x=>["rejected","superseded","delivered"].includes(x.status)))continue;
      pending.set(a.ref,{at:note.at,role:note.role,action:review.action,
        finding:it.finding,limitation:it.limitation,related});
    }
  }
  return pending;
}
function sources(r,d,actions={}){
  const pending=mode?new Map():pendingLeads(r,safeNotes(d.notes),d.briefs);
  const feed=box("feed"),find=node("input"),route=node("select");
  find.placeholder="搜索编号、标题、媒体、领域或待核摘要";find.value=filter;find.type="search";find.setAttribute("aria-label","检索新闻");
  route.setAttribute("aria-label","新闻来源");selectOptions(route,[["","全部来源"],["Apple News","Apple News"],["Web Search","Web Search"]],lane);
  function load(){
    const rows=(r.news||[]).filter(x=>!restrictedLead(x)&&(!lane||x.channel===lane)&&[x.ref,x.title,x.publisher,...(x.domains||[]),pending.get(x.ref)?.finding||""].join(" ").toLowerCase().includes(filter.toLowerCase()));
    feed.replaceChildren(p("共 "+rows.length+" 条档案 · 仅经复核的正文可以支持研究判断"));
    for(const a of rows){
      const depth=a.evidence_level==="body"?tr(a.coverage)+"正文":tr(a.evidence_level);
      let node0=details(a.title,view({channel:a.channel,published_at:a.published_at,...(a.updated_at?{原文更新:a.updated_at}:{}),observed_at:a.observed_at,
        首次可知:a.first_knowable_at,本机收件:a.transport_at,核验后可用:a.available_at,读取方式:a.method,
        status:a.status,claim_type:a.claim_type,domains:a.domains,revision:a.revision,来源摘要:a.ref,
        summary:a.usable?a.summary:"仅供核对线索",facts:a.facts,观点归属:a.attributed_opinions}),
        [a.publisher,a.channel,depth,tr(a.status),local(a.observed_at)].join(" · "));
      const w=pending.get(a.ref);
      if(w){
        const note=box("lead-note",pill("待核线索 · 未供预测",true),
          p(w.finding||"没有可核对的摘要。"),p("资料限制　"+(w.limitation||"尚未核对原件。"),"note"),
          p("复核任务　"+w.action+"　·　"+w.role+"　·　"+local(w.at)+" ET","note"));
        if(w.related.length)note.append(p("关联草稿 "+w.related.length+" 份　·　"+
          [...new Set(w.related.map(x=>tr(x.reason)||tr(x.status)))].join("，"),"note"));
        node0.querySelector("summary").after(note);
      }
      const link=referenceLink(a.reference);
      if(link)node0.append(link);
      node0.dataset.ref=a.ref;
      feed.append(node0);
    }
  }
  actions.lookup=ref=>{
    lane=route.value="";filter=find.value=ref;load();
    const item=Array.from(feed.children).find(n=>n.dataset.ref===ref);
    if(!item)return;
    item.open=true;item.querySelector("summary").focus({preventScroll:true});
    item.scrollIntoView({block:"center"});
  };
  find.oninput=()=>{filter=find.value.trim();load()};route.onchange=()=>{lane=route.value;load()};load();
  const archive=r.quality?.origin_archive;
  const out=panel("新闻档案",box("row block",find,route),feed);
  if(pending.size)feed.before(p("最近订阅检索有 "+pending.size+" 条待核摘要。展开标题可查出处与限制。","note"));
  if(archive?.count)out.append(details("上游取证原档 · "+archive.count+" 条",box("",
    p("仅供溯源，不并入本期覆盖、评分或事件。"),
    table(["登记时间","路径","来源","标题","完整度","旧用途"],archive.items.map(x=>[local(x.registered_at),x.channel,x.publisher,x.title,tr(x.coverage),x.consumer])))));
  return out;
}
function companies(list,heading,archive){
  const container=panel(heading);
  if(!list?.length){container.append(empty("暂无可用公司资料"));return container;}
  container.append(p(archive?"独立试阅材料，缺分仅展示区间。原件不进入历史决策。":"分项满分为 5。缺少分项、未核交易资格和新发现的公司单独标记。"));
  container.append(table(["代码","方向","状态","名次","加权分",...dims],list.map(c=>
    [c.symbol||c.detail?.name,c.category,c.start?"start":tr(c.status),c.rank,c.total!=null?num(c.total):
      c.provisional_interval?num(c.provisional_interval.lower)+" – "+num(c.provisional_interval.upper):"—",
      ...weightKeys.map(k=>c.scores?.[k])])));
  for(const c of list){
    const comparisons=(archive?state.research?.archive:state.research)?.comparisons?.[c.symbol];
    const row=!c.detail||!c.scores||!c.weights||!c.contributions?
      box("block",p("该版仅有部分公司资料。等待完整评估后再显示分项和同业对照。","note")):
      archive&&c.detail.score_evidence?companyEvidence(c,comparisons):reviewedCompany(c,state.research?.assessment_at,state.research?.news,comparisons);
    const saved=companyDays(state,c.symbol);
    if(saved)row.prepend(saved);
    if(!mode&&c.symbol){
      const actions=box("row");
      if(state.replay_available)actions.append(button("按 "+c.symbol+" 回放",()=>openStudyDialog(c.symbol)));
      if(c.symbol!==state.selection?.symbol)actions.append(button("设置为关注股票",()=>setup(c)));
      if(actions.childElementCount)row.append(actions);
    }
    container.append(details((c.symbol||"标杆")+" · "+(c.detail?.name||c.category||"研究详情"),row));
  }
  return container;
}
function reviewText(src){
  const a=src.reading;
  if(!a||a.usable!==false||src.superseded||!src.edition)return null;
  const items=(heading,claims,empty)=>box("",node("h4",heading),...(claims.length?
    claims.map(s=>p(s)): [p(empty,"note")]));
  return box("draft-reading block",
    a.inherited?p("原件改版后沿用旧稿提案，下列内容须按新版重新核对。","warn"):box(""),
    p("线索首见 "+local(a.first_seen)+" ET　·　正文读取 "+local(a.body_seen)+" ET","note"),
    p("本机最早可知 "+local(a.first_knowable)+" ET　·　送审 "+local(a.submitted)+" ET","note"),
    box("cols",items(a.inherited?"旧稿待核事实":"待核事实",a.facts,"本稿未列事实。"),
      items((a.inherited?"旧稿 · ":"")+"原文观点与归属 · 待核",a.opinions.map(o=>o.speaker+"　"+o.opinion),"本稿未列署名观点。")));
}
function briefSupport(x,news,state,related,jump){
  const items=x.support||[],m=x.measurement;
  const inherited=items.some(src=>src.reading?.inherited);
  const note=state+(inherited?" · 旧稿待重核":"")+" · "+x.role+" · 当次关注 "+x.symbol+" · "+local(x.at)+" ET";
  if(!items.length)return details(tr(x.kind)+" · "+short(x.draft),view(x),note);
  const focus=m?(m.scope==="category"?m.category:m.symbol+" · "+m.category):null;
  const original=items[0].reading||news.get(items[0].lead);
  const label=m?focus+" · "+m.metric:(original?.publisher||tr(x.kind))+" · "+short(x.draft);
  const summary=box("brief-detail",p(state+" · 仅为研究草稿。未经独立复核，不参与趋势、评分和预测。","note"));
  if(x.reason)summary.append(p(tr(x.reason),"warn"));
  if(related.length||x.earlier_topics?.length){
    summary.append(p("原提案、引用、摘要和数值一致，仅研究领域不同。各稿独立保留。","note"));
    const changes=related.map(next=>button("查看待核更正稿 "+short(next.packet),()=>jump(next.draft)));
    const past=(x.earlier_topics||[]).map(id=>button("查看原稿 "+short(id),()=>jump(id)));
    summary.append(box("row block",...changes,...past));
  }
  if(m)summary.append(p((m.purpose==="consensus"?"事前预期":"观测指标")+" · "+m.observed_on+
    (m.period?" · "+m.period:"")+(x.status==="awaiting_review"?" · 待核值 "+m.value+" "+m.unit:"")));
  for(const src of items){
    const a=src.reading||news.get(src.lead);
    summary.append(p(a?a.title+" · "+a.publisher:"线索 "+short(src.lead)));
    if(src.host_in_topics&&related.length)summary.append(p("原稿行业栏含网址，另稿待核。","warn"));
    else if(src.host_in_topics)summary.append(p("行业栏含网址。请核对原文后以业务主题另交更正稿。","warn"));
    else if(src.topics?.length)summary.append(p("研究领域　"+src.topics.join("、")));
    if(src.superseded)summary.append(p("证据已改版，需要重新核对。","warn"));
    else if(src.received)summary.append(p("原件 "+short(src.edition)+" · 实收 "+local(src.received)+" ET"+
      (src.published?" · 首发 "+local(src.published)+" ET":" · 缺精确首发时间")+(src.updated?" · 原文更新 "+local(src.updated)+" ET":""),"note"));
    const copy=x.status==="awaiting_review"?reviewText(src):null;
    if(copy)summary.append(copy);
    const link=referenceLink(a?.reference);
    if(link)summary.append(link);
  }
  if(x.packet)summary.append(p("送审版本 "+short(x.packet),"note"));
  return details(label,summary,note);
}
function paperHandoff(items){
  const labels={work:"篇名",year:"年份",chapter_or_page:"章节或页码",applicability:"适用性",qualitative:"定性属性",factor:"规则键"};
  const list=box("feed paper-handoff",node("h4","学习岗 · 待补材料"),
    p("线索与原件分开登记。补齐提案并独立复核后，才可进入候选评估。","note"));
  for(const item of items){
    const prev=item.previous,received=item.status==="awaiting_proposal";
    const status=received?"原件已到，待补提案":item.status==="source_changed"?"原件已改版，待重核":"待收原件";
    const info=box("brief-detail",p(item.publisher+" · 首见 "+local(item.first_seen)+" ET"),
      p("线索 "+short(item.lead)+(received?" · "+item.format.toUpperCase()+" "+short(item.edition)+" · 实收 "+local(item.received)+" ET":""),"note"),
      p("提案待核　"+item.missing.map(v=>labels[v]||v).join("、")));
    if(prev){
      info.append(node("h4","此前单独登记的引用 · "+candidateName(prev.factor)),
        p("题名、文献编号和首次可知时间相同。"+(received?"尚未确认与本次原件同版。":"")+"以下处理只属于原引用。","note"),
        p(prev.evidence_key+" · 核验 "+local(prev.checked)+" ET · 可用 "+local(prev.available)+" ET · 引用 "+short(prev.reference)));
      if(!prev.decisions.length)info.append(p("当前设置下尚无可核对的取舍。","note"));
      for(const d of prev.decisions){
        info.append(p(d.symbol+" · "+local(d.at)+" ET · "+decisionName(d.status)+" · "+count(d.samples)+" 个分钟样本"),
          p((d.reasons.map(decisionReason).join("、")||"已记录本轮处理")+" · 规则 "+short(d.rule)+" · 模型 "+short(d.model),"note"));
      }
    }else if(item.citation_count!=null)info.append(p(item.citation_count?"旧引用有多个匹配，无法确定归属。":"截至查询时未找到对应的旧输入。","note"));
    const link=referenceLink(item.reference);
    if(link)info.append(link);
    info.append(details("完整引用与版本",view(item)));
    list.append(details(item.title,info,status));
  }
  return list;
}
function pendingResearch(d){
  const rows=d.briefs?.rows||[],stat=d.briefs?.counts||{},cards=d.financials||[];
  const names={awaiting_source:"等原件",awaiting_review:"等复核",awaiting_blind_votes:"等盲评",
    delivered:"已交付",superseded:"原件已改版",rejected:"已驳回",blocked:"须检查",pending:"待处理"};
  const news=new Map((d.research?.news||[]).map(x=>[x.ref,x]));
  const entry=panel("研究交接",p("材料按实际收件时间入账。三份独立意见和复核齐全后，事件才进入研究。"));
  if(d.financial_intake?.length){
    const snapshot=box("filing-refresh",node("h4","SEC 财季 · 最近一次定时收件"));
    for(const x of d.financial_intake){
      const failure=x.status==="unavailable"||!x.quarters;
      const previous=x.previous||cards.find(a=>a.symbol===x.symbol&&a.quarters?.length&&Date.parse(a.received_at)<=Date.parse(x.finished));
      const windowHeld=x.reason==="SOURCE_CLOCK_WINDOW"&&x.status==="unavailable";
      const state=windowHeld?"本项未启动":{missed:"本轮漏收 · 不补采",fault:"收件任务失败",unavailable:"收件失败"}[x.status]||
        (!x.quarters?"无可核财季":x.fresh?"新收 "+x.quarters+" 季":"与已存版本相同");
      snapshot.append(p(x.symbol+" · "+local(x.finished)+" ET · "+state,failure?"warn":""));
      if(x.planned)snapshot.append(p("原定 "+local(x.planned)+" ET。"+(x.scope==="selection_only"?"仅能核对计划时选股，财季授权待核。":"按计划时选股和检查时配置定位。"),"note"));
      if(failure){
        snapshot.append(p((x.reason||"NO_VERIFIED_QUARTERS")+" · "+(previous?"此前快照 "+short(previous.version)+" 于 "+local(previous.received_at)+" ET 收齐。":"未查到此前可用快照。")+
          (windowHeld?"临近夜间日卡准备，本项留待下次定时收件。":
           x.status==="missed"?"保持计算进程运行，等待下一收件周期。":"核对获准主体、公开联系标识和两份原件，下一收件周期重试。"),"note"));
      }else snapshot.append(p("快照 "+short(x.version)+" · "+(x.first_received_at?"本版收齐 ":"首次收齐 ")+local(x.received_at)+" ET　·　复核和评分采用情况见下方。","note"));
    }
    entry.append(snapshot);
  }
  if(d.service?.collect_originals||d.material_receipts?.length)entry.append(
    details("公开原文收件 · 夜间自动读取"+(d.service?.collect_originals?"已开启":"已关闭"),view(d.material_receipts||[])));
  if(rows.length){
    const elements=new Map(),jump=id=>{
      const target=elements.get(id);
      if(!target)return;
      target.open=true;
      target.querySelector("summary").focus({preventScroll:true});
      target.scrollIntoView({block:"start"});
    };
    for(const row of rows){
      const related=rows.filter(v=>v.earlier_topics?.includes(row.draft));
      elements.set(row.draft,briefSupport(row,news,names[row.status]||row.status,related,jump));
    }
    entry.append(p(Object.entries(stat).map(([k,n])=>(names[k]||k)+" "+n).join("　·　")),
      box("feed brief-list",...elements.values()),
      details("逐项摘要与缺口",view(rows.map(row=>({...row,support:row.support?.map(({reading,...info})=>info)})))));
  }else entry.append(p("暂无结构化草稿。新闻档案可查来源摘要。"));
  if(d.briefs?.papers?.length)entry.append(paperHandoff(d.briefs.papers));
  for(const x of cards){
    const usage=x.usage||[],scored=usage.find(u=>u.scored),profile=usage.find(u=>u.profile);
    const status=scored?(profile?"当前资料与评分依据":"上期资料 · 评分仍采用"):profile?"本期资料 · 未用于当前评分":"当前未引用";
    const block=box("filing-usage",
      p((x.latest===false?"历史快照":"最近快照")+" "+short(x.version)+" · 收齐 "+local(x.received_at)+" ET","note"));
    if(x.first_received_at)block.append(p("同份文件首次收齐于 "+local(x.first_received_at)+" ET。此后曾收到 "+short(x.replaced_version)+"，本次按新版本重新复核。","note"));
    if(!usage.length)block.append(p("当前公司资料和评分尚未引用这份快照。申报原件与金额需经独立复核。","note"));
    for(const u of usage){
      block.append(p("公司版 "+short(u.company_version)+" · 采用 "+u.quarters.join("、")),
        p("公司声明 "+local(u.declared_at)+" ET · 送审 "+local(u.packet_at)+" ET","note"),
        p("审件 "+short(u.packet)+" · 复核 "+local(u.reviewed_at)+" ET · 交付 "+local(u.delivered_at)+" ET","note"));
      if(u.scored)block.append(p("评分版 "+short(u.score_version)+" · Rule of 40 分项 "+u.rule40_points+" 分"));
      if(u.profile&&!u.scored)block.append(p("公司资料已采用。当前评分未使用本版四季合计。","note"));
    }
    block.append(eventTable(["财季","营收 USD","经营利润 USD","上年营收 USD","增长率 %","经营现金流 USD","资本开支 USD"],
      x.quarters.map(a=>[a.quarter,a.revenue,a.operating_income,a.prior_revenue,num(a.growth_pct),a.cash_from_operations,a.capex])),
      x.gaps?.length?details("未核齐的财务字段 · "+x.gaps.length+" 项",gaps(x.gaps)):box(""),details("查看申报和采用记录",view({版本:x.version,申报原件来源摘要:x.lead_refs,详情:x.quarters,采用记录:usage})));
    entry.append(details(x.symbol+" · SEC 财季原始测算（"+x.quarters.length+" 季） · "+status,block));
  }
  return entry;
}
function webIndex(data,lookup){
  if(!data)return box("");
  const group=box("web-index panel",node("h4","Web Search · 最近一批逐题检索"),
    p("工作台实收 "+local(data.at)+" ET　·　"+short(data.batch),"note"),
    p("实查 "+data.attempted+" / "+data.topics.length+" 题，返回 "+data.hits+" 项，去重后 "+data.unique+
      " 条直链线索，新增 "+data.added+" 条。"),
    p("本轮窗口内 "+(data.current??"待核")+" 条。检索只取得标题，站点标明出处。已过窗的线索仅供查档，标题不参与评分或预测。","note"));
  if(data.visible<data.unique)group.append(p("当前研究已读到其中 "+data.visible+" 条。新收件等待研究更新，失效版本不再展开。","warn"));
  const names={SEC:"SEC", "Issuer IR":"公司公告",Exchange:"交易所",Breaking:"突发消息",Premarket:"盘前消息"};
  const states={index:"索引",empty:"没有命中",blocked:"访问受阻",failed:"搜索失败",unreadable:"结果不可解析",not_requested:"本批未查"};
  for(const t of data.topics){
    const title=names[t.topic]||t.topic;
    if(t.status==="not_requested"){group.append(p(title+" · "+states[t.status],"note"));continue;}
    const content=box("web-result",p("检索 "+local(t.started_at)+" 至 "+local(t.observed_at)+" ET","note"));
    const shown=t.results.filter(row=>publicReference(row.reference));
    for(const row of shown){
      const link=referenceLink(row.reference);
      if(!link)continue;
      const card=box("lead-note",node("b",row.title),p((row.added?"新增":"复用首次记录")+
        " · "+short(row.lead)+" · "+(row.in_window===true?"本轮窗口内":row.in_window===false?"已过窗 · 仅查档":"窗口待核"),"note"),
        p("首见 "+local(row.first_seen)+" ET　·　实收 "+local(row.received)+" ET","note"),link);
      if(lookup)card.append(box("row block",button("核对这条档案",()=>lookup(row.lead))));
      content.append(card);
    }
    if(t.gaps.length)content.append(p(t.gaps.map(tr).join("　·　"),"warn"));
    if(data.path_rules===2&&t.unlinked?.length)content.append(details("仅存索引标题 · "+t.unlinked.length,box("",...t.unlinked.map(x=>p(x)))));
    const info=t.status==="index"?"返回 "+t.hits+" 项 · 本轮 "+
      shown.filter(row=>row.in_window===true).length+" 条 · 档案直链 "+shown.length+" 条":states[t.status];
    group.append(details(title,content,info));
  }
  return group;
}
function coveragePanel(r){
  const u=r.universe;if(!u)return box("");
  const original=new Map((r.news||[]).map(x=>[x.ref,x]));
  const group=panel("手选研究与原文线索",p((u.category||"尚未指定分类")+" · 已排名 "+u.ranked+" 家 · 待核 "+u.tasks.length+" 家 · 未上市标杆 "+u.benchmarks.length+" 家"));
  group.append(p("此处仅列已核原文提及的公司与手选股票。编辑分类不会改变方向交接或冻结名单。"));
  if(u.topics.length)group.append(details("方向清单 · "+u.topics.length+" 个",table(["方向","可查代码","已核趋势","研究设置"],
    u.topics.map(g=>[g.category,g.mentions,g.trend_refs.length,g.selected?"手选分类":mode?"—":button("填入选股设置",()=>setup({category:g.category}))]))));
  const stages={related:"关联观察",manual:"手动待核",discovered:"原文线索",restricted:"暂不可用",incomplete:"待补分项",ranked:"可排名"};
  const origins={selected:"关注",peer:"已选同业",research:"研究范围"};
  const columns=["代码","范围","进展","交易资格","最近复核","出处"];
  const records=u.companies.map(c=>{
    const evidence=box("");
    for(const key of c.article_refs){
      const doc=original.get(key);
      if(!doc)continue;
      evidence.append(details(doc.title,box("",p(doc.publisher+" · "+local(doc.published_at)),p(key,"break"),referenceLink(doc.reference)||p(doc.channel))));
    }
    let proof=c.article_refs.length?details(c.article_refs.length+" 条",evidence):"—";
    const line=[c.symbol,origins[c.origin],stages[c.stage],tr(c.status),local(c.latest_at),proof];
    if(!mode)line.push(c.origin==="selected"?"当前关注":button("研究此公司",()=>setup(c)));
    return line;
  });
  if(!mode)columns.push("选股设置");
  if(records.length)group.append(details("核对公司来源 · "+records.length+" 个代码",table(columns,records)));
  if(u.tasks.length)group.append(details("待核业务方向与资格 · "+u.tasks.length+" 家",view(u.tasks)));
  return group;
}
const money=v=>Number.isFinite(v)?v.toLocaleString("zh-CN",{minimumFractionDigits:2,maximumFractionDigits:4}):"—";
const count=v=>Number.isFinite(v)?v.toLocaleString("zh-CN"):"—";
const marketPhase={closed:"今日休市",before:"盘前",during:"交易中",after:"已收盘"};
const marketRoles={target:"关注",peer:"同业",market:"市场",sector:"板块"};
const priceStates={current:"已收",missing:"缺日线",late:"未更新",halted:"停牌",unusable:"行情未通过核对"};
function changeNode(v){
  return node("span",Number.isFinite(v)?(v>0?"+":"")+ret(v):"—",v>0?"moveUp":v<0?"moveDown":"");
}
function candles(canvas,values){
  if(!canvas.isConnected)return;
  const w=canvas.clientWidth,h=canvas.clientHeight;
  const bars=values.filter(v=>v.close!=null);
  if(!bars.length||w<100||h<64)return;
  const ratio=Math.min(devicePixelRatio||1,3),ctx=canvas.getContext("2d");
  canvas.width=Math.round(w*ratio);canvas.height=Math.round(h*ratio);ctx.scale(ratio,ratio);
  const last=bars.at(-1),hi=Math.max(...bars.map(x=>x.high)),lo=Math.min(...bars.map(x=>x.low)),range=hi-lo||1;
  const left=4,right=w-64,spacing=(right-left)/values.length,priceH=h-80;
  const y=p=>14+(hi-p)*priceH/range;
  const x=i=>left+(i+.5)*spacing;
  const vol=Math.max(1,...bars.map(x=>x.volume||0));
  const line=(x0,y0,x1,y1,color)=>{ctx.beginPath();ctx.strokeStyle=color;ctx.moveTo(x0,y0);ctx.lineTo(x1,y1);ctx.stroke()};
  ctx.font='11px system-ui';ctx.textAlign="left";ctx.textBaseline="middle";
  for(let j=0;j<4;j++){
    const level=hi-j*range/3;line(left,y(level),right,y(level),"#363c44");
    ctx.fillStyle="#abb4bf";ctx.fillText(money(level),right+6,y(level));
  }
  ctx.setLineDash([4,4]);line(left,y(last.close),right,y(last.close),"#95b5b0");ctx.setLineDash([]);
  for(const [i,v] of values.entries()){
    if(v.close==null)continue;
    const top=y(Math.max(v.open,v.close)),bottom=y(Math.min(v.open,v.close));
    const color=v.close>=v.open?"#70d6b1":"#ff9086",cw=Math.max(2,Math.min(22,spacing*.65));
    line(x(i),y(v.high),x(i),y(v.low),color);
    ctx.fillStyle=color;ctx.fillRect(x(i)-cw/2,top,cw,Math.max(1.25,bottom-top));
    const vh=30*v.volume/vol;
    ctx.fillStyle=v.close>=v.open?"#387763":"#994f4d";ctx.fillRect(x(i)-cw/2,h-24-vh,cw,vh);
  }
  ctx.textAlign="center";ctx.fillStyle="#abb4bf";
  const keys=w>480?[0,5,10,15,values.length-1]:[0,Math.floor(values.length/2),values.length-1];
  for(const i of [...new Set(keys)])if(values[i])ctx.fillText(values[i].day.slice(5),Math.max(22,x(i)),h-9);
}
function priceTable(m){
  return table(["代码","角色","交易日","收盘","1 日","5 日","20 日","成交量","状态","实收 ET"],
    m.instruments.map(x=>[x.symbol,marketRoles[x.role],x.as_of,money(x.close),changeNode(x.return_1),
    changeNode(x.return_5),changeNode(x.return_20),count(x.volume),priceStates[x.state],local(x.received)]));
}
function study(d){
  if(!d.market)return null;
  d=pendingView(d);
  const expected=d.market.next_market;
  const pending=d.prepared?.target===expected?d.prepared:null;
  const draft=d.provisional;
  const usable=c=>c?.sigma_day>0&&c.symbol===d.selection.symbol&&c.target===expected;
  if(pending?.holds?.length)return null;
  if(usable(pending?.fallback?.card)&&pending.revision==="v2"&&pending.opening?.picked===pending.fallback.card.version)
    return {card:pending.fallback.card,label:"待启用版本 v1",evidence:pending.fallback.evidence};
  if(pending?.revision==="v2"&&(!pending.opening?.picked||pending.opening.picked!==pending.card?.version))return null;
  if(usable(pending?.card))
    return {card:pending.card,label:pending.revision==="friday"?"周五预估":pending.revision==="initial"?"周末初估":pending.revision==="v2"?"盘前修订候选 v2":"待启用版本 "+pending.revision};
  return usable(draft)?{card:draft,label:"非定时试算"}:null;
}
// A previous local process can still send a trial after the opening decision.
function pendingView(d){
  const target=d.market?.next_market;
  const t=d.provisional,x=t?.day_slot;
  if(x&&(d.run||d.mode==="replay"||d.provisional_holds?.length||!t.version||t.symbol!==d.selection?.symbol||
         x.target!==t.target||x.through!==t.window_end||!(x.through<x.target)||!x.parameters?.ref||
         !(Date.parse(t.at)<=Date.parse(d.as_of)))){
    d={...d,provisional:null,provisional_basis:null,provisional_missing:[]};
  }
  if(!d.market&&d.provisional){
    const t=Date.parse(d.as_of),day=d.provisional.target;
    if(Number.isFinite(t)&&typeof day==="string"&&/^\d{4}-\d\d-\d\d$/.test(day)){
      const et=new Intl.DateTimeFormat("en-CA",{timeZone:"America/New_York",year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hourCycle:"h23"});
      const k=Object.fromEntries(et.formatToParts(t).map(p=>[p.type,p.value]));
      const today=[k.year,k.month,k.day].join("-");
      if(d.day===today&&d.provisional.symbol===d.selection?.symbol&&
        (day>today||(day===today&&!d.active_settings&&Number(k.hour)*60+Number(k.minute)<570)))return d;
    }
    return {...d,prepared:null,provisional:null,provisional_basis:null,provisional_missing:[],provisional_holds:[]};
  }
  if(d.market?.phase==="during"||(d.active_settings&&(!target||target===d.day)))
    return {...d,prepared:null,provisional:null,provisional_basis:null,provisional_missing:[],provisional_holds:[]};
  if(target&&d.prepared&&d.prepared.target!==target)d={...d,prepared:null};
  if(target&&d.provisional&&(d.provisional.target!==target||
      (d.provisional.day_slot&&d.prepared?.card&&!(Date.parse(d.prepared.card.at)<Date.parse(d.provisional.at)))))
    return {...d,provisional:null,provisional_basis:null,provisional_missing:[],provisional_holds:[]};
  return d;
}
// A new trial can fill its own card alongside a pre-upgrade preparation.
// Never append its probabilities to the saved version or pass it to Part 2.
function separateDayTrial(d,card){
  if(d.mode!=="local"||d.run||!card||card.day_slot||d.provisional_holds?.length)return null;
  const reviewed=pendingView(d),trial=reviewed.provisional,slot=trial?.day_slot;
  if(!slot||trial===card||reviewed.prepared?.card!==card||reviewed.prepared?.holds?.length||
     trial.version===card.version||trial.symbol!==card.symbol||trial.target!==card.target||
     trial.target!==d.market?.next_market||slot.status==="lagged"||
     !(trial.sigma_day>0&&Number.isFinite(trial.mu_close)))return null;
  return trial;
}
function marketBlock(d,expanded=false){
  d=pendingView(d);
  const m=d.market;if(!m||mode)return box("");
  const x=m.instruments[0],a=study(d),part=a?.card,up=x.state==="current";
  const group=panel("最近收盘 · "+m.last_close,box("row",pill(marketPhase[m.phase]),p("日线已到 "+m.complete+" / "+m.instruments.length+"　·　下次开盘 "+m.next_market,"note")));
  const active=d.activated&&d.card?.symbol===x.symbol&&d.card.target===d.day&&
    ["during","before"].includes(m.phase)&&JSON.stringify(d.active_settings)===JSON.stringify(d.selection)?d.card:null;
  const c=active||part;
  const info=up?"最近 "+x.as_of+" · "+(x.basis==="raw"?"未复权":"按原价格口径"):priceStates[x.state];
  group.append(stats([[x.symbol+" 收盘",up?money(x.close):"—",info],["当日涨跌",up?ret(x.return_1):"—",up?bp(x.return_1):"待当日日线"],
    ["成交量",up?count(x.volume):"—",up?x.source:"未收到可用日线"],
    c?[(active?"日卡":a.label)+" · 日内",ret(c.mu_id),c.target+" · 波动 "+bp(c.sigma_day)]:["20 日涨跌",up?ret(x.return_20):"—","仅同口径完整窗口"]]));
  for(const row of m.instruments)if(row.action_days?.length)group.append(p(row.symbol+" 在 "+row.action_days.join("、")+" 有公司行动，跨越该日的原价涨跌暂不显示。","warn"));
  const missingEdition=m.instruments.filter(row=>row.edition_missing).map(row=>row.symbol);
  if(missingEdition.length)group.append(p(missingEdition.join("、")+" 缺有效复权版本，仅展示单日行情，不能核对跨日涨跌。","warn"));
  const absent=m.instruments.filter(row=>row.state!=="current").map(row=>row.symbol);
  if(absent.length){
    const action=d.service?.refreshing_daily?"正在更新当前选择。":
      d.service?.automatic_daily&&m.next_close_check?"下次自动核对 "+hm(m.next_close_check)+" ET。":
      d.service?.automatic_daily?"可点击「更新行情」再取。":"请在本机接收合格日线。";
    group.append(p(absent.join("、")+" 尚缺 "+m.last_close+" 的可用日线。"+action+
      (!up&&x.as_of?" 最近有效交易日 "+x.as_of+"，见下方历史。":""),"warn"));
  }
  const failed=d.daily_refresh?.symbols?.join(",")===m.instruments.map(x=>x.symbol).join(",")?d.daily_refresh.gaps:[];
  if(failed?.length)group.append(p("最近请求未收齐　"+failed.map(tr).join(" · "),"warn"));
  if(!expanded&&x.prices?.some(v=>v.close!=null)){
    const graph=node("canvas",undefined,"ohlc");graph.setAttribute("aria-label",x.symbol+" 最近 21 个交易日的开高低收与成交量");graph.setAttribute("role","img");
    group.append(graph,p("日线与成交量　绿色为收高，红色为收低。原价可能受拆股、分红影响，缺日保留空位。","note"));
    requestAnimationFrame(()=>candles(graph,x.prices));
  }
  if(!expanded&&!active){
    if(d.prepared?.revision==="v2"&&!d.prepared.opening)group.append(noOpening());
    if(!d.activated&&d.active_settings)group.append(lockedGap(d));
    if(d.prepared?.missing?.length)group.append(missingDaily(d.prepared.missing,d.prepared.at));
    else if(!part&&d.provisional_missing?.length)group.append(missingDaily(d.provisional_missing,d.provisional?.at));
    const blocked=[...new Set([...(d.prepared?.holds||[]),...(d.provisional_holds||[])])];
    if(blocked.length)group.append(p(x.symbol+" · "+blocked.map(tr).join(" · "),"warn"));
  }
  if(!expanded&&d.prepared?.fallback?.card&&part===d.prepared.fallback.card)
    group.append(p("盘前 v2 未采用，拟沿用 v1。"+d.prepared.opening.reasons.map(tr).join(" · "),"note"));
  if(!expanded&&d.lock_changed)group.append(p("当天设置已锁定，新选择仅作试算。","note"));
  if(absent.length)group.append(details("各证券最近有效记录 · 按历史交易日查看",priceTable(m)));
  else group.append(expanded?priceTable(m):details("比较关注股、同业和基准",priceTable(m)));
  if(d.daily_refresh?.archive_gaps?.length)group.append(details("以前的行情文件异常",gaps(d.daily_refresh.archive_gaps)));
  if(!expanded)group.append(box("row block",button("查看每日估计",()=>{location.hash="day"}),button("查看盘中与历史对照",()=>{location.hash="live"})));
  return group;
}
function studyVersions(c){
  return p("日卡 "+short(c.version)+"　·　研究 "+short(c.research_version)+"　·　基线 "+short(c.baseline_version)+"　·　价格 "+short(c.panel_version),"note");
}
function noOpening(){
  return p("当前服务未提供盘前选版记录，无法确认采用 v1 还是 v2。请核对服务版本，或等开盘前启用记录。","warn");
}
function studyPanel(d){
  d=pendingView(d);
  const trial=study(d),scheduled=d.prepared;
  const unavailable=scheduled&&!scheduled.card&&!scheduled.fallback;
  const missing=()=>box("",gaps([...(scheduled.holds||[]),...(scheduled.gaps||[])]),
    missingDaily(scheduled.missing,scheduled.at));
  if(!trial){
    if(scheduled?.revision==="v2"&&!scheduled.opening)return panel(d.selection.symbol+" · "+scheduled.target+" · 待核对盘前版本",noOpening(),
      scheduled.holds?.length?gaps(scheduled.holds):box(""),scheduled.gaps?.length?gaps(scheduled.gaps):box(""));
    if(scheduled)return panel(d.selection.symbol+" · "+scheduled.target+" · 先验卡暂未启用",openingHistory(scheduled.opening),missing(),
      d.provisional?.gaps?.length?details("非定时试算也未制卡",box("",gaps(d.provisional.gaps),missingDaily(d.provisional_missing,d.provisional.at))):box(""));
    if(d.provisional_holds?.length)return panel(d.selection.symbol+" · 非定时试算 · 暂停",gaps(d.provisional_holds));
    if(d.provisional?.gaps?.length)return panel(d.selection.symbol+" · 非定时试算 · 资料不足",gaps(d.provisional.gaps),
      missingDaily(d.provisional_missing,d.provisional.at));
    return null;
  }
  const c=trial.card;
  return panel(trial.label+" · "+c.symbol+" · "+c.target,
    p("截至 "+local(c.at)+" ET 可用，日线止于 "+c.window_end+"。仅作研究，未作为开盘先验签发。","note"),studyVersions(c),
    stats([["隔夜预期",ret(c.mu_on),bp(c.mu_on)],["日内预期",ret(c.mu_id),bp(c.mu_id)],
      ["收盘至收盘",ret(c.mu_close),bp(c.mu_close)],["日内波动",bp(c.sigma_day),tr(c.rv_basis)]]),
    table(["市场 β","板块 β","趋势","震荡","事件","参考前收","隐含收盘价"],[[num(c.beta_market),num(c.beta_sector),
      pct(c.regime?.trend),pct(c.regime?.range),pct(c.regime?.event),money(c.previous_close),money(c.implied_close)]]),
    unavailable?box("",p("同日定时准备尚未通过。当前仅为非定时试算。","warn"),missing()):
      openingHistory(scheduled?.opening,scheduled?.opening?.picked?c.version:null),
    dayCandleView(c.day_slot,c.implied_close,c.mu_close,c.version),
    trialInputs(c,trial.evidence||(c===d.provisional?d.provisional_basis:scheduled?.evidence)),
    scheduled?.fallback&&scheduled.card?details("盘前 v2 未采用 · 查看候选版依据",trialInputs(scheduled.card,scheduled.evidence)):box(""),
    volumeEffect(c.risk),details("估计使用的价格与缺项",gaps(c.gaps)),
    c!==d.provisional&&d.provisional?.target===c.target&&d.provisional?.symbol===c.symbol&&d.provisional.sigma_day>0&&
      (!d.provisional.day_slot||(d.provisional.version!==c.version&&Date.parse(c.at)<Date.parse(d.provisional.at)))?
      details("比较最新非定时试算",box("",p("最近读取于 "+local(d.provisional.at)+" ET，未覆盖已登记的准备版本。"),studyVersions(d.provisional),
        table(["日线截至","隔夜预期","日内预期","日内波动"],[[d.provisional.window_end,ret(d.provisional.mu_on),ret(d.provisional.mu_id),bp(d.provisional.sigma_day)]]),
        dayCandleView(d.provisional.day_slot,d.provisional.implied_close,d.provisional.mu_close,d.provisional.version),
        volumeEffect(d.provisional.risk),trialInputs(d.provisional,d.provisional_basis))):box(""),
    p("缺少合格的新闻或盘前数据时，只使用已核实的输入。试算不计入回放或影子日。","note"));
}

let pastPanel=null,pastTimer,pastAt=0,pastUntil=Infinity;
function resetPast(){
  clearTimeout(pastTimer);
  if(pastPanel)pastPanel.replaceChildren();
  pastPanel=null;pastAt=0;pastUntil=Infinity;
}
// Timers can be suspended during sleep. Re-check the wall clock before any
// re-use, including a partial rollback to after the first verification.
function pastCurrent(now){
  if(!pastPanel)return false;
  if(now<pastAt||now>=pastUntil){
    resetPast();return false;
  }
  pastAt=now;return true;
}
function stockPanel(s){
  const labels={base:"原个股模型",base_zero:"同风险零收益",base_beta:"同格市场 β"};
  const label=s.scope==="all"?"每两分钟预测未来六分钟":"每六分钟预测一次 · 上表不重叠子集";
  return box("block",node("h4",label+"　"+count(s.n)+" 对　·　"+s.days+" 日"),
    table(["方法","方向命中 / 有方向","平均绝对误差 bp","均方根误差 bp","80% 覆盖","90% 覆盖","平均对数得分"],
      s.controls.map(c=>[labels[c.control],c.votes?count(c.hits)+" / "+count(c.votes)+"　"+pct(c.hits/c.votes):"—",
        num(c.mae,3),num(c.rmse,3),pct(c.coverage80),pct(c.coverage90),num(c.log_score,6)])));
}
function showPast(v){
  const studies={minute:"分钟线",midpoint:"中间价 · S57",depth:"盘口深度"};
  const names={development:"开发",frozen:"已看冻结段"};
  const title="既有盘中研究 · 匿名历史样本";
  const group=panel(title,p("历史个股对照　"+v.stock[0].first+" 至 "+v.stock[0].last+"　·　非当前选股，不进入新模型或影子日。","note"));
  group.append(...v.stock.map(stockPanel));
  const rows=v.groups.map(x=>[studies[x.study],names[x.phase],x.first+" 至 "+x.last,x.scored_days+" / "+x.days,
    count(x.scored)+" / "+count(x.issued),x.votes?pct(x.hits/x.votes):"—",num(x.mae,3),num(x.zero_mae,3),num(x.rmse,3),num(x.gain,6),
    x.depth_days?num(x.depth_gain,6)+"（"+x.depth_days+" 日）":"—"]);
  group.append(details("分钟线、中间价和盘口深度的独立对照",box("",
    table(["研究","阶段","区间","计分日 / 总日","计分 / 签发","方向命中","MAE bp","零值 MAE bp","RMSE bp","相对零值 Δ","相对无深度 Δ"],rows),
    p("Δ 是逐日等权的对数得分差，正值较好。各研究和对照有重复样本，不可相加。冻结段已经查阅。","note"))),
    p("误差和得分按日等权，方向按投票计数。未测算交易收益。资料截至 "+local(v.as_of)+" ET，核验于 "+local(v.checked_at)+" ET。","note"),
    button("重新核验历史资料",recheckPast));
  return group;
}
function recheckPast(){
  resetPast();reload();
}
function historyPanel(){
  const started=Date.now();
  if(pastCurrent(started))return pastPanel;
  const group=box("block",p("正在核验历史研究的来源和有效期…","note"));
  pastPanel=group;pastAt=started;
  (async()=>{
    try{
      const response=await fetch("/api/prior-studies",{cache:"no-store",signal:AbortSignal.timeout(20000)});
      if(!response.ok)throw Error();
      const v=await response.json();
      if(group!==pastPanel)return;
      const now=Date.now(),until=Date.parse(v.valid_until),checked=Date.parse(v.checked_at);
      if(v.status==="verified"&&now>=pastAt&&checked<=now&&Date.parse(v.as_of)<=checked&&until>now&&
          v.history_only&&v.day_credit===0&&v.orders===false&&v.production===false){
        pastAt=now;pastUntil=until;
        group.replaceChildren(showPast(v));
        pastTimer=setTimeout(()=>{if(group===pastPanel)recheckPast()},Math.min(2147483600,until-now+10));
        return;
      }
      const err={missing:"本机没有完整的匿名历史资料。",expired:"历史资料超出有效期。",checking:"另一窗口正在核验，请稍后重试。"};
      group.replaceChildren(panel("既有盘中研究",p(err[v.status]||"历史资料未通过核验。"),button("重新核验",recheckPast)));
    }catch{
      if(group!==pastPanel)return;
      group.replaceChildren(panel("既有盘中研究",p("未能读取本机匿名历史资料。"),button("重新核验",recheckPast)));
    }
  })();
  return group;
}

let awaitingRefresh=null,postingRefresh=false;
function trackRefresh(result,label){
  // A desk poll may have completed while the manual request was in flight.
  if(page==="live"){resetPast();forgetPoint();}
  if(result.requested_at)awaitingRefresh={at:Date.parse(result.requested_at),began:Date.now(),label,
    revision:result.selection_revision,attempts:0};
  reload();
}
function progressRefresh(d){
  clearTimeout(updateTimer);
  const passive=Boolean(mode)||page==="report",service=d.service||{};
  if(postingRefresh&&!passive){
    $("refresh").disabled=true;
    $("refresh").textContent="更新中…";
    return;
  }
  if(passive)awaitingRefresh=null;
  const behind=awaitingRefresh&&!(Date.parse(service.refreshed_at)>=awaitingRefresh.at);
  // A ready worker can accompany a snapshot opened before the selection preview committed.
  // Keep the old intraday lock independent from this request for the newly selected stock.
  const currentEdit=awaitingRefresh?.revision&&d.mode==="local"&&d.selection_revision===awaitingRefresh.revision;
  const missingPreview=currentEdit&&(!d.research?.at||d.research.symbol!==d.selection?.symbol);
  const busy=!passive&&(behind||missingPreview||service.refreshing_daily||service.status==="refresh");
  const timed=awaitingRefresh&&Date.now()-awaitingRefresh.began>150000;
  $("refresh").disabled=Boolean(busy&&!timed&&!service.error);
  $("refresh").textContent=passive?"重新读取":$("refresh").disabled?"更新中…":service.automatic_daily?"更新行情":"重新读取";
  if(passive)return;
  const label=awaitingRefresh?.label||"";
  if(busy&&!timed&&!service.error){
    message(label+(service.refreshing_daily?"正在核对最新日线，先展示已入库价格。":"正在整理本机资料。"));
    const delay=currentEdit&&(missingPreview||behind)?Math.min(1800,100*2**Math.min(5,awaitingRefresh.attempts++)):1800;
    updateTimer=setTimeout(()=>{if(!$("settings").open)reload();else progressRefresh(d)},delay);
  }else if(awaitingRefresh){
    awaitingRefresh=null;
    const gaps=d.daily_refresh?.gaps||[];
    message(label+(service.error?"更新异常，请检查运行日志。":timed?"更新尚未完成，请稍后查看运行日志。":
      service.automatic_daily?(gaps.length?"本轮行情有缺口，详见收盘面板。":"本轮行情核对完成。"):"已读取本机资料。"));
  }
}

function priceStudyLine(study){
  return "仅日线研究 · 名单 "+study.version+" · 生效日 "+study.effective_session+
    "，核验时间 "+local(study.available_at)+" ET。核验前不发日卡，不使用试阅评分或事件增量，未核准交易。";
}

function ownerNotice(d){
  const area=$("ownerNotice");
  if(!area)return;
  const link=d&&!mode&&page!=="report"&&globalThis.OwnerFlow?.notice(d);
  if(!link){area.replaceChildren();return;}
  if(area.textContent!==link.textContent)area.replaceChildren(link);
}
async function submitOwner(d,body){
  if(mode||page!=="research"||!body||'directions' in body||'proposal' in body||d.token!==state?.token||d.selection_revision!==state?.selection_revision||
     d.owner_flow.revision!==state?.owner_flow?.revision)throw Error("CHOICE_CHANGED");
  try{
    const reply=await post("/api/owner-choice",body,{"X-Selection-Revision":d.selection_revision},d.token);
    if(!reply?.version)throw Error("CHOICE_CHANGED");
  }finally{
    if(!mode&&page==="research"&&state?.token===d.token)await reload();
  }
}
function research(d){
  if(d.price_study){
    screen(panel("名单日线研究",p(priceStudyLine(d.price_study)),p("这一组只评估日线价格。新闻、公司试阅与调权请返回本机研究查看。"),
      button("查看每日跟踪",()=>{location.hash="day";})));
    return;
  }
  const owner=!mode&&globalThis.OwnerFlow?.panel(d,payload=>submitOwner(d,payload));
  if(!d.selection||!mode&&location.hash==="#news"&&owner){
    const actions={};
    const archive=sources({at:d.as_of,news:d.owner_flow?.news??d.research?.news??[]},d,actions);
    screen(box("",title("01　研究范围","新闻与方向","复核通过的方向自动交给 Agent 2，最终跟踪公司由你确认。无需先设置股票。"),
      owner||empty("尚未收到方向研究记录。"),box("split",archive,webIndex(d.web_index,actions.lookup))));
    return;
  }
  const r=d.research,q=r.quality||{},archive=r.archive;
  const rows=Object.entries(q.routes||{}).map(([name,x])=>[name,x.observations,x.bodies,x.usable,x.failures]);
  const archiveCounts=["Apple News","Web Search"].map(channel=>{
    const group=(r.news||[]).filter(x=>x.channel===channel);
    return [channel,group.length,group.filter(x=>x.evidence_level==="body").length,group.filter(x=>x.in_window).length,group.filter(x=>x.usable).length];
  });
  const actions={},archiveList=sources(r,d,actions);
  const left=panel("本轮新闻核对",p(q.session_start?local(q.session_start)+" 至 "+local(q.session_end):"尚未开始核对"),
    rows.length?table(["来源","观察","读到正文","可用","缺口数"],rows):empty("暂无两路收件"),
    node("h4","本机历史档案 · 分路版本数"),
    table(["采集路径","入库","有正文","本轮范围","可用"],archiveCounts),
    p("正文包括部分阅读。未经复核的内容保留为线索。"),details("逐源缺口",view(q.routes||{})),details("失败原因与次数",view(q.failures||[])));
  const trends=currentTrends(r,d.selection.weeks);
  screen(box("",title("01　研究范围",d.selection.category||"方向与公司",d.selection.symbol+"　/　同业 "+(d.selection.peers.join(" · ")||"未指定")+"　/　市场 "+d.selection.market+"　/　板块 "+d.selection.sector),
    owner||box(""),
    marketBlock(d),
    stats([["关注股票",d.selection.symbol,"基准与同业可编辑"],["本机新闻",r.news?.length??0,"全部可见版本"],["已核依据",q.registered??0,"可用于研判"],["在列公司",(r.companies||[]).filter(x=>x.rank).length,"评分完整且可排名"]]),
    r.at?p((r.updates_pending?"有更新待处理，以下是上一份研究快照。":"")+"研究资料截至 "+local(r.at)+" ET",r.updates_pending?"warn":""):box(""),
    box("split",box("",left,!mode?webIndex(d.web_index,actions.lookup):box(""),trends),archiveList),trendHistory(r),coveragePanel(r),companies((r.companies||[]).filter(c=>c.symbol),"公司研究与排名"),
    (r.companies||[]).some(c=>!c.symbol)?companies(r.companies.filter(c=>!c.symbol),"未上市标杆 · 不计排名"):box(""),!mode?pendingResearch(d):p("回放仅读取截至当时已经复核交付的依据。"),
    archive?.companies?.length?companies(archive.companies,"既有公司深研 · 试阅",true):gaps(archive?.gaps),
    panel("复核与补件",details("查看处理清单（"+(r.review?.tasks?.length||0)+"）",view(r.review?.tasks||[])))));
}
function daily(d){
  d=pendingView(d);
  const r=d.research,c=d.card,s=d.active_settings||d.selection;
  const pending=study(d);
  const locked=d.active_settings&&!pending&&!d.prepared;
  const target=c?.target||pending?.card.target||(locked?d.day:d.prepared?.target||r.target||d.day);
  let out=box("",title("02　每日跟踪",(c||locked?s.symbol:d.selection.symbol)+" · "+target,
    "先验卡使用盘前锁定的参数。前一交易日的结果仅在实际可知后进入下一轮。"));
  if(d.price_study)out.append(p(priceStudyLine(d.price_study),"callout"));
  if(d.incidents?.some(r=>r.part==="PART1")||d.clearances?.some(r=>r.part==="PART1"))out.append(recoveryPanel(d,"PART1"));
  if(d.inactive_peers?.length)out.append(p("制卡组别受限 · "+d.inactive_peers.join("、")+"。本次保留完整同业组，暂停发卡。","warn"));
  const proposals=priorDrafts(d);
  if(proposals)out.append(proposals);
  const approved=shadowArea(d,false);
  if(approved)out.append(approved);
  if(d.approved?.enabled)out.append(node("h3","本机日频研究"));
  if(d.lock_changed)out.append(p("下一交易日已按原设置准备 v1。当前选择仅作试算，不能替换原设置的开盘先验。","note"));
  if(d.activated&&c?.sigma_day){
    out.append(stats([["隔夜预期",ret(c.mu_on),bp(c.mu_on)],["日内预期",ret(c.mu_id),bp(c.mu_id)],
      ["日内波动",bp(c.sigma_day),tr(c.rv_basis)],["隐含收盘价",num(c.implied_close),c.previous_close?"参考前收 "+num(c.previous_close):"前收尚不可得"]]));
    out.append(panel("先验卡 · "+d.revision,p(local(c.at)+"　/　版本 "+short(c.version)+"　/　数据截至 "+c.window_end),
      table(["趋势","震荡","事件","市场 β","板块 β","90% 日内区间"],[[pct(c.regime.trend),pct(c.regime.range),pct(c.regime.event),
      num(c.beta_market),num(c.beta_sector),c.bands?.id?.["90"]?.map(bp).join(" 至 ")||"样本不足"]]),gaps(c.gaps),
      dayCandleView(c.day_slot,c.implied_close,c.mu_close,c.version),
      openingHistory(d.opening,c.version),
      volumeEffect(c.risk),details("估计与校准",view({风险:c.risk,响应:c.events,校准:c.calibration,波动份额:c.shares,弱项:c.weak})),
      details("周度基线与复核",view(d.baseline))));
  }else {
    const trial=studyPanel(d);
    if(d.active_settings)out.append(lockedGap(d));
    if(trial)out.append(trial);
    else if(!d.active_settings)out.append(empty("当期先验卡未启用。"+(d.day_gaps?.map(tr).join(" · ")||"等待夜间任务或有效数据。")));
  }
  const draft=d.provisional;
  if(!d.market&&draft?.sigma_day)out.append(panel("非定时试算 · "+draft.symbol+" · "+draft.target,
    table(["日线截至","隔夜预期","日内预期","日内波动"],[[draft.window_end,ret(draft.mu_on),ret(draft.mu_id),bp(draft.sigma_day)]]),gaps(draft.gaps)));
  if(d.market){
    if(d.activated&&d.market.phase==="after"){
      const next=studyPanel(d);
      if(next)out.append(next);
    }
    if(d.activated&&s.symbol!==d.selection.symbol)out.append(p("当日先验仍绑定 "+s.symbol+"，下方收盘资料使用新选择 "+d.selection.symbol+"。","note"));
    out.append(marketBlock(d,true));
  }
  if(mode&&d.activated&&c?.target===d.day){
    out.append(resultBlock({run:mode,symbol:c.symbol,day:d.day}));
  }else if(mode&&d.active_settings&&!d.activated){
    out.append(resultBlock({run:mode,symbol:d.active_settings.symbol,day:d.day,stopped:true}));
  }else if(!mode){
    const dates=(d.report?.days||[]).filter(x=>x.symbol===d.selection.symbol&&x.daily).reverse().map(x=>x.day);
    const journal=journalPicker(d.local_history||[],false);
    if(journal)out.append(journal);
    else if(d.activated&&c)out.append(resultBlock({symbol:c.symbol,day:d.day,auto:true}));
    if(dates.length)out.append(resultBlock({run:d.report.run,symbol:d.selection.symbol,day:dates[0],choices:dates,auto:true}));
    if(!dates.length||d.studies?.some(x=>x.symbol===d.selection.symbol&&x.run!==d.report.run)){
      const saved=companyDays(d,d.selection.symbol);
      if(saved)out.append(saved);
    }
  }
  if(d.study_card)out.append(panel("已验证的独立研究对照",p("仅本机对照，继续单独保留原先验和盘中输入。"),
    details("对照版本",view(d.study_card))));
  out.append(dailyEvidence(r,d.selection));
  for(const row of r.observations||[])out.append(marketObservation(row,r,d.activated?c:null));
  if(r.event_tracking?.events.length)out.append(panel("事件跟踪 · 按交易日",
    p("使用本页截止时已登记的标签。市场 "+r.event_tracking.market+" · 板块 "+r.event_tracking.sector+"。","note"),
    eventWindows(r.event_tracking.events,r.event_tracking.windows)));
  out.append(eventLedger(r));
  screen(out,true);
}

function draw(canvas,series){
  if(!canvas.isConnected)return;
  const ratio=window.devicePixelRatio||1,w=canvas.clientWidth,h=canvas.clientHeight;
  canvas.width=w*ratio;canvas.height=h*ratio;
  const ctx=canvas.getContext("2d");ctx.scale(ratio,ratio);
  const max=Math.max(.01,...series.map(x=>Math.abs(x[2]||0)+(x[3]||0)))*1.1;
  const x=i=>48+(w-76)*i/Math.max(1,series.length-1), y=v=>h/2-10-v/max*(h/2-30);
  ctx.font="11px system-ui";ctx.fillStyle="#abb4bf";
  for(const v of [-max,0,max]){
    ctx.fillText(num(v,1),0,y(v)+3);
    ctx.strokeStyle=v?"#363c44":"#627471";
    ctx.beginPath();ctx.moveTo(45,y(v));ctx.lineTo(w-15,y(v));ctx.stroke();
  }
  for(let i=0;i<series.length;i+=Math.max(1,Math.ceil(series.length/(w<500?3:6)))){
    ctx.fillText(hm(series[i][1]).slice(0,5),x(i)-16,h-4);
  }
  for(const [delta,color] of [[1,"#668e85"],[-1,"#668e85"],[0,"#79dfc2"]]){
    ctx.strokeStyle=color;ctx.fillStyle=color;ctx.lineWidth=delta?1:2;
    ctx.beginPath();let prev=false;
    series.forEach(([idx,,mu,s],i)=>{
      if(mu===null){prev=false;return;}
      const vx=x(i),vy=y(mu+delta*s);
      if(prev&&series[i-1][0]+1===idx)ctx.lineTo(vx,vy);
      else ctx.moveTo(vx,vy);
      if(!delta)ctx.fillRect(vx-1,vy-1,2,2);
      prev=true;
    });
    ctx.stroke();
  }
}
function previousIssue(info,d,inStudy){
  const last=info?.last;
  if(!last||last.symbol!==info.symbol||last.day>d.day)return null;
  if(inStudy&&(!d.study_range||last.day<d.study_range[0]||last.day>d.study_range[1]))return null;
  return last;
}
function slotMessage(state,reasons){
  const labels={CLOSED:"休市",BEFORE:"盘前",FIRST_SLOT:"开盘预热中",PROCESSING:"等待本格回执",
    MISSED:"错过签发时限",FAULT:"计算失败",NO_RECEIPT:"未收到时格结果",DAILY_ONLY:"仅日频研究",EXPIRED:"上一格已过期",
    FUTURE:"设备时钟早于签发时间",AFTER:"已收盘",FINISHED:"当日预测窗口已结束"};
  if(Object.hasOwn(labels,state))return labels[state];
  if(reasons.includes("LATE_COMPUTE"))return "计算超时 · 已停报";
  if(reasons.some(k=>k==="INACTIVE_TARGET"||k==="INACTIVE_MEMBER"||k==="UNVERIFIED_LISTING"))return "未获准 · 已停报";
  if(reasons.some(k=>/HALTED_OR_WARMUP|HALT_STATUS|ISSUE_INTERRUPTION/.test(k)))return "交易中断或复牌预热 · 已停报";
  if(reasons.some(k=>/MINUTE_LATE|STALE|SLOT_DEADLINE/.test(k)))return "输入过期 · 已停报";
  if(reasons.some(k=>/NO_MINUTES|MISSING_|NO_USABLE_PRIOR|PRIOR_UNAVAILABLE|MINUTE_GAP/.test(k)))return "输入缺失 · 已停报";
  if(reasons.some(k=>/WARMUP/.test(k)))return "预热中";
  return "本格已停报";
}
function slotNotice(d,s,model){
  const info=d.slot_status||{},a=d.live;
  let state=info.state;
  const streaming=!mode&&d.mode==="local";
  const close=streaming&&d.market?.phase==="after";
  const afterLast=streaming&&d.market?.phase==="during"&&info.end&&!info.next_end&&
    Date.now()>=Date.parse(info.end)+s.minutes*60000;
  if(state==="ISSUED"&&model?.mean_bps!=null)state=Date.parse(a.at)>Date.now()?"FUTURE":"EXPIRED";
  if(state==="PROCESSING"&&mode&&slot!=="")state="NO_RECEIPT";
  const reasons=[...new Set([...(model?.gaps||[]),...(model?.gaps?.includes("NO_USABLE_PRIOR")?d.day_gaps||[]:[])])];
  const current=slotMessage(state,reasons);
  const heading=close?"已收盘":afterLast?"当日预测窗口已结束":current;
  const region=panel(s.symbol+" · "+heading);
  region.classList.add("slot-notice");
  const paused=state==="CLOSED"||state==="BEFORE"||close;
  const line=info.end?d.day+" "+hm(info.end)+" ET"+(close||afterLast?"　"+current:""):d.day;
  region.append(p(line+(state==="FAULT"&&info.error?" · "+info.error:""),"note"));
  if(reasons.length){
    const legs=window.PriceBoard?.minuteLegs?.(d,s);
    const overview=legs?reasons.filter(k=>!/^(SYMBOL|MARKET|SECTOR)_(NO_MINUTES|MISSING_OR_DUPLICATE_MINUTE|MINUTE_GAP)$/.test(k)):reasons;
    if(overview.length)region.append(gaps(overview));
    if(legs){
      region.append(table(["行情输入","本格核验","最后闭柱 · ET","已核来源"],legs.rows));
      if(legs.hint)region.append(p("最后闭柱只说明该时刻有记录。"+legs.hint,"note"));
    }
    if(!legs?.hint&&reasons.some(k=>k.includes("MINUTE")||k.endsWith("_STALE")))
      region.append(p("需个股、市场和板块三路分钟柱从开盘连续到格末，按同一口径在截止前送达。"));
  }
  if(state==="CLOSED"||close)region.append(p("下个交易日 "+(info.next_day||d.market?.next_market)+"，09:30 ET 开盘。"));
  if(["BEFORE","PROCESSING","FIRST_SLOT"].includes(state))region.append(p(info.next_end&&state!=="PROCESSING"?"首个时格在 "+hm(info.next_end)+" ET 闭合，收齐日卡和三路数据后才能计算。":"格末后十秒内核验，超时不再签发。"));
  if(afterLast&&!close)region.append(p("剩余时段只结算到期结果，不再开启新窗口。"));
  if(["MISSED","FAULT","NO_RECEIPT"].includes(state))region.append(
    p("检查运行记录中的计算任务与收件时钟。恢复后从下一合格时格继续，已过时格不补发。"),
    button("查看运行记录",()=>{location.hash="log"}));
  if(state==="FUTURE"||state==="EXPIRED")region.append(p(state==="FUTURE"?"核对设备与服务时钟后重新读取。":"等待下一格按时完成，旧值仅在标明日期的历史区查阅。"));
  if(reasons.some(k=>k.startsWith("HOLD_")))region.append(p("停报范围须通过健康检查和独立复核，解除后才能恢复。","note"));
  if(reasons.includes("NO_USABLE_PRIOR"))region.append(p("当日缺有效先验，需在后续交易日重新制卡并启用。"));
  if(paused||reasons.includes("NO_USABLE_PRIOR"))region.append(button("查看每日估计",()=>{location.hash="day"}));
  const last=previousIssue(info,d,Boolean(mode));
  region.append(p(last?"同股最近签发时格　"+last.day+" "+hm(last.end)+" ET":"本次记录中该股尚无已签发的六分钟预测。","note"));
  if(mode&&last&&(last.day!==d.day||last.slot!==info.slot))region.append(button("查看上次签发与误差",()=>{
    day=last.day;slot=String(last.slot);reload();
  }));
  return region;
}
function minuteText(d){
  const s=d.service||{},v=d.minute_pull,info=s.minute_notice,phase=d.market?.phase;
  const layout=(info?.day===d.day?info?.layout:null)||v?.layout;
  const source=s.minute_stream?"逐行三路行情"+(layout==="by_symbol"?" · 按证券分别接收":""):s.minute_producer?"三路分文件行情":"独立签收的分钟包";
  const roles={equity:"个股",market_index:"市场指数",sector_index:"板块指数",other:"清单内其他证券"};
  const waiting=x=>{
    const list=(x?.waiting_roles||[]).map(k=>roles[k]).filter(Boolean);
    return list.length?"尚未收齐的原件有"+list.join("、")+"。":"";
  };
  const channel=s.approved_shadow?"已开获准影子计算，发出前另核许可、日卡和逐格凭据。":"仅本机研究，获准影子计算未开启。";
  if(!s.minute_bridge)return ["自动分钟收件未开启","如已获准使用本机逐行行情，可在停机后用 start-minute-analysis.command 启动。需要当日源许可和独立核验。"];
  const line=(title,hint)=>[title,source+"。"+hint+" "+channel];
  if(phase==="closed")return line("休市","下一交易日核对当日配置。");
  if(info?.day===d.day&&info.status==="PREOPEN"){
    if(info.missing?.length)return line("当日来源配置缺失或无法核实","请核对 "+info.missing.join("、")+" 的权限、日期及来源。");
    const why=info.reason_codes?.[0];
    if(why==="STREAM_REQUIRED")return line("逐行收件未开启","按证券分别接收须使用本机分钟研究入口，核对当日导出配置。");
    if(why==="MINUTE_SELECTION")return line("三路标的与许可不符","核对本日锁定的个股、市场指数和板块指数。");
    if(why==="MINUTE_EXPIRY"||why==="APPROVAL_TIME")return line("来源许可时间不符","核对交易日期、生效时间及首根闭合时的有效期。");
    if(why==="OPENING_HOLD")return line("盘前仍有未解除的停报","按原流程独立核实并解除故障，不能跳过首根分钟柱。");
    if(info.stage==="opening")return line("盘前独立核验未就绪","核对独立 opening.json、三处目录和开盘前的核验时刻。");
    if(info.stage==="approval")return line("当日来源许可未核实","核对 approval.json、当日批准摘要与三路来源范围。");
    const age=Date.parse(d.as_of)-Date.parse(info.as_of);
    if(info.stage==="waiting_bars"&&age>=0&&age<15000&&Date.parse(d.as_of)<Date.parse(info.until))
      return line("等待首根闭合分钟柱","当日来源范围已核，尚未收件。每分钟仍需独立核验。");
    return line("等待核实当日来源","首根闭合前核对当日许可，收件时重新核实。");
  }
  const seen=Date.parse(d.as_of);
  const pending=info?.day===d.day&&info.status==="WAITING"&&Date.parse(info.end)<=seen&&(!v?.end||Date.parse(v.end)<Date.parse(info.end));
  const row=pending?info:v;
  const end=Date.parse(row?.end||row?.as_of);
  const reasons=[...(row?.reason_codes||[]),...(row?.waiting_for||[])];
  if(!Number.isFinite(end)||end>seen||new Date(end).toISOString().slice(0,10)!==d.day)
    return line(phase==="after"?"已收盘，今日没有收件回执":"尚无当日收件回执","交易日首根分钟柱闭合后核对当日获准来源。");
  const stamp="格末 "+hm(row.end||row.as_of)+" ET。";
  const witness=reasons.some(k=>["MINUTE_VERIFICATION_PENDING","MINUTE_EVIDENCE_PENDING"].includes(k));
  if(pending&&seen>=end+10000)return line("收件已过截止，等待最终回执",stamp+"不能用上一分钟的回执替代。");
  if(pending)return line(witness?"待独立核验":"等待完整三路原件",stamp+waiting(row)+"格末十秒内仍须收齐并通过核验。");
  if(reasons.includes("STREAM_LAYOUT_CHANGED"))return line("逐行收件方式已变更",stamp+"核对当日导出配置和原文件，不能跨文件续接同一笔收件。");
  if(reasons.includes("STREAM_SCOPE"))return line("证券代码与批准范围或文件名不符",stamp+"核对三路证券及其原文件。本格不补签。");
  if(row.status==="NO_APPROVED_MINUTE_SOURCE")return line("未找到可核准的分钟源",stamp+"核对当日配置、来源许可与盘前原件。");
  const restored=d.live?.day===d.day&&Date.parse(d.live.end)>=end?d.live.prediction?.gaps||[]:[];
  if(row.status==="BLOCKED"&&reasons.some(k=>["STREAM_CONFLICT","STREAM_PREFIX_CHANGED","STREAM_TAIL_CHANGED"].includes(k))&&Date.parse(row.conflicting_end)===end-60000)
    return line(reasons.includes("STREAM_PREFIX_CHANGED")?"前一分钟的封存行情已被改写":"前一分钟的重传与原件冲突",stamp+"受影响的行情截止 "+hm(row.conflicting_end)+" ET。相关时格暂停展示，已发预测可查历史。请核对来源和独立回执。");
  const conflict=Date.parse(d.minute_conflict);
  if(restored.includes("MARKET_MINUTE_CONFLICT")&&conflict<end&&new Date(conflict).toISOString().slice(0,10)===d.day)
    return line("此前分钟行情存在冲突","争议行情截止 "+hm(d.minute_conflict)+" ET，最近收件格末 "+hm(row.end)+" ET。后续计算依赖这段行情，暂停发布。请核对来源和独立回执。");
  if(restored.includes("MARKET_MINUTE_CONFLICT")||reasons.some(k=>["STREAM_CONFLICT","STREAM_TAIL_CHANGED","STREAM_EXPORT_CONFLICT"].includes(k)))
    return line("同格分钟行情冲突",stamp+"本格停报，涉及的窗口不计分。请核对原件和独立回执。");
  const evidence=Date.parse(d.minute_evidence_gap);
  if(restored.includes("MARKET_MINUTE_EVIDENCE")&&evidence<end&&new Date(evidence).toISOString().slice(0,10)===d.day)
    return line("此前分钟原件无法核实","最早受影响的行情截止 "+hm(d.minute_evidence_gap)+" ET，最近收件格末 "+hm(row.end)+" ET。相关计算暂停，请核对三路原件和独立回执。");
  if(restored.includes("MARKET_MINUTE_EVIDENCE"))return line("旧收件凭据无法核实",stamp+"保留原账，暂停使用。请核对当日许可和三路原件。");
  if(restored.includes("MARKET_MINUTE_GUARD"))return line("全部标的暂停收件",stamp+"旧批次含未解除的全局或指数停报，不能用于新预测。");
  if(restored.includes("SYMBOL_MINUTE_GUARD"))return line("所选个股暂停收件",stamp+"该股原有故障尚未解除，不能用于新预测。");
  if(reasons.includes("GLOBAL_GUARD"))return line("全部标的暂停收件",stamp+"核对全局停报及获准清单中各指数的状态。独立解除前不得恢复，已过时格不补签。");
  if(reasons.includes("EQUITY_GUARD"))return line("所选个股暂停收件",stamp+"须独立核实该股的故障和解除凭据，已过时格不补签。");
  if(["MINUTE_ONLY","PARTIAL_MINUTE"].includes(row.status)&&(row.rows===3||row.duplicate)){
    const lag=(Date.parse(row.as_of)-end)/1000;
    const stale=phase==="during"&&seen>=end+70000;
    const timing=["equity","market_index","sector_index"].map(k=>{
      const pub=Date.parse(row.stream?.published_at?.[k]),got=Date.parse(row.producer?.received_at?.[k]);
      return end<=pub&&pub<=got&&got<=Date.parse(row.as_of)?
        roles[k]+"发布 +"+num((pub-end)/1000,3)+" 秒，收件 +"+num((got-end)/1000,3)+" 秒":"";
    }).filter(Boolean);
    return line(stale?"最近回执已过期":phase==="after"?"已收盘 · 最近已核收件":"最近已核收件",
      stamp+(row.duplicate?"已收过，本次未重复入账。":"已核 "+row.rows+" 路"+(lag>=0?"，格末后 "+num(lag,3)+" 秒收到。":""))+
      (timing.length?"相对格末，"+timing.join("。")+"。":"")+
      (stale?"检查来源和计算进程。":(row.status==="PARTIAL_MINUTE"?"仅核当前三路，整批有未解除项。":"")+"收件与签发分开。"));
  }
  if(reasons.some(k=>["MINUTE_DEADLINE","LATE_MINUTE"].includes(k))){
    const last=row.last_wait,at=Date.parse(last?.as_of);
    const known=last?.status==="WAITING"&&last.day===d.day&&Date.parse(last.end)===end&&end<=at&&at<end+10000&&at<=Date.parse(row.as_of);
    const checks=known?last.reason_codes||[]:[];
    const label=checks.some(k=>["MINUTE_VERIFICATION_PENDING","MINUTE_EVIDENCE_PENDING"].includes(k))?"独立核验":
      checks.some(k=>["STREAM_MISSING","MINUTE_EXPORT_MISSING","STREAM_INCOMPLETE_LINE","STREAM_INCOMPLETE_MINUTE"].includes(k))?"完整三路原件":"";
    const text=label?"收件超时 · 截止前最后等待"+label:witness?"独立核验超时":"行情收件超时";
    const detail=label?"格末后 "+num((at-end)/1000,3)+" 秒记录。"+waiting(last):waiting(row);
    return line(text,stamp+detail+"本格不能补签，需核对原件和独立凭据的到达时间。");
  }
  if(["PARTIAL_MINUTE","HALTED"].includes(row.status))return line("交易中断或部分收件",stamp+"逐股核对停牌和预热状态。");
  if(reasons.some(k=>["MINUTE_GAP","STREAM_GAP"].includes(k)))return line("分钟行情不连续",stamp+"检查自开盘以来的三路输入，不能用旧行情填补。");
  return line("本次收件未通过",stamp+"在运行记录核对来源、独立凭据和拒收原因。");
}
function minutePanel(d){
  const [title,help]=minuteText(d);
  const area=panel("分钟收件 · "+title,p(help,"note"));
  area.classList.add("minute-receipt");
  return area;
}
// For a timer tick, compare what the live panel would display, including
// clock-driven withdrawals. User requests and navigation always rebuild it.
const livePanels=new WeakMap();
function liveRevision(d,now){
  const session=d.service||{},a=d.live,shadow=d.approved,slot=d.slot_status;
  const end=Date.parse(slot?.end)+(d.active_settings||d.selection)?.minutes*60000;
  const deadlines=[a?.at,a?.prediction?.expires_at,a?.quality?.cost_receipt?.valid_until,
    shadow?.daily?.at,shadow?.daily?.valid_until,shadow?.live?.at,
    shadow?.live?.expires_at,shadow?.live?.cost_proof?.valid_until];
  return JSON.stringify([d.token,d.mode,d.day,d.selection,d.active_settings,d.live,
    d.day_gaps,slot,d.incidents,d.clearances,d.series,d.local_history,d.approved,
    d.market?.phase,d.market?.next_market,d.price_study,session.workspace,
    typeof session.minute_bridge==="boolean"?minuteText(d):null,
    deadlines.map(t=>now>=Date.parse(t)),now>=end]);
}
function studyShelf(open){
  const slot=box("");
  const shelf=details("历史研究对照",slot,"展开时核验匿名样本，查看历史行情和盘口。");
  shelf.dataset.studies="true";
  function change(){
    if(!shelf.isConnected||mode||page!=="live")return;
    if(shelf.open)slot.replaceChildren(historyPanel());
    else {resetPast();slot.replaceChildren();}
  }
  shelf.ontoggle=change;
  if(open)shelf.open=true;
  return shelf;
}
function live(d,poll=false){
  const root=body.firstElementChild;
  const revision=mode?null:liveRevision(d,d.mode==="fixture"?Date.parse(d.as_of):Date.now());
  const openStudy=!!root?.querySelector?.("details[data-studies][open]");
  const historyReady=d.mode!=="local"||(archivedPoint?.node.isConnected&&(!openStudy||pastPanel?.isConnected));
  if(poll&&!mode&&!postingRefresh&&!awaitingRefresh&&historyReady&&livePanels.get(root)===revision){
    pollJournals(root);
    return;
  }
  if(d.price_study){
    screen(panel(d.selection.symbol+" · 本次未运行盘中预测",p(priceStudyLine(d.price_study)),
      p("查看六分钟结果需选择含分钟研究的回放或本机研究，并取得已核准的个股、市场和板块分钟数据。"),
      button("查看每日跟踪",()=>{location.hash="day";})));
    return;
  }
  const a=d.live, model=currentCost(a,d.mode==="local"&&!mode,Date.now());
  const show=model?.mean_bps!=null&&Boolean(boardContext(d).prediction);
  const s=d.active_settings||d.selection;
  let out=box("liveEvidence",title("03　盘中预测",s.symbol+" · 未来六分钟",s.minutes+" 分钟一格，使用已经结束的行情柱。"+(mode?"仅展示隔离回放中写入的预测。":"过期或必需行情缺失时停止展示数值。")));
  const approved=shadowArea(d,true);
  if(approved)out.append(approved);
  if(d.incidents?.length||d.clearances?.length)out.append(recoveryPanel(d,"live"));
  if(d.approved?.enabled)out.append(node("h3","本机盘中研究"));
  if(mode&&(d.navigation?.length||d.series.length)){
    const choose=node("select");choose.setAttribute("aria-label","查看时格");
    const options=d.navigation?.length?d.navigation:d.series;
    const times=options.map(([i,t])=>[String(i),hm(t)]);
    selectOptions(choose,times,slot||String(d.slot_status?.slot??a?.slot??options.at(-1)[0]));
    choose.onchange=()=>{slot=choose.value;reload()};
    const nav=box("row block",pill("历史记录"),choose);
    if(slot!=="")nav.append(button("返回日末",()=>{slot="";reload()}));
    out.append(nav);
  }
  if(show){
    const factors=details("时格因子与质量",view({因子:a.factors,数据质量:a.quality}));
    factors.dataset.point=[d.mode,mode,a.symbol,a.day,a.end,a.at].join("/");
    factors.id="issueEvidence";
    factors.dataset.forecast=model.digest||"";
    const previous=body.querySelector("details[data-point][open]");
    if(previous?.dataset.point===factors.dataset.point)factors.open=true;
    const note=model.cost_bps==null?"缺少往返成本，不提供方向建议":Math.abs(model.mean_bps)<=model.cost_bps?"预测幅度不够覆盖成本":"预测幅度超过估计往返成本，仅作研究";
    out.append(stats([["预测涨跌",ret(model.mean_bps),bp(model.mean_bps)],["上涨概率",pct(model.p_up),"正态分布估计"],["预测 σ",bp(model.sigma_bps),"六分钟尺度"],["往返成本",bp(model.cost_bps),tr(model.status)]]),
      p(note,"callout"),panel("预测分解",p(hm(a.end)+" 至 "+hm(model.horizon_end)+"　·　先验卡 "+short(model.card_version)+"　·　模型 "+short(model.model_version)),
      table(["漂移","门控 g","市场基准","OFI 基准"],[[bp(model.drift),num(model.gate),bp(model.controls.market),bp(model.controls.ofi)]]),
      minuteCandleView(a.candle,model.candle_bps,d.card?.day_slot?.contribution_bps),
      model.model_used==="WARMUP_DRIFT"?p("首个完整因子格为第 "+(model.first_factor_slot+1)+" 格。等待 "+model.warmup_factors.join("、")+"，目前仅显示日卡漂移，本格不计因子胜负。","note"):Object.keys(model.contributions).length?table(["因子","贡献"],Object.entries(model.contributions).sort((a,b)=>Math.abs(b[1])-Math.abs(a[1])).map(([k,v])=>[k,bp(v)])):Number.isFinite(model.candle_bps)?p("当前采用漂移和分钟蜡烛图贡献。","note"):p("尚无通过检验的因子权重，当前只含漂移。"),
      gaps(model.limitations),factors));
  }else out.append(slotNotice(d,s,model));
  if(!mode&&typeof d.service?.minute_bridge==="boolean")out.append(minutePanel(d));
  if(d.series.some(x=>x[2]!==null)){
    const canvas=node("canvas"); canvas.setAttribute("aria-label","日内预测轨迹与上下一个标准差"); canvas.setAttribute("role","img");
    out.append(panel(s.symbol+" · "+d.day+" 日内预测记录",p("中线为六分钟预测，两侧为上下一个标准差。缺口保留为空白。"),canvas));requestAnimationFrame(()=>draw(canvas,d.series));
  }
  if(mode&&show)out.append(resultBlock({run:mode,symbol:a.symbol,day:a.day,slot:a.slot}));
  if(!mode){
    const journal=journalPicker(d.local_history||[],true);
    if(journal)out.append(journal);
    if(d.mode==="local"){
      if(postingRefresh||awaitingRefresh)out.append(p("正在更新本机资料。完成后重新核对选中的历史原件。","note"));
      else out.append(historyPoint(null,d.archived_history),studyShelf(openStudy));
    }
  }
  if(d.series.length)out.append(panel(s.symbol+" · "+d.day+" 最近时格 · 历史",table(["格末","预测","上涨概率","波动","状态"],d.series.slice(-12).reverse().map(x=>[hm(x[1]),ret(x[2]),pct(x[4]),bp(x[3]),x[2]==null?"停报":"研究记录"]))));
  if(!mode&&!postingRefresh&&!awaitingRefresh)livePanels.set(out,revision);
  screen(out,true);
}
function assessment(d){
  const r=d.report;
  if(!r){
    const note=d.runs?.length?"请选择已保存的回放。打开后会重新核验这份结果。":"尚无完成的回放。请点「按日回放」选择股票和日期。";
    screen(panel("隔离回放",empty((d.report_error?"默认回放未通过核验。":"")+note)));
    return;
  }
  let c=r.counts,x=r[metric],m=x.model, sel=node("select");
  const scope=r.initialization?.price_study;
  if(scope&&metric==="six_minutes"){metric="intraday";x=r[metric];m=x.model;}
  const targets=[["intraday","开盘至收盘"],["overnight","前收到开盘"],["close","前收到收盘"]];
  if(!scope)targets.push(["six_minutes","盘中六分钟"]);
  selectOptions(sel,targets,metric);
  sel.onchange=()=>{metric=sel.value;assessment(d)};sel.setAttribute("aria-label","评估目标");
  const fmt=y=>[y.n,y.votes?y.hits+"/"+y.votes+" · "+pct(y.direction):"—",num(y.log_score,4),bp(y.mae_bps),bp(y.rmse_bps),num(y.brier,4),pct(y.gaussian90)];
  const pairs=Object.entries(x.paired).map(([k,z])=>[tr(k),...fmt(z.control),num(z.delta_log_score,4)]);
  const key={intraday:"id",overnight:"on",close:"close"}[metric], warm=r.initialization;
  const first=r.days.find(y=>y.initial_at), symbol=r.days.find(y=>y.symbol)?.symbol||"";
  const lines=r.days.map(y=>{
    const link=button(y.day,()=>{mode=r.run;day=y.day;slot="";switchView(y.session==="closed"?"log":"day");});
    const values=key?[ret(y["actual_"+key]),ret(y["mu_"+key])]:[y.checked,y.missing_sources];
    const issue=y.gaps?.length||Object.keys(y.reasons||{}).length;
    return [link,tr(y.session),y.daily?y.revision:"—",...values,scope||y.session==="closed"?"—":y.issued+" / "+y.planned,
      scope||y.session==="closed"?"—":y.labeled,y.session==="closed"?"—":issue?details("查看",box("",gaps(y.gaps),view(y.reasons))):"已核"];
  });
  screen(box("",box("row",title("04　历史模拟",r.first+" — "+r.last,symbol+"　·　"+c.sessions+" 个交易日 · 截至 "+local(r.as_of)+" 的可用标签"),sel),
    stats([["日频发出",c.daily+" / "+c.sessions,"已核 "+c.settled+" 日"],scope?["本次范围","仅日线","未安排盘中时格"]:["六分钟发出",c.issued+" / "+c.planned,"已核 "+c.labeled+" 格"],["方向准确率",pct(m.direction),m.hits+" 票命中，共 "+m.votes+" 票"],["平均 log score",num(m.log_score,4),m.n+" 个有效样本"]]),
    p((r.anchor_exclusions?.length?"复核发现 "+r.anchor_exclusions.length+" 天的前收价不一致，已排除这些天的隔夜和收盘评分。日内和放量结果保留，原报告未改。":"")+(scope?priceStudyLine(scope):"")+"两周样本仅用于初步诊断。空格表示未能评估，回放不增加正式影子天数。"+(r.net_return==null?
        "缺少可核验的成交与成本，不报告净收益。":"单仓不重叠，扣费后模拟收益 "+pct(r.net_return)+"，压力成本下 "+pct(r.execution.stress_return)+"。"),"callout"),
    details("输入覆盖与初始化",box("",
      scope?p("名单来源 "+short(scope.intake)+" · 核验收件 "+short(scope.receipt)):p("已检查 "+c.checked+" / "+c.planned+" 格。停报 "+c.no_prediction+" 格，错过 "+c.missed+" 格。"),
      warm?p("部署前可追溯 "+warm.eligible_sessions+" 个交易日，最长初始化需求 "+warm.required_sessions+" 日。实际可用程度按来源分开核对。"):p("无初始化记录。"),
      warm?table(["部署前来源","收到的版本"],[["日线","daily"],["盘前","pre"],["分钟","minute"],["新闻","news"]].map(([label,k])=>[label,warm.receipts?.[k]||0])):p(""),
      warm?.prefix_upper_bounds?box("",
        p("可核日历有 "+warm.prefix_upper_bounds.calendar_sessions+" 个交易日。按首次实收，部署前最多可见 "+warm.prefix_upper_bounds.minute_sessions+" 个分钟交易日。完整度还需逐格核对。"),
        table(["时段","日历日","可见上限","分钟上限"],Object.entries(warm.by_duration).map(([k,v])=>[k==="210"?"早收":"正常",v.calendar_sessions,v.received_upper_bound,v.minute_upper_bound])),
        details("窗口需求、分折及缺口",view({需求:warm.breakdown,分折:warm.folds,至少缺少:warm.shortfall_at_least}))):p(""),
      p("三路完整特征 "+(c.observed_days??"—")+" 日，六分钟三对照完整配对 "+(c.paired_days??"—")+" 日。"),
      p("研究影子计天 "+r.live_shadow_days+" / 10。回放状态与本机研究账本隔离。"))),
    accuracyPanel(r),
    scope?box(""):details("六分钟成交与成本核验",view(r.execution)),
    panel("同样本比较",p("每行仅用双方均有预测和结果的记录。Δ 为更新版减去该对照的平均 log score，正值表示更新版较高。"),
      p(first?"冻结对照从首个可用版本 "+local(first.initial_at)+" ET 开始，此前缺失不补算。":"本期未得到可冻结的模型。","note"),
      table(["预测","样本","方向","log score","MAE","RMSE","Brier","正态 90% 覆盖","Δ 分数"],[["持续更新",...fmt(m),"—"],...pairs]),
      details("各组配对明细",view(x.paired))),
    box("cols",panel("上涨概率校准",p("Brier 分 "+num(m.brier,4)+"　·　分箱绝对校准误差 "+pct(m.ece)),
      m.bins.length?table(["预测分箱","样本","平均预测","实际上涨"],m.bins.map(b=>[(b.bin*10)+"–"+(b.bin*10+10)+"%",b.n,pct(b.p),pct(b.rate)])):empty("无可评估的方向概率")),
      panel("区间与误差",p("平均实际减预测 "+bp(m.bias_bps)),x.conformal?table(["校准目标","样本","覆盖率","平均宽度"],Object.entries(x.conformal).map(([k,z])=>[k+"%",z.n,pct(z.coverage),bp(z.width)])):p("盘中使用六分钟预测波动率。"))),
    panel("逐日核对",p("点选交易日可查看当时版本与输入缺口。"),table(["日期","日历","先验卡",...(key?["实际收益","预测收益"]:["检查格","缺源格"]),"六分钟发出 / 应有","已核格","说明"],lines)),
    panel("跨日版本",table(["日期","日线截至","校准反馈数","先验卡","基线","盘中模型","标签收件"],r.days.filter(y=>y.card).map(y=>[y.day,y.window_end,y.errors_used,short(y.card),short(y.baseline),short(y.model),local(y.observed)])),
    details("复核与后续工作",view(r.part1_review?.tasks||[])))));
  barNotice(r.initialization?.bar_study);
}
function barNotice(study){
  if(!study)return;
  const note=box("panel",p("按历史 K 线闭合后 1 秒模拟可见，实际收件较晚。日线为原价，分钟线仅作拆股调整。此模式只使用行情，未加载新闻和真实盘口。六分钟标签从闭柱价起算，包含签发前的时间。不计实钟影子日。","note"),
    details("来源与实际收件时间",table(["标的","频率","收件 ET","原件版本"],study.sources.map(v=>[
      v.symbol,v.kind==="daily"?"日线":"分钟",local(v.received),short(v.digest)]))));
  body.prepend(note);
}
function forwardView(d){
  const a=d.forward;
  if(!a)return panel("研究与评估口径",p("本环境不读取外部实钟账本。历史回放不产生实钟影子日。"));
  return panel("实钟对账",p("基准成熟和配对分别取各对象的日期并集。共同有效日要求完整登记对象和所有必要基准当日同时有效。"),
      table(["采集","基准成熟","配对","共同有效","最长连续","当前连续"],[[a.collection_days,a.benchmark_days,a.paired_days,a.common_days,a.longest,a.live_streak+" / "+a.minimum]]),
      a.verified?p("已核实钟登记，研究候选另列。"):p("没有通过核验的完整实钟登记。","warn"),
      gaps(a.gaps),details("逐对象与恢复条件",view({口径:a.status,对象:a.objects,恢复:a.recovery})),
      details("逐日核对",view(a.days)));
}
function recoveryPanel(d,scope){
  const notices=(d.incidents||[]).filter(x=>scope!=="PART1"||x.part==="PART1");
  const clear=(d.clearances||[]).filter(x=>scope!=="PART1"||x.part==="PART1");
  const title=scope==="log"?"停报与恢复":notices.length?"当前停报范围":"最近解除记录";
  const body=box("recovery");
  const steps={HEALTH:"待健康检查",REVIEW:"待独立复核",MU:"待 Mu 确认",CHANGED:"复核件已变化或不可用，须重新提交复核",REUSED:"凭据引用冲突，需单独复核",READY:"待系统登记"};
  const affected=x=>(x.scope==="ALL"?"全部股票":x.scope)+" · "+(x.part==="PART1"?"日频":"盘中");
  for(const x of notices){
    const step=x.progress?.stage||"HEALTH";
    body.append(node("h4",affected(x)+" · "+steps[step]),p(local(x.at)+" ET　"+x.reasons.map(tr).join("、"),"warn"));
    if(x.progress?.review_seen)body.append(p("独立复核已于 "+local(x.progress.review_seen)+" ET 收到。","note"));
    if(x.requires_mu)body.append(p("需先排除故障、取得独立复核，再由 Mu 确认本次恢复。重启不会解除熔断。","note"));
    body.append(details("核对本次故障和复核依据",view(x)));
  }
  if(clear.length){
    const list=scope==="log"?clear:clear.slice(0,1);
    for(const x of list)body.append(p(affected(x)+" · 已于 "+local(x.clearance.at)+" ET 解除。"+x.reasons.map(tr).join("、")+"。"),
      details("核对解除时间与依据",view(x)));
  }
  if(!clear.length&&!notices.length)body.append(p("当前标的和全局均无停报记录。","note"));
  if(mode)body.append(p("隔离回放只展示当时的记录，不接受本机解除凭据。","note"));
  else if(clear.length||notices.length){
    if(d.active_settings&&!d.activated)body.append(p("当日日卡仍不可用，需等待后续交易日合法制卡并启用。","note"));
    if(d.approved?.enabled&&d.approved?.daily?.slot_ready===false)body.append(p("本日核准模型未启用，需等待下一次盘前激活。","note"));
    body.append(p("解除后只检查新的时格。三路行情仍须从开盘连续、按时到达，错过的时格不补发。","note"));
  }
  return panel(title,body);
}
function notificationPanel(d){
  const n=d.notifications;
  const channels={
    unavailable:["未接入","目前不会发送短信。接入后不会自动补发历史通知。"],
    test:["隔离测试","仅模拟投递，不会发送真实短信。"],
    connected:["通道已连接","通道受理后，仍需另行核实手机是否收到。"]
  };
  const states={started:"开始",completed:"完成",waiting:"等待",paused:"暂停",failed:"执行失败",interrupted:"中断"};
  const delivery={unavailable:"未接入 · 未发送",queued:"排队中",sending:"发送中",accepted:"通道已受理",
    failed:"发送失败",uncertain:"投递结果待核实"};
  const known=(map,key)=>typeof key==="string"&&Object.hasOwn(map,key);
  const amount=v=>Number.isSafeInteger(v)&&v>=0&&v<1e9;
  if(!n||!known(channels,n.channel)||!Array.isArray(n.rows)||!amount(n.total))
    return box("panel notification-panel",node("h3","运行通知"),p("暂时无法核对通知记录。","warn"));
  const [channel,hint]=channels[n.channel], counts=n.counts;
  const slackTest=n.project_channel==="test";
  const out=box("panel notification-panel",node("h3","运行通知"),
    box("notice-channels",pill("短信 · "+channel,n.channel!=="connected"),
      pill("Slack · #general "+(slackTest?"隔离测试":"自动投递未接通"),true)),
    p(hint+(slackTest?" Slack 只模拟投递，不会向频道发消息。":"")+
      " 需要各角色独立机器人完成安装和授权，频道自动投递未接通。频道只允许状态与公开简报，详细报告仅在本机。","note"));
  if(n.degraded===true)out.append(p("通知日志有缺口，以下记录可能不完整。","warn"));
  const opened=new Set(Array.from(document.querySelectorAll(".notification-panel details.project-detail[open]"),
    el=>el.reportKey));
  const projectDelivery={...delivery,blocked:"已阻止投递",partial:"部分受理"};
  // The server verifies the source digest. Only keep expansion for this exact revision.
  function reportFor(r,label){
    const report=r.project_report;
    const safe=(v,max)=>typeof v==="string"&&v.trim()&&v.length<=max&&
      !/[<>@\\\u0000-\u0008\u000b-\u001f\u007f]|https?:|\d{9,}|[a-f0-9]{12,}|[a-f0-9]{6}-[a-f0-9]{6}|\/[a-z._-][\w.-]*\//i.test(v)&&
      !/[CUDGWT][A-Z0-9]{8,}/.test(v);
    const body=typeof report?.detail==="string"?
      report.detail.replace(/\n记录版本\s+[a-f0-9]{6}-[a-f0-9]{6}$/i,""):report?.detail;
    if(!["unavailable","test"].includes(n.project_channel)||!report||report.id!==r.id||
      typeof report.version!=="string"||!/^[a-f0-9]{64}$/.test(report.version)||
      !known(projectDelivery,report.delivery)||!safe(report.title,160)||!safe(report.summary,1000)||
      !(body===null||safe(body,12000))){
      return [label,report?"报告待核实":"暂无报告"];
    }
    const title=report.title.includes(label)?report.title:label+" · "+report.title;
    const preview=report.public_summary;
    const brief=safe(preview,500)&&!(/[\n\u2028\u2029]/.test(preview))?"公开简报预览 · "+preview:"暂无可核实的公开简报";
    const content=box("project-report",node("strong",title),p(brief,"project-public"),
      p("本机摘要 · "+report.summary,"note project-local"));
    if(body){
      const detail=node("details",undefined,"project-detail");
      detail.reportKey=r.id+":"+report.version;
      detail.open=opened.has(detail.reportKey);
      detail.append(node("summary","详细报告（仅本机）"),p(body,"project-body"));
      content.append(detail);
    }
    const status=report.delivery==="unavailable"?"未接入 · 未发送":
      report.delivery==="accepted"?"模拟受理":"模拟 · "+projectDelivery[report.delivery];
    return [content,status];
  }
  // Mirror runtime/lifecycle.py. Never interpolate unknown free text or identifiers.
  const labels={
    agent:["总控","Communicate","Agent 1","Agent 2","Agent 3","事件复核","行情适配","Part 1","Part 2",
      "标签与评估","Learning","Training","模型复核"],
    stage:["工作台服务","交易日历","资料收件","方向研究","方向自动交接","方向确认","公司普查","公司研究","名单确认",
      "夜间增量","原件核对","学习研究","研究交接","日卡准备","盘前修订","日卡激活","盘中研究",
      "盘后复盘","日终结算","候选训练","日终备份","同类估计","个股基线","日卡计算",
      "日线输入核对","基线变动核对","事件响应估计","日卡复盘","研究参数调整","盘中因子转换"]
  };
  const reasons=["服务已就绪","服务已正常停止","上次运行缺少结束回执","服务停止，任务未完成","执行异常",
    "任务已取消","错过时限","来源未齐","等待核实材料","等待独立复核","等待本人确认","等待公司目录",
    "等待公司资料","等待市场与板块设置","日卡不可用","行情不齐","准入条件未满足","有效样本不足",
    "保留原版","暂无新候选","已交接","本段没有可用预测","休市","委托已变更","没有可交付更新","本段记录不完整",
    "独立备份未核齐","部分时格停报"];
  const seen=new Set(), rows=[];
  for(const r of n.rows){
    if(!r||typeof r.id!=="string"||!/^[a-f0-9]{64}$/.test(r.id)||seen.has(r.id)||
      !["agent","stage"].includes(r.kind)||!known(states,r.state)||!known(delivery,r.delivery)||
      !known(channels,r.channel)||typeof r.at!=="string"||!(Date.parse(r.at)<=Date.parse(d.as_of)))continue;
    seen.add(r.id);
    const test=r.channel==="test", accepted=r.delivery==="accepted";
    const receipt=r.channel==="unavailable" ? delivery.unavailable :
      test ? (accepted?"模拟受理":"模拟 · "+delivery[r.delivery]) :
      accepted ? "通道已受理 · 送达未证实" : delivery[r.delivery];
    const result=r.state==="interrupted"&&r.kind==="stage"&&r.label==="工作台服务"?"上次运行缺少正常停止回执":
      states[r.state]+(reasons.includes(r.reason)?" · "+r.reason:"");
    const tries=amount(r.attempts)&&r.attempts>1?" · 尝试 "+r.attempts+" 次":"";
    const label=labels[r.kind].includes(r.label)?r.label:r.kind==="stage"?"工作流阶段":"运行角色";
    const [report,slack]=reportFor(r,label);
    rows.push([local(r.at),report,
      node("span",result,["failed","interrupted"].includes(r.state)?"warn":""),
      box("notice-status",node("span","短信 · "+receipt+tries,["failed","uncertain"].includes(r.delivery)?"warn":""),
        node("span","Slack · "+slack,"project-delivery"))]);
  }
  if(!rows.length)out.append(n.total||n.rows.length||n.degraded?p("通知明细待核实。","warn"):p("尚无运行通知。","note"));
  else{
    const summary=[(rows.length<n.total?"最近 "+rows.length+" 条 / ":"")+"共 "+n.total+" 条"];
    for(const key of ["queued","sending","failed","uncertain"]){
      if(amount(counts?.[key])&&counts[key])summary.push("短信"+delivery[key]+" "+counts[key]+" 条");
    }
    out.append(p(summary.join("　·　"),"note"),table(["时间（美东）","角色与报告","任务状态","投递状态"],rows));
  }
  return out;
}
function networkPanel(d){
  const out=box("panel network-panel",node("h3","只读联网设置"),
    p("已开启只表示允许按条件运行，实际收件见来源记录。订阅检索与外部逐题搜索分别运行。","note"));
  const states={off:"已关闭",ready:"已开启",waiting:"等待条件",blocked:"运行受阻"};
  const rows=d.service.network;
  if(!Array.isArray(rows)||!rows.length){
    out.append(p("暂时无法核对逐项设置。","warn"));
    return out;
  }
  const list=box("network-list");
  for(const row of rows){
    if(!row||typeof row.label!=="string"||!row.label.trim()||typeof row.enabled!=="boolean"||
      typeof row.state!=="string"||!Object.hasOwn(states,row.state)||
      (row.state==="ready"&&!row.enabled)||(row.state==="off"&&row.enabled)){
      list.append(p("此项联网设置待核实。","warn"));continue;
    }
    const held=["waiting","blocked"].includes(row.state);
    const status=(held?(row.enabled?"开 · ":"关 · "):"")+states[row.state];
    const reason=typeof row.reason==="string"&&row.reason.trim()?row.reason:held?"原因待核实":"";
    const flag=typeof row.flag==="string"&&/^--no-[a-z][a-z0-9-]{1,63}$/.test(row.flag)?row.flag:null;
    list.append(box("network-row",box("row",node("strong",row.label),pill(status,held)),
      ...(reason?[p(reason,"note")]:[]),
      ...(flag?[node("code",flag,"network-flag")]:[])));
  }
  out.append(list,p("各项所列参数用于启动时单独关闭对应功能。此页只读。","note"));
  return out;
}
function logPage(d){
  const t=d.training,s=d.service,q=d.intake;
  const last=d.tasks[0];
  const {scrollTop,scrollLeft}=(hasNotifications(d)&&document.querySelector?.(".notification-panel .scroll"))||{};
  screen(box("",title("05　运行记录",mode?"隔离回放":"本机服务",mode?"仅核回放内的任务和反馈。":
    last?"最近任务回执　"+local(last.at)+" ET · "+tr(last.task)+" · "+tr(last.status||last.session||"已记录"):"暂无任务回执。"),
    (!mode&&globalThis.OwnerFlow?.note(d))||box(""),
    stats([["已记任务",d.counts.task||0,"包含休市与停报"],["训练记录",d.counts.training||0,"独立保留模型版本"],["事件版本",d.counts.event||0,"另表回填标签"],["正式影子",d.shadow_days+" / 10","历史不计天"]]),
    ...(hasNotifications(d)?[notificationPanel(d)]:[]),
    forwardView(d),
    recoveryPanel(d,"log"),
    box("cols",panel("学习与训练",p(t?t.symbol+"　最近训练 "+local(t.at)+" · 分钟样本 "+count(t.samples)+" · 完整交易日 "+count(t.complete_sessions):"当前设置尚无训练结果，等待首个训练周期。"),
      p("盘中研究候选连续日 "+d.candidate_streak+" / 10，只核当前候选。"),gaps(t?.gaps),t?.decisions?.length||t?.candidate||t?.last_decision?trainingDisposition(t):p("本轮尚无新候选结论。","note"),details("本机学习材料",view(d.library)),details("候选清单",view(d.learning)),
      details("因子保留与移除复检",t?.review?.retirement?view(t.review.retirement):p("尚无满足同版检验条件的因子。")),
      details("训练与复核记录",view(t)),details("日频候选与前向检验",view(d.daily_study)),
      details("已隔离的候选故障",view(d.study_fault))),
    panel("来源与恢复",p(mode?"回放只读当时可用记录。":"自动匿名日线 "+(s.automatic_daily?"开":"关")+"　·　读取已存读报卡片 "+(s.reader?"开":"关")),
      mode?p(""):box("",...(hasNetwork(d)?[]:[p("SEC 与公司公告 "+(s.public_filings?"开":"关"))]),minutePanel(d)),
      gaps(q?.gaps),details("最近分钟接收",view(d.minute_pull)),details("公开公告收件",view(d.filings)),
      details("最近导入",view(d.inbox)),details("最近故障",view(d.fault)),
      details("覆盖与缺失检查",view(d.safety)),
      details("备份状态",view(d.retention)),details("研究配置",view(d.selection)),
      p("记录保存在本机私有目录。已验证的独立加密备份数以另行核验结果为准。"))),
    ...(hasNetwork(d)?[networkPanel(d)]:[]),
    panel("夜间研究与用量",p(mode?"历史时钟不调用大模型。":hasNetwork(d)?"以下只列实际登记的调用与用量。":(s.subscription?"订阅研究已开启":"订阅研究未开启")),
      d.provider_block?p("最近阻断记录　"+local(d.provider_block.at)+" ET · "+tr(d.provider_block.reason),"warn"):p("无已登记的阻断。"),
      d.usage.length?table(["完成时间","岗位","状态","输入","输出","合计","估算"],d.usage.map(x=>
        [local(x.finished_at),x.role,x.status,x.tokens?.input_tokens??"缺测",x.tokens?.output_tokens??"缺测",
         x.tokens?.total??"缺测",x.estimate])):p("此环境暂无订阅会话调用。"),
      details("逐次用量及原因",view({用量:d.usage,补充记录:d.usage_notes})),details("待核的订阅研究线索",view(safeNotes(d.notes))),d.briefs?.papers?.length?paperHandoff(d.briefs.papers):box("")),
    panel("最近任务",table(["时间","任务","目标","阶段","结果"],d.tasks.map(x=>[local(x.at),tr(x.task),x.target,x.part||"—",tr(x.status||x.session||"已记录")])))));
  if(scrollTop||scrollLeft){
    const next=document.querySelector(".notification-panel .scroll");
    if(next){next.scrollTop=scrollTop;next.scrollLeft=scrollLeft;}
  }
}
const expertFields=[
  ["research","sigma_days","波动窗口",20,10,60,1],["research","match_days","形态匹配窗口",252,20,504,1],
  ["research","match_tolerance","匹配容差",.5,.1,1,.01],["research","beta_days","β 窗口",60,20,120,1],
  ["research","trend_prior","趋势先验",1,.5,3,.01],["research","close_tail","收盘尾部",.25,.1,.4,.01],
  ["research","confidence_strength","置信收缩",10,3,30,.1],
  ["signal","ridge","岭惩罚",.1,.01,1,.01],["signal","other_penalty","非核心项惩罚",2,1,5,.1],
  ["signal","gate_pseudocount","门控先验样本",10,1,60,.1],
  ["signal","evening_ratio","黄昏星中间实体上限（待确认）",.25,.10,.50,.01],
  ["safety","T16_gap_pp","覆盖缺口（百分点）",10,5,20,.1],
  ["safety","T17_windows","连续落后窗口",3,2,6,1],["safety","T18_missing_pct","日缺失阈值（%）",1,.5,5,.1],
  ["daily","prior_days","日线先验样本",30,20,120,1],["daily","pre_loading","盘前系数",.1,0,.5,.01],
  ["daily","iv_weight","IV 权重",.2,0,.5,.01],["daily","pead_threshold","财报漂移阈值",2,1.5,2.5,.01]
];
function editableFields(){
  const labels={daily_weight:"日线蜡烛图权重",minute_weight:"盘中蜡烛图权重",unconfirmed:"未确认形态倍率",
    body_weight:"实体权重",wick_weight:"影线权重",window_weight:"窗口权重",pattern_weight:"反转形态权重",
    heat_ratio:"放量门槛（倍）",heat_prior:"放量率收缩样本数"};
  const fields=Object.entries(state?.candle_controls||{}).map(([k,range])=>["candle",k,labels[k]||k,...range,.01]);
  return [...expertFields,...fields];
}
function expertValues(form){
  const current=state.selection||{},result={};
  for(const [group,key] of editableFields()){
    if(!(group in result))result[group]={...(current[group]||{})};
    const v=form.get(group+"."+key);
    if(v==="")delete result[group][key];else result[group][key]=Number(v);
  }
  for(const k of Object.keys(result))if(!Object.keys(result[k]).length)delete result[k];
  return result;
}
function currentTrial(r,now,seen){
  const a=r?.archive;
  if(!a?.companies?.length&&!r?.old_changes?.length)return false;
  if(a?.companies?.length&&now>=seen&&Date.parse(a.as_of)<=now&&now<Date.parse(a.valid_until)){
    if(!r.old_changes?.length)return false;
    const prior=r.old_changes;
    r.old_changes=prior.filter(x=>Date.parse(x.valid_until)>now);
    return prior.length!==r.old_changes.length;
  }
  r.archive={companies:[],gaps:["CANDIDATE_EXPIRED_OR_FUTURE"]};
  delete r.old_changes;
  return true;
}
function currentLocal(a,now){
  return Boolean(a?.valid&&Date.parse(a.at)<=now&&now<Date.parse(a.prediction.expires_at));
}
function currentCost(a,check,now){
  const m=a?.prediction,receipt=a?.quality?.cost_receipt;
  if(!check||m?.cost_bps==null||Date.parse(receipt?.valid_until)>now)return m;
  return {...m,cost_bps:null,direction:"NONE",cost:{outcome:"UNKNOWN",direction:"NONE"}};
}
function dayFresh(d,now){
  if(!d||d.mode!=="local"||!d.selection)return true;
  const stamp=Date.parse(d.as_of);
  if(!(stamp<=now))return false;
  if(d.market?.refresh_at)return now<Date.parse(d.market.refresh_at);
  // A still running older desktop service may not provide a calendar deadline.
  const zone=new Intl.DateTimeFormat("en-CA",{timeZone:"America/New_York",year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",hourCycle:"h23"});
  const section=time=>{
    const p=Object.fromEntries(zone.formatToParts(time).map(v=>[v.type,v.value]));
    const timeET=Number(p.hour)*60+Number(p.minute);
    const limits=d.market?.session_type==="closed"?[1439]:[510,540,570,d.market?.session_type==="early_close"?780:960,1439];
    return [p.year,p.month,p.day,limits.filter(x=>timeET>=x).length].join("/");
  };
  return section(now)===section(stamp);
}
function dayVersion(d){
  const a=d?.approved;
  return JSON.stringify([d?.owner_flow?.revision,d?.owner_flow?.last_night?.at,d?.owner_flow?.last_use?.at,
    d?.day,d?.selection,d?.activated,d?.revision,d?.card?.version,d?.day_gaps,
    d?.prepared,d?.lock_changed,d?.active_settings,d?.day_missing,d?.day_cutoff,d?.day_issued,d?.opening,d?.provisional_missing,d?.provisional?.version,d?.provisional_holds,d?.market,d?.incidents,d?.clearances,d?.prior_drafts,d?.study_card,d?.studies,d?.daily_refresh?.finished,d?.research?.at,d?.research?.event_status?.coverage,
    d?.counts?.settlement,d?.research?.event_tracking?.windows,d?.research?.archive?.version,a?.daily?.prior_ref,a?.daily?.slot_ready,a?.gaps,d?.local_history?.map(x=>[x.day,x.labeled])],
    (k,v)=>k==="as_of"?undefined:v);
}
function frontVersion(d){
  if(page==="day")return JSON.stringify([dayVersion(d),d.live,d.slot_status?.state,
    d.approved?.live?.expires_at,d.approved?.daily?.valid_until,d.selection_revision]);
  if(page==="log")return JSON.stringify([dayVersion(d),d.briefs?.papers,d.training?.model_ref,d.notifications,d.service?.network]);
  if(page!=="research")return dayVersion(d);
  const f=d.owner_flow;
  return JSON.stringify([dayVersion(d),d.token,d.selection_revision,d.research?.version,d.research?.updates_pending,
    f?.coverage?.apple,f?.coverage?.web,f?.pending,f?.gaps,f?.saved_drafts,f?.news?.map(a=>[a.ref,a.latest,a.usable,a.in_window,a.status]),
    d.web_index,d.financial_intake,d.briefs?.rows,d.briefs?.linked,d.briefs?.papers,d.financials?.map(x=>[x.version,x.latest,x.usage]),d.material_receipts?.[0],d.notes?.map(x=>x.at)]);
}
function refreshTrial(now=Date.now()){
  const changed=currentTrial(state?.research,now,lastSeen);
  lastSeen=now;
  if(changed){
    $("categories").replaceChildren();
    $("trial").replaceChildren();
    if($("settings").open)trial();
  }
  return changed;
}
function checkClock(){
  const now=Date.now(),rollback=now<lastSeen;
  const expired=state?.mode==="local"&&!mode&&["day","live"].includes(page)&&state.live?.valid&&
    [state.live.prediction?.expires_at,state.live.quality?.cost_receipt?.valid_until].some(t=>lastSeen<Date.parse(t)&&Date.parse(t)<=now);
  const changed=refreshTrial(now);
  if(state&&(changed||expired||rollback||["day","research","live"].includes(page)&&!mode&&!dayFresh(state,now))){
    resetPast();forgetPoint();
    const sameSession=expired&&!changed&&!rollback&&state.chart&&!state.chart.error&&dayFresh(state,now);
    if(sameSession){
      showBoard(state);
      if(page==="live")body.replaceChildren(empty("正在核对当前时格…"));
    }else screen(empty("正在核对时效…"));
    if(!reading||rollback)reload(sameSession);
    return true;
  }
  return false;
}
function companySelection(saved,company){
  const requested=company?.symbol?.trim().toUpperCase();
  const direction=company?.category;
  const changeDirection=!requested&&direction&&direction!==saved.category;
  const known=requested&&saved.peers?.includes(requested);
  const symbol=requested||saved.symbol||"";
  // A dated price-study list does not set the user's live company group.
  if(requested&&requested!==saved.symbol&&!known)return {
    symbol,category:direction||"",market:"",sector:"",peers:"",
    hint:"这家公司不在当前组。请指定市场和板块，按需填写同业。历史回放的分组只用于该次研究。"
  };
  if(changeDirection)return {
    symbol,category:direction,market:saved.market||"",sector:"",peers:"",
    hint:"方向已改变。请核对关注股，重新指定板块和同业。"
  };
  return {symbol,category:saved.category||"",market:saved.market||"",sector:saved.sector||"",
    peers:(saved.peers||[]).map(x=>known&&x===requested?saved.symbol:x).join(", "),
    hint:known?"本机同组换股。原关注股进入同业，沿用当前组的方向和基准。":""};
}
function editGroup(f,saved,company){
  const manual=new Set();
  const fields=["market","sector","category","peers"];
  const apply=choice=>{
    const draft=companySelection(saved,choice);
    for(const key of fields)if(!manual.has(key))f.elements[key].value=draft[key];
    $("groupHint").textContent=manual.size?"已手动编辑本组设置，保存前请核对公司、市场、板块和同业。":draft.hint;
  };
  f.elements.symbol.value=company?.symbol||saved.symbol||"";
  apply(company);
  for(const key of fields){
    f.elements[key].oninput=()=>{manual.add(key);trial();};
  }
  f.elements.symbol.oninput=()=>{
    const symbol=f.elements.symbol.value.trim().toUpperCase();
    if(!symbol){
      for(const key of fields)if(!manual.has(key))f.elements[key].value="";
      $("groupHint").textContent="请填写关注股票。";
    }else{
      const known=(state.research?.companies||[]).find(x=>x.symbol===symbol);
      const atSource=company?.symbol===symbol?company:null;
      apply(atSource||known||{symbol});
    }
    trial();
  };
}
function sameStudyGroup(f,s){
  if(!s?.symbol)return false;
  const code=k=>f.elements[k].value.trim().toUpperCase();
  const peers=code("peers").split(/[,，\s]+/).filter(Boolean);
  return code("market")===s.market&&code("sector")===s.sector&&f.elements.category.value.trim()===(s.category||"")&&
    JSON.stringify([code("symbol"),...peers].sort())===JSON.stringify([s.symbol,...s.peers].sort());
}
function editRevision(){return state.selection_revision??state.edit_revision;}
function setup(company=null){
  if(refreshTrial())company=null;
  if(mode||!state)return;
  const f=$("setup"),s=state.selection||{weights:state.weights};
  // Bind this edit to the state the user actually saw. Polls must not rebase an old form.
  f.editBase={owner:state.token,revision:editRevision(),selection:JSON.stringify(state.selection)};
  editGroup(f,s,company);
  const fields={
    minutes:s.minutes||2,weeks:s.weeks||3,cohort:s.daily?.cohort_days||21};
  for(const [k,v] of Object.entries(fields))f.elements[k].value=v??"";
  $("expert").replaceChildren();
  for(const [g,k,label,def,min,max,step] of editableFields()){
    const field=node("label",label),n=node("input");n.type="number";n.name=g+"."+k;
    n.value=s[g]?.[k]??"";n.min=min;n.max=max;n.step=step;n.placeholder="默认 "+def;
    field.append(n);$("expert").append(field);
  }
  $("weights").replaceChildren();
  weightKeys.forEach((k,i)=>{const l=node("label",dims[i]),n=node("input");n.name=k;n.value=s.weights[k];n.type="number";n.required=true;n.min=0;n.max=100;n.step="0.01";l.append(n);$("weights").append(l);});
  const opts=[...(state.research.trends||[]),...(state.research.universe?.topics||[]),...(state.research.archive?.companies||[])];
  $("categories").replaceChildren(...[...new Set(opts.map(v=>v.category).filter(Boolean))].map(v=>new Option(v,v)));
  $("error").textContent="";trial();$("settings").showModal();
}
const weights=()=>Object.fromEntries(weightKeys.map(k=>[k,Number($("setup").elements[k].value)]));
function trial(){
  const w=weights(),target=$("trial");
  try{
    const valid=(state.research.companies||[]).filter(x=>x.status==="active"&&x.symbol);
    const result=ResearchRank.preview(valid.map(x=>({instrument_id:x.symbol,membership:x.start?"start":"regular",scores:x.scores})),w);
    target.replaceChildren(p("合计 100% · 原有分项不变，以下为改权预览。"));
    if(!sameStudyGroup($("setup"),state.selection))target.append(p("当前分组已改变。待新组的分项和资格核实后再排名。下方试阅区间仅用于参考。","note"));
    else if(result.ranked.length)target.append(table(["代码","名次","分数"],result.ranked.map(x=>[x.instrument_id,x.rank,num(x.total)])));
    else target.append(p("未满分项的公司暂不参与排名。"));
    currentTrial(state.research,Date.now(),lastSeen);
    const arch=state.research.archive;
    const archived=arch&&Date.parse(arch.valid_until)>Date.now()?arch.companies||[]:[];
    if(archived.length)target.append(table(["试阅公司","可评分权重","分数区间"],archived.map(x=>{const y=ResearchRank.trial(x.scores,w);return [x.symbol,y.covered+"%",y.interval?.map(v=>num(v)).join(" – ")||"—"]})));
    return true;
  }catch{target.replaceChildren(p("六项权重须合计 100%，当前合计 "+num(Object.values(w).reduce((x,y)=>x+y,0))+"%。","warn"));return false;}
}
async function post(path,body,extraHeaders={},token=state.token){
  const reply=await fetch(path,{method:"POST",headers:{"Content-Type":"application/json","X-Desk-Token":token,...extraHeaders},body:JSON.stringify(body),signal:path==="/api/refresh"?AbortSignal.timeout(25000):undefined});
  if(!reply.ok)throw Error(reply.status===409?"SELECTION_CHANGED":"请求未通过检查");return reply.json();
}
// One writer per desk tab. The server compares the previous durable selection
// as well, so a delayed request cannot replace a newer choice after a refresh.
let selectionTail=Promise.resolve(),selectionIntent=0;
function saveSelection(data){
  const form=$("setup"),base=form.editBase,intent=++selectionIntent;
  const write=selectionTail.then(async()=>{
    if(intent!==selectionIntent||form.editBase!==base)return null;
    if(!base||mode||state?.token!==base.owner||editRevision()!==base.revision||
        JSON.stringify(state.selection)!==base.selection)throw Error("SELECTION_CHANGED");
    const headers=base.revision?{"X-Selection-Revision":base.revision}:{};
    const reply=await post("/api/selection",data,headers,base.owner);
    if(form.editBase!==base||state?.token!==base.owner||mode)return null;
    // Only this same dialog's acknowledged write may advance its own pending second edit.
    if(reply.selection_revision&&editRevision()===base.revision){
      base.revision=state["selection_revision" in state?"selection_revision":"edit_revision"]=reply.selection_revision;
      base.selection=JSON.stringify(reply.settings);
      state.selection=reply.settings;
    }
    return intent===selectionIntent?reply:null;
  });
  selectionTail=write.catch(()=>null);
  return write;
}
$("setup").onsubmit=async e=>{
  e.preventDefault();if(!trial())return;
  const f=new FormData(e.target),symbol=k=>f.get(k).trim().toUpperCase();
  try{
    const extra=expertValues(f);
    const saved=await saveSelection({...extra,symbol:symbol("symbol"),market:symbol("market"),sector:symbol("sector"),category:f.get("category").trim(),
      peers:symbol("peers").split(/[,，\s]+/).filter(Boolean),minutes:+f.get("minutes"),weeks:+f.get("weeks"),weights:weights(),
      daily:{...(extra.daily||{}),cohort_days:+f.get("cohort")}});
    if(!saved)return;
    $("settings").close();day="";slot="";trackRefresh(saved,"已保存。选股和权重将用于下一次准备，已锁定的版本不变。");
  }catch(error){if(error.message==="SELECTION_CHANGED"){$("error").textContent="选股或工作台版本已变化，未覆盖。请关闭设置，重新读取后再编辑。";reload();return;}$("error").textContent="保存失败。请检查代码是否重复、参数是否在范围内，或重新读取页面。";}
};
$("resetExpert").onclick=()=>{for(const n of $("expert").querySelectorAll("input"))n.value=""};
$("weights").oninput=trial;
$("reset").onclick=()=>{for(const k of weightKeys)$("setup").elements[k].value=state.weights[k];trial()};
$("cancel").onclick=()=>$("settings").close();
$("change").onclick=()=>setup();
function openStudyDialog(symbol=null){
  replayDialog(state,(job,tab)=>{
    mode=job.run;day=tab==="report"?"":job.selectedDay||job.last;slot="";filter="";lane="";
    switchView(tab);
  },symbol);
}
$("openReplay").onclick=()=>openStudyDialog();
$("refresh").onclick=async()=>{
  try{
    if(mode||page==="report"){await reload();return;}
    $("refresh").disabled=true;
    postingRefresh=true;
    if(page==="live"){resetPast();forgetPoint();}
    const receipt=await post("/api/refresh",{});
    postingRefresh=false;
    trackRefresh(receipt,"");
  }catch{postingRefresh=false;$("refresh").disabled=false;message("本机服务不可用。")}
};
// Only the verified response can activate a named study. The URL carries a local
// lookup key and historical cursor, with no company identifiers or credentials.
function studyLocation(search){
  const q=new URLSearchParams(search);
  if(!q.has("study"))return null;
  if([...q.keys()].some(k=>!["study","day","slot"].includes(k)||q.getAll(k).length!==1))return {key:"invalid"};
  const key=q.get("study"), day=q.get("day")||"", slot=q.get("slot")||"";
  if(!/^[0-9a-f]{24}$/.test(key)||q.has("day")&&!/^\d{4}-\d\d-\d\d$/.test(day)||
    q.has("slot")&&(!day||!/^(0|[1-9]\d{0,2})$/.test(slot)))return {key:"invalid"};
  return {key,day,slot};
}
function latestStudies(entries){
  // Inventory order breaks ties on the same end date, newest saved first.
  const picked=new Map();
  for(const item of entries||[]){
    if(!picked.has(item.symbol)||item.last>picked.get(item.symbol).last)picked.set(item.symbol,item);
  }
  return [...picked.values()].sort((a,b)=>a.symbol.localeCompare(b.symbol));
}
function syncStudyAddress(d){
  const url=new URL(location.href);
  if(!d.study_key&&!url.searchParams.has("study")&&(!url.searchParams.has("sample")||page==="live"))return;
  url.search="";
  if(d.study_key){
    url.searchParams.set("study",d.study_key);
    if(day||page!=="report")url.searchParams.set("day",day||d.day);
    if(slot!==""&&page==="live")url.searchParams.set("slot",slot);
  }
  history.replaceState({desk:true},"",url.href);
  deskSearch=url.search;
}
function studySelect(d){
  const choice=$("studySymbol"),list=latestStudies(d.studies);
  choice.hidden=!list.length;
  if(!list.length)return;
  selectOptions(choice,[["","按股票查回放"],...list.map(x=>[x.symbol,"最新 · "+x.symbol+(x.daily_only?" · 仅日线":x.bar_study?" · 分钟模拟":"")])],
    list.find(x=>x.run===mode)?.symbol||"");
  choice.onchange=()=>{
    const item=list.find(x=>x.symbol===choice.value);
    if(!item)return;
    const span=(Date.parse(item.last)-Date.parse(day))/86400000;
    mode=item.run;day=span>=0&&span<14?day:item.last;filter="";lane="";
    switchView(["report","day","live"].includes(page)?page:"day");
  };
}
function switchView(tab){
  openingStudy=null;
  if(tab&&location.hash!=="#"+tab){
    // One navigation owns this read. A hashchange plus an explicit reload
    // would start two identical reads and discard the first valid response.
    const dest=new URL(location.href);
    dest.hash=tab;
    dest.search="";
    history.pushState({desk:true},"",dest.href);
    deskSearch=dest.search;
  }
  $("studySymbol").hidden=true;
  clearTimeout(expiryTimer);
  screen(empty("正在读取所选日期和版本…"));
  $("health").textContent="重新核验"; $("time").textContent="—";
  $("change").hidden=true;$("openReplay").hidden=true;
  $("categories").replaceChildren();$("trial").replaceChildren();
  state=null;slot="";reload();
}
$("environment").onchange=e=>{mode=e.target.value;day="";filter="";lane="";switchView()};
$("day").onchange=e=>{day=e.target.value;switchView()};
function beforeSelection(d,poll){
  clearTimeout(expiryTimer);
  const localResearch=!mode&&d.mode==="local";
  const history=localResearch&&page==="live";
  const reading=history&&!postingRefresh&&!awaitingRefresh;
  if(reading&&poll&&body.firstElementChild?.dataset.unselected&&
      archivedPoint?.node.isConnected&&pastPanel?.isConnected)return;
  const actions=box("buttons",button("设置股票",()=>setup()));
  const start=panel("开始研究",p("先选择关注股票、市场与板块基准，启用本机跟踪。"),actions);
  const out=box("block",start);
  if(history){
    out.dataset.unselected="true";
    if(reading)out.append(historyPoint(null,d.archived_history),historyPanel());
    else out.append(p("正在更新本机资料。完成后重新核对选中的历史原件。","note"));
  }else if(localResearch){
    const archive=node("a","查看历史六分钟结果","sample-link");
    archive.href="#live";
    actions.append(archive);
  }
  screen(out);
}
let nextSlotTimer;
function armNextSlot(d){
  clearTimeout(nextSlotTimer);
  if(mode||d.run||d.mode!=="local"||d.chart?.historical||d.chart?.phase!=="during"||!d.slot_status||
      !["#day","#live"].includes(location.hash)||d.slot_status?.symbol!==d.selection?.symbol)return;
  const slot=d.slot_status,now=Date.now(),due=Date.parse(slot.next_due);
  // Read the same journal as regular refresh. The price cursor never advances this timer.
  const delay=slot.state==="PROCESSING"?550:Number.isFinite(due)?Math.max(150,due-now+180):null;
  if(delay===null)return;
  const ticket=epoch;
  nextSlotTimer=setTimeout(()=>{
    if(ticket===epoch&&!reading&&!mode&&!document.hidden&&!postingRefresh)reload(true);
  },delay);
}
function boardContext(d){
  const symbol=d.selection.symbol,archived=d.mode==="replay";
  const now=d.mode==="local"?Date.now():Date.parse(d.as_of);
  const pending=!archived&&study(d);
  const active=d.activated&&d.card?.target===d.day&&d.card.symbol===symbol?d.card:null;
  const phase=d.chart?.phase??d.market?.phase;
  const card=pending?.card||(archived||phase==="during"||phase==="before"?active:null);
  const label=pending?.label||(archived?"历史先验":active&&card?"当日已锁定":"等待下一版");
  const issue=d.live?.symbol===symbol&&d.live.day===d.day?d.live:null;
  const slot=d.slot_status,m=issue?.prediction,issuedAt=Date.parse(issue?.at);
  const eligible=issue&&(archived||phase==="during"&&
    (d.mode==="fixture"&&issuedAt<=now&&now<Date.parse(m?.expires_at)||d.mode==="local"&&currentLocal(issue,now)));
  const bound=issue&&active&&slot?.state==="ISSUED"&&slot.day===d.day&&slot.symbol===symbol&&
    slot.slot===issue.slot&&m?.slot===issue.slot&&m.day===d.day&&m.card_version===active.version&&
    m.model_version&&m.digest&&(!("issue_ref" in slot)&&!("next_due" in slot)||slot.issue_ref===m.digest)&&
    Date.parse(slot.end)===Date.parse(issue.end)&&Date.parse(m.slot_end)===Date.parse(issue.end)&&
    Date.parse(m.issued_at)===issuedAt&&issuedAt<=Date.parse(d.as_of)&&
    Date.parse(m.horizon_end)===Date.parse(issue.end)+360000;
  const prediction=eligible&&bound&&m.status!=="NO_PREDICTION"?currentCost(issue,d.mode==="local",now):null;
  const issueReasons=[...(issue?.prediction?.gaps||[]),...(d.day_gaps||[])];
  const stopped=issue&&(issue.prediction?.status==="NO_PREDICTION"||d.slot_status?.state==="STOPPED");
  const reason=d.active_settings?.symbol&&d.active_settings.symbol!==symbol?"选股已切换，等待下一次准备。当前标的尚未签发。":
    d.price_study?"本次仅回放日线。":
    !archived&&phase==="closed"?"今日休市。":
    !archived&&phase==="after"?"已收盘，过往时格请在历史区查看。":
    !archived&&phase==="before"?"盘前准备，等待常规交易开始。":
    slot?.state==="PROCESSING"?"正在核对本格签发回执。":
    slot?.state==="MISSED"?"本格停报 · 已错过签发时间，不补发。":
    slot?.state==="FAULT"?"本格停报 · 计算失败，请查看运行记录。":
    slot?.state==="NO_RECEIPT"?"本格停报 · 未收到签发回执。":
    slot?.state==="FIRST_SLOT"?"等待首个时格闭合并完成核验。":
    stopped?"本格停报 · "+([...new Set(issueReasons)].slice(0,3).map(tr).join(" · ")||"尚无合格预测。"):
    issue&&!eligible?"上一格已失效，等待下一次合格签发。":
    issue&&!bound?"本格停报 · 时格、先验或模型版本不符。":
    issueReasons.length?"本格停报 · "+[...new Set(issueReasons)].slice(0,3).map(tr).join(" · "):
    phase==="closed"?"今日休市。":phase==="after"?"已收盘，过往时格请在历史区查看。":
    active&&card?"日卡已锁定，等待合格的闭合分钟行情。":"等待日卡和已闭合行情。";
  return {symbol,card,label,trial:separateDayTrial(d,card),prediction,issue:issue?.end,modelAt:issue?.at,page,reason,
    authority:archived?"历史模拟":d.mode==="fixture"?"隔离测试":"本机研究"};
}
function showBoard(d){
  if(typeof PriceBoard==="undefined")return;
  if(!["day","live"].includes(page)||!d.selection||!d.chart||d.chart.error){PriceBoard.hide();return;}
  const ctx=boardContext(d);
  PriceBoard.show(d,ctx);
}
function render(poll=false){
  const d=state;
  if(!location.hash&&!location.search&&!mode&&d.mode==="local"&&d.selection&&d.chart&&!d.chart.error){
    history.replaceState(history.state,"","#live");
  }
  page=location.hash.slice(1);
  if(!["research","day","live","report","log"].includes(page))page="research";
  ownerNotice(d);
  if(page!=="live"||mode||d.mode!=="local"){resetPast();forgetPoint(true);}
  progressRefresh(d);
  document.querySelectorAll("nav a").forEach(a=>{if(a.hash==="#"+page)a.setAttribute("aria-current","page");else a.removeAttribute("aria-current")});
  $("health").textContent=tr(d.service.status)||"已连接";
  $("mode").textContent=(d.bar_study||page==="report"&&d.report?.initialization?.bar_study)?"历史 K 线模拟":page==="report"?"隔离回放":tr(d.mode);
  $("time").textContent=local(page==="report"&&d.report?d.report.as_of:d.as_of)+" ET";
  studySelect(d);
  const titles=new Map((d.studies||[]).map(x=>[x.run,x.symbol+(x.daily_only?" · 仅日线":x.bar_study?" · 分钟模拟":"")+" · "+x.last+" · "+x.run.slice(-6)]));
  const runs=(d.runs||[]).map(run=>[run,titles.get(run)||"回放 · "+run]);
  const noDefault=page==="report"&&!d.report&&runs.length>0;
  const opts=page!=="report"?[["","本机研究"],...runs]:noDefault?[["","选择已保存的回放"],...runs]:runs;
  selectOptions($("environment"),opts,mode||(page==="report"?d.report?.run:""));
  $("environment").hidden=page==="report"&&runs.length<2&&!noDefault;
  $("openReplay").hidden=!d.replay_available;
  $("change").hidden=Boolean(mode)||page==="report";
  $("day").hidden=!mode||!["live","day","research"].includes(page);
  selectOptions($("day"),d.days.map(k=>[k,k]),d.day);
  const pinned=!mode&&page==="live"&&d.mode==="local"&&sampleLocation(location.search);
  if(pinned){
    clearTimeout(expiryTimer);
    resetPast();
    $("mode").textContent="历史复盘";
    $("change").hidden=true;
    const group=historyPoint(pinned);
    if(body.firstElementChild!==group)screen(group);
    return;
  }
  const independent=page==="log"&&(hasNotifications(d)||hasNetwork(d))||
    !mode&&["research","log"].includes(page)&&d.owner_flow&&globalThis.OwnerFlow;
  if(!d.selection&&page!=="report"&&!independent){beforeSelection(d,poll);return;}
  const mismatch=d.active_settings&&d.selection&&d.active_settings.symbol!==d.selection.symbol;
  if(mismatch&&["live","day"].includes(page)){
    body.replaceChildren(panel(d.selection.symbol+" · 等待下一次准备",p("选股已切换。盘前锁定的其他标的预测仅保留在历史区，不与当前行情并列。")));
  }else if(page==="live")live(d,poll);
  else ({research,day:daily,report:assessment,log:logPage})[page](d);
  showBoard(d);
  if(page!=="report"&&mode)barNotice(d.bar_study||d.report?.initialization?.bar_study);
  clearTimeout(expiryTimer);
  const deadlines=[["day","research","live"].includes(page)&&!mode?d.market?.refresh_at:null,["live","day"].includes(page)&&d.live?.valid?d.live.prediction.expires_at:null,
    d.owner_flow?.expires_at,d.owner_flow?.census_expires_at,
    ...(d.prior_drafts||[]).map(x=>x.valid_until),
    d.research?.archive?.valid_until,...(d.research?.old_changes||[]).map(x=>x.valid_until),
    page==="live"?d.approved?.live?.expires_at:null,
    page==="live"?d.approved?.live?.cost_proof?.valid_until:null,
    ["day","live"].includes(page)?d.live?.quality?.cost_receipt?.valid_until:null,
    page==="day"||page==="live"?d.approved?.daily?.valid_until:null];
  const deadline=deadlines.filter(t=>Date.parse(t)>Date.now()).sort((a,b)=>Date.parse(a)-Date.parse(b))[0];
  if(deadline&&Date.parse(deadline)>Date.now()){
    expiryTimer=setTimeout(()=>{
      refreshTrial();if($("settings").open)trial();
      if(!mode&&d.mode==="local"&&d===state&&d.live?.valid&&
        [d.live.prediction?.expires_at,d.live.quality?.cost_receipt?.valid_until].includes(deadline)&&dayFresh(d,Date.now())){
        showBoard(d);
        if(page==="live")body.replaceChildren(empty("正在核对当前时格…"));
        if(!reading)reload(true);
      }else{screen(empty("正在核对时效…"));reload();}
    },Math.min(2147483600,Date.parse(deadline)-Date.now()+10));
  }
}
function currentLog(d){
  return !mode&&d.mode==="local"&&d.view==="current"&&!("run" in d)&&!d.report;
}
function hasNetwork(d){
  return currentLog(d)&&d.service?.network!==undefined;
}
function hasNotifications(d){
  return currentLog(d)&&d.notifications!==undefined;
}
function retryDay(id,delay){
  const entry=location.hash;
  if(mode||!["","#day","#research","#news","#live"].includes(entry))return;
  setTimeout(()=>{
    if(id===epoch&&!mode&&location.hash===entry)reload();
  },delay);
}
async function soleStudy(d){
  if(d.report||d.report_error||!d.archived_default&&d.runs?.length!==1)return;
  // The report page may have one verified study with no default pointer.
  // Resolve it by name only for this view and keep the home page unchanged.
  const run=d.archived_default?null:d.runs[0];
  try{
    const response=await fetch("/api/desk?"+new URLSearchParams(run?{run}:{view:"report"}),{cache:"no-store",signal:AbortSignal.timeout(145000)});
    if(!response.ok)throw Error();
    const study=(await response.json()).report;
    if(!study||(run?study.run!==run:!d.runs.includes(study.run)||study.initialization?.bar_study))throw Error();
    d.report=study;
  }catch{ d.report_error="REPORT_UNVERIFIED"; }
}
async function reload(quietDay=false){
  if(archivedPoint){
    if(mode||location.hash!=="#live")forgetPoint(true);
    else pointCurrent(Date.now());
  }
  if(pastPanel){
    if(mode||location.hash!=="#live")resetPast();
    else pastCurrent(Date.now());
  }
  if(!quietDay){globalThis.AgentFlow?.begin(!state||!!openingStudy);ownerNotice(null);}
  if(!quietDay&&typeof PriceBoard!=="undefined")PriceBoard.hide();
  let id=++epoch,params=new URLSearchParams();
  reading=id;
  const opening=openingStudy;
  if(opening){
    params.set("study",opening.key);
    day=opening.day||"";slot=location.hash==="#live"?opening.slot||"":"";
  }else if(mode)params.set("run",mode);
  if(location.hash!=="#report"){
    if(day)params.set("day",day);
    if(slot!=="")params.set("slot",slot);
  }
  const current=!opening&&!mode&&!params.size&&!["#day","#report"].includes(location.hash);
  try{
    let endpoint=null;
    if(current){
      // An existing worker can still serve the newly installed browser files.
      const status=await fetch("/api/status",{cache:"no-store",signal:AbortSignal.timeout(3500)});
      if(!status.ok)throw Error("status");
      endpoint=await status.json();
      if(id!==epoch)return;
      if(endpoint.service!=="trading-research"||!["local","fixture"].includes(endpoint.mode)||
        !/^[a-f0-9]{64}$/.test(endpoint.token)||typeof endpoint.workspace!=="string"||!endpoint.workspace||
        ("current_view" in endpoint&&endpoint.current_view!==true))throw Error("service");
      if(endpoint.current_view===true)params.set("view","current");
    }
    if((mode||opening)&&!quietDay){
      $("health").textContent="读取回放…";
      screen(empty("正在核对所选回放。已归档的账本会从私有存档临时取回。"));
    }
    const quoteTicket=globalThis.DayTape?.begin();
    const livePanel=current&&endpoint?.current_view===true&&location.hash==="#live"&&!location.search;
    let r=await fetch("/api/desk?"+params.toString(),{
      cache:"no-store",headers:livePanel?{"X-Desk-Panel":"live"}:{},
      signal:AbortSignal.timeout(mode||opening?145000:endpoint?.current_view?10000:25000)
    });
    if(!r.ok)throw Error("read");const d=await r.json();if(id!==epoch)return;
    if(livePanel&&location.hash!=="#live")return;
    if("panel" in d&&(!livePanel||d.panel!=="live"))throw Error("panel");
    globalThis.DayTape?.bind(d.chart,quoteTicket);
    if(!mode&&!opening&&(d.run||!["local","fixture"].includes(d.mode)))throw Error("cursor");
    if(current){
      if(d.mode!==endpoint.mode||d.token!==endpoint.token||d.service?.workspace!==endpoint.workspace||
        d.service?.current_view!==endpoint.current_view||"run" in d||!d.research||typeof d.research!=="object"||Array.isArray(d.research))
        throw Error("workspace");
      if(endpoint.current_view===true){
        if(d.view!=="current"||d.report!==null)throw Error("current");
      }else{
        d.report=null;d.report_error=null;
      }
    }
    if(opening){
      if(d.study_key!==opening.key||!d.run||d.mode!=="replay"||
        day&&(!d.study_range||d.study_range[0]>day||d.study_range[1]<day))throw Error("study");
      mode=d.run;openingStudy=null;filter="";lane="";
    }
    if(mode&&(d.mode!=="replay"||d.run!==mode))throw Error("run");
    // A selected run can open at its own default date. Reuse exactly
    // what the user sees, including before the first bookmark refresh.
    if(mode&&location.hash!=="#report")day=d.day;
    if(!mode&&location.hash==="#report"){
      await soleStudy(d);
      if(id!==epoch)return;
    }
    if(!mode&&["","#day","#research","#news","#live"].includes(location.hash)&&!dayFresh(d,Date.now())){
      globalThis.AgentFlow?.unavailable("状态已过期");
      ownerNotice(null);
      screen(empty("当日资料已过时，等待本机时钟与版本重新对齐。"));
      $("health").textContent="重新核验";
      retryDay(id,1000);
      return;
    }
    const unchanged=quietDay===true&&["day","research"].includes(page)&&state&&$("health").textContent===(tr(d.service.status)||"已连接")&&dayFresh(state,Date.now())&&frontVersion(state)===frontVersion(d);
    if(globalThis.AgentFlow){
      if(location.hash==="#report"||(!mode&&location.hash==="#live"&&d.mode==="local"&&sampleLocation(location.search)))AgentFlow.begin(true);
      else AgentFlow.show(d,!d.run&&!params.has("day")&&!params.has("slot"));
    }
    state=d;refreshTrial();if($("settings").open)trial();
    if(unchanged){
      $("time").textContent=local(d.as_of)+" ET";
      if(typeof PriceBoard!=="undefined")showBoard(d);
      armNextSlot(d);
      return;
    }
    message();render(quietDay===true&&page==="live");armNextSlot(d);syncStudyAddress(d);
  }catch(err){
    if(id!==epoch)return;
    globalThis.AgentFlow?.unavailable();
    ownerNotice(null);
    resetPast();forgetPoint();$("refresh").disabled=false;
    if(state)currentTrial(state.research,0,1);
    $("categories").replaceChildren();$("trial").replaceChildren();
    $("health").textContent="读取失败";
    screen(box("",empty(mode||openingStudy?"该回放暂时未能核验，请检查运行目录或选择另一份回放。":"暂时无法显示已核记录。请检查本机服务后重新读取。"),
      button(mode||openingStudy?"重读此回放":"重新读取",()=>reload()),
      button("回到本机研究",()=>{openingStudy=null;mode="";day="";slot="";switchView("log")})));
    console.warn("desk",err.name);
    if(!openingStudy&&!mode)retryDay(id,5000);
  }finally{if(id===reading)reading=0;}
}
window.addEventListener("popstate",e=>{
  // The original local page can have a null history state. A query change
  // still changes workspaces even when the browser emits no hashchange.
  if(!e.state?.desk&&location.search===deskSearch)return;
  if(location.search!==deskSearch)forgetPoint(true);
  deskSearch=location.search;
  openingStudy=studyLocation(deskSearch);mode="";day="";slot="";filter="";lane="";
  state=null;screen(empty("正在重新读取当前页面…"));
  reload();
});
window.addEventListener("hashchange",()=>{slot="";reload()});
// A full navigation aborts outgoing fetches. Retire their request ids
// before an abort can mark the departing workspace as unavailable.
window.addEventListener("pagehide",()=>{clearTimeout(nextSlotTimer);epoch++;reading=0;clearTimeout(expiryTimer);clearTimeout(updateTimer)});
window.addEventListener("pageshow",e=>{if(e.persisted){refreshTrial();resetPast();forgetPoint();screen(empty("正在重新核验资料…"));reload();}});
document.addEventListener("visibilitychange",()=>{if(checkClock())return;if(!document.hidden&&!mode&&page==="research"&&!reading&&!$("settings").open)reload(true);else if(!document.hidden&&!mode&&["live","day"].includes(page)){resetPast();forgetPoint();screen(empty("正在重新核验时段和版本…"));reload();}});
setInterval(()=>{
  if(checkClock())return;
  if(pastPanel)pastCurrent(Date.now());
  if(archivedPoint)pointCurrent(Date.now());
  if(reading)return;
  // Refresh real provider activity before its short lease expires, including off-hours.
  const activeAgent=state?.agent_flow?.expires_at || state?.service?.subscription;
  if(!document.hidden&&!mode&&page==="research"&&!$("refresh").disabled&&!$("settings").open){
    if(!state||activeAgent||Date.now()-Date.parse(state.as_of)>30000||["重新核验","读取失败"].includes($("health").textContent))reload(true);
  }else if(!document.hidden&&!mode&&page==="day"&&!$("refresh").disabled){
    if(activeAgent||state?.chart?.phase==="during"||state?.prior_drafts?.length||state?.market?.phase==="before"||Date.now()-Date.parse(state?.as_of)>30000||["重新核验","读取失败"].includes($("health").textContent))reload(true);
  }else if(!$("settings").open&&!document.hidden&&!mode&&!$("refresh").disabled&&["live","log"].includes(page))reload(page==="live");
},5000);
reload();
