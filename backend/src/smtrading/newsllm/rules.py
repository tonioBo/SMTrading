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
- Gold set of 11/12 (200 labelled news, code-side errors): names compared without accents and with the English names
  of European issuers (`BRANDS`: «Munich Re»), a share class or a European listing of the model's bare ticker (MOG →
  MOG-A, OHLA → OHLA.MC), a ticker never cited inside another issuer's brand («Groupe ADP») nor with another
  exchange («(OB:AFG)»), nor a name followed by another legal form («IREN Limited»); `resolve_subject`: the company
  rated after the verb, or the one leading the headline by name. The rule: no warning without the company's figures
  (`WARN_KW`), no author's «(Downgrade)» tag, the legal and guidance tipi only with an authority's action or a
  forecast (`LEGAL_EVENT_KW`, `GUIDANCE_EVENT_KW`), never a shareholder-rights firm's «investigation» (`LAW_FIRM`).
"""

import re
import unicodedata
from collections.abc import Callable, Iterable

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
SOFT_KW = re.compile(r"\bbrutal\b|\bslash\w*|\bplung\w*|\btumbl\w*|\bcrolla|\bcrollo\b", re.IGNORECASE)
# a warning counts (with direzione = negativa) only on the company's figures or stock (gold set of 11/12: «Eli
# Lilly's Japanese Unit Warns of Supply Limits for Mounjaro» is not a profit warning)
WARN_KW = re.compile(
    r"\bwarn(?:s|ed|ing)?\b(?:\W+[\w'’-]+){0,4}?\W+(?:profits?|earnings|sales|revenues?|results|margins?|loss(?:es)?"
    r"|demand|guidance|outlook|forecasts?|cash|dividends?|impairments?|write-?downs?|charges?|shortfall|miss\w*"
    r"|slowdown|declin\w*|weak\w*|lower|stocks?|shares|orders|bookings|growth|debt|liquidity|going concern)\b"
    r"|\b(?:revenue|sales|earnings|profit|margin|guidance) warning\b", re.IGNORECASE)
# a Seeking Alpha author's rating tag at the end of the headline («S&P 500: The Bounce Is Hitting Resistance…
# (Downgrade)», gold set of 11/12): the author's view, not a rating action on a company
_AUTHOR_TAG = re.compile(r"\(\s*(?:rating\s+)?(?:downgrade|upgrade)d?\s*\)", re.IGNORECASE)
# a shareholder-rights law firm's «investigation» (a call for plaintiffs, not an authority's: gold set of 11/12,
# «Levi & Korsinsky Commences Investigation into Salesforce…», «Investor Rights Firm Investigates…»)
LAW_FIRM = re.compile(
    r"\b(?:law firm|investor rights firm|shareholder rights|investor alert|LLP|P\.C\.|Esq\.?|Levi\s*&\s*Korsinsky"
    r"|Pomerantz|Rosen Law|Bragar Eagel|Faruqi|Kessler Topaz|Bronstein|Robbins Geller|Glancy|Schall Law"
    r"|Kirby McInerney|Gainey McKenna|Johnson Fistel|Halper Sadeh|Ademi|Rigrodsky|Block\s*&\s*Leviton"
    r"|Bernstein Liebhard|Hagens Berman|Portnoy Law|Holzer|commences (?:an )?investigation"
    r"|investigation on behalf of|lead plaintiff)", re.IGNORECASE)
# the legal tipo counts without a hard keyword only with an authority's or a court's action (gold set of 11/12:
# «Robinhood Addresses Cybersecurity and Encryption Standards», «Principal Financial Group Reports System
# Disruption Following Suspicious Activity», «TotalEnergies Threatens to Sue Germany» are not one)
LEGAL_EVENT_KW = re.compile(
    r"(?<!-)\b(?:SEC|DOJ|FTC|FDA|EMA|CFTC|FCA|ESMA|ECB|BaFin|Consob|AMF|CNMV|regulators?|watchdogs?|authorit(?:y|ies)"
    r"|prosecutors?|attorneys? general|justice department|department of justice|court|judge|jury|verdict|ruling"
    r"|fined?|fines|penalt\w*|sanction\w*|bans?|banned|recalls?|indict\w*|raid\w*|subpoena\w*|charged|probes?"
    r"|investigat\w*|criminal|material weakness\w*|restat\w*|NT 10-[KQ]|delist\w*|complete response letter"
    r"|outlook to negative|negative outlook|creditwatch|downgrad\w*|trading halt|halts? trading|EU|European Commission"
    r"|short[- ]sell\w*|shorted by|short report|regulatory (?:scrutiny|action|review)"
    r"|multa\w*|sanzion\w*|indagin\w*|sequestr\w*|tribunale|procura"
    r"|antitrust(?!\s+(?:violations?|lawsuits?|suits?|claims?|complaints?)\b))\b", re.IGNORECASE)
# the guidance tipo counts without a hard keyword only with a forecast in the headline (gold set of 11/12:
# «Salesforce’s CFO Sees “Not Any Deceleration…” Its Backlog Growth Just Slowed» is not one; «Munich Re Expects Net
# Profit to Fall Next Year» is)
GUIDANCE_EVENT_KW = re.compile(
    r"\b(?:guidance|outlook|forecasts?|projections?|targets?|estimates?|previsioni|stime|obiettiv\w*)\b"
    r"|\b(?:expects?|sees|predicts?|projects?|anticipates?|prevede)\b(?:\W+[\w'’-]+){0,5}?\W+"
    r"(?:fall\w*|declin\w*|drop\w*|lower|loss\w*|below|weak\w*|shrink\w*|miss\w*|down|calo)\b", re.IGNORECASE)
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
    "deutsche", "koninklijke", "compagnie", "societe", "groupe", "svenska", "industria", "telefonaktiebolaget",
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
    # the English (or short) names of European issuers whose catalog name a headline never writes (gold set of 11/12:
    # «Munich Re Expects Net Profit to Fall Next Year» lost MUV2.DE; «Jefferies Upgrades Groupe ADP» became ADP,
    # Automatic Data Processing; «Maserati’s new turnaround bet…» became RACE.MI). Folded, lowercase, punctuation
    # as spaces («saint gobain», «h m»).
    "MUV2.DE": ("munich re",), "HNR1.DE": ("hannover re",), "ADP.PA": ("groupe adp", "aeroports de paris"),
    "STLAM.MI": ("maserati", "jeep", "peugeot", "chrysler", "alfa romeo", "citroen", "lancia"),
    "STLAP.PA": ("maserati", "jeep", "peugeot", "chrysler", "alfa romeo", "citroen", "lancia"),
    "ML.PA": ("michelin",), "SGO.PA": ("saint gobain",), "ITX.MC": ("inditex", "zara"), "SAN.MC": ("santander",),
    "SAB.MC": ("sabadell",), "ERIC-B.ST": ("ericsson",), "LHA.DE": ("lufthansa",), "AI.PA": ("air liquide",),
    "CFR.SW": ("richemont", "cartier"), "ABI.BR": ("ab inbev", "anheuser busch"), "AF.PA": ("air france",),
    "HM-B.ST": ("h m", "hennes"), "MAERSK-A.CO": ("maersk",), "MAERSK-B.CO": ("maersk",), "ORSTED.CO": ("orsted",),
    "LISN.SW": ("lindt",), "DB1.DE": ("deutsche boerse",), "GLE.PA": ("socgen",), "VOW3.DE": ("vw",),
    "VOW.DE": ("vw",), "CDI.PA": ("dior",), "EL.PA": ("luxottica",),
}
# never the first two words of a name by themselves («United States Steel», «Bank of America»)
_NOT_A_START = frozenset({"of", "and", "the", "de", "di", "la", "le", "del", "states", "kingdom", "arab", "for"})
_SUFFIXES = frozenset({
    "inc", "incorporated", "corp", "corporation", "co", "company", "ltd", "limited", "plc", "spa", "s", "p", "a",
    "nv", "sa", "ag", "se", "group", "holding", "holdings", "the", "class", "b", "c", "adr", "llc", "lp", "oyj",
    "ab", "asa", "as", "n", "v", "aktiengesellschaft", "kgaa", "publ", "abp", "sgps", "anonyme", "societe",
    "commandite", "par", "actions", "en", "europeenne",
})
# leading words a headline drops («Koninklijke Philips» → «Philips», «AB Volvo» → «Volvo», «L'Air Liquide»)
_PREFIXES = frozenset({"the", "ab", "koninklijke", "l"})


def _hard(title: str) -> bool:
    """A hard keyword (`GRAVE_KW`) outside an author's rating tag (`_AUTHOR_TAG`)."""
    return GRAVE_KW.search(_AUTHOR_TAG.sub(" ", title)) is not None


