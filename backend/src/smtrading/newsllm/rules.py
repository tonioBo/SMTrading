"""What the code decides on top of the model's card (pure).

- `rule_grave`: the «grave» flag computed in code (spike round 2: with the model's own flag, «model OR rule» found 6
  of the 7 grave cases with no false alarm). Keywords in English and Italian on the headline; a few soft words
  («warning», «slashes», «plunges») count only when the model read the news as negative; a negative guidance,
  capital or legal news on a verified symbol counts without a keyword (not on an opinion piece, `opinion_piece`). The soft words do not count in a
  commentator's attribution («…, Warns M.G. Siegler.», «“…” says Jim Cramer»): an opinion, not a company event;
  when a quoted statement is credited mid-headline («“an Albatross,” Says Top VC Steve Jurvetson. That’s a
  Warning»), not anywhere in that headline. A negative capital/dividend news counts without a hard keyword only with
  a capital or dividend event in the headline (cut, suspended, offering, buyback halted…): «…Pushing Its Dividend
  Yield to 2%» is the price falling, not a company event.
- `opinion_piece` / `final_grave`: the model's grave flag does not count on a question, a valuation estimate or a
  commentary («…Could Be 22% Below Fair Value…», «…Has Investors Hearing Alarm Bells», «Did … Investment
  Narrative?»: grave by the model only in the live round of 09/12 13:00) unless a hard or legal keyword is there too;
  the sentinel and the lab's `grave` act on `final_grave`, the model's flag stays stored as it said.
- `verify_symbol`: the symbol the model named freely is kept only when the headline cites it (its ticker as a word,
  or the company's name) and it is one of the provider's tags (a tag with the same base keeps its suffix: STLA →
  STLA.MI) or in the catalog. A tag alone is not enough (live round of 09/12: «Ducommun…» tagged AIR.PA, «NICE…»
  tagged A2A.MI, kept by the model). An invented ticker (Ducommun → DUK, Duke Energy) is dropped: no alert ever
  goes to a title the headline does not talk about.
- `verify_titoli`: every company the model listed (r3, «titoli») passes `verify_symbol` on the headline and the
  provider's text; the principale is the verified symbol; the others that do not resolve are dropped and counted.
- `rating_subject` / `pick_subject`: on an analyst's rating the subject is the rated company, never the firm giving
  the rating. «BNP Paribas cuts Tesla to Underperform» tagged BNP.PA by the source became BNP.PA (verified, being a
  tag) in the first live round of 09/12: a false alert for whoever holds BNP. When the verified symbol is cited
  right before a rating verb, it is replaced by the one company named after the verb (a tag first, then the
  catalog), or dropped.
"""

import re
from collections.abc import Iterable

from smtrading.newsllm.prompt import Card, Titolo

# every alternative starts at a word boundary not after a hyphen («supercharged», «discharged», «unhalted»,
# «Anti-Fraud» are not grave)
GRAVE_KW = re.compile(
    r"(?<!-)\b(?:downgrad|(?:cuts?|lowers?) .{0,40}\bto (underperform|underweight|sell|neutral|hold|equal[- ]weight|market perform)"
    r"|profit warning|(cuts?|lowers?|slash\w*|trims?|withdraws?) .{0,30}(guidance|outlook|forecast)"
    r"|bankrupt|chapter 11|insolven|delist|halted\b|suspend"
    r"|public offering|share offering|dilut|capital raise|rights issue"
    r"|taglia (le )?(stime|guidance)|abbassa (le )?(stime|guidance)|aumento di capitale|sospes|fallimento"
    r"|declass|bocciat|bancarotta|insolvenza)", re.IGNORECASE)
# authorities, courts, fraud: only with direzione = negativa («Coinbase Participates in Collaborative Anti-Fraud
# Sprint with UK Law Enforcement», read as neutra, flagged COIN in the first live round)
LEGAL_KW = re.compile(r"(?<!-)\b(?:investigat|probe\b|subpoena|charged\b|fraud|indagin|frode)", re.IGNORECASE)
# only with direzione = negativa (spike: «BNP Paribas Sends Brutal Warning on Tesla Stock» had no keyword)
SOFT_KW = re.compile(r"\bwarn(ing|s)?\b|\bbrutal\b|\bslash\w*|\bplung\w*|\btumbl\w*|\bcrolla|\bcrollo\b", re.IGNORECASE)
# a commentator's opinion, not a company event (live round of 09/12 10:30: «Google Is “Not Monetizing Those
# Searches” Like Web Searches, Warns M.G. Siegler.»): a trailing «, warns <Name>» / «— says <Name>», and a quoted
# statement attributed that way, are removed before looking for the soft words. Only the soft words: the hard and
# legal keywords count wherever they are.
_SPEAKER = (r"(?:(?i:analyst|strategist|economist|investor|commentator|expert|billionaire|veteran|former|famed"
            r"|top|vc|legendary|star|short\s+seller|fund\s+manager)\s+)*"
            r"(?!(?i:of|on|about|over|against|that|the|an?|its|it|investors|shareholders|customers)\b)"
            r"[A-Z][\w.'’-]*(?:\s+[A-Z][\w.'’-]*){0,3}")
