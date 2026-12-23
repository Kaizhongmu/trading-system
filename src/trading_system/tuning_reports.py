"""Pages for the two sealed, separate parameter experiments. Never access new results here."""
from html import escape
from math import fsum, sqrt
from statistics import fmean

from . import replay_reports as ui
from .intraday_tuning import comparison, PAIRINGS
from .core import canonical, check, decode, digest
from .shadow_exchange import private_dir, private_read


INTRO = ("用每个已结束的两分钟收益调整随后六分钟的风险。每晚只纳入成熟且整日有完整行情的误差，"
         "在第二个后续交易日生效。观察期与真实前瞻日分账。所有时点按纽约时间。")
LIMITS = ("只检验市场中间报价。缺同期新闻版本、个股和板块，不给市场自身设 β 对照。"
          "h、g、因子晋级与淘汰均无变动。未验证交易成本和真实订单流，不能用于交易。")


def hac(rows, contrast="joint_vs_current", lag=5):
    """Equal-weight observed days. Bartlett weights use actual session distance across gaps."""
    a,b = PAIRINGS[contrast]
    pairs = {i:(r["side"][a]["log_sum"]-r["side"][b]["log_sum"])/r["n"]
             for i,r in enumerate(rows) if r["n"]}
    return hac_pairs(pairs,lag)


def hac_pairs(pairs,lag=5):
    """Keys are intact calendar positions, including gaps between scored pairs."""
    n = len(pairs)
    if n<=lag:
        return None
    mu = fmean(pairs.values())
    z = {i:v-mu for i,v in pairs.items()}
    lrv = fsum(v*v for v in z.values())
    for k in range(1,lag+1):
        lrv += 2*(1.-k/(lag+1))*fsum(v*z.get(i-k,0.) for i,v in z.items())
    return mu*n/sqrt(lrv) if lrv>0 else None


def _slot(summary, k):
    if not summary:
        return "—"
    return ui.fmt(summary["differences"][k]["mean"],6,signed=True)


def _stats(s):
    if not s:
        return "<section>积累可用历史中。无评分分母的交易日不计胜负。</section>"
    names = (("current","原方案"),("scale","仅调波动"),("shrink","仅收缩均值"),("joint","组合"),
             ("matched","同尺度零"),("zero","原零"),("unpooled","不收缩波动"),("fast","较快更新"),("slow","较慢更新"))
    lines = []
    for key,title in names:
        v = s["side"][key]
        lines.append([title,ui.fmt(v["log_score"],6),ui.fmt(v["mae_bps"],5),ui.fmt(v["rmse_bps"],5),
                      ui.fmt(v["qlike"],6),ui.pct(v["hits"],v["votes"]),v["votes"]])
    bands = []
    for key,title in (("current","原方案"),("joint","组合")):
        b = s["calibration"][key]
        bands.append([title,b["n"],*[ui.fmt(100*b[k],2)+"%" if b[k] is not None else "—" for k in ("h80","h90")],
                      ui.fmt(b["w80"]),ui.fmt(b["w90"])])
    return ('<section><h2>预测与对照</h2><p>对数分越高越好。QLIKE 为零均值二阶矩损失，省略共同常数，越低越好。'
            '按日等权比较，绝对误差和均方根误差按已核格计算。方向分母排除预测或实现为零的格。</p>'
            +ui.table(["方案","对数分","MAE · bp","RMSE · bp","QLIKE","方向命中","方向分母"],lines)
            +'<h3>同格自适应区间</h3>'
            +ui.table(["方案","共同格数","80% 覆盖","90% 覆盖","80% 宽度 · bp","90% 宽度 · bp"],bands)+'</section>')


def _chart(seg):
    dates = [r["day"] for r in seg]
    days = [comparison([r],test=False) for r in seg]
    def values(group,k,name,pct=False):
        return [(s[group][k][name]*(100 if pct else 1) if s and s[group][k][name] is not None else None)
                for s in days]
    def tracks(field):
        return [(title,values("side",key,field)) for key,title in
                (("current","原方案"),("joint","组合"),("zero","原零"))]
    return ('<section><h2>逐日曲线</h2><div class="plots">'+
        ui.chart("日平均对数分 · nat",dates,tracks("log_score"))+
        ui.chart("绝对误差均值 · bp",dates,tracks("mae_bps"))+
        ui.chart("组合减对照 · nat",dates,[(title,values("differences",key,"mean"))
                 for key,title in (("joint_vs_current","原方案"),("joint_vs_zero","原零"))],rules=[0.])+
        ui.chart("同尺度均值贡献 · nat",dates,[("组合减同尺度零",values("differences","joint_vs_matched","mean"))],rules=[0.])+
        ui.chart("80% 区间覆盖",dates,[(title,values("calibration",k,"h80",True))for k,title in
                 (("current","原方案"),("joint","组合"))],percent=True,rules=[80.])+
        ui.chart("90% 区间覆盖",dates,[(title,values("calibration",k,"h90",True))for k,title in
                 (("current","原方案"),("joint","组合"))],percent=True,rules=[90.])+'</div></section>')


