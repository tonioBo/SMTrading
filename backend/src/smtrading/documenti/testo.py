"""The pure text work of uso 6 (spec 2026-12-11-documenti-societari-design): an official document's HTML as plain
text, the useful sections of a 10-K/10-Q (Risk Factors, MD&A), the pieces that fit the local model's context, the
numbers of a fact checked verbatim against the text, and the red flags the rules see without the model.

Nothing here calls anything; nothing raises on a strange document (at worst the whole text, or nothing)."""

import re
from html.parser import HTMLParser

# tags whose content is never text: scripts, styles, the inline XBRL header (hidden facts of a 10-K/10-Q)
_SKIP = frozenset({"script", "style", "head", "title", "ix:header", "noscript"})
# tags that end a line (a table cell does not: a row of the table of contents stays one line)
_BLOCK = frozenset({"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section",
                    "article", "ul", "ol", "dt", "dd", "blockquote", "pre", "hr", "header", "footer"})
_VOID = frozenset({"br", "hr", "img", "meta", "link", "input", "col", "area", "base", "wbr", "source"})
_HIDDEN_STYLE = re.compile(r"display\s*:\s*none", re.IGNORECASE)


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._stack: list[bool] = []  # per open element: does it hide its content
        self._hidden = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if tag in _BLOCK:
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(" ")
        if tag in _VOID:
            return
        hides = tag in _SKIP or any(k == "style" and v and _HIDDEN_STYLE.search(v) for k, v in attrs)
        self._stack.append(hides)
        self._hidden += hides

    def handle_startendtag(self, tag: str, attrs) -> None:
        if tag.lower() in _BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in _VOID:
            return
        if self._stack:
            self._hidden -= self._stack.pop()
        if tag in _BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self.parts.append(data)


def _lines(text: str) -> str:
    out = (" ".join(line.split()) for line in text.splitlines())
    return "\n".join(line for line in out if line)


def html_to_text(raw: str) -> str:
    """The visible text, one line per block, blank lines dropped; a plain text is only tidied."""
    if "<" not in raw:
        return _lines(raw.replace("\xa0", " "))
    parser = _Text()
    try:
        parser.feed(raw)
        parser.close()
    except Exception:  # noqa: BLE001, S110  a broken page: what was read so far
        pass
    return _lines("".join(parser.parts).replace("\xa0", " "))


# --- sections of a 10-K / 10-Q --------------------------------------------------------------------------------------

_ITEM_LINE = re.compile(r"^\s*item\s+(\d{1,2}[a-z]?)\s*[.:\-–—]?\s*(.*)$", re.IGNORECASE | re.MULTILINE)
# (item, words the heading starts with): the sections worth reading
_WANTED = {
    "10-K": (("1a", "risk factors"), ("7", "management")),
    "10-Q": (("2", "management"), ("1a", "risk factors")),
}
_TRAILING_PAGE = re.compile(r"\s\d{1,3}$")


def sezioni(text: str, tipo: str) -> str:
    """Risk Factors and MD&A of a 10-K/10-Q (the body's heading, a line of its own: never the table of contents'
    line ending with a page number), each up to the next «Item N.» heading; the whole text when none is found or
    for any other form."""
    wanted = _WANTED.get(tipo.upper().removesuffix("/A"))
    if not wanted:
        return text
    heads = list(_ITEM_LINE.finditer(text))
    out: list[str] = []
    for item, words in wanted:
        best = ""
        for i, m in enumerate(heads):
            title = m.group(2).strip().lower().replace("’", "'")
            if m.group(1).lower() != item or not title.startswith(words) or _TRAILING_PAGE.search(title):
                continue
            end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
            body = text[m.start():end].strip()
            if len(body) > len(best):
                best = body
        if best:
            out.append(best)
    return "\n".join(out) if out else text


def pezzi(text: str, size: int, max_pezzi: int) -> list[str]:
    """`text` in at most `max_pezzi` pieces of at most `size` characters, cut between lines (a longer line is cut
    where it must)."""
    out: list[str] = []
    cur = ""
    for line in text.splitlines():
        while len(line) > size:
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:size])
            line = line[size:]
        if not line:
            continue
        if cur and len(cur) + 1 + len(line) > size:
            out.append(cur)
            cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
        if len(out) >= max_pezzi:
            return out[:max_pezzi]
    if cur:
        out.append(cur)
    return out[:max_pezzi]


# --- verification -----------------------------------------------------------------------------------------------

_QUOTES = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "\xa0": " ", "–": "-", "—": "-"})
_NUMBER = re.compile(r"\d(?:[\d,.]*\d)?")
MIN_QUOTE_CHARS = 20


def normalizza(text: str) -> str:
    """One space between words, plain quotes and dashes: the form the checks compare."""
    return " ".join(text.translate(_QUOTES).split())


def numeri(s: str) -> list[str]:
    """The numbers written in `s`, as written («1,234.5», «12»)."""
    return _NUMBER.findall(s or "")


def _present(token: str, text: str) -> bool:
    return re.search(rf"(?<![\d.,]){re.escape(token)}(?![\d]|[.,]\d)", text) is not None


def numero_presente(n: str, text: str) -> bool:
    """`n` is in the (normalized) text as a whole number: verbatim, or with its thousands separators left out."""
    n = n.strip()
    if not n or not n[0].isdigit():
        return False
    if _present(n, text):
        return True
    bare = n.replace(",", "")
    return _present(bare, text.replace(",", "")) if bare != n or "," in text else False


def citazione_presente(quote: str, text: str) -> bool:
    """A quote of at least MIN_QUOTE_CHARS characters found in the text (case and spacing ignored)."""
    q = normalizza(quote).lower()
    return len(q) >= MIN_QUOTE_CHARS and q in text.lower()


# --- red flags by rule ------------------------------------------------------------------------------------------

ALLARMI = ("going_concern", "restatement", "diluizione", "taglio_guidance")
_ITEM_FLAGS = {"4.02": "restatement", "1.03": "going_concern", "3.02": "diluizione"}
_OFFERING_FORMS = frozenset({"424B5", "424B3", "424B2", "S-3", "S-1"})
_GOING_CONCERN = re.compile(r"substantial doubt[^.]{0,200}going concern|going concern[^.]{0,120}substantial doubt"
                            r"|continuit[àa] aziendale", re.IGNORECASE)


def allarmi_regola(tipo: str, voci: list[str], text: str) -> list[dict]:
    """The red flags certain without the model: the 8-K items (4.02 non-reliance → restatement, 1.03 bankruptcy →
    going_concern, 3.02 unregistered sales of equity → diluizione), an offering prospectus (diluizione) and the going
    concern doubt written in the text."""
    found: dict[str, dict] = {}
    for v in voci:
        if v in _ITEM_FLAGS:
            found.setdefault(_ITEM_FLAGS[v], {"tipo": _ITEM_FLAGS[v], "fonte": "regola", "voce": v})
    if tipo.upper().removesuffix("/A") in _OFFERING_FORMS:
        found.setdefault("diluizione", {"tipo": "diluizione", "fonte": "regola", "voce": tipo})
    m = _GOING_CONCERN.search(text or "")
    if m:
        found.setdefault("going_concern", {"tipo": "going_concern", "fonte": "regola",
                                           "citazione": m.group(0)[:300]})
    return [found[k] for k in ALLARMI if k in found]