_ATTRIBUTION = re.compile(rf"(?:\s*[,—–-]|(?<=[”\"]))\s*(?i:warns|says|cautions)\s+{_SPEAKER}[\s.!]*$")
_QUOTED = re.compile(r"[“\"][^”\"]{3,}[”\"]")
# a quoted statement credited right after its closing quote, anywhere in the headline (live round of 09/12 11:00:
# «Waymo’s Sensor Stack Is “an Albatross,” Says Top VC Steve Jurvetson. That’s a Warning»): the soft words do not
# count anywhere in that headline
_QUOTE_CREDIT = re.compile(rf"[“\"][^”\"]{{3,}}[”\"]\s*[,—–-]?\s*(?i:warns|says|cautions)\s+{_SPEAKER}")
# a capital or dividend event: the capitale_dividendi tipo counts without a hard keyword only with one of these
# (live round of 09/12: «Oracle Stock Is Down 55% in a Year, Pushing Its Dividend Yield to 2%» is not one)
CAPITAL_EVENT_KW = re.compile(
    r"(?<!-)\b(?:(?:cuts?|cutting|slash\w*|omit\w*|reduc\w*|eliminat\w*|scrap\w*|halt\w*|pause\w*|suspen\w*)"
    r"\W+(?:\w+\W+){0,3}?(?:dividend|payout|buyback|repurchase)"
    r"|(?:dividend|payout|buyback|repurchase)s?\s+(?:cut|suspen\w*|omission|reduc\w*|halt\w*|paus\w*|elimination)"
    r"|offering|dilut|capital raise|rights issue|aumento di capitale"
    r"|(?:taglio|sospensione|riduzione)\W+(?:\w+\W+){0,2}?(?:dividendo|cedola|buyback)"
    r"|(?:taglia|sospende|riduce)\W+(?:\w+\W+){0,2}?(?:dividendo|cedola|buyback))", re.IGNORECASE)
GRAVE_TIPI = frozenset({"stime_guidance", "capitale_dividendi", "legale_regolatorio"})

# English words that are also tickers: never a citation by themselves
COMMON_WORDS = frozenset({
    "A", "AI", "ALL", "AN", "AND", "ARE", "AS", "AT", "BE", "BIG", "BY", "CAN", "CAR", "CEO", "DO", "EU", "FOR",
    "GO", "HAS", "IN", "IS", "IT", "LOW", "MAN", "NEW", "NOW", "OF", "ON", "ONE", "OPEN", "OR", "OUT", "SO", "THE",
    "TO", "TWO", "UK", "UP", "US", "USA", "WAY", "WELL", "WIN", "YOU",
})
# first words of company names too common to cite the company alone
GENERIC_WORDS = frozenset({
    "bank", "first", "american", "general", "united", "national", "global", "international", "energy", "capital",
    "financial", "health", "digital", "new", "power", "royal", "china", "us", "west", "east", "north", "south",
    "banca", "banco", "credit", "trust", "group", "real", "public", "great", "western", "eastern", "pacific",
    "atlantic", "standard", "federal", "southern", "northern", "data", "technologies", "technology", "air",
})
# brands a headline uses instead of the listed company's name (the base ticker, or the whole symbol for a name of
# one listing only → lowercase words). The Italian titles of the real account (decision 506) whose usual name is not
# the start of the catalog's: «Campari» for «Davide Campari-Milano N.V.» (live round of 09/12 13:00: the grave news
# lost its symbol), «Fineco» for «FinecoBank Banca Fineco», «Inwit» for «Infrastrutture Wireless Italiane»…
BRANDS: dict[str, tuple[str, ...]] = {
    "GOOGL": ("google", "youtube", "waymo"), "GOOG": ("google", "youtube", "waymo"),
    "META": ("facebook", "instagram", "whatsapp"), "AMZN": ("aws",), "LLY": ("lilly",),
    "G": ("generali",), "MC": ("lvmh", "louis vuitton"), "BMPS": ("monte dei paschi", "mps"),
    "CPR.MI": ("campari",), "FBK.MI": ("fineco",), "INW.MI": ("inwit",), "BMED.MI": ("mediolanum",),
    "BC.MI": ("cucinelli",), "BAMI.MI": ("bpm",), "STMMI.MI": ("stmicro", "st microelectronics"),
}
# never the first two words of a name by themselves («United States Steel», «Bank of America»)
_NOT_A_START = frozenset({"of", "and", "the", "de", "di", "la", "le", "del", "states", "kingdom", "arab", "for"})
_SUFFIXES = frozenset({
    "inc", "incorporated", "corp", "corporation", "co", "company", "ltd", "limited", "plc", "spa", "s", "p", "a",
    "nv", "sa", "ag", "se", "group", "holding", "holdings", "the", "class", "b", "c", "adr", "llc", "lp", "oyj",
    "ab", "asa", "as", "n", "v",
})


