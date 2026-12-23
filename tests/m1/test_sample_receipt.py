"""Reduced samples test measurement semantics, not access to a publication."""
from unittest import TestCase
from datetime import datetime, timedelta, timezone

from trading_system import news_routes as routes, sample_receipt as samples
from trading_system.core import canonical, digest


def fixture():
    start = datetime(2024,1,3,16,tzinfo=timezone.utc)
    def mark(i):
        return (start+timedelta(seconds=i)).isoformat()
    lines = [dict(channel=routes.APPLE,article_id=str(i),publisher=p,coverage="partial",
                  first_seen_at=mark(i*4),opened_at=mark(i*4+1),body_seen_at=mark(i*4+2) if i else None,
                  evidence_level="body" if i else "headline",limit_observed_at=None if i else mark(2),
                  published_at=None,time_precision="conflict" if i==1 else "unknown",cards_at_sample=1,
                  admission="pending" if i else "lead",events=[],first_knowable_at=None,available_at=None)
             for i,p in enumerate(routes._MAGAZINES)]
    proof = dict(start=mark(0),finish=mark(26),elapsed_seconds_approx=26,start_precision="second",
                 elapsed_from_first_card_seconds=26,sampled=7,orders=False,admitted=0,day_credit=0,
                 observed_cards_by_sample=[1]*7,conflicts=1,explicit_times_with_body=0,body_samples=6,
                 body_gaps=1,failures=[dict(channel=routes.APPLE,publisher=routes._MAGAZINES[0],
                                            observed_at=mark(2),reason="not available")])
    return lines,proof


def log(items,proof):
    data = b"".join(canonical(v)+b"\n" for v in items)
    return samples.apple_log(data,dict(proof,articles_sha256=digest(data)))


class SampleWindow(TestCase):
    def test_visible_card_count_does_not_imply_text_coverage(self):
        lines,m = fixture()
        a = log(lines,m)
        self.assertEqual(a["body_attempts"],7)
        self.assertEqual(a["first_screen_card_count"],7)
        self.assertEqual(a["partial_bodies"],6)
        self.assertEqual(a["complete_texts"],0)
        self.assertFalse(a["paid"])
        self.assertEqual(a["timing_conflicts"],["1"])

    def test_attempts_and_clocks_do_not_inherit(self):
        lines,m = fixture()
        for patch in (dict(orders=True),dict(day_credit=1),dict(admitted=False),dict(conflicts=True),dict(conflicts=0),dict(failures=[]),
                      dict(finish=m["start"]),dict(elapsed_seconds_approx=23),dict(body_samples=7)):
            with self.assertRaises(ValueError):
                log(lines,dict(m,**patch))
        for patch in (dict(publisher=lines[0]["publisher"]),dict(admission="lead"),
                      dict(available_at=m["finish"]),dict(body_seen_at=m["start"]),
                      dict(opened_at=m["finish"]),dict(events=[1]),dict(cards_at_sample=True),
                      dict(published_at=m["start"]),dict(evidence_level="read"),dict(time_precision="exact")):
            with self.assertRaises(ValueError):
                log([lines[0],dict(lines[1],**patch),*lines[2:]],m)
        with self.assertRaises(ValueError):
            samples.apple_log(b"x",dict(m,articles_sha256="other"))

    def test_two_route_metrics_preserve_earlier_receipt_and_unbound_links(self):
        from test_web_receipt import _fixture
        query,web,articles = _fixture()
        rows,proof = fixture()
        for r in rows:
            r.update(title="Synthetic",locator="Synthetic",revision=1,credibility="media")
        apple = b"".join(canonical(v)+b"\n" for v in rows)
        header = dict(proof,articles_sha256=digest(apple))
        parent = routes.merge_routes(apple,articles,cutoff=proof["finish"],
                                      failures=proof["failures"]+web["failures"])
        prior = canonical(parent)
        evidence = samples.assess(apple,header,articles,web,query,parent)
        self.assertEqual(canonical(parent),prior)
        self.assertEqual(evidence["metrics"]["web"]["failed"],2)
        self.assertEqual(evidence["metrics"]["apple"]["partial"],6)
        self.assertEqual(evidence["links"]["first_seen_url_matches"],2)
        self.assertEqual(evidence["metrics"]["overlap_active_seconds"],6)
        self.assertEqual(evidence["report"]["groups"],parent["groups"])
        self.assertEqual(evidence["report"]["admitted"],0)
        with self.assertRaisesRegex(ValueError,"REVIEW_PARENT"):
            samples.assess(apple,header,articles,web,query,dict(parent,admitted=1))
        with self.assertRaisesRegex(ValueError,"REVIEW_TIME"):
            samples.assess(apple,header,articles,web,query,dict(parent,cutoff=header["start"]))
