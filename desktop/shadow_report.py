"""Local, read-only LIVE-01 report. No raw source text enters the document."""
from datetime import date, datetime, timezone
from hashlib import sha256
import json
import re
from zoneinfo import ZoneInfo

_ET = ZoneInfo("America/New_York")
_DAYS = ("collection_days", "baseline_days", "paired_days", "common_days", "streak")
_GATES = dict(minutes="分钟行情", ofi="真实订单流", prior="盘前先验卡",
              model="盘中模型", backup="独立双备份")
_CONTROLS = {
    "overnight": {"zero_return", "previous_volatility", "market_beta"},
    "close_to_close": {"zero_return", "previous_volatility", "market_beta"},
    "return_6min_bps": {"zero_prediction", "market_beta", "ofi_only"},
}


def _check(ok):
    if not ok:
        raise ValueError("SHADOW_REPORT")


def _keys(obj, names):
    _check(type(obj) is dict and obj.keys() == set(names))


def _count(n):
    _check(type(n) is int and 0 <= n <= 2**53 - 1)
    return n


def _counts(obj, names):
    fields = names.split()
    _keys(obj, fields)
    return [_count(obj[k]) for k in fields]


def _day(s):
    _check(type(s) is str and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", s))
    return date.fromisoformat(s)


def _time(s):
    _check(type(s) is str and re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?"
        r"(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])", s))
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)


def _clock(t):
    return t.astimezone(_ET).strftime("%Y-%m-%d %H:%M:%S ET · %Z")


def _verified(s, live, pin, cutoff):
    """Require an independently supplied receipt. A digest alone cannot attest provenance."""
    raw = json.dumps(live, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                     allow_nan=False).encode()
    _check(type(pin) is str and sha256(raw).hexdigest() == pin)
    _check(live["registry_verified"] is True and live["system"]["status"] == "COMPLETE"
           and live["system"]["missing_targets"] == [] and live["released"] is False
           and live["production_changed"] is False and live["first_day"] == s["target_day"]
           and _time(live["as_of"]) == cutoff
           and _day(live["through"]) == cutoff.astimezone(_ET).date())
    days = live["closed"]
    _check(days and days == sorted(set(days)) and days[0] == live["first_day"]
           and all(_day(d) <= _day(live["through"]) for d in days))

    def dates(series):
        items = series["dates"]
        _check(items == sorted(set(items)) and set(items) <= set(days)
               and _count(series["total"]) == len(items))
        return set(items)

    objects = live["objects"].values()
    _check({o["target"] for o in objects} == _CONTROLS.keys())
    joint, base, pairs = set(days), set(), set()
    for obj in objects:
        checks = obj["benchmarks"]
        _keys(checks, _CONTROLS[obj["target"]])
        common = set(days)
        for row in checks.values():
            matured, paired = dates(row["matured"]), dates(row["paired"])
            _check(paired <= matured)
            base.update(matured)
            pairs.update(paired)
            common.intersection_update(paired)
        _check(common == dates(obj["common"]))
        joint.intersection_update(common)
    system = live["system"]
    _check(joint == dates(system))
    streak = 0
    for d in days:
        streak = streak + 1 if d in joint else 0
    _check(streak == _count(system["current"]) == s["streak"]
           and len(joint) == s["common_days"] and len(base) == s["baseline_days"]
           and len(pairs) == s["paired_days"])


def _metric(label, value):
    n = "待核" if value is None else value
    return f"<div><dt>{label}</dt><dd>{n}</dd></div>"


def _block(name, values, note):
    return f'<section><h2>{name}</h2><dl>{values}</dl><p>{note}</p></section>'


def _slots(row, cutoff):
    if row is None:
        return _block("盘中记录", "", "尚未核对日志，不能判断哪些时段停报或漏记。")
    _check(type(row) is dict)
    row = row.copy()
    at = _time(row.pop("as_of"))
    expected, withheld, missing, bad, observed = _counts(row, "expected withheld missing anomalous observed")
    _check(at <= cutoff and expected == withheld + missing + bad + observed)
    return _block("盘中记录", _metric("停报", withheld) + _metric("未观察", missing)
                  + _metric("异常", bad) + _metric("其余实录", observed),
                  f"核对至 {_clock(at)}，应记 {expected} 格。按每个标的、每个已结束时段各计一格。"
                  "停报有记录但未给预测，未观察表示没有记录。")


def _history(row):
    if row is None:
        return _block("收盘日线", "", "长窗覆盖和短窗核对结果待核。")
    n, low, high, matched, total = _counts(row, "symbols min_days max_days matched total")
    _check(low <= high and matched <= total and matched <= n * high
           and (n > 0 and low > 0 or n == high == 0) and (n != 1 or low == high))
    days = "—" if not n else low if low == high else f"{low}–{high}"
    return _block("收盘日线", _metric("覆盖标的与基准", n) + _metric("每项交易日", days)
                  + _metric("两次取数一致", f"{matched} / {total}" if total else "无可核行")
                  + _metric("待核行数", total - matched if total else "—"),
                  "同一来源的长短窗口按原价核对。历史覆盖不能证明当时已收到分钟行情。")