def rule_grave(title: str, card: Card, verified: str | None) -> bool:
    neg = card.direzione == "negativa"
    if _hard(title):
        return True
    law_firm = LAW_FIRM.search(title) is not None
    if neg and LEGAL_KW.search(title) and not law_firm:
        return True
    plain = _without_commentary(title)
    if neg and (SOFT_KW.search(plain) or WARN_KW.search(plain)):
        return True
    if card.tipo == "capitale_dividendi" and not CAPITAL_EVENT_KW.search(title):
        return False
    if card.tipo == "legale_regolatorio" and (law_firm or not LEGAL_EVENT_KW.search(title)):
        return False
    if card.tipo == "stime_guidance" and not GUIDANCE_EVENT_KW.search(_QUOTED.sub(" ", title)):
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
    if _hard(title) or LEGAL_KW.search(title):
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


def fold(text: str) -> str:
    """The text without accents («Münchener Rück» → «Munchener Ruck», «Nestlé» → «Nestle»): a headline in English
    often drops them."""
    return "".join(ch for ch in unicodedata.normalize("NFKD", text or "") if not unicodedata.combining(ch))


def _plain(text: str) -> str:
    """Folded, lowercase, every punctuation mark a space (positions kept as far as the folding keeps them)."""
    return re.sub(r"[^\w\s]", " ", fold(text).lower())


