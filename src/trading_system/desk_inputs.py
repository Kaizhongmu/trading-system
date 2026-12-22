"""Verify a host-only plan and the original material behind an expiring research pack."""
from __future__ import annotations

from pathlib import Path
import re

from .core import ET, canonical, check, decode, digest, instant, validate
from .intake import publication_order
from .research_scores import score_rows
from .shadow_exchange import private_dir, private_read
from .symbol_status import review as review_symbols


def settings():
    path = Path(__file__).resolve().parents[2] / "config/parameters/run-v2.json"
    raw = path.read_bytes()
    check(digest(raw) == ("2c7a55b8c392bbe22044a01bea7a4589"
                          "23717c8bb54a9fae955ec9028f7d6ec4"), "RUN_PARAMETERS")
    return decode(raw)


def inside(root, name):
    check(type(name) is str and name.strip() and not Path(name).is_absolute()
          and Path(name).as_posix() == name and name != "." and ".." not in Path(name).parts,
          "RELATIVE_INPUT")
    return root / name


def _check_candidates(root, index, evidence, review, sha):
    # Reuse the desktop projection to verify both supported register formats and excerpts.
    from desktop.review_packet import assemble
    payload, audit = assemble(root, approved=index["approved"], topic=index["topic"],
                              batch=index["batch"], as_of=review["as_of"])
    check(digest(payload) == sha and decode(payload) == review, "RESEARCH_CHANGED")
    for company, entry in zip(review["companies"], audit["inputs"]):
        basis = evidence["companies"][company["symbol"]]
        check((basis["candidate_sha256"], basis["ledger_sha256"])
              == (entry["company_sha256"], entry["register_sha256"]), "EVIDENCE_PIN")


def _articles(raw, ledger, companies, cutoff):
    found = set()
    for line in raw.splitlines():
        article = decode(line)
        validate("news.article", article)
        publication_order(article)
        key = article["article_id"]
        entry = ledger[key]
        symbols = entry["symbols"]
        check(key not in found and digest(line) == entry["sha256"] and symbols
              and set(symbols) <= set(companies) and len(set(symbols)) == len(symbols)
              and entry["locator"].strip() and article["source_url"].startswith("https://")
              and instant(article["first_seen_at"]) <= instant(entry["observed_at"])
              <= instant(article["available_at"]) <= instant(cutoff), "ARTICLE_PIN")
        found.add(key)
        yield article, tuple(symbols), entry
    check(found == set(ledger), "ORPHAN_ARTICLE")


def load_plan(path, pin, now):
    check(type(pin) is str and re.fullmatch("[a-f0-9]{64}", pin), "PLAN_PIN")
    root = private_dir(path.parent)
    plan = decode(private_read(path, pin))
    params = settings()
    check(plan["version"].upper() == params["version"] and plan["version"].strip(),
          "PLAN_VERSION")

    def read(field):
        name, expected = plan[field]
        check(type(expected) is str and re.fullmatch("[a-f0-9]{64}", expected), "PIN_REQUIRED")
        return private_read(inside(root, name), expected)

    review = decode(read("review"))
    index = decode(read("index"))
    evidence = decode(read("evidence"))
    check(index["batch"] == review["batch"] == plan["batch"] and "runtime" not in review
          and index["topic"] == review["topic"] and evidence["index_sha256"] == plan["index"][1],
          "PACK_SCOPE")
    cutoff = instant(now)
    check(instant(review["as_of"]) <= instant(plan["report_through"]) <= cutoff
          < instant(review["valid_until"]) and plan["effective_session"]
          <= cutoff.astimezone(ET).date().isoformat(), "STALE_RESEARCH")
    originals = {c["symbol"]: c for c in review["companies"]}
    candidates = private_dir(inside(root, plan["candidates"]))
    _check_candidates(candidates, index, evidence, review, plan["review"][1])
    groups = {s: c["category"] for s, c in originals.items()}
    check(set(groups.values()) == set(plan["sector"]), "SECTOR_SCOPE")
    funds = [plan["market"], *plan["comparators"], *sorted(set(plan["sector"].values()))]
    check(len(set(funds)) == len(funds) and not set(funds).intersection(groups)
          and all(re.fullmatch(r"[A-Z]{1,5}(?:[.-][A-Z])?", s)
                  for s in (*funds, *groups)), "UNIVERSE_SCOPE")
    scores = score_rows(review, evidence, list_version=plan["list_version"],
                        effective_session=plan["effective_session"])
    articles = list(_articles(read("articles"), decode(read("ledger")), groups,
                              plan["report_through"]))
    screen = dict(status="unknown", rows=[], issues=["NO_DIRECTORY_CHECK"])
    if "directory" in plan:
        directory, batch = plan["directory"]
        screen = review_symbols(inside(root, directory), batch,
                                {s: s in funds for s in (*funds, *groups)}, as_of=now)
    refreshed = None
    if "refresh" in plan:
        from .refresh_sources import bind_refresh
        refreshed = bind_refresh(root, plan, [*groups, *funds], params["calendar_version"], now)
        # If either the original capture or recheck failed, never display a pass.
        if refreshed["directory"]["status"] != "screened":
            screen = dict(status="unknown", rows=[], issues=refreshed["directory"]["issues"])
    return dict(params=params, plan=plan, review=review, scores=scores, groups=groups, screen=screen,
                refresh=refreshed,
                articles=articles, funds=sorted(funds), prices=private_dir(inside(root, plan["prices"])),
                output=inside(root, plan["output"]), pin=pin)


def code_version():
    """Fingerprint executable modules and the schema set, independent of checkout metadata."""
    here = Path(__file__).resolve().parent
    root = here.parents[1]
    import sys
    loaded = [Path(module.__file__).resolve() for name, module in list(sys.modules.items())
              if name == __package__ or name.startswith(__package__ + ".")]
    check(loaded and all(f.parent == here and f.suffix == ".py" for f in loaded), "MODULE_SCOPE")
    selected = [here / "desk.py", here / "desk_refresh.py", root / "desktop/review_packet.py", *loaded,
                *(root / "contracts").glob("*/*.schema.json")]
    return digest(canonical({str(p.relative_to(root)): digest(p.read_bytes()) for p in selected}))