def _list(seg):
    body = []
    for r in seg:
        reason = r["reason"] or ("完整" if r["clean"] else "不更新")
        version = r["version"]
        s = comparison([r],test=False)
        body.append([escape(r["day"]),escape(reason),escape(version[:12]) if version else "—",
                     escape(r["cutoff"] or "—"),r["issued"],r["n"],r["missing"],r["applied"],
                     _slot(s,"joint_vs_current"),_slot(s,"joint_vs_matched")])
    return ('<section><h2>逐日记录</h2><p>截尾前的已发预测原样保留。缺结果的格不补零，跨日先结算再更新。</p>'+
            ui.table(["日期","行情","价格版本","隔离截止","发出","核分","缺结果","纳入反馈","组合分差","同尺度对零"],body)+'</section>')


def _period(name,s,seg):
    m = s["differences"]["joint_vs_current"]
    t = s["reports"]["joint_vs_current"].get("t")
    return ('<section><h2>'+escape(name)+'</h2><p>组合与原方案按日配对，日均分差 '+
            _slot(s,"joint_vs_current")+' nat。改善 '+str(m["better"])+' / '+str(s["scored_days"])+' 个有结果日。'
            '日聚类 t 为 '+ui.fmt(t,3)+'，另按五日滞后校正的 t 为 '+ui.fmt(hac(seg),3)+
            '，检验族共 '+str(len(PAIRINGS))+' 项，按 BY 校正。月度表只描述，不用来调整候选。</p></section>'+_stats(s))


def render_series(months,periods,*,title,description):
    files,years = {},[]
    order = sorted(months)
    for year in sorted({m[:4] for m in order}):
        data,links = [],[]
        for m in order:
            if not m.startswith(year):
                continue
            v = months[m]
            seg = v["rows"]
            s = comparison(seg,test=False)
            check(canonical(s)==canonical(v["summary"]) and m==v["month"]
                  and all(r["day"].startswith(m+"-") for r in seg),"TUNE_MONTH_SCORES")
            data.extend(seg)
            summary = ui.tiles([("交易日",len(seg)),("核分格",sum(r["n"]for r in seg)),
                                ("组合较原方案",_slot(s,"joint_vs_current")),("同尺度对零",_slot(s,"joint_vs_matched"))])
            label = m+"　"+title
            files[m+".html"] = ui.page(label,INTRO,summary+_chart(seg)+_stats(s)+_list(seg),
                                      LIMITS,ui.links(order,order.index(m)))
            links.append([ui._link(m),len(seg),sum(r["refit"] for r in seg),sum(r["n"] for r in seg),
                          sum(r["missing"]for r in seg),_slot(s,"joint_vs_current"),_slot(s,"joint_vs_matched")])
        tag = periods[year]
        stats = comparison(data)
        check(canonical(stats)==canonical(tag["result"]),"TUNE_YEAR_SCORES")
        years.append(_period(year+"　"+tag["role"],stats,data)+'<section><h2>每月明细</h2>'+
            ui.table(["月份","日数","价格拟合","已核格","缺结果","组合分差","同尺度对零"],links)+'</section>')
    files["index.html"] = ui.page(title,description+" "+INTRO,"".join(years),LIMITS)
    return files


def render(*,source,summary_pin,output,verify=False):
    """Use the independently verified summary and only its own monthly performance records."""
    root,pages = private_dir(source),private_dir(output)
    check(root!=pages and root not in pages.parents and pages not in root.parents,"TUNE_PATH")
    doc = decode(private_read(root/"summary.json",summary_pin))
    check(doc["schema"] in ("HIST-15","HIST-16") and doc["day_credit"]==0 and
          doc["orders"] is doc["eligible"] is doc["independent"] is doc["production_changed"] is False,
          "TUNE_REPORT_SCOPE")
    transfer = doc["schema"]=="HIST-16"
    start = 2020 if transfer else 2023
    labels = [f"{year}-{m:02}" for year in (start,start+1) for m in range(1,13)]
    check(sorted(doc["months"])==labels,"TUNE_REPORT_DATES")
    months = {m:decode(private_read(root/(m+".month.json"),doc["months"][m])) for m in labels}
    rows = [r for v in months.values() for r in v["rows"]]
    check(len(rows)==doc["sequence"]==(505 if transfer else 502)
          and [r["day"] for r in rows]==sorted({r["day"] for r in rows})
          and rows[-1]["receipt"]==doc["head"]
          and all(r["eligible"] is False and r["day_credit"]==0 and
                  digest(canonical({k:v for k,v in r.items() if k!="receipt"}))==r["receipt"]
                  for r in rows),"TUNE_REPORT_RECEIPT")
    years = {str(start):dict(result=doc["development"],role="预热与开发"),
             str(start+1):dict(result=doc["stress"],role="已锁参数的跨期复算" if transfer else "已阅压力复算")}
    title = "跨期复验 · 六分钟预测" if transfer else "盘中校准 · 六分钟预测"
    description = ("从空状态开始，仅沿用封存的估计规则。较晚时期提出的方法不能用于证明当时已经实发。"
                   if transfer else "比较均值收缩和短窗波动变化。不以既往研究期间充当独立验证。")
    files = render_series(months,years,title=title,description=description)
    return ui.seal(pages,files,verify)