def name_core(name: str) -> str:
    """The company's name without accents, punctuation, corporate suffixes and a leading «The»/«Koninklijke»/«AB»,
    lowercase («Intesa Sanpaolo S.p.A.» → «intesa sanpaolo», «Koninklijke Philips N.V.» → «philips»)."""
    words = _plain(name or "").split()
    while words and words[-1] in _SUFFIXES:
        words.pop()
    while len(words) > 1 and words[0] in _PREFIXES:
        words = words[1:]
    return " ".join(words)


def _word_in(text: str, phrase: str, flags: int = 0) -> bool:
    return re.search(rf"(?<![\w.]){re.escape(phrase)}(?![\w])", text, flags) is not None


def _span(text: str, phrase: str, flags: int = 0) -> tuple[int, int] | None:
    """Where `phrase` stands in `text` as whole words (any run of spaces between its words), or None."""
    pat = r"\s+".join(re.escape(w) for w in phrase.split())
    if not pat:
        return None
    m = re.search(rf"(?<![\w.]){pat}(?![\w])", text, flags)
    return (m.start(), m.end()) if m else None


def _aliases(symbol: str) -> tuple[str, ...]:
    base = symbol.split(".")[0]
    return BRANDS.get(symbol.upper(), ()) + (BRANDS.get(base, ()) if base != symbol.upper() else ())


def _others_aliases(plain: str, symbol: str) -> list[tuple[int, int]]:
    """The spans of the headline that are another issuer's brand («Groupe ADP» is Aéroports de Paris): a ticker
    written inside one is not a citation of the ticker's company."""
    own = set(_aliases(symbol))
    out = []
    for alias in {a for aa in BRANDS.values() for a in aa} - own:
        sp = _span(plain, alias)
        if sp and len(alias.split()) > 1:
            out.append(sp)
    return out


# a ticker written with its exchange («AF Gruppen (OB:AFG)», «Moncler's (BIT:MONC)») is that exchange's listing: the
# catalog's suffix it stands for («» for the US ones)
_EXCHANGES = {
    "NYSE": "", "NASDAQ": "", "NASDAQGS": "", "NASDAQGM": "", "NASDAQCM": "", "NYSEAMERICAN": "", "NYSEAM": "",
    "NYSEARCA": "", "OB": "OL", "OSE": "OL", "OM": "ST", "XTRA": "DE", "DB": "DE", "BIT": "MI", "ENXTPA": "PA",
    "ENXTAM": "AS", "ENXTBR": "BR", "ENXTLS": "LS", "BME": "MC", "SWX": "SW", "CPSE": "CO", "HLSE": "HE",
    "WBAG": "VI", "ISE": "IR",
}
_EXCHANGE_BEFORE = re.compile(r"\b([A-Za-z]{2,12}):\s*$")


