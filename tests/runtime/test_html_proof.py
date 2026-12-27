"""Visible financial facts and their positions survive HTML tokenization."""
from unittest import TestCase
from trading_system.runtime.brief_material import _public


def body(text, head=""):
    raw = f"<html><head>{head}</head><body>{text}</body></html>".encode()
    return _public(raw, "https://example.org/issuer", None)[1]


class StaticEvidence(TestCase):
    def test_exact_publication_is_bound_to_the_article_not_its_widgets(self):
        url = "https://example.org/issuer"
        t = "2026-12-24T13:01:02-05:00"
        utc = "2026-12-24T18:01:02Z"
        later = "2026-12-24T18:01:03Z"
        primary = f'<link rel="canonical" href="{url}">'
        shell = '<article itemscope itemtype="https://schema.org/Article">'
        original = f'<meta itemprop="mainEntityOfPage" itemid="{url}" itemscope>'
        stamp = f'<meta itemprop="datePublished" content="{t}">'
        updated = f'<meta itemprop="dateModified" content="{later}">'
        card = f"<aside itemscope>{stamp.replace(t,later)}</aside>"
        other = f'<time datetime="{later}">Other story</time>'

        def read(text, head=primary, manual=None):
            raw = f"<html><head>{head}</head><body>story{text}</body></html>".encode()
            return _public(raw, url, manual)[2]

        text = shell + original + stamp + updated + card + other + "</article>"
        self.assertEqual(read(text), t)
        self.assertEqual(read(text, manual=utc), t)
        for v in (
            text.replace(stamp, ""),
            text.replace(url, url + "2"),
            text.replace(t, t[:10]),
            text.replace(stamp, "<aside hidden>" + stamp + "</aside>"),
            stamp,
        ):
            self.assertIsNone(read(v))
        self.assertIsNone(read(text, head=""))
        self.assertIsNone(read(text.replace(shell, "<article>")))
        self.assertIsNone(read(text.replace("datePublished", "dateModified")))
        with self.assertRaises(ValueError):
            read(text.replace(t, t[:-6]))
        with self.assertRaisesRegex(ValueError, "PUBLICATION_CONFLICT"):
            read(text, manual=later)
        with self.assertRaisesRegex(ValueError, "PUBLICATION_CONFLICT"):
            read(text + text.replace(t, later))

    def test_json_ld_requires_the_same_canonical_article_and_checks_other_clocks(self):
        from trading_system.core import canonical

        url = "https://example.org/issuer"
        t = "2026-12-24T13:01:02-05:00"
        modified = "2026-12-24T13:01:03-05:00"
        primary = f'<link rel="canonical" href="{url}">'
        og = '<meta property="article:published_time" content="2026-12-24T18:01:02Z">'
        story = {
            "@context": "https://schema.org",
            "@type": "NewsArticle",
            "url": url,
            "datePublished": t,
            "mainEntityOfPage": {"@id": url},
            "dateModified": modified,
        }

        def run(data, head=primary):
            script = '<script type="application/ld+json">' + canonical(data).decode() + "</script>"
            raw = ("<html><head>" + head + script + "</head><body>story</body></html>").encode()
            return _public(raw, url, None)

        self.assertEqual(run(story)[2], t)
        self.assertEqual(run(story, primary + og)[2], t)
        self.assertIsNone(run(story, "")[2])
        for v in (
            dict(story, url=url + "2"),
            dict(story, mainEntityOfPage=url + "2"),
            dict(story, mainEntityOfPage={"@id": url, "url": url + "2"}),
            dict(story, datePublished=t[:10]),
            {"@graph": [story]},
            dict(story, **{"@type": "VideoObject"}),
        ):
            self.assertIsNone(run(v)[2])
        with self.assertRaisesRegex(ValueError, "PUBLICATION_CONFLICT"):
            run(dict(story, datePublished=modified), primary + og)

    def test_update_bound_to_exact_published_article_cannot_supply_first_release(self):
        url = "https://example.org/main"
        stamp = "2026-12-23T13:01:00-05:00"
        later = "2026-12-24T13:05:00-05:00"
        canonical = f'<link rel="canonical" href="{url}">'
        published = f'<meta property="article:published_time" content="{stamp}">'
        modified = f'<meta property="article:modified_time" content="{later}">'

        def parse(head, content=""):
            times = set()
            raw = ("<html><head>" + head + "</head><body>real text" + content + "</body></html>").encode()
            return _public(raw, url, None, updates=times)[2], times

        self.assertEqual(parse(canonical + modified), (None, set()))
        self.assertEqual(parse(published + modified), (stamp, set()))
        self.assertEqual(parse(canonical + published, modified), (stamp, set()))
        self.assertEqual(parse(canonical + published + modified), (stamp, {later}))
        self.assertEqual(
            parse(canonical + published + modified.replace(later, later[:10])), (stamp, set())
        )
        other = (
            '<article itemscope itemtype="https://schema.org/Article" itemid="'
            + url
            + '2">'
            + (
                f'<meta itemprop="datePublished" content="{stamp}"><meta itemprop="dateModified" content="{later}"></article>'
            )
        )
        self.assertEqual(parse(canonical + published, other), (stamp, set()))
        self.assertEqual(parse(canonical + published, other.replace(url + "2", url)), (stamp, {later}))
        for extra in (modified + modified.replace("13:05", "13:06"), modified.replace("12-24", "12-22")):
            with self.assertRaisesRegex(ValueError, "MODIFICATION_CONFLICT"):
                parse(canonical + published + extra)

    def test_only_head_page_metadata_can_supply_the_open_graph_clock(self):
        url = "https://example.org/main"
        stamp = "2026-12-24T18:01:02Z"
        meta = f'<meta property="article:published_time" content="{stamp}">'
        canonical = f'<link rel="canonical" href="{url}">'

        def read(head="", body="", tail=""):
            raw = f"<html><head>{canonical}{head}</head><body>main{body}</body>{tail}</html>"
            return _public(raw.encode(), url, None)[2]

        related = f'<aside><article itemid="{url}2">{meta}</article></aside>'
        self.assertIsNone(read(body=related))
        self.assertIsNone(read(tail=meta))
        self.assertIsNone(read(f'<meta property="og:url" content="{url}2">' + meta))
        self.assertEqual(read(f'<meta property="og:url" content="{url}">' + meta), stamp)
        self.assertEqual(read(meta, related.replace("02Z", "03Z")), stamp)
        self.assertEqual(_public((meta + "<body>main</body>").encode(), url, None)[2], stamp)
        for tag in ("template", "noscript", "iframe", "title"):
            self.assertIsNone(read(f"<{tag}>{meta}</{tag}>"))
            self.assertEqual(read(f"<{tag}>{meta.replace('02Z','03Z')}</{tag}>" + meta), stamp)
        with self.assertRaisesRegex(ValueError, "PUBLICATION_CONFLICT"):
            read(meta.replace("content=", 'content="invalid" content='))
        micro = f'<article itemscope itemtype="https://schema.org/Article" itemid="{url}">'
        date = f'<meta itemprop="datePublished" content="{stamp}"></article>'
        self.assertEqual(read(body=micro + date), stamp)
        for other in (f'<meta itemprop="url" content="{url}2">', f'<link itemprop="url" href="{url}2">'):
            self.assertIsNone(read(body=micro + other + date))

    def test_webpage_inside_article_and_related_elements_cannot_conflict_with_its_identity(self):
        url = "https://example.org/item"
        stamp = "2026-12-24T13:01:02-05:00"
        doc = f'<html><head><link rel="canonical" href="{url}"></head><body>'
        article = f'<article itemscope itemtype="https://schema.org/NewsArticle" itemid="{url}">story'
        page = f'<div itemprop="mainEntityOfPage" itemscope itemtype="https://schema.org/WebPage" itemid="{url}">'
        date = f'<meta itemprop="datePublished" content="{stamp}">'

        def read(inner):
            raw = (doc + article + inner + "</article></body></html>").encode()
            return _public(raw, url, None)[2]

        self.assertEqual(read(page + "</div>" + date), stamp)
        self.assertIsNone(read(page.replace(url, url + "2") + "</div>" + date))
        self.assertIsNone(read(page + f'<link itemprop="url" href="{url}2"></div>' + date))
        for tag in ("aside", "nav", "iframe"):
            self.assertIsNone(read(f"<{tag}>{date}</{tag}>"))
            self.assertEqual(read(date + f"<{tag}>{date.replace('02-','03-')}</{tag}>"), stamp)

    def test_auxiliary_scripts_cannot_supply_or_conflict_with_primary_article_time(self):
        from trading_system.core import canonical

        url = "https://example.org/item"
        doc = f'<html><head><link rel="canonical" href="{url}"></head><body>'
        stamp = "2026-12-24T13:01:02-05:00"
        primary = f'<article itemscope itemtype="https://schema.org/NewsArticle" itemid="{url}">story'
        date = f'<meta itemprop="datePublished" content="{stamp}">'
        row = {"@context": "https://schema.org", "@type": "Article", "url": url, "datePublished": stamp}
        script = '<script type="application/ld+json">' + canonical(row).decode() + "</script>"

        def read(body):
            return _public((doc + body + "</body></html>").encode(), url, None)[2]

        main = primary + "<footer>" + date + "</footer></article>"
        self.assertEqual(read(main), stamp)
        self.assertEqual(read("story" + script), stamp)
        for tag in ("nav", "aside", "iframe", "template", "noscript", "footer"):
            widget = f"<{tag}>{script}</{tag}>"
            self.assertIsNone(read("story" + widget))
            self.assertEqual(read(main + widget.replace("02-", "03-")), stamp)

    def test_explicit_source_offsets_are_normalized_only_at_the_document_boundary(self):
        from trading_system.core import instant
        from trading_system.runtime.brief_material import published_time

        for item in ("2026-12-24T10:01:02-08:00", "2026-12-25T02:01:02+08:00"):
            with self.assertRaises(ValueError):
                instant(item)
            self.assertEqual(published_time(item), "2026-12-24T18:01:02+00:00")
        for offset in ("+14:01", "-00:00", "+01:60", "", "Z ", "-25:00"):
            with self.assertRaises(ValueError):
                published_time("2026-12-24T10:01:02" + offset)

    def test_inline_digits_do_not_acquire_spaces(self):
        for plain, styled in (
            ("Revenue $10m", "Revenue $<b>10</b>m"),
            ("Revenue $10m", "Revenue $1<span>0</span>m"),
            ("EPS 0.61", "EPS <span>0.</span>61"),
            ("EPS +2.5%", "EPS +<span>2.5</span>%"),
            ("EPS +2.5%", "EPS&nbsp;+2.5%"),
            ("前后", "前<!--no content-->后"),
            ("Increase 10", "<p>Increase</p><p>10</p>"),
            ("10 5", "10<br>5"),
            ("10 5", "10 <i>5</i>"),
        ):
            self.assertEqual(body(plain), body(styled), (plain, styled))
        self.assertNotEqual(body("10<br>5"), body("10<span>5</span>"))
        self.assertNotEqual(body("10<div>5</div>"), body("105"))
        self.assertNotEqual(body("10"), body("11"))

    def test_hidden_subtree_changes_visible_amount(self):
        left = "EPS <span hidden>0.55</span><span>0.61</span>"
        right = "EPS <span>0.55</span><span hidden>0.61</span>"
        self.assertNotEqual(body(left), body(right))
        self.assertEqual(body(left), body("EPS 0.61"))
        for attr in (
            "hidden",
            "hidden='hidden'",
            "style='display:none'",
            "style='visibility: hidden'",
            "style='color:red; DISPLAY : NONE !important;'",
            "style='opacity:0'",
        ):
            self.assertEqual(body(left), body("EPS <span " + attr + "><b>0.55</b><br/></span>0.61"))
        for raw in (
            "<body hidden>value</body>",
            "<body><span hidden>hidden</span></body>",
            "<body>value<span hidden>undecidable</body>",
            "<body>a</body><body>b</body>",
        ):
            with self.assertRaises(ValueError):
                _public(raw.encode(), "https://example.org/issuer", None)

    def test_preserve_empty_rows_columns_and_numeric_attributes(self):
        def row(*cells):
            return "<tr>" + "".join("<td>" + x + "</td>" for x in cells) + "</tr>"

        def digest(*rows):
            return body("<table><tr><th>Q1</th><th>Q2</th></tr>" + "".join(rows) + "</table>")

        self.assertNotEqual(digest(row("10", "")), digest(row("", "10")))
        self.assertNotEqual(digest(row("10", "5")), digest(row("10<span>5</span>", "")))
        self.assertNotEqual(digest(row("10", "5")), digest(row("10"), row("5")))
        self.assertNotEqual(digest(row("10", "5")), digest(row("10", "5"), row("", "")))
        self.assertNotEqual(digest(row("10")), digest("<tr><td colspan='2'>10</td></tr>"))
        self.assertEqual(digest(row("10", "5")), digest(row("1<b>0</b>", "<span>5</span>")))
        self.assertNotEqual(
            body("<ix:nonFraction sign='-'>10</ix:nonFraction>"),
            body("<ix:nonFraction>10</ix:nonFraction>"),
        )

    def test_external_layout_is_not_executed_and_head_scripts_do_not_change_business_content(self):
        css = "<style>.outdated{display:none}</style>"
        first = "<span class='outdated'>0.55</span><span>0.61</span>"
        second = "<span>0.55</span><span class='outdated'>0.61</span>"
        self.assertNotEqual(body(first, css), body(second, css))
        self.assertNotEqual(body(first, css), body(first, "<style>span{display:none}</style>"))
        self.assertEqual(body(first, css), body(first, css + "<script>var count=22</script>"))
        self.assertNotEqual(
            body("EPS <img src='report-a' alt='1'>"), body("EPS <img src='report-b' alt='1'>")
        )

    def test_preformatted_amounts_retain_their_columns(self):
        first = "Q1       Q2\n0.61"
        second = "Q1       Q2\n         0.61"
        for tag in (
            "pre",
            "textarea",
            "div style='white-space:pre'",
            "span style='white-space: pre-wrap'",
        ):

            def measured(value):
                return body("<" + tag + ">" + value + "</" + tag.split()[0] + ">")

            self.assertNotEqual(measured(first), measured(second))
        self.assertEqual(body("<pre>Q1\n0.61</pre>"), body("<pre>Q1\r\n0.<b>61</b></pre>"))
        self.assertNotEqual(body("<pre>Q1\n0.61</pre>"), body("<pre>Q1 0.61</pre>"))
        self.assertEqual(body(first), body(second))

    def test_visibility_cascade_requires_new_evidence_before_reuse(self):
        for template in (
            "<span style='display:none;display:inline'>{}</span>",
            "<span style='visibility:hidden'><span style='visibility:visible'>{}</span></span>",
            "<span style='display:none!important; display:block!important'>{}</span>",
            "<span hidden style='display:inline'>{}</span>",
            "<span style='visibility:hidden'><b style='all:initial'>{}</b></span>",
        ):
            self.assertNotEqual(
                body("EPS " + template.format("0.61")), body("EPS " + template.format("0.55"))
            )
        css = "<style>[hidden] { display:inline!important }</style>"
        self.assertNotEqual(
            body("EPS <span hidden>0.61</span>", css), body("EPS <span hidden>0.55</span>", css)
        )
        self.assertEqual(body("EPS<span hidden>stale</span>"), body("EPS"))

    def test_line_break_resets_column_within_preformatted_statements(self):
        def column(before, separator, after):
            return body("<pre>Q1       Q2" + before + separator + after + "10</pre>")

        for separator in ("<br>", "<br/>", "<br />", "<BR>", "<div></div>", "<p></p>"):
            self.assertNotEqual(column("         ", separator, ""), column("", separator, "         "))
        self.assertEqual(column("", "<br>", "    "), column("", "\n", "    "))
        self.assertEqual(body("10<br>5"), body("10 5"))
