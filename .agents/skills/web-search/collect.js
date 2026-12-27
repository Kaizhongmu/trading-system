// Collector for an authorized subscription host. No API calls on import.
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
        hits.push({title:m[1],url:m[2]});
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
    ["Issuer IR", "AI infrastructure power data centers company press release" + label + window(22), ["investor.nvidia.com","news.microsoft.com","ir.amd.com","investor.tsmc.com","investor.broadcom.com"]],
    ["Exchange", "US equities market trading holiday notices" + label + window(22), ["nyse.com","nasdaqtrader.com","nasdaq.com"]],
    ["Breaking", "US technology breaking news artificial intelligence" + window(6), ["reuters.com","apnews.com","bloomberg.com"]],
    ["Premarket", "US premarket stocks" + due + window(6), ["nasdaq.com","finance.yahoo.com","cnbc.com","marketwatch.com"]],
    ["DIGITIMES", "AI semiconductor chips memory" + label + window(22), ["digitimes.com","digitimes.com.tw"]],
    ["What's Next 科技早知道", "\"科技早知道\" AI" + zh + window(22), ["sv101.net","justpodmedia.com","podcasts.apple.com","xyzfm.link","xiaoyuzhoufm.com","sheng.fm"]],
    ["硅谷101", "\"硅谷101\" 人工智能 新一期" + zh + window(22), ["sv101.net","podcasts.apple.com","xiaoyuzhoufm.com","sv101.fireside.fm"]],
  ];
}
if (typeof module !== "undefined") {
  module.exports = collectWebTopics;
  module.exports.publicTopics = publicTopics;
}