def _other_exchange(folded: str, at: int, symbol: str) -> bool:
    """True when the ticker at `at` is written with an exchange whose listings are not `symbol`'s."""
    m = _EXCHANGE_BEFORE.search(folded[:at])
    if not m or m.group(1).upper() not in _EXCHANGES:
        return False
    suffix = symbol.split(".")[1] if "." in symbol else ""
    return _EXCHANGES[m.group(1).upper()] != suffix


# a legal form written right after a name must be the catalog name's («Citi Initiates Coverage of IREN Limited» is not
# Iren S.p.A.)
_FORMS = {"inc": "inc", "incorporated": "inc", "corp": "corp", "corporation": "corp", "ltd": "ltd", "limited": "ltd",
          "plc": "plc", "ag": "ag", "aktiengesellschaft": "ag", "spa": "spa", "nv": "nv", "se": "se", "asa": "asa",
          "oyj": "oyj", "llc": "llc"}


def _form_clash(plain: str, end: int, name: str | None) -> bool:
    """True when the headline writes, right after the name ending at `end`, a legal form the catalog's name lacks."""
    m = re.match(r"\s+(\w+)", plain[end:])
    if not m or m.group(1) not in _FORMS:
        return False
    words = re.sub(r"[^\w\s]", "", fold(name or "").lower()).split()  # «S.p.A.» → «spa»
    return not any(_FORMS.get(w) == _FORMS[m.group(1)] for w in words)


def _name_spans(plain: str, symbol: str, name: str | None, *, strong: bool = False) -> list[tuple[int, int]]:
    """The spans of the headline naming the instrument: its brands, its name's whole core, its first two words and
    (not `strong`) its distinctive first word; never one followed by another legal form (`_form_clash`)."""
    found = [sp for b in _aliases(symbol) if (sp := _span(plain, b))]
    core = name_core(name or "")
    if core:
        words = core.split()
        phrases = [core]
        if (len(words) >= 3 and words[0] not in _NOT_A_START and len(words[1]) >= 3
                and words[1] not in GENERIC_WORDS and words[1] not in _NOT_A_START):
            phrases.append(f"{words[0]} {words[1]}")
        if not strong and len(words[0]) >= 4 and words[0] not in GENERIC_WORDS:
            phrases.append(words[0])
        found += [sp for ph in phrases if (sp := _span(plain, ph)) and not _form_clash(plain, sp[1], name)]
    return found


def citation(title: str, symbol: str, name: str | None) -> tuple[int, int] | None:
    """Where the headline first cites the instrument, or None: its ticker (base, before the suffix) as a whole word,
    written as a ticker (upper case, not a common English word, not inside another issuer's brand: «Groupe ADP»), or
    its name, compared without accents and punctuation («S&P Global», «Nestle»): the whole core, its first two words
    («Capital One») or its first word, when distinctive; or a known brand (`BRANDS`: «Google» for GOOGL, «Campari»
    for CPR.MI, «Munich Re» for MUV2.DE)."""
    folded = fold(title)
    plain = _plain(title)
    found: list[tuple[int, int]] = []
    base = symbol.split(".")[0]
    if len(base) >= 2 and base not in COMMON_WORDS:
        masked = list(folded)
        if len(folded) == len(plain):
            for a, b in _others_aliases(plain, symbol):
                masked[a:b] = " " * (b - a)
        sp = _span("".join(masked), base)
        if sp and not _other_exchange(folded, sp[0], symbol):
            found.append(sp)
    found += _name_spans(plain, symbol, name)
    if not found:
        return None
    start = min(a for a, _ in found)
    return start, max(b for a, b in found if a == start)


def cited(title: str, symbol: str, name: str | None) -> bool:
    """True when the headline cites the instrument (`citation`)."""
    return citation(title, symbol, name) is not None