def _news(name, row, unit, label="有返回的入口"):
    if row is None:
        return _block(name, "", "缺少本路采集回执，覆盖与准入均待核。")
    _check(type(row) is dict)
    row = row.copy()
    plan = row.pop("planned")
    covered, full, failed, attempts, partial, leads, admitted = _counts(
        row, "covered full failed attempts partial leads admitted")
    _check((plan is None or covered <= _count(plan)) and failed <= attempts
           and admitted <= full + partial)
    return _block(name, _metric(label, f"{covered} / {plan}" if plan else covered)
                  + _metric(unit, attempts) + _metric("无返回或受限", failed)
                  + _metric("审签准入", admitted) + _metric("全文", full)
                  + _metric("局部正文", partial) + _metric("仅线索", leads),
                  ("入口总数待核。" if plan is None else "") +
                  "标题和索引仅供追查。正文按篇计，准入另核。")


_CSS = """
:root{color-scheme:light dark;--bg:#f3f5f4;--paper:#fff;--ink:#162b30;--muted:#51666a;
--edge:#dbe3e1;--accent:#086554;--gap:#934604}
@media(prefers-color-scheme:dark){:root{--bg:#101719;--paper:#182426;--ink:#eef7f5;--muted:#b0c3c4;
--edge:#344748;--accent:#87e5c9;--gap:#ffc78c}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.6 system-ui,"PingFang SC",sans-serif;
font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
main{max-width:1060px;margin:auto;padding:clamp(14px,4vw,42px)}
header,footer,.gate{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px 18px}
header{margin-bottom:18px}h1,h2,p,dl,dd{margin:0}
h1{font-size:21px}h2{font-size:17px}p,dt,footer,time{color:var(--muted);font-size:14px}
section,.hero{border-radius:18px;padding:clamp(16px,3vw,26px);background:var(--paper);border:1px solid var(--edge)}
.hero{color:#f6fffb;background:linear-gradient(117deg,#12373e,#0d5149);border:0}
.hero p,.hero dt{color:#c9e5df}.hero span{font-size:14px;color:#a5ead4}
.hero strong{display:block;font-size:clamp(27px,4vw,40px);letter-spacing:-.04em;line-height:1.35}
.hero b{font-size:clamp(54px,8vw,80px);line-height:1.2}
.hero small{font-size:17px;color:#b7dbd2}.hero dl{border-top:1px solid #ffffff40;padding-top:16px;margin-bottom:0}
.grid,.lead,dl{display:grid;gap:14px;grid-template-columns:repeat(2,minmax(0,1fr))}
.lead{grid-template-columns:1fr 2fr;align-items:center;gap:22px}.lead p{margin-top:8px}
.grid,footer{margin-top:14px}dl{margin:17px 0;grid-template-columns:repeat(4,minmax(0,1fr))}
dd{font-size:21px;font-weight:630}.gate{border-bottom:1px solid var(--edge);padding:10px 0}
.gate:last-child{border:0}.gap{color:var(--gap)}.ok{color:var(--accent)}
.stack{display:grid;gap:14px}section p{margin-top:10px}
@media(max-width:940px){section dl{grid-template-columns:1fr 1fr}}
@media(max-width:700px){.grid,.lead{grid-template-columns:1fr}.hero dl{grid-template-columns:1fr 1fr}
.lead{gap:10px}.grid,.stack{gap:10px}dd{font-size:19px}}
@media print{.hero{background:white;color:black;border:1px solid}.hero *{color:black!important}
section,.hero{break-inside:avoid}}
"""


def render(summary: dict, *, live=None, verified_digest=None) -> bytes:
    """Validate a local aggregate. Positive joint credit needs an external receipt."""
    try:
        return _render(summary, live, verified_digest)
    except (TypeError, KeyError, AttributeError, ValueError, ArithmeticError, RecursionError):
        raise ValueError("SHADOW_REPORT") from None


