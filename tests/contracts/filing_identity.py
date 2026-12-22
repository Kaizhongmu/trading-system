"""Q02 本机核查。先由调用方核独立清单和原件，再锁定署名、档案及文件角色。"""

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Optional

from cash_review import reject
from upstream_research import check


ROOT = "https://www.sec.gov/Archives/edgar/data/"
PATH = re.compile(re.escape(ROOT) + r"([1-9][0-9]{0,9})/(?:([0-9]{18})/)?"
                  r"(?:(xsl(?:SCHEDULE_13[DG]_X0[12]|F345X06|Form13F_X02))/)?"
                  r"([A-Za-z0-9][A-Za-z0-9_.-]*\.(?:html?|xml|txt))")
INDEX = re.compile(r"([0-9]{10}-[0-9]{2}-[0-9]{6})-index\.html?")
SCHEDULES = {prefix + kind + amendment for prefix in ("SC ", "SCHEDULE ")
             for kind in ("13D", "13G") for amendment in ("", "/A")}
REPORTS = {"Form 10-Q", "Form 10-K", "10-Q", "10-K"}
OWNERS = {"Form 4", "Form 4/A"}
MANAGERS = {"13F-HR", "13F-HR/A", "13F-NT", "13F-NT/A"}
FORMS = {29: SCHEDULES | {"DEF 14A", "13F-HR"}, 30: REPORTS | OWNERS, 31: MANAGERS}
ALL_FORMS = set.union(*FORMS.values())


@dataclass(frozen=True)
class Archive:
    cik: str
    accession: str
    filename: str
    xsl: Optional[str]
    is_index: bool

    @property
    def key(self):
        # 只用于发现可能的重复。相同键不能直接证明网址、呈现关系或历史相同。
        return self.cik, self.accession, "index" if self.is_index else self.filename


def parse_url(url):
    """逐字检查原始地址，不解码、不折叠路径。申报号只用于分组。"""
    match = isinstance(url, str) and PATH.fullmatch(url)
    check(match, "申报网址或档案目录无效")
    cik, folder, xsl, name = match.groups()
    index = INDEX.fullmatch(name)
    if index:
        accession = index[1]
        check(not xsl and folder in (None, accession.replace("-", "")), "索引与申报目录错配")
    else:
        check(folder and ".." not in name and "index" not in name.lower(), "文件名或申报目录无效")
        accession = f"{folder[:10]}-{folder[10:12]}-{folder[12:]}"
        check(not xsl or name.endswith(".xml"), "呈现目录与文件类型不符")
        check(not xsl or not xsl.startswith("xslSCHEDULE") or name == "primary_doc.xml",
              "呈现目录与申报正文错配")
        check(name != accession + ".txt", "完整申报包不能替代单件")
    return Archive(cik.zfill(10), accession, name, xsl, bool(index))


@dataclass(frozen=True)
class Binding:
    archive: Archive
    form: str
    role: str
    symbol: str
    issuer: str
    issuer_cik: str
    publisher: str
    date_text: str
    url: str
    title: str
    source_role: str
    index_ciks: tuple

    @property
    def accession(self):
        return self.archive.accession

    @property
    def key(self):
        return self.archive.key


def file_role(archive, form, label):
    check(archive.is_index == (label == "Filing Detail"), "索引与正文混用")
    if archive.is_index:
        return "index"
    name, xsl = archive.filename, archive.xsl
    if form in MANAGERS:
        check(name.endswith(".xml") and xsl in (None, "xslForm13F_X02"), "管理人文件类型错误")
        if name == "primary_doc.xml":
            check("Information Table" not in label and "信息表" not in label, "封面误标为信息表")
            return "notice" if form.startswith("13F-NT") else "cover"
        check(form.startswith("13F-HR") and ("Information Table" in label or "信息表" in label),
              "缺少信息表绑定或误用通知")
        return "table"
    if form in OWNERS:
        check(name.endswith(".xml") and xsl in (None, "xslF345X06"), "交易申报类型错误")
    elif form.startswith("SCHEDULE "):
        kind = form.split()[1].removesuffix("/A")
        check(name == "primary_doc.xml" and (not xsl or xsl.startswith(f"xslSCHEDULE_{kind}_")),
              "申报表与呈现目录不符")
    else:
        check(name.endswith((".htm", ".html", ".txt")), "正文类型错误")
    return "body"


def bind_row(n, row, issuer_ciks):
    archive = parse_url(row["url"])
    issuer, publisher, symbol = row["issuer"], row["publisher"], row["symbol"]
    cik = issuer_ciks[symbol]
    check(row["channel"] == "SEC EDGAR" and issuer.strip() and publisher.strip()
          and row["date_text"].strip() and row["role"].strip()
          and re.fullmatch(r"[0-9]{10}", cik) and int(cik), "申报主体或出处缺失")
    parts = row["title"].split(" · ", 3)
    check(len(parts) == 4 and parts[2] == archive.accession and parts[3].strip(),
          "标题与申报号不符")
    author, form, _, label = parts
    check(form in FORMS.get(n, ALL_FORMS), "表单超出工作单")
    check(author == (issuer if form in OWNERS else publisher), "标题与署名不符")
    role = file_role(archive, form, label)
    if form in OWNERS and role == "body":
        check(label == publisher.partition("（")[0], "申报人标记与正文不符")
    ciks = ()
    if archive.is_index:
        ciks = tuple(re.findall(r"(?<![A-Za-z0-9_])CIK +([0-9]{10})(?![0-9])", " ".join(row["facts"])))
    return Binding(archive, form, role, symbol, issuer, cik, publisher, row["date_text"],
                   row["url"], row["title"], row["role"], ciks)