def verify_symbol(model_symbol: str | None, tags: list[str], title: str, catalog: dict[str, str],
                  cita: Callable[[str, str, str | None], bool] = cited) -> str | None:
    """The verified symbol, or None. `catalog`: the candidate symbols found in the catalog (the model's symbol, the
    same + «.MI», its share classes, its other European listings, the provider's tags) → the instrument's name. A tag alone is not enough: the headline must name it
    too (`cita`: `cited`, stricter for the
    European sources, `fontieu.cita`; a tag not in the catalog only by its ticker)."""
    if not model_symbol:
        return None
    sym = model_symbol.strip().upper()
    upper_tags = [t.strip().upper() for t in tags if t and t.strip()]
    for t in upper_tags:
        if (t == sym or ("." in t and t.split(".")[0] == sym)) and cita(title, t, catalog.get(t)):
            return t
    for cand in candidates(sym):
        if cand in catalog and cita(title, cand, catalog[cand]):
            return cand
    # another European listing of the bare ticker («OHLA» is OHLA.MC): the cited one, when one only
    if "." not in sym:
        listed = [k for k in catalog if k.split(".")[0] == sym and "." in k and cita(title, k, catalog[k])]
        if len({name_core(catalog[k]) for k in listed}) == 1:
            return min(listed, key=lambda k: (not k.endswith(".MI"), k))
    return None


def verify_titoli(titoli: Iterable[Titolo], principale: str | None, direzione: str, model_symbol: str | None,
                  tags: list[str], text: str, catalog: dict[str, str],
                  cita: Callable[[str, str, str | None], bool] = cited) -> tuple[list[dict[str, str]], int]:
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
        v = verify_symbol(t.simbolo, tags, text, catalog, cita)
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
    """The symbols to look up in the catalog for `verify_symbol`: the symbol, its Milan listing, and its share
    classes as the catalog writes them (gold set of 11/12: the model said MOG, the catalog has MOG-A; BRK.B → BRK-B)."""
    if not model_symbol:
        return []
    sym = model_symbol.strip().upper()
    if sym.endswith(".MI"):
        return [sym]
    out = [sym, f"{sym}.MI"]
    head, _, tail = sym.rpartition(".")
    if head and len(tail) == 1:  # a share class written with a dot
        out.append(f"{head}-{tail}")
    elif "." not in sym and "-" not in sym:
        out += [f"{sym}-A", f"{sym}-B"]
    return out


# a rating verb right after the firm: these always are an analyst's action
_RATING_VERB = r"(?:downgrades|upgrades)\b"
# these only when the rest of the headline speaks of a rating («Intel raises full-year guidance», «Abbott Initiates
# VOYAGER Clinical Trial», «Vistra Maintains Growth Outlook» are not one)
_RATING_VERB_SOFT = (r"(?:cuts?|raises?|lowers?|lifts?|trims?|boosts?|adjusts?|sets?|sends?|issues?|warns?|"
                     r"slashes|hikes?|moves?|initiates?|reiterates?|reaffirms?|maintains?|resumes?|assumes?|starts?)\b")
_RATING_WORDS = re.compile(
    r"\b(?:underperform|outperform|underweight|overweight|equal[- ]weight|market perform|sell|buy|hold|neutral"
    r"|price targets?|targets?|PT|rating|warning|coverage)\b", re.IGNORECASE)
