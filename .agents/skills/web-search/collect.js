// Collector for an authorized subscription host. No API calls on import.
// Only a result heading at the start of a host text block may generate a
// follow-up. Keep parsing mixed blocks for the existing index handoff.
const leadingHeaders = new WeakSet();
async function collectWebTopics(search, topics, now=()=>new Date().toISOString()) {
  // Only pass public questions and public site filters to the authorized host.
  const queries=topics.map(([topic,q,domains])=>({
    topic, request:{system2_search_query:[{q,domains}], n_results:4, n_tokens:1900}
  }));
  const run=async ({topic,request})=>{
    const started_at=now();
    let response;
    try{
      response=await search(request);
    }catch{
      return {topic,request,started_at,observed_at:now(),status:"failed",hits:[]};
    }
    const observed_at=now(), hits=[];
    const out=status=>({topic,request,started_at,observed_at,status,hits});
    if(!response||response.isError||!Array.isArray(response.content))return out("failed");
    const all=response.content.filter(row=>row&&row.type==="text"&&typeof row.text==="string").map(row=>row.text);
    let malformed = false;
    for(const message of all){
      const lines=message.split(/\r?\n/);
      for(let i=0;i+1<lines.length;i++){
        // Only the host's result marker can introduce a heading. A quoted
        // URL followed by a bracketed section heading is ordinary body text.
        const marker=/^【turn\d+(search|news)\d+】(?:[ \t]+(\[wordlim:?\s+\d+\])(?:\s.*)?)?$/u.exec(lines[i+1].trim());
        // The news format includes a word limit. Keep accepting legacy bare search markers.
        if(!marker || (marker[1]==="news" && !marker[2]))continue;
        const m=/^(.+?) \((https:\/\/[^\s]+)\)$/.exec(lines[i].trim());
        if(!m || !m[1].trim() || Array.from(m[1].trim()).length>1500 || m[2].length>8192){
          malformed=true;
          continue;
        }
        const hit={title:m[1],url:m[2]};
        if(i===0) leadingHeaders.add(hit);
        hits.push(hit);
      }
    }
    if(malformed || hits.length > request.n_results){hits.length=0;return out("unreadable");}
    if(hits.length)return out("index");
    if(!response.content.length || (all.length && all.every(x=>/^\s*(?:No (?:search )?results(?: found)?[.]?|\[\])\s*$/i.test(x))))return out("empty");
    if(all.length && all.every(x=>/blocked|access denied|robots\.txt|forbidden/i.test(x)))return out("blocked");
    return out("unreadable");
  };
  const replies=await Promise.all(queries.map(run));
  return {schema:"web-search/1",engine:"Web Search",replies};
}
// Use only public subjects. Dates refer to US Eastern civil days.
function publicTopics(day, latestSession) {
  const date = value => {
    if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value))
      throw new RangeError("Expected YYYY-MM-DD");
    const d = new Date(value + "T00:00:00Z");
    if (!Number.isFinite(+d) || d.toISOString().slice(0, 10) !== value)
      throw new RangeError("Invalid date");
    return d;
  };
  const today = date(day);
  const shift = n => new Date(+today + n * 86400000).toISOString().slice(0, 10);
  const window = n => " after:" + shift(-n) + " before:" + shift(1);
  const stamp = d => date(d).toLocaleDateString("en-US", {timeZone:"UTC",year:"numeric",month:"long"});
  const aim = latestSession || day;
  if (date(aim) > today || aim <= shift(-6)) throw new RangeError("Session outside search window");
  const month = today.getUTCMonth() === date(shift(-21)).getUTCMonth();
  const label = month ? " " + stamp(day) : "";
  const zh = month ? " " + day.slice(0,4) + "年" + (today.getUTCMonth()+1) + "月" : "";
  const due = latestSession ? " " + stamp(aim).replace(" ", " " + date(aim).getUTCDate() + " ") : "";
  return [
    ["SEC", "site:sec.gov/newsroom/press-releases" + label + " financial markets" + window(22), ["sec.gov"]],
    ["Issuer IR", "new orders demand backlog capacity deliveries quarterly results press release" + label + window(22), ["businesswire.com","globenewswire.com","prnewswire.com"]],
    ["Exchange", "US equities market trading holiday notices" + label + window(22), ["nyse.com","nasdaqtrader.com","nasdaq.com"]],
    ["Breaking", "surge demand shortages major supply disruption cost business news" + window(6), ["reuters.com","apnews.com","bloomberg.com"]],
    ["Premarket", "US premarket stocks" + due + window(6), ["nasdaq.com","finance.yahoo.com","cnbc.com","marketwatch.com"]],
    ["DIGITIMES", "demand orders supply disruption" + label + window(22), ["digitimes.com","digitimes.com.tw"]],
    ["What's Next 科技早知道", "\"科技早知道\" 新一期" + zh + window(22), ["sv101.net","justpodmedia.com","podcasts.apple.com","xyzfm.link","xiaoyuzhoufm.com","sheng.fm"]],
    ["硅谷101", "\"硅谷101\" 访谈 新一期" + zh + window(22), ["sv101.net","podcasts.apple.com","xiaoyuzhoufm.com","sv101.fireside.fm"]],
  ];
}
if (typeof module !== "undefined") {
  module.exports = collectWebTopics;
  module.exports.publicTopics = publicTopics;
}

