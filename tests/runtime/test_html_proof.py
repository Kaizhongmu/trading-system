"""Visible financial facts and their positions survive HTML tokenization."""
from unittest import TestCase
from trading_system.runtime.brief_material import _public


def body(text, head=""):
    raw = f"<html><head>{head}</head><body>{text}</body></html>".encode()
    return _public(raw, "https://example.org/issuer", None)[1]


class StaticEvidence(TestCase):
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