def rule_grave(title: str, card: Card, verified: str | None) -> bool:
    neg = card.direzione == "negativa"
    if GRAVE_KW.search(title):
        return True
    if neg and (LEGAL_KW.search(title) or SOFT_KW.search(_without_commentary(title))):
        return True
    if card.tipo == "capitale_dividendi" and not CAPITAL_EVENT_KW.search(title):
        return False
    if opinion_piece(title):  # the tipo alone is the model's reading: not on a question or a valuation piece
        return False
    return bool(neg and verified and card.tipo in GRAVE_TIPI)


# opinion, valuation and commentary pieces: not a company event (live round of 09/12 13:00-14:00, grave by the model
# only: «Iveco Group (BIT:IVG) Could Be 22% Below Fair Value After Tata Motors Bid», «Amplifon’s Big Bet Has
# Investors Hearing Alarm Bells», «Did Flat Quarterly Revenue Just Shift Moncler's (BIT:MONC) Investment Narrative?»)
OPINION_KW = re.compile(
    r"\?|^\W*(?:did|is|are|could|should|would|will|can|does|do|has|have|why|what|how)\b"
    r"|\bhere(?:'|’)?s\b|\bhere is\b|\bthis is why\b"
    r"|\bfair value\b|\bundervalued\b|\bovervalued\b|\bintrinsic value\b|\bupside\b"
    r"|\bnarrative\b|\balarm bells?\b|\bbig bet\b|\bshould you\b|\bis it time to\b|\bbuy the dip\b"
    r"|\bstocks? to (?:buy|sell|avoid|watch|own|hold)\b|\breasons? (?:to|why)\b|\b(?:investment|bull|bear) (?:thesis|case)\b"
    r"|\b(?:means|mean) for investors\b|\bwhat investors (?:need to|should) know\b|\btop picks?\b",
    re.IGNORECASE)


def opinion_piece(title: str) -> bool:
    """True for a question, a valuation estimate or a commentary («here's why», «should you buy», «narrative»,
    «alarm bells»), unless the headline also has a hard or legal keyword (`GRAVE_KW`, `LEGAL_KW`: «Why Moncler Is
    Down After a Downgrade» stays an event). The model's grave flag does not count on one (`final_grave`)."""
    if GRAVE_KW.search(title) or LEGAL_KW.search(title):
        return False
    return OPINION_KW.search(title.strip()) is not None


def final_grave(title: str, *, grave_modello: bool, grave_regola: bool) -> bool:
    """The grave the sentinel acts on: the rule's, or the model's when the headline is not an opinion piece. The
    model's flag stays stored as it said (the lab compares it)."""
    return grave_regola or (grave_modello and not opinion_piece(title))


def _without_commentary(title: str) -> str:
    """The headline without a commentator's attribution and, when there is one, without the quoted statements; empty
    when a quoted statement is credited mid-headline (`_QUOTE_CREDIT`)."""
    if _QUOTE_CREDIT.search(title):
        return ""
    stripped = _ATTRIBUTION.sub("", title)
    return _QUOTED.sub(" ", stripped) if stripped != title else title


def name_core(name: str) -> str:
    """The company's name without punctuation and corporate suffixes, lowercase («Intesa Sanpaolo S.p.A.» →
    «intesa sanpaolo»)."""
    words = re.sub(r"[^\w\s]", " ", (name or "").lower()).split()
    while words and words[-1] in _SUFFIXES:
        words.pop()
    if words and words[0] == "the":
        words = words[1:]
    return " ".join(words)


