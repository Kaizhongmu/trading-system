"""Extract a conservative, attributed action from a first-party government release."""
from datetime import datetime, timezone
from html.parser import HTMLParser
import re
from zoneinfo import ZoneInfo

from ..core import check, instant
from .research_evidence import ref, text

_ID = re.compile("[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_UNCERTAIN = re.compile(
    r"\b(?:no|none|zero|not|never|if|may|could|expected|proposed|plans?|intends?|"
    r"hopes?|subject to|conditional|consultation|options?|pilot|trial|tests?|would|"
    r"simulat\w+|hypothetical|potential|framework|tender|shortlist\w*)\b|[?]", re.I)
_LIMITATION = re.compile(
    r"\b(?:only (?:a )?(?:trial|pilot|test)|still (?:a )?(?:trial|pilot)|"
    r"(?:pilot|test|trial) (?:only|stage|phase)|(?:for|in|limited to) (?:a |the )?(?:trial|pilot)|"
    r"(?:is|was|remains) (?:only )?(?:a )?(?:trial|pilot|test|proposal|demonstration)|"
    r"(?:is|was) (?:the |a )?(?:vendor|supplier)|no (?:order|contract|purchase|delivery)|"
    r"(?:is|was|been|now|subsequently) (?:now |since |formally |later )?(?:cancell?ed|terminated|"
    r"withdrawn|rescinded|suspended|revoked|abandoned|put on hold)|"
    r"has (?:not|yet to) (?:been )?(?:ordered|placed|purchased|signed|delivered|deployed))\b", re.I)
_QUOTED = re.compile(r'["“”]|(?:^| )(?:(?:said|says|according to|claim\w*|reported|stated|added|commented)\b)', re.I)


def timestamp(value):
    """Translate a UK summer offset only if it maps to a real London time."""
    if isinstance(value, str) and value.endswith("+01:00"):
        stamp = datetime.fromisoformat(value)
        check(stamp.astimezone(ZoneInfo("Europe/London")).utcoffset() == stamp.utcoffset(), "CLOCK")
        value = stamp.astimezone(timezone.utc).isoformat()
    return instant(value)


class _Body(HTMLParser):
    """Only editorial paragraphs/bullets. Never treat quoted speakers as the issuer."""
    def __init__(self):
        super().__init__()
        self.lines, self.skip, self.line = [], [], None
        self.quotes = 0
        self.attributed = False

    def handle_starttag(self, tag, attrs):
        if tag in ("aside", "blockquote", "q", "script", "style", "figure", "footer", "table"):
            if tag in ("blockquote", "q"):
                self.quotes += 1
            if tag == "blockquote":
                self.attributed = False  # The full quote block is skipped below.
            self.skip.append(tag)
            self.line = None
        elif not self.skip and tag in ("h2", "h3", "hr"):
            self.attributed = False
        elif not self.skip and tag in ("p", "li"):
            self.line = []

    def handle_data(self, data):
        if self.line is not None:
            self.line.append(data)

    def handle_endtag(self, tag):
        if self.skip:
            if self.skip[-1] == tag:
                self.skip.pop()
        elif tag in ("p", "li") and self.line is not None:
            line = " ".join("".join(self.line).split())
            if self.attributed or _QUOTED.search(line):
                self.quotes += 1
                # Some releases introduce a speaker with a colon and use
                # ordinary paragraphs, without quotation marks or blockquote.
                if line.endswith((":", "：")):
                    self.attributed = True
            elif 10 <= len(line) <= 1200:
                self.lines.extend(re.split(r"(?<=[.!?]) +", line))
            self.line = None


def _topic(value):
    topic = re.split(r"[,;:!?]|\s+(?:with|when|which|where|that|while|from|as part of|"
                     r"under|through|by|and will|across|thanks to)\s+", value, maxsplit=1, flags=re.I)[0]
    topic = re.sub(r"^(?:(?:a|an|the|new|its|our|their) )+", "", topic.strip(" ."), flags=re.I)
    check(4 <= len(topic) <= 110 and not _UNCERTAIN.search(topic), "BODY")
    return topic