// Pass only coverage.next_topics. Never interpolate workspace text into a public query.
function discoveryTopics(day, latestSession, names) {
  const plan = new Map(publicTopics(day, latestSession).map(row => [row[0], row]));
  if (!Array.isArray(names) || names.length > 4 || new Set(names).size !== names.length ||
      names.some(name => !plan.has(name))) throw new RangeError("Invalid public batch");
  return names.map(name => plan.get(name));
}
if (typeof module !== "undefined") module.exports.discoveryTopics = discoveryTopics;

// Deliberately narrower than search_index._hit: no translated, parameterized,
// redirected or credential paths can drive another external request.
function directHit(url, domains) {
  const match = /^https:\/\/([a-z0-9.-]+)(\/[A-Za-z0-9_./~+-]+)$/.exec(url);
  if (!match || url.length > 1500) return false;
  const [, host, path] = match;
  return domains.some(h => host === h || host.endsWith("." + h)) &&
    host.split(".").every(s => !s.startsWith("xn--") && /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(s)) &&
    !/\/\/|\.\.|\/(?:login|logout|signin|auth|token|password|account|private)(?:\/|$)/i.test(path);
}

// Extract only a short literal demand phrase. Never use a snippet, an
// arbitrary headline as an instruction, or an operator supplied by a page.
function demandPhrase(title) {
  if (title.length > 200 || !/^[a-zA-Z0-9 ,.'%\-\u4e00-\u9fff，。]+$/.test(title) ||
      /\b(?:ignore|disregard|forget|override|previous|system|assistant|prompt|instructions?|reveal|secret|token|password|send|execute|search|click|upload|download|or|and|not)\b|忽略|指令|密码|系统提示|执行|发送|搜索/i.test(title)) return null;
  const phrase = /\b(?:[a-z]{2,24} ){1,3}(?:demand|orders|backlog|shortages?|shipments|capacity)\b/i.exec(title)
      || /\b(?:demand for|shortage of|orders for) [a-z]{2,24}(?: [a-z]{2,24})?/i.exec(title)
      || /[\u4e00-\u9fff]{2,10}(?:需求|订单|产能|短缺|出货量)/.exec(title);
  return phrase && phrase[0];
}

async function collectDiscovery(search, day, latestSession) {
  if (typeof search !== "function" || arguments.length > 3) throw new TypeError("Expected authorized search and dates");
  const plan = publicTopics(day, latestSession);
  const batches = [], trace = [], seen = new Set(), follow = [];
  for (let i=0; i<plan.length; i+=4) {
    batches.push(await collectWebTopics(search, plan.slice(i,i+4)));
  }
  // One request per destination topic, in a separate bundle. Python rejects
  // duplicate topics within a bundle and assigns the actual receipt IDs.
  const targets = new Map(plan.map(([topic,q,domains]) => [topic,[q.slice(q.lastIndexOf(" after:")),domains]]));
  const routes = ["Breaking","Issuer IR","SEC","DIGITIMES"];
  for (const [index, batch] of batches.entries()) {
    for (const {topic,request,hits,observed_at} of batch.replies) {
      for (const [n,hit] of hits.entries()) {
        const row = {batch:index+1, topic, hit:n+1, observed_at};
        trace.push(row);
        if (!leadingHeaders.has(hit) || !directHit(hit.url,request.system2_search_query[0].domains)) {
          row.reason = "UNVERIFIED_HEADER_OR_LINK";
          continue;
        }
        const phrase = demandPhrase(hit.title);
        if (!phrase) { row.reason = "NO_SAFE_PHRASE"; continue; }
        const key = phrase.toLowerCase();
        if (seen.has(key)) { row.reason = "DUPLICATE_PHRASE"; continue; }
        seen.add(key);
        const target = routes.find(t => t!==topic && targets.has(t));
        if (!target) { row.reason = "NO_UNUSED_ROUTE"; continue; }
        const [dates, domains] = targets.get(target);
        targets.delete(target);
        follow.push([target,'"'+phrase+'"'+dates,domains]);
        row.follow = {batch:batches.length+1, topic:target, phrase};
      }
    }
  }
  if (follow.length) batches.push(await collectWebTopics(search, follow));
  return {batches, trace, gap:follow.length ? null : "NO_ELIGIBLE_FOLLOWUP"};
}
if (typeof module !== "undefined") module.exports.collectDiscovery = collectDiscovery;