def _durations(s):
    t, a, w = s["timing"], s["apple"], s["web"]
    _keys(t, "apple_ms web_ms wall_ms overlap_ms active_ms inquiries empty opens blocked conflicts bodies".split())
    for k, v in t.items():
        if k in ("wall_ms", "web_ms", "overlap_ms", "active_ms") and w["attempts"] == 0:
            _check(v is None)
        else:
            _count(v)
    _check(w["planned"] == w["attempts"] == t["inquiries"] + t["opens"]
           and t["empty"] <= t["inquiries"] and t["blocked"] <= t["opens"]
           and t["empty"] + t["blocked"] == w["failed"]
           and w["covered"] == w["attempts"] - w["failed"]
           and t["bodies"] <= min(a["planned"], a["full"] + a["partial"]))
    if w["attempts"]:
        aw, ww = t["apple_ms"], t["web_ms"]
        use, overlap, span = t["active_ms"], t["overlap_ms"], t["wall_ms"]
        _check(use <= overlap <= min(aw, ww) and max(aw, ww) <= span
               and span >= aw + ww - overlap - 2
               and (not overlap or abs(span + overlap - aw - ww) <= 2))
    def display(v):
        return "待核" if v is None else f"{v / 1000:.1f} 秒"
    def missed(n, total):
        return f"{n}/{total}（{n/total:.1%}）" if total else "无尝试"
    values = "".join(_metric(name, display(t[key + "_ms"])) for key, name in (
        ("wall", "两路首尾跨度"), ("apple", "Apple News"), ("web", "Web Search"), ("overlap", "采集窗口重叠")))
    note = (f"读到正文 {t['bodies']} 刊，打开受阻 {missed(a['failed'], a['attempts'])}，"
            f"时间冲突 {t['conflicts']} 条。网页检索无返回 {missed(t['empty'], t['inquiries'])}，"
            f"打开失败 {missed(t['blocked'], t['opens'])}。网页请求与读报窗口实际重叠 "
            f"{display(t['active_ms'])}，各请求耗时只算一次。")
    return _block("本批采集实测", values, note)


def _render(s, live, pin):
    fields = (*_DAYS, "as_of", "target_day", "gates", "slots", "history", "apple", "web")
    measured = "timing" in s
    _keys(s, (*fields, "timing") if measured else fields)
    cutoff = _time(s["as_of"])
    _check(cutoff <= datetime.now(timezone.utc))
    start = _day(s["target_day"])
    gates = s["gates"]
    _keys(gates, _GATES)
    _check(all(v is None or type(v) is bool for v in gates.values()))
    for key in _DAYS:
        if s[key] is not None:
            _count(s[key])
    values = [s[k] for k in _DAYS[1:] if s[k] is not None]
    _check(values == sorted(values, reverse=True))
    streak = s["streak"]
    if any(values) or live is not None or pin is not None:
        _verified(s, live, pin, cutoff)
    highlight = "待核" if streak is None else streak
    if streak is None:
        title = "连续天数待核"
        note = "缺少完整核对结果，暂时无法确认进度。"
    elif streak:
        title = "已达到时长要求" if streak >= 10 else "正在累计有效日"
        note = "只计所有必要对照共同有效的连续交易日。满十天仍需独立评估。"
    elif s["common_days"] is None:
        title = "当前没有连续有效日"
        note = "历史共同有效日总数待核。"
    elif s["common_days"]:
        title = "连续记录已中断"
        note = "此前的共同有效日保留。缺失的交易日不能用回放补齐。"
    else:
        title = "尚未开始计天"
        note = ("计划首日尚未到。" if start > cutoff.astimezone(_ET).date()
                else "所有必要对照尚未共同通过核验。")
        note += "单独采集资料、核对基准误差或登记零收益预案，都不能算作完整影子日。"
    gaps = "、".join(label for k, label in _GATES.items() if gates[k] is not True)
    if gaps:
        note += (" 当前仍缺或待核" if streak or s["common_days"] else " 启动条件未齐，仍缺或待核") + gaps + "。"
    tiles = "".join(_metric(label, s[key]) for key, label in zip(
        _DAYS, ("采集日", "基准误差日", "配对日", "共同有效日")))
    status = ""
    for k, label in _GATES.items():
        value = gates[k]
        state = "已核通过" if value else "待核" if value is None else "未通过"
        status += f'<div class="gate">{label}<b class="{"ok" if value else "gap"}">{state}</b></div>'
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>影子运行对账 · {start}</title><style>{_CSS}</style></head>
<body><main><header><h1>影子运行对账</h1><time>快照 · {_clock(cutoff)}</time></header>
<div class="hero"><div class="lead"><div><span>连续有效交易日</span>
<div><b>{highlight}</b> <small>/ 10 天</small></div><p>计划首日 · {start}</p></div>
<div><strong>{title}</strong><p>{note}</p></div></div><dl>{tiles}</dl></div>
<div class="grid"><div class="stack">{_slots(s["slots"], cutoff)}{_history(s["history"])}</div>
<section><h2>运行条件</h2>{status}<p>同一天，预测与基准都有实测误差才算配对。全部必要对照都配对才算共同有效。停报、迟到和历史回放均不计天。</p></section>
{_news("Apple News · 七刊深读", s["apple"], "点开文章")}
{_news("Web Search · 网页检索", s["web"], "请求次数", "有返回的请求" if measured else "有返回的入口")}</div>{_durations(s) if measured else ""}
<footer><span>两路采集分别登记，不相加。采集进度不决定计天资格。</span>
<b>本机只读 · 不自动刷新 · 不下单</b></footer></main></body></html>""".encode()