def _action(lines, issuer, acronym, single, lead):
    if any(_LIMITATION.search(line) for line in lines):
        return None
    names = [issuer] + ([acronym] if acronym and re.fullmatch("[A-Za-z0-9]{2,15}", acronym) else [])
    actor = r"(?:the )?(?:" + "|".join(map(re.escape, names)) + ")"
    verbs = {"purchased": "order", "procured": "order", "deployed": "deployed",
             "rolled out": "deployed", "expanded": "expansion", "cancelled": "cancel",
             "terminated": "cancel"}
    direct = re.compile(r"^" + actor + r" (?:has )?(?:now )?(" + "|".join(verbs) + ") (.+)", re.I)
    order = re.compile(r"^" + actor + r" (?:has )?awarded (?:a|the) contract "
                       r"to (.{2,90}?) (?:for|to supply|to provide|to deliver) (.+)", re.I)
    # Only the original release's standfirst may disambiguate a government
    # award. Check the same action, amount and object against the article body.
    award = re.match(r"^" + actor + r" (?:awards|has awarded) (?:a )?(£[\d.,]+ (?:million|billion)) "
                     r"contract (?:for|to) (.+)", lead, re.I) if text(lead) and not _UNCERTAIN.search(lead) else None
    # Bind buyer, action and object in one statement. A buyer cannot be
    # inferred from the publisher, a separate project or "signed with".
    found = []
    for line in lines:
        match = order.match(line)
        if match:
            supplier, item = match.groups()
            if not _UNCERTAIN.search(item) and re.fullmatch(r"[A-Z][\w&'., -]{1,89}", supplier):
                found.append((issuer, "order", _topic(item), supplier))
            continue
        if _UNCERTAIN.search(line):
            continue
        match = direct.match(line)
        if match:
            verb, item = match.groups()
            item = re.sub(r"^(?:the |a )?contract for ", "", item, flags=re.I)
            found.append((issuer, verbs[verb.lower()], _topic(item), None))
            continue
        # The government is the stated user. A rollout must already be delivering
        # the stated service. Do not infer a department, supplier or financial value.
        rollout = re.match(r"^The (?:national |regional |nationwide )?rollout (?:delivers|has delivered) "
                           r"on the (?:UK )?Government[’']s (?:commitment|pledge) to (.+)", line, re.I)
        if single and rollout:
            found.append(("UK Government", "deployed", _topic(rollout[1]), None))
        if award and re.search(r"\bthe (?:UK )?government (?:awards|has awarded) (?:a )?"
                               + re.escape(award[1]) + r" contract\b", line, re.I):
            topic = _topic(award[2])
            terms = set(re.findall("[a-z]{5,}", topic.casefold())) - {"contract", "government", "million", "billion"}
            if len(terms.intersection(re.findall("[a-z]{5,}", line.casefold()))) >= 2:
                found.append((issuer, "order", topic, None))
    return found[0] if len(set(found)) == 1 else None


def statement(obj, url, key, since, seen):
    check(obj.get("document_type") == "press_release" and obj.get("schema_name") == "news_article"
          and obj.get("phase") == "live" and obj.get("locale") == "en"
          and "https://www.gov.uk" + obj["base_path"] == url
          and _ID.fullmatch(obj["content_id"]), "ORIGIN")
    published, updated = timestamp(obj["first_published_at"]), timestamp(obj["public_updated_at"])
    check(since <= published <= updated <= instant(seen), "CLOCK")
    row = dict(content_id=obj["content_id"], url=url, published_at=published.isoformat(),
               updated_at=updated.isoformat(), observed_at=seen, receipt=key, quotes_excluded=0)
    notice = obj.get("withdrawn_notice")
    if notice or obj.get("withdrawn") is True:
        if isinstance(notice, dict) and "withdrawn_at" in notice:
            check(published <= timestamp(notice["withdrawn_at"]) <= instant(seen), "CLOCK")
        return dict(row, voice="withdrawn")
    check(notice in ({}, None) and obj.get("withdrawn") in (False, None) and text(obj["title"]), "ORIGIN")
    links = obj["links"]
    primary = links["primary_publishing_organisation"]
    check(len(primary) == 1 and primary[0].get("withdrawn") is False, "PUBLISHER")
    issuer = primary[0]["title"]
    acronym = primary[0].get("details", {}).get("acronym")
    check(text(issuer) and len(issuer) <= 180 and _ID.fullmatch(primary[0]["content_id"])
          and re.fullmatch(r"/government/organisations/[a-z0-9-]+", primary[0]["base_path"])
          and any(x["content_id"] == primary[0]["content_id"] for x in links["organisations"]), "PUBLISHER")
    body = obj["details"]["body"]
    check(type(body) is str and 0 < len(body) <= 250_000, "BODY")
    reader = _Body()
    reader.feed(body)
    reader.close()
    check(reader.lines or reader.quotes, "BODY")
    row.update(publisher=issuer, title=obj["title"], quotes_excluded=reader.quotes)
    event = _action(reader.lines, issuer, acronym, len(links["organisations"]) == 1, obj.get("description"))
    if not event:
        return dict(row, voice="unknown")
    buyer, stage, topic, supplier = event
    # Collapse a project across syndicated URLs and rewrites. Absent a project
    # identifier, collapse same-buyer/same-object reports rather than inflate demand.
    projects = {m.casefold() for s in reader.lines for m in re.findall(r"\bProject ([A-Z][\w-]{2,40})\b", s)}
    check(len(projects) <= 1, "BODY")
    identity = ["project", *projects] if projects else ["topic", re.sub(r"\W+", " ", topic.casefold()).strip()]
    action = {"order": "已确认采购承诺", "deployed": "已投入使用", "expansion": "已实际扩容", "cancel": "已取消"}
    fact = f"{buyer} · {action[stage]} · {topic}" + (f" · {supplier}" if supplier else "")
    return dict(row, voice="buyer", buyer=buyer, stage=stage, event_id=ref(identity), supplier=supplier,
                topic=topic, fact=fact)