# the rated company follows one of these; the firm giving the rating never does
_AFTER_PREPOSITION = re.compile(r"\b(?:on|of|for|to|at|by|from|in|about)\s+$", re.IGNORECASE)
# words after the verb that never name the rated company
_NOT_A_NAME = frozenset({
    "underperform", "outperform", "underweight", "overweight", "equal", "weight", "market", "perform", "sell", "buy",
    "hold", "neutral", "price", "target", "targets", "rating", "ratings", "warning", "brutal", "stock", "stocks",
    "shares", "share", "coverage", "after", "from", "with", "the", "its", "their", "amid", "over", "into", "strong",
    "outlook", "estimates", "estimate", "says", "sees", "following", "talks", "merger", "end", "ends", "bullish",
    "bearish", "cash", "flow",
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


# ---- the headline's subject (gold set of 11/12) ----
# a rating action and the text naming the rated company: a strict verb, or a soft one followed by a rating word
_RATING_ACTION = re.compile(rf"(?<![\w-])(?i:(?P<strict>{_RATING_VERB})|{_RATING_VERB_SOFT})\s+(?P<after>.+)$")
# what follows the company leading the headline when it is not the subject: a relation («Apple supplier Foxconn»,
# «Tesla-backed…») or a list of companies («Apple, Google face…», «Apple and Alphabet…»)
_RELATION = re.compile(
    r"^(?:\s*['’]s)?[\s-]*(?:suppliers?|rivals?|peers?|partners?|customers?|clients?|competitors?|backed|backers?"
    r"|investors?|owned|-owned|billionaire|co-?founder|founder|ceo|cfo|chief|chairman|alum\w*|veteran|exec\w*"
    r"|analysts?|highlights|names|reaffirms|reiterates|comments|identifies|lists|picks|ranks|favors|prefers|likes"
    r"|initiates|assumes|upgrades|downgrades|advis\w*|securities|capital markets|research|notes)\b"
    r"|^(?:\s*['’]s)?(?:\s+[A-Z][\w-]*)?\s*(?:,|&|/|\+|\band\b|\bor\b|\bvs\.?|\bversus\b|\bwith\b)",
    re.IGNORECASE)
# the company a headline is about when cited after these, wherever it stands («Dell Sees “Nothing That Suggests”
# Server Memory Prices Will Fall. Good News for Micron»)
_FOCUS = re.compile(
    r"\b(?:news|boost|blow|win|setback|headwind|tailwind|threat|risk|catalyst|relief|trouble|problem|bonanza|windfall"
    r"|means|mean|implications?)\s+(?:for|to)\s+$", re.IGNORECASE)
# a holder's, an adviser's or an underwriter's news: the company leading the headline is not its subject
# («Berkshire Hathaway Reduces Stake in Nucor», «Citigroup Acts as Joint Book-Running Manager for Ormat»)
_NO_LEAD = re.compile(
    r"\b(?:stake|voting rights|holdings? notification|acts as|appointed as|book-?running|depositary|underwrit\w*"
    r"|advis\w*)\b", re.IGNORECASE)
# everyday words that are also a listed company's whole name («Investor AB»): never the company leading a headline
# by themselves («Investor Rights Firm Investigates CrowdStrike's…», gold set of 11/12)
_LEAD_NOT = frozenset({
    "investor", "investors", "target", "block", "match", "shell", "gold", "silver", "oil", "copper", "steel", "fund",
    "funds", "chip", "chips", "progressive", "carnival", "nuclear", "solar", "lithium", "uranium", "crypto",
    "nasdaq", "nova",
})


def rating_object(title: str) -> str | None:
    """The headline after a rating verb («Wells Fargo Downgrades Carter's to Underweight» → «Carter's to
    Underweight»), whoever gives the rating; None when the headline is not an analyst's rating action."""
    for m in _RATING_ACTION.finditer(title):
        after = m.group("after").strip()
        if after and (m.group("strict") or _RATING_WORDS.search(after)):
            return after
    return None


def lookup_words(title: str) -> list[str]:
    """The words to look up in the catalog for the headline's subject (lowercase, as a name starts): the
    headline's first word and the words naming the rated company after a rating verb."""
    out: list[str] = []
    m = re.match(r"\W*([A-Za-zÀ-ÿ][\w&'’-]*)(?:\s+([A-Za-zÀ-ÿ][\w&'’-]*))?", title)
    if m and len(m.group(1)) >= 3 and m.group(1).lower() not in _NOT_A_NAME:
        out.append(m.group(1).lower())
    if m and m.group(2) and len(m.group(1)) < 3:  # «GE Vernova…»: a short first word, the two together
        out.append(f"{m.group(1)} {m.group(2)}".lower())
    after = rating_object(title)
    for w in name_words(after or ""):
        if w not in out:
            out.append(w)
    return out


def brand_symbols(title: str) -> list[str]:
    """The symbols whose brand (`BRANDS`) the headline writes (a base ticker for a brand keyed by it)."""
    plain = _plain(title)
    return sorted(k for k, aliases in BRANDS.items() if any(_span(plain, a) for a in aliases))


def _choose(hits: list[str], companies: dict[str, str | None], prefer: list[str]) -> str | None:
    """One company among `hits`: one issuer only (its listings share the name's core or a brand); its listing a tag
    or the model's (`prefer`, in order), else the Milan one, else the one without a suffix."""
    if not hits:
        return None
    cores = {name_core(companies.get(h) or "") or h for h in hits}
    if len(cores) > 1 and len({frozenset(_aliases(h)) or h for h in hits}) > 1:
        return None
    for p in prefer:
        if p in hits:
            return p
    return min(hits, key=lambda h: (not h.endswith(".MI"), "." in h, h))  # Milan, then no suffix


def _first_cited(text: str, companies: dict[str, str | None]) -> tuple[list[str], tuple[int, int] | None]:
    """The companies cited first in `text` (the longest citation at the earliest place) and where."""
    spans = {s: sp for s, n in companies.items() if (sp := citation(text, s, n))}
    if not spans:
        return [], None
    start = min(a for a, _ in spans.values())
    end = max(b for a, b in spans.values() if a == start)
    return [s for s, sp in spans.items() if sp == (start, end)], (start, end)


def resolve_subject(title: str, verified: str | None, model_symbol: str | None, tags: list[str],
                    companies: dict[str, str | None], *, at_stake: bool = False) -> str | None:
    """The headline's subject among `companies` (the catalog's instruments the headline may cite: the model's and the
    provider's symbols, the names starting with `lookup_words`, the `brand_symbols`), or `verified` unchanged. Only
    when the model named a company (`model_symbol`).
    - On an analyst's rating action, the company cited first after the verb («Wells Fargo Downgrades Carter's to
      Underweight»: the model's CART is Maplebear) — `verified` when none is.
    - Else, the company the headline starts with, when the model's verified symbol is cited only after it or is
      missing («Cheniere Inks Expanded Enel LNG Deal» tagged ENEL.MI, «Maserati’s new turnaround bet: A Ferrari
      veteran…»); not when it is followed by a relation or a list («Apple supplier Hon Hai…», «Apple, Google…»), nor
      when the model's company is the focus («…Good News for Micron»), nor on a reading that may alert (`at_stake`:
      the model's grave flag or the rule's; «Nvidia leads chip stocks lower as Micron gets a downgrade» stays MU) —
      a grave reading is never moved to another company by the headline's shape alone.
    Two listings of one company: a tag first, then the model's, then Milan (`_choose`)."""
    if not model_symbol:
        return verified
    up_tags = [t.strip().upper() for t in tags if t and t.strip()]
    prefer = [*([verified] if verified else []), *up_tags, *candidates(model_symbol)]
    after = rating_object(title)
    if after is not None:
        if verified and citation(after, verified, companies.get(verified)):
            return verified
        # the rated company stands right after the verb («Downgrades Carter's to…») or after «on/of/for» («Maintains
        # Buy Rating on Arista…», «Initiates Coverage of FedEx Freight»)
        plain = _plain(after)
        at = {len(plain) - len(plain.lstrip())} | {m.end() for m in re.finditer(r"\b(?:on|of|for)\s+", plain)}
        spans = {s: sp for s, n in companies.items() if (sp := citation(after, s, n)) and sp[0] in at}
        if spans:
            start = min(a for a, _ in spans.values())
            end = max(b for a, b in spans.values() if a == start)
            return _choose([s for s, sp in spans.items() if sp == (start, end)], companies, prefer) or verified
        return verified
    if at_stake or _NO_LEAD.search(title):
        return verified
    plain = _plain(title)
    lead_at = len(plain) - len(plain.lstrip())
    # the lead is named by a brand, its whole name or its name's first two words: never by a ticker or a first word
    # alone («Five Texas Law Enforcement Agencies…» is not Five Below, «Citi…» not Citi Trends)
    spans = {s: sp for s, n in companies.items() if not s.endswith("-USD")  # a coin's name is an everyday word
             if (sps := [sp for sp in _name_spans(plain, s, n, strong=True) if sp[0] == lead_at])
             for sp in [max(sps, key=lambda x: x[1])]}
    if not spans:
        return verified
    end = max(b for _, b in spans.values())
    hits = [s for s, sp in spans.items() if sp[1] == end]
    if plain[lead_at:end].strip() in _LEAD_NOT or _RELATION.match(fold(title)[end:]):
        return verified
    # another company named the same way («Vertex» is Vertex, Inc. and Vertex Pharmaceuticals): not guessed
    same = {name_core(n or "") for s, n in companies.items()
            if any(sp == (lead_at, end) for sp in _name_spans(plain, s, n))}
    if len(same - {name_core(companies.get(h) or "") for h in hits}) > 0:
        return verified
    lead = _choose(hits, companies, prefer)
    if lead is None or lead == verified:
        return verified
    if verified is not None:
        own = citation(title, verified, companies.get(verified))
        if own is not None and (own[0] <= lead_at or _FOCUS.search(fold(title)[:own[0]])):
            return verified
        if name_core(companies.get(verified) or "") == name_core(companies.get(lead) or "") != "":
            return verified  # another listing of the same company
    return lead
