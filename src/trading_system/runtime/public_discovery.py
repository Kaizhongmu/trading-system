"""Research-only public demand observations. No theme, symbol or owner input.

USAspending's read-only POST search returns federal contract *transactions*.
Action dates do not establish publication time. Keep this lane separate from
reviewed news, predictions, and any evidence of company revenue or paid use.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re
import subprocess

from ..core import ET, canonical, check, decode, digest, instant
from .research_evidence import direction_start, ref

_URL = "https://api.usaspending.gov/api/v2/search/spending_by_transaction/"
_LIMIT = 4 * 1024 * 1024
# Chinese labels for standard two-digit NAICS sectors. Never used for querying,
# selecting, scoring, or filtering. New sectors remain eligible without a label.
_SECTOR = {
    "11": "农林牧渔", "21": "采矿及油气开采", "22": "公用事业", "23": "建筑",
    "31": "制造", "32": "制造", "33": "制造", "42": "批发", "44": "零售", "45": "零售",
    "48": "运输仓储", "49": "运输仓储", "51": "信息业", "52": "金融保险", "53": "房地产与租赁",
    "54": "专业、科学及技术服务", "55": "企业管理", "56": "行政支持与环境治理",
    "61": "教育服务", "62": "医疗和社会援助", "71": "艺术娱乐与休闲", "72": "住宿餐饮",
    "81": "其他服务", "92": "公共管理",
}
_FIELDS = ["Award ID", "Recipient Name", "Recipient UEI", "Transaction Amount",
           "Awarding Agency", "Awarding Sub Agency", "Action Date", "Transaction Description",
           "Mod", "NAICS", "PSC", "Action Type"]


def _now():
    return datetime.now(ET).isoformat()


def _query(start, end, order):
    return dict(filters=dict(time_period=[dict(start_date=start, end_date=end)],
                             award_type_codes=list("ABCD")),
                fields=_FIELDS, limit=100, sort="Transaction Amount", order=order)


def _fetch(query):
    # Fixed endpoint only. System TLS, no redirects, cookies, credentials or curlrc.
    cmd = ["/usr/bin/curl", "-q", "--silent", "--globoff", "--proto", "=https",
           "--connect-timeout", "5", "--max-time", "18", "--max-filesize", str(_LIMIT),
           "-H", "Content-Type: application/json", "--data-binary", "@-",
           "--write-out", r"\n%{http_code}", "--url", _URL]
    try:
        result = subprocess.run(cmd, input=canonical(query), stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=20, env={"LC_ALL": "C"})
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("SOURCE_TRANSPORT") from None
    check(result.returncode not in (35, 51, 58, 60, 77, 83, 90, 91), "SOURCE_TLS")
    check(result.returncode == 0, "SOURCE_TRANSPORT")
    body, _, status = result.stdout.rpartition(b"\n")
    check(status == b"200", "SOURCE_STATUS")
    return body


def _rows(raw):
    check(isinstance(raw, bytes) and 0 < len(raw) <= _LIMIT, "SOURCE_SIZE")
    response = decode(raw)
    rows, meta = response.get("results"), response.get("page_metadata")
    check(isinstance(rows, list) and len(rows) <= 100 and isinstance(meta, dict)
          and meta.get("page") == 1 and type(meta.get("hasNext")) is bool, "SOURCE_FORMAT")
    return rows, meta["hasNext"]


def _save(home, raw):
    key = digest(raw)
    path = home / (key + ".json")
    try:
        with path.open("xb") as out:
            out.write(raw)
    except FileExistsError:
        check(path.read_bytes() == raw, "SOURCE_CONFLICT")
    return key


def _text(value):
    check(isinstance(value, str) and 0 < len(value.strip()) <= 4096, "SOURCE_FIELD")
    return " ".join(value.split())


def _transaction(row, receipt, start, end):
    day = date.fromisoformat(row["Action Date"]).isoformat()
    check(start <= day <= end, "SOURCE_DATE")
    key, award, mod = (_text(row[k]) for k in ("generated_internal_id", "Award ID", "Mod"))
    check(re.fullmatch(r"CONT_AWD_[A-Za-z0-9._-]{1,200}", key)
          and key.startswith("CONT_AWD_" + award + "_"), "AWARD")
    code = _text(row["NAICS"]["code"])
    check(re.fullmatch(r"[0-9]{6}", code), "INDUSTRY")
    segment = _text(row["NAICS"]["description"])
    amount = Decimal(str(row["Transaction Amount"]))
    check(amount.is_finite() and 0 < abs(amount) < 10**15 and amount.as_tuple().exponent >= -2,
          "AMOUNT")
    _text(row["Transaction Description"])  # Never use a title-only or blank transaction.
    buyer, supplier = _text(row["Awarding Agency"]), _text(row["Recipient Name"])
    data = dict(award_id=key, modification=mod, buyer=buyer, supplier=supplier,
                supplier_uei=_text(row["Recipient UEI"]) if row.get("Recipient UEI") else None,
                naics=code, segment=segment, source_date=day, published_at=None,
                observed_at=receipt["observed_at"], receipt=receipt["sha256"],
                url="https://www.usaspending.gov/award/" + key,
                stage="采购承诺" if amount > 0 else "撤减",
                fact=f"{day} · {buyer} → {supplier} · {award} / {mod} · USD {amount:,.2f}")
    return dict(data, ref=ref([row, receipt["sha256"]])), amount


def _build(home, started, weeks, receipts, at, buyer_receipts=None):
    check(type(weeks) is int and 1 <= weeks <= 52, "FREQUENCY")
    start = direction_start(started, weeks).date().isoformat()
    end = instant(started).astimezone(ET).date().isoformat()
    check([r["order"] for r in receipts] == ["desc", "asc"], "SOURCE_SCOPE")
    last = instant(started)
    awards, conflicts, gaps = defaultdict(dict), set(), []
    total = invalid = repeats = 0
    for receipt in receipts:
        seen = instant(receipt["observed_at"])
        check(last <= seen <= instant(at), "SOURCE_CLOCK")
        last = seen
        if "error" in receipt:
            gaps.append(receipt["order"] + "/" + receipt["error"])
            continue
        key = receipt["sha256"]
        check(re.fullmatch("[a-f0-9]{64}", key), "SOURCE_KEY")
        raw = (home / (key + ".json")).read_bytes()
        check(digest(raw) == key, "SOURCE_CHANGED")
        rows, more = _rows(raw)
        total += len(rows)
        check(receipt["query"] == _query(start, end, receipt["order"])
              and receipt["has_next"] == more, "SOURCE_SCOPE")
        for row in rows:
            try:
                data, amount = _transaction(row, receipt, start, end)
            except (KeyError, TypeError, ValueError, InvalidOperation):
                invalid += 1
                continue
            award, mod = data["award_id"], data["modification"]
            if mod in awards[award]:
                repeats += 1
                if awards[award][mod][0] != ref(row):
                    conflicts.add(award)
                continue
            awards[award][mod] = (ref(row), data, amount)

    groups, cuts = defaultdict(list), defaultdict(list)
    for award, events in awards.items():
        entries = list(events.values())
        if len({(r["buyer"], r["supplier"], r["naics"]) for _, r, _ in entries}) != 1:
            conflicts.add(award)
        if award in conflicts:
            continue
        # One award is one demand signal, even after many modifications.
        # Any disclosed reduction in this sample keeps it out of positive votes.
        negative = [r for _, r, amount in entries if amount < 0]
        target = cuts if negative else groups
        item = max(negative or [r for _, r, _ in entries], key=lambda r: r["source_date"])
        target[item["naics"]].append(item)

    directions = []
    # Missing either side of the scan makes the cross-check incomplete.
    # Keep the good receipt and its coverage without proposing a direction.
    for code, evidence in sorted(groups.items()) if not gaps else ():
        buyers = len({r["buyer"].casefold() for r in evidence})
        if buyers < 2 or len({r["segment"] for r in evidence}) != 1:
            continue
        segment = evidence[0]["segment"]
        direction = dict(
            sector="美国联邦采购 · " + _SECTOR.get(code[:2], "NAICS " + code[:2]), segment=segment, naics=code,
            demand=f"{buyers} 个采购机关在 {len(evidence)} 份不同合同上有正向承诺，可能包括旧约增资。",
            short_term="本期多个机关存在采购活动，未推断增长。",
            quarter="下季度观察不同机关是否继续增加承诺，规模及持续性未知。",
            confidence="有限，仅反映联邦合同抽样", evidence=evidence,
            counterevidence=cuts[code],
            invalidation="后续撤销、缩减或下季度不再有多个机关独立采购时，撤回持续需求判断。",
        )
        directions.append(dict(direction, ref=ref(direction)))
    directions.sort(key=lambda d: (-len(d["evidence"]), d["naics"]))
    gaps.extend(["仅美国联邦合同金额两端各首 100 笔，非全市场或七刊覆盖。",
                 "行动日期不代表首次公开。未核交付、付款、净增量及受益公司的收入。"])
    if not directions:
        gaps.append("NO_CROSS_BUYER_EVIDENCE")
    coverage = dict(source=_URL, start=start, end=end, received=total, invalid=invalid,
                    duplicates=repeats, conflicts=len(conflicts), contracts=len(awards),
                    reductions=sum(map(len, cuts.values())), observed_groups=len(groups))
    result = dict(at=at, started_at=started, weeks=weeks, receipts=receipts,
                  directions=directions, gaps=gaps, coverage=coverage)
    if buyer_receipts is not None:
        from . import buyer_news

        summary, observations = buyer_news.rebuild(home, buyer_receipts, started, weeks, at,
                                                   receipts[-1]["observed_at"])
        result.update(buyer_receipts=buyer_receipts, buyer_news=summary)
        directions.extend(observations)  # Separate evidence, never a second federal buyer.
    return dict(result, version=ref(result))


def collect(home, *, weeks=3, clock=_now, fetch=_fetch, buyer_fetch=None):
    """Persist source bytes before extraction. Caller owns scheduling and handoff."""
    check(type(weeks) is int and 1 <= weeks <= 52, "FREQUENCY")
    home = Path(home)
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    started = clock()
    start = direction_start(started, weeks).date().isoformat()
    end = instant(started).astimezone(ET).date().isoformat()
    receipts = []
    for order in ("desc", "asc"):
        query = _query(start, end, order)
        try:
            raw = fetch(query)
            observed = clock()
            _, more = _rows(raw)
        except (OSError, ValueError) as exc:
            reason = str(exc) if str(exc) in {"SOURCE_TRANSPORT", "SOURCE_TLS", "SOURCE_STATUS",
                                              "SOURCE_SIZE", "SOURCE_FORMAT"} else "SOURCE_ERROR"
            receipts.append(dict(order=order, error=reason, observed_at=clock()))
            continue
        receipts.append(dict(order=order, observed_at=observed, query=query,
                             sha256=_save(home, raw), has_next=more))
    buyer_receipts = None
    if buyer_fetch is not None:
        from . import buyer_news

        buyer_receipts = buyer_news.collect(home, started, weeks, clock, buyer_fetch)
    result = _build(home, started, weeks, receipts, clock(), buyer_receipts)
    _save(home, canonical(result))
    return result


def verify(home, proposal, *, empty=False):
    """Check exact local receipts and transformation, not a human or editorial signature."""
    try:
        version = proposal["version"]
        check(re.fullmatch("[a-f0-9]{64}", version), "PROPOSAL_KEY")
        check((Path(home) / (ref(proposal) + ".json")).read_bytes() == canonical(proposal),
              "PROPOSAL_CHANGED")
        rebuilt = _build(Path(home), proposal["started_at"], proposal["weeks"],
                         proposal["receipts"], proposal["at"], proposal.get("buyer_receipts"))
        return rebuilt == proposal and bool(rebuilt["directions"]) != empty
    except (KeyError, TypeError, OSError, ValueError, OverflowError, AttributeError):
        return False
