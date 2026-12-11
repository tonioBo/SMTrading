"""Uso 6, the pure text work: HTML to text, the useful sections of a 10-K/10-Q, the pieces that fit the model's
context, the numbers verified against the text, the rule red flags."""

from smtrading.documenti import testo

HTML = """<html><head><style>.x{color:red}</style><script>var a=1;</script></head><body>
<ix:header><ix:hidden>dei:Secret 999</ix:hidden></ix:header>
<div style="display:none">hidden 777</div>
<p>Revenue was $1,234.5 million,&nbsp;up 12%.</p><table><tr><td>Item 1A.</td><td>Risk Factors</td><td>12</td></tr></table>
<div>Net loss of $(45.2) million</div></body></html>"""


def test_html_to_text_drops_scripts_hidden_and_xbrl_header():
    t = testo.html_to_text(HTML)
    assert "Revenue was $1,234.5 million, up 12%." in t
    assert "Net loss of $(45.2) million" in t
    assert "var a" not in t and "color" not in t and "999" not in t and "777" not in t
    # a table row is one line: the table of contents never looks like a heading
    assert "Item 1A. Risk Factors 12" in t


def test_plain_text_kept():
    assert testo.html_to_text("Just text\n\n\nmore") == "Just text\nmore"


TEN_K = "\n".join([
    "Table of contents",
    "Item 1A. Risk Factors 12",
    "Item 7. Management's Discussion and Analysis 40",
    "Item 1. Business",
    "We sell things.",
    "Item 1A. Risk Factors",
    "Our supply chain may fail. " * 5,
    "Item 1B. Unresolved Staff Comments",
    "None.",
    "Item 7. Management's Discussion and Analysis of Financial Condition and Results of Operations",
    "Revenue grew 10% to $5,000 million. " * 5,
    "Item 7A. Quantitative and Qualitative Disclosures About Market Risk",
    "Rates.",
])


def test_sections_of_a_10k_are_risk_factors_and_mdna():
    s = testo.sezioni(TEN_K, "10-K")
    assert "Our supply chain may fail." in s and "Revenue grew 10%" in s
    assert "We sell things." not in s and "Rates." not in s and "Unresolved" not in s


def test_sections_of_a_10q_use_item_2():
    lines = ["Part I", "Item 2. Management's Discussion and Analysis", "Sales fell 3%.",
             "Item 3. Quantitative and Qualitative Disclosures", "x",
             "Part II", "Item 1A. Risk Factors", "No material changes.", "Item 2. Unregistered Sales", "y"]
    q = "\n".join(lines)
    s = testo.sezioni(q, "10-Q")
    assert "Sales fell 3%." in s and "No material changes." in s and "x" not in s.split()


def test_sections_fall_back_to_whole_text_and_other_forms_untouched():
    assert testo.sezioni("No headings here", "10-K") == "No headings here"
    assert testo.sezioni("8-K body", "8-K") == "8-K body"


def test_pieces_respect_size_and_cap():
    text = "\n".join(f"Paragraph {i} " + "w" * 50 for i in range(100))
    parts = testo.pezzi(text, 500, 3)
    assert len(parts) == 3 and all(len(p) <= 500 for p in parts)
    assert parts[0].startswith("Paragraph 0")
    long = "x" * 1200
    assert [len(p) for p in testo.pezzi(long, 500, 10)] == [500, 500, 200]
    assert testo.pezzi("", 500, 3) == []


def test_numbers_extracted_and_verified_verbatim():
    t = testo.normalizza("Revenue was $1,234.5 million, up 12%. EPS $0.98. Shares 3 000 000.")
    assert testo.numeri("ricavi 1,234.5 milioni (+12%)") == ["1,234.5", "12"]
    assert testo.numero_presente("1,234.5", t) and testo.numero_presente("12", t)
    assert testo.numero_presente("1234.5", t)  # the separators may be left out
    assert not testo.numero_presente("1,234.6", t)
    assert not testo.numero_presente("234.5", t)  # never a piece of a longer number
    assert not testo.numero_presente("0.9", t)


def test_quote_present_needs_enough_words():
    t = testo.normalizza("There is substantial doubt about the Company's ability to continue as a going concern.")
    assert testo.citazione_presente("substantial doubt about the company’s ability", t)
    assert not testo.citazione_presente("doubt", t)  # too short to prove anything
    assert not testo.citazione_presente("no doubt at all about the company", t)


def test_rule_red_flags():
    t = testo.normalizza("Management concluded there is substantial doubt about our ability to continue as a "
                         "going concern.")
    flags = testo.allarmi_regola("8-K", ["4.02", "3.02", "9.01"], t)
    assert {f["tipo"] for f in flags} == {"restatement", "diluizione", "going_concern"}
    assert all(f["fonte"] == "regola" for f in flags)
    assert testo.allarmi_regola("424B5", [], "")[0]["tipo"] == "diluizione"
    assert testo.allarmi_regola("8-K", ["1.03"], "")[0]["tipo"] == "going_concern"
    assert testo.allarmi_regola("10-Q", [], "all fine") == []