def check_group(n, group):
    first = group[0]
    form = first.form
    check(len({(b.symbol, b.issuer, b.issuer_cik, b.publisher, b.date_text, b.form)
               for b in group}) == 1, "同号申报的主体、署名、日期或表单不一致")
    roles = {b.role: b for b in group}
    check(len(roles) == len(group), "同组文件重复登记或出现未核呈现别名")
    archives = {b.archive.cik for b in group}
    if form not in REPORTS:
        check("index" in roles, "缺少申报索引")
    listed = set(roles["index"].index_ciks) if "index" in roles else set()
    if form in MANAGERS:
        check(len(archives) == 1 and archives == listed, "管理人档案未与索引对应")
        check(n != 29 or set(roles) == {"index"}, "索引线索超出范围")
        check("table" not in roles or "cover" in roles, "信息表缺少同组封面")
        return
    check("body" in roles, "申报缺少正文")
    if form in SCHEDULES:
        # 归档可在标的或申报方。只用已核索引中列出的身份，不用申报号前缀。
        check(first.issuer_cik in listed and archives <= listed, "跨档案申报缺少身份绑定")
    else:
        check(archives == {first.issuer_cik}, "档案与标的身份不符")
        if "index" in roles:
            check(first.issuer_cik in listed, "索引缺发行人身份")


def bind_filings(n, rows, issuer_ciks):
    """rows 只含已核清单的 SEC 底稿。按输入顺序返回逐件绑定，按申报号核组。"""
    check(n in range(29, 36) and rows, "批次或申报范围无效")
    bound = tuple(bind_row(n, row, issuer_ciks) for row in rows)
    groups = defaultdict(list)
    for item in bound:
        groups[item.accession].append(item)
    for group in groups.values():
        check_group(n, group)
    return bound


def check_filings(n, rows, issuer_ciks, bound):
    current = bind_filings(n, rows, issuer_ciks)
    check(current == bound, "已核署名、顺序或申报文件被替换")
    return current


def filing_probes(n, rows, issuer_ciks, bound):
    """在实物的内存副本上分别验地址语法、文件组和人工锁定的原件。"""
    check_filings(n, rows, issuer_ciks, bound)
    sample = bound[0].url
    invalid = [sample.replace("https:", "http:"), sample.replace("www.", ""),
               sample.replace(ROOT, ROOT + "0"), sample.replace(ROOT, ROOT + "../"),
               sample.replace(ROOT, ROOT + "%2F"), sample + "?", sample + "#", sample + "\n"]
    for url in invalid:
        reject(parse_url, url)
    tests = len(invalid)

    def edit(pos, **changes):
        revised = list(rows)
        revised[pos] = dict(rows[pos], **changes)
        return revised

    reject(bind_filings, n, [*rows, rows[0]], issuer_ciks)
    reject(check_filings, n, edit(0, role=rows[0]["title"]), issuer_ciks, bound)
    tests += 2
    index = next((i for i, b in enumerate(bound) if b.archive.is_index), None)
    if index is not None:
        origin = bound[index]
        alias = origin.url.removesuffix("l") if origin.url.endswith("l") else origin.url + "l"
        check(parse_url(alias).key == origin.key, "索引别名未识别")
        reject(check_filings, n, edit(index, url=alias), issuer_ciks, bound)
        reject(bind_filings, n, edit(index, facts=[]), issuer_ciks)
        reject(bind_filings, n, edit(index, title=origin.title.removesuffix("Filing Detail")
                                     + origin.source_role), issuer_ciks)
        tests += 3
        other = next((b for b in bound if b.accession != origin.accession), None)
        if other:
            prefix = ROOT + str(int(origin.archive.cik)) + "/"
            reject(parse_url, prefix + other.accession.replace("-", "") + "/" + origin.archive.filename)
            reject(bind_filings, n, edit(index, title=origin.title.replace(origin.accession,
                                                                           other.accession)), issuer_ciks)
            tests += 2
    body = next((i for i, b in enumerate(bound) if b.role != "index" and b.form not in REPORTS), None)
    if body is not None:
        item = bound[body]
        reject(bind_filings, n, edit(body, publisher=item.title), issuer_ciks)
        reject(bind_filings, n, [rows[body]], issuer_ciks)
        reject(parse_url, item.url.replace("/" + item.accession.replace("-", ""), ""))
        tests += 3
    rendered = next((i for i, b in enumerate(bound) if b.archive.xsl), None)
    if rendered is not None:
        item = bound[rendered]
        path = "/" + item.archive.xsl + "/"
        raw = item.url.replace(path, "/")
        check(parse_url(raw).key == item.key, "同一 XML 的候选呈现未识别")
        reject(parse_url, item.url.replace(path, path + path[1:]))
        reject(bind_filings, n, [*rows, dict(rows[rendered], url=raw)], issuer_ciks)
        reject(check_filings, n, edit(rendered, url=raw), issuer_ciks, bound)
        tests += 3
    cross = next((i for i, b in enumerate(bound) if b.form in SCHEDULES
                  and b.archive.cik != b.issuer_cik), None)
    if cross is not None:
        item = bound[cross]
        pos = next(i for i, b in enumerate(bound) if b.accession == item.accession and b.archive.is_index)
        stripped = [s.replace(item.archive.cik, "") for s in rows[pos]["facts"]]
        reject(bind_filings, n, edit(pos, facts=stripped), issuer_ciks)
        tests += 1
    check_filings(n, rows, issuer_ciks, bound)
    return tests