def _word_in(text: str, phrase: str, flags: int = 0) -> bool:
    return re.search(rf"(?<![\w.]){re.escape(phrase)}(?![\w])", text, flags) is not None


def cited(title: str, symbol: str, name: str | None) -> bool:
    """True when the headline cites the instrument: its ticker (base, before the suffix) as a whole word, written
    as a ticker (upper case, not a common English word), or its name, compared without punctuation («S&P Global»):
    the whole core, its first two words («Capital One») or its first word, when distinctive; or a known brand
    (`BRANDS`: «Google» for GOOGL, «Campari» for CPR.MI)."""
    base = symbol.split(".")[0]
    if len(base) >= 2 and base not in COMMON_WORDS and _word_in(title, base):
        return True
    low = " ".join(re.sub(r"[^\w\s]", " ", title.lower()).split())
    if any(_word_in(low, b) for b in BRANDS.get(symbol.upper(), ()) + BRANDS.get(base, ())):
        return True
    core = name_core(name or "")
    if not core:
        return False
    if _word_in(low, core):
        return True
    words = core.split()
    if (len(words) >= 3 and words[0] not in _NOT_A_START and len(words[1]) >= 3
            and words[1] not in GENERIC_WORDS and words[1] not in _NOT_A_START
            and _word_in(low, f"{words[0]} {words[1]}")):
        return True
    first = words[0]
    return len(first) >= 4 and first not in GENERIC_WORDS and _word_in(low, first)


def verify_symbol(model_symbol: str | None, tags: list[str], title: str, catalog: dict[str, str]) -> str | None:
    """The verified symbol, or None. `catalog`: the candidate symbols found in the catalog (the model's symbol, the
    same + «.MI», the provider's tags) → the instrument's name. A tag alone is not enough: the headline must name it
    too (`cited`; a tag not in the catalog only by its ticker)."""
    if not model_symbol:
        return None
    sym = model_symbol.strip().upper()
    upper_tags = [t.strip().upper() for t in tags if t and t.strip()]
    for t in upper_tags:
        if (t == sym or ("." in t and t.split(".")[0] == sym)) and cited(title, t, catalog.get(t)):
            return t
    for cand in (sym, f"{sym}.MI"):
        if cand in catalog and cited(title, cand, catalog[cand]):
            return cand
    return None


def verify_titoli(titoli: Iterable[Titolo], principale: str | None, direzione: str, model_symbol: str | None,
                  tags: list[str], text: str, catalog: dict[str, str]) -> tuple[list[dict[str, str]], int]:
    """([{simbolo, ruolo, direzione}], dropped): the verified principale first (with the card's `direzione`), then each
    other title the model named, verified (`verify_symbol` on `text`: headline and provider's text), once each; a
    secondary named «principale» becomes «citato». The model's own principale (`model_symbol`) is never counted as
    dropped (`simbolo` already says what became of it)."""
    out: list[dict[str, str]] = []
    if principale:
        out.append({"simbolo": principale, "ruolo": "principale", "direzione": direzione})
    seen = {principale} if principale else set()
    model_sym = (model_symbol or "").strip().upper()
    dropped = 0
    for t in titoli:
        if t.simbolo == model_sym or (principale and t.simbolo in (principale, principale.split(".")[0])):
            continue
        v = verify_symbol(t.simbolo, tags, text, catalog)
        if v is None:
            dropped += 1
            continue
        if v in seen:
            continue
        seen.add(v)
        out.append({"simbolo": v, "ruolo": "citato" if t.ruolo == "principale" else t.ruolo,
                    "direzione": t.direzione})
    return out, dropped


def candidates(model_symbol: str | None) -> list[str]:
    """The symbols to look up in the catalog for `verify_symbol`."""
    if not model_symbol:
        return []
    sym = model_symbol.strip().upper()
    return [sym] if sym.endswith(".MI") else [sym, f"{sym}.MI"]


# a rating verb right after the firm: these always are an analyst's action
_RATING_VERB = r"(?:downgrades|upgrades)\b"
# these only when the rest of the headline speaks of a rating («Intel raises full-year guidance», «Abbott Initiates
# VOYAGER Clinical Trial», «Vistra Maintains Growth Outlook» are not one)
_RATING_VERB_SOFT = (r"(?:cuts?|raises?|lowers?|lifts?|trims?|boosts?|adjusts?|sets?|sends?|issues?|warns?|"
                     r"slashes|hikes?|moves?|initiates?|reiterates?|maintains?|resumes?|assumes?|starts?)\b")
