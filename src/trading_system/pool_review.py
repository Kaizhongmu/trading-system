"""Post-close HIST-21 diagnostics. Read only. Not part of the training loop."""
import csv
import io

from . import daily_pool, daily_pool_replay, training
from .core import check


def _review(rows):
    """S39 uses only scores available through this close, including prior calendar years."""
    history = {k:[] for k in ("matched","joint")}
    steps = []
    for r in rows:
        s,n,day = r["side"],r["n"],r["day"]
        record = dict(day=day,n=n,active=r["trained"])
        for k,pairs in history.items():
            diff = (s["mix"]["log_sum"]-s[k]["log_sum"])/n if n else None
            if diff is not None and r["trained"]:
                pairs.append((day,diff))
                del pairs[:-10]
            alarm = training.shadow_deterioration(pairs)
            record[k] = dict(gain=diff,active_days=len(pairs),eligible=alarm["eligible"],
                          net=alarm["test"]["mean"],t=alarm["test"].get("t"),
                          alert=bool(n and r["trained"] and alarm["shadow_alert"]))
        steps.append(record)
    return steps


def review(source,summary_pin):
    """Return an auditable anonymous series and a UTF-8 CSV. No path or issuer names."""
    doc,rows = daily_pool_replay.read_results(source,summary_pin)
    points = _review(rows)
    stream = io.StringIO(newline="")
    dest = csv.writer(stream)
    dest.writerow(["交易日","学习截至","状态","版本","核对数","累计生效日","成熟交易日",
        "零权重","市场权重","原联合权重","漂移权重","限幅漂移","日均对数分","平均绝对误差_bp",
        "均方根误差_bp","方向命中","方向分母","区间数","80%实际覆盖率","90%实际覆盖率",
        "减同风险零","减同风险市场","减原联合","减四路等权","减历史漂移","减原尺度零","减原尺度市场","减原方案",
        "近十日零对照可审","对零告警","近十日原联合可审","对联合告警","事件","h","g","晋级","前瞻计日"])
    count = 0
    for r,p in zip(rows,points):
        a = daily_pool.aggregate([r])
        weights = r["params"]["weights"]
        count += r["trained"]
        m = a["metrics"]["mix"] if a else {}
        b = a["bands"]["mix"] if a else {}
        status = "启用组合" if r["trained"] else "沿用原联合" if a else "预热"
        dest.writerow([r["day"],r["through"],status,r["version"][:12],r["n"],count,r["params"]["n"],
            *(weights[k] if r["trained"] else None for k in daily_pool.COMPONENTS),
            r["params"]["drift"] if a else None,*(m.get(k) for k in ("log_score","mae","rmse","hits","votes")),
            *(b.get(k) for k in ("n","h80","h90")),
            *(a["differences"][k]["mean"] if a else None for k in daily_pool.CONTROLS),
            *(int(p[k][f]) for k in ("matched","joint") for f in ("eligible","alert")),
            "缺同期正式版本","未估",1,0,0])
    check(count==doc["updates"],"POOL_REVIEW_COUNT")
    return dict(summary=summary_pin,steps=points,diagnostic_only=True,**daily_pool_replay.LIMITS), \
           stream.getvalue().encode("utf-8-sig")