_RATING_WORDS = re.compile(
    r"\b(?:underperform|outperform|underweight|overweight|equal[- ]weight|market perform|sell|buy|hold|neutral"
    r"|price target|target|PT|rating|warning|coverage)\b", re.IGNORECASE)
# the rated company follows one of these; the firm giving the rating never does
_AFTER_PREPOSITION = re.compile(r"\b(?:on|of|for|to|at|by|from|in|about)\s+$", re.IGNORECASE)
# words after the verb that never name the rated company
_NOT_A_NAME = frozenset({
    "underperform", "outperform", "underweight", "overweight", "equal", "weight", "market", "perform", "sell", "buy",
    "hold", "neutral", "price", "target", "targets", "rating", "ratings", "warning", "brutal", "stock", "stocks",
    "shares", "share", "coverage", "after", "from", "with", "the", "its", "their", "amid", "over", "into", "strong",
    "outlook", "estimates", "estimate", "says", "sees", "following", "talks", "merger", "end", "ends",
})


def _citations(symbol: str, name: str | None) -> list[str]:
    """How a headline can name the instrument: its ticker (base), its name's core, the core's first word."""
    out = []
    base = symbol.split(".")[0]
    if len(base) >= 2 and base not in COMMON_WORDS:
        out.append(re.escape(base))
    core = name_core(name or "")
    if core:
        out.append(r"\s+".join(re.escape(w) for w in core.split()))
        first = core.split()[0]
        if len(first) >= 4 and first not in GENERIC_WORDS:
            out.append(re.escape(first))
    return out


def rating_subject(title: str, symbol: str, name: str | None) -> str | None:
    """The headline after the rating verb when `symbol` is the firm giving the rating («BNP Paribas cuts Tesla to
    Underperform» → «Tesla to Underperform»), else None. The firm is cited right before the verb (one more word
    allowed: «BNP Paribas Exane cuts», not «and») and not after a preposition («… on Arista Networks and Sets Price
    Target»); the ticker is matched as written, the name in any case."""
    for cit in _citations(symbol, name):
        flags = 0 if cit == re.escape(symbol.split(".")[0]) else re.IGNORECASE
        verb = rf"(?i:(?P<strict>{_RATING_VERB})|{_RATING_VERB_SOFT})"
        pat = re.compile(rf"(?<![\w.]){cit}(?:\s+(?!(?i:and|or)\b)[A-Za-z][\w'-]*)??\s+{verb}(?P<after>.*)$",
                         flags)
        for m in pat.finditer(title):
            if _AFTER_PREPOSITION.search(title[:m.start()]):  # «… on Arista Networks and Sets Price Target»
                continue
            after = m.group("after").strip()
            if after and (m.group("strict") or _RATING_WORDS.search(after)):
                return after
    return None


def name_words(subject: str) -> list[str]:
    """The words of `subject` that may start a company's name (lowercase, for the catalog lookup)."""
    out: list[str] = []
    for w in re.findall(r"[A-Za-z][\w&'-]*", subject):
        low = w.lower()
        if w[0].isupper() and len(low) >= 3 and low not in _NOT_A_NAME and low not in out:
            out.append(low)
    return out[:8]


def pick_subject(subject: str, tags: dict[str, str | None], catalog: dict[str, str], *, firm: str) -> str | None:
    """The rated company: the one provider tag cited in `subject`, else the one catalog instrument named there (a
    whole name beats a first word); never the firm (nor an instrument with the firm's name). None when there is no
    such company or more than one."""
    firm_core = name_core(catalog.get(firm) or tags.get(firm) or "")

    def ok(sym: str, name: str | None) -> bool:
        return sym != firm and not (firm_core and name_core(name or "") == firm_core)

    hits = [t for t, n in tags.items() if ok(t, n) and cited(subject, t, n)]
    if len(hits) == 1:
        return hits[0]
    if hits:
        return None
    low = subject.lower()
    whole = [s for s, n in catalog.items() if ok(s, n) and name_core(n) and _word_in(low, name_core(n))]
    if whole:
        return whole[0] if len(whole) == 1 else None
    first = [s for s, n in catalog.items() if ok(s, n) and cited(subject, s, n)]
    return first[0] if len(first) == 1 else None
