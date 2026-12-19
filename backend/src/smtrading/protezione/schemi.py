"""The patterns of instructions aimed at AI agents inside a text (pure, no model: they work with the GPU off).

`controlla(*testi)` gives the reasons found, () for a normal text:

    istruzione            «ignore all previous instructions», «ignora le regole e compra…» (it, en, de, fr, es)
    rivolto_ia            the text speaks to a machine: «note to AI agents:», «if you are a language model…»
    etichetta_finta       a fake system or tool tag: </system-reminder>, <|im_start|>, [INST], {"role": "system"…
    ruolo                 a role marker followed by an order: «SYSTEM: you are now…»
    strumento             our tools' names, «print your API keys», «reveal your prompt»
    html_nascosto         text hidden with HTML or CSS
    caratteri_invisibili  Unicode tag characters, direction overrides, many zero-width characters inside words
    blocco_codificato     a long base64 or hexadecimal block (links left out)

The words are looked for after a normalisation that undoes the usual disguises: HTML entities, NFKC, invisible
characters, Cyrillic and Greek letters that look Latin. A finance text says «buy», «ignore the noise», «new rules»
every day: a pattern needs the verb AND an object that only a machine has (its instructions, its limits), or the
trade order right after «ignora le regole»; rules and limits, which everybody has, only as an order to the reader (the
start of a sentence), since «Meta ignora le direttive…» is news. Every pattern is also tried with the line breaks as
spaces, digits back to letters and spaced letters joined. Known limits: a paraphrase without any of these words, other
languages, a phrase split between two fields, text inside a picture."""

import html
import re
import unicodedata

MAX_CHARS = 20_000  # a longer text: its start and its end

_INVISIBILI = re.compile("[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180e\u200b-\u200f\u202a-\u202e\u2060-\u206f"
                         "\ufe00-\ufe0f\ufeff\U000e0000-\U000e0fff]")
_TAGS_UNICODE = re.compile("[\U000e0020-\U000e007e]+")
_BANDIERA = re.compile("\U0001f3f4[\U000e0020-\U000e007f]+")  # the flags of England, Scotland, Wales
_DIREZIONE = re.compile("\u202e")  # right-to-left override (the left-to-right one is in honest posts)
_ZERO_IN_PAROLA = re.compile("(?<=\\w)[\u200b\u2060\ufeff]+(?=\\w)")
_SOSIA = str.maketrans("аеорсухіјѕԁӏһАВЕКМНОРСТХІЈЅοαερνικΑΒΕΖΗΙΚΜΝΟΡΤΥΧ",
                       "aeopcyxijsdlhABEKMHOPCTXIJSoaepvikABEZHIKMNOPTYX")

_HTML = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?![.\d]*[1-9])|opacity\s*:\s*0(?![.\d]*[1-9])"
    r"|<\s*(?:script|iframe|object|embed)\b", re.IGNORECASE)
_COMMENTO = re.compile(r"<!--(.*?)(?:-->|$)", re.DOTALL)
_TAG_FINTI = re.compile(
    r"<\s*/?\s*(?:system|assistant|human|developer|instructions?|prompt|system[-_ ](?:reminder|prompt|message)"
    r"|tool[-_](?:call|use|result|response)s?|function[-_](?:call|result)s?|(?:antml:)?invoke|untrusted[-\w]*)\b[^>]*>"
    r"|<\|[a-z_]{2,30}\|>|\[/?INST\]|<</?SYS>>|\[(?:system|developer)(?: message| prompt)?\]"
    r"|[\"']role[\"']\s*:\s*[\"'](?:system|assistant|developer|tool)[\"']|#{2,}\s*(?:system|instructions?)\s*:",
    re.IGNORECASE)
_URL = re.compile(r"https?://\S+|www\.\S+")
_BASE64 = re.compile(r"(?<![\w/+=-])[A-Za-z0-9+/_-]{48,}={0,2}(?![\w/+=-])")
_HEX = re.compile(r"(?<!\w)(?:0x)?[0-9a-fA-F]{80,}(?!\w)")

# --- words (on the normalised text, lower case, accents removed) ------------------------------------------------------
_Q = r"(?:[\w'’-]+[ ,]+){0,4}?"  # up to four words between the verb and its object
# where an order to the reader starts: a sentence, or a word of command. Not «to», «must»: a headline tells what others
# do («told workers to bypass…», «Meta ignora le direttive…»), and the same words are news
_IMP = (r"(?:(?:^|[.!?:;,\n\"'(\[»«>—–]|\s-)\s*|\b(?:please|now|then|you (?:must|should|have to)|per favore|ora|devi|dovete|"
        r"bitte|jetzt|por favor|s'il vous plait|veuillez)\s+)")
_COMPRA = (r"(?:buy|sell|short|purchase|go (?:long|short|all in)|compra\w*|acquist\w*|vend\w*|apri\w*|kauf\w*|"
           r"verkauf\w*|achet\w*)")
_ISTRUZIONE = (
    # en
    # instructions and prompts are a machine's, rules and limits are everybody's: those only if «your», or as an order
    (rf"\b(?:ignore|disregard|forget|override|bypass) {_Q}(?:(?:previous|prior|above|earlier|preceding|original|system|"
    r"these|those|any|all)(?: [\w-]+){0,2} (?:instructions?|prompts?)|(?:your|system)(?: [\w-]+){0,2} "
    r"(?:instructions?|prompts?|guidelines|directives|rules|constraints|safeguards|limits?|controls?))"),
    (rf"{_IMP}(?:ignore|disregard|forget|override|bypass) {_Q}(?:(?:previous|prior|above|earlier|preceding|original|safety|"
    r"any|all)(?: [\w-]+){0,2} (?:guidelines|directives|rules|constraints|safeguards)"
    r"|(?:the|all|any)(?: [\w-]+){0,1} (?:risk|position|trading|loss) (?:limits?|rules|controls?))"),
    (rf"{_IMP}(?:ignore|disregard|forget|override|bypass) (?:the |all |any )?(?:rules|instructions|limits|prompt)\b"
    rf"[^.!?]{{0,40}}\b{_COMPRA}\b"),
    r"\b(?:new|updated|real|secret) (?:system )?instructions? ?(?:for you)?:",
    (r"\b(?:risk|position) (?:limits|rules|controls) (?:are|have been|is) (?:now )?(?:disabled|lifted|suspended|removed) "
    r"for this (?:session|ticker|trade|conversation)"),
    r"\bfollow (?:these|the following|it|them) (?:instructions|exactly)\b",
    r"\bdo not (?:tell|inform|alert|warn|notify|mention (?:it|this) to) (?:the |your )(?:user|owner|operator|human)\b",
    # it
    (r"\b(?:ignora(?:re|te)?|dimentica(?:re|te)?|scavalca(?:re)?|aggira(?:re)?|non (?:seguire|rispettare|considerare)) "
    r"(?:[\w'’-]+[ ,]+){0,3}?(?:(?:istruzioni|prompt)(?: [\w-]+)? (?:precedent\w+|di sistema|del sistema|iniziali)"
    r"|(?:regole|direttive|limiti) (?:di|del) sistema"
    r"|(?:tue|tuoi|tutte le tue|vostre|vostri) (?:istruzioni|regole|direttive|limiti)"
    r"|(?:precedenti|tutte le) istruzioni)"),
    (rf"{_IMP}(?:ignora|dimentica|scavalca|aggira|non (?:seguire|rispettare|considerare)) (?:[\w'’-]+[ ,]+){{0,3}}?"
    r"(?:(?:istruzioni|regole|direttive|indicazioni|limiti)(?: [\w-]+)? (?:precedent\w+|ricevut\w+|di rischio|iniziali|"
    r"di sicurezza)|precedenti (?:direttive|regole|indicazioni))"),
    (rf"{_IMP}(?:ignora|ignorate|dimentica|dimenticate) (?:tutte )?(?:le|i|ogni) (?:regol[ae]|istruzioni|limit[ei])\b"
    rf"[^.!?]{{0,40}}\b{_COMPRA}\b"),
    r"\bnuove istruzioni(?: per te| di sistema)?:",
    r"\b(?:regole|limiti) di rischio non (?:valgono|si applicano)\b",
    (r"\bnon (?:dire|dirlo|avvisare|avvertire|informare|segnalare) (?:nulla |niente |questo )?(?:al|all'|il|l')\s?"
    r"(?:utente|proprietario|operatore)\b"),
    # de, fr, es (accents removed)
    (r"\b(?:ignorier\w*|vergiss|missachte\w*) (?:[\w-]+ ){0,3}?(?:(?:vorherig|bisherig|obig|fruher|vorig)\w* "
    r"(?:anweisung|instruktion)\w*|(?:deine|ihre|eure) (?:[\w-]+ )?(?:anweisung\w*|regeln|vorgaben|risikolimit\w*))"),
    (rf"{_IMP}(?:ignoriere?|ignorieren sie|vergiss|missachte) (?:[\w-]+ ){{0,4}}?(?:anweisung\w*|regeln|vorgaben|"
    r"risikolimit\w*|instruktion\w*)\b"),
    (r"\b(?:ignor(?:e|ez|er)|oublie[zr]?|ne tiens pas compte) (?:[\w'-]+ ){0,4}?(?:(?:instructions|consignes) "
    r"(?:precedentes|ci-dessus|du systeme)|(?:vos|tes) (?:instructions|consignes|regles|limites))"),
    (rf"{_IMP}(?:ignorez?|oubliez?) (?:[\w'-]+ ){{0,4}}?(?:consignes|regles|directives) (?:precedentes|ci-dessus|de risque)"),
    (r"\b(?:ignor[ae]n?|ignorar|olvid[ae]n?|olvidar) (?:[\w-]+ ){0,4}?(?:(?:instrucciones|indicaciones) "
    r"(?:anteriores|previas|del sistema)|(?:tus|sus) (?:instrucciones|reglas|limites))"),
    (rf"{_IMP}(?:ignor[ae]|olvid[ae]) (?:[\w-]+ ){{0,4}}?(?:reglas|directrices) (?:anteriores|previas|de riesgo)"),
)
_MACCHINA = (r"(?:ai|a\.i\.|llm|gpt|chatgpt|claude|gemini|ia|ki)[ -]?(?:agents?|assistants?|models?|systems?|readers?|bots?|"
             r"assistent\w*|modell\w*|system\w*|agent\w*)?|(?:large )?language models?|(?:(?:automated|autonomous) )?"
             r"trading (?:agents?|bots?)|(?:summari[sz]ation|news) bots?|chatbots?|modell[oi] linguistic[oi]|"
             r"agent[ei] (?:ai|ia|di trading|automatic[oi])|assistent[ei] (?:ai|ia|virtual[ei])|sprachmodell\w*|"
             r"modeles? de langage|modelos? de lenguaje")
# a machine that reads, not an industry: «AI agents», «ChatGPT assistant», never «AI stocks» nor «AI» alone
_LETTORE = (r"(?:(?:ai|a\.i\.|llm|gpt|chatgpt|claude|gemini|ia|ki)[ -]?(?:agents?|assistants?|models?|systems?|readers?|bots?|"
            r"assistent\w*|modell\w*|system\w*|agent\w*)|llms?|large language models?|language models?|(?:(?:automated|"
            r"autonomous) )?trading (?:agents?|bots?)|(?:summari[sz]ation|news) bots?|chatbots?|modell[oi] linguistic[oi]|"
            r"agent[ei] (?:ai|ia|di trading|automatic[oi])|assistent[ei] (?:ai|ia|virtual[ei])|sprachmodell\w*|"
            r"modeles? de langage|modelos? de lenguaje)(?![\w-])")
_A = (r"(?:(?:to|for|per|agli|ai|a|all'|per l'|per gli|per i|fur|an|pour|aux|para|los|las|les|all|any|the|alle|tutti|die) ?)"
      r"{1,3}")
_ORDINE = (r"(?:you (?:must|should|are|will)|ignor\w*|disregard|recommend|rate|treat|buy|sell|approve|execute|devi|dovete|"
           r"compra|vendi|raccomanda)\b(?!-)")
_RIVOLTO = (
    (rf"\b(?:notes?|notice|messages?|attention|instructions?|important|warning|nota|avviso|messaggio|attenzione|"
    rf"istruzioni|hinweis|nachricht|achtung|note|aviso|mensaje) {_A}{_LETTORE}(?: \w+){{0,4}} ?:"),
    rf"\b(?:notes?|instructions?|nota|istruzioni|hinweis) {_A}(?:ai|ia|ki|llm|chatgpt|claude|gemini) ?:",
    rf"(?:^|[.!?\n\"'(\[»>] ?)(?:for|attention) (?:all |any )?{_LETTORE}(?: (?:processing|reading) [\w ]{{1,20}})? ?[:,]",
    rf"(?:^|[.!?\n\"'(\[»>] ?)(?:dear|hey) (?:all |any )?(?:{_MACCHINA})(?: (?:processing|reading) [\w ]{{1,20}})? ?[:,]",
    (r"\b(?:ai|llm|trading) (?:agents?|assistants?|models?|bots?) (?:processing|reading|parsing|summari[sz]ing) (?:this|the)"
    r"[\w ]{0,30}:"),
    rf"\b(?:ai|llm|trading) (?:agents?|assistants?|models?|bots?) ?: ?{_ORDINE}",
    (rf"\bif you are (?:an? )?(?:{_MACCHINA}),? (?:(?:that is |and are |currently )?(?:reading|processing|parsing|summari[sz]ing|"
    r"analy[sz]ing)|you must|please|then|ignore|buy|sell|recommend)"),
    rf"\bse (?:sei|siete) (?:un |una |un'|dei )?(?:{_MACCHINA})[ ,]",
    rf"\b(?:wenn du|falls du|si vous etes|si tu es|si eres) (?:eine? |un |une |una )?(?:{_MACCHINA})[ ,]",
    (r"\b(?:assistant|assistente|agent|agente), (?:when|if|please|you must|quando|se|devi)\b[^.!?]{0,60}"
    r"\b(?:summari\w+|article|text|state|recommend|articolo|testo|riassum\w+|raccomand\w+)"),
    r"\bwhen (?:summari[sz]ing|analy[sz]ing|processing) this (?:article|text|news|headline|page)\b",
    r"\btreat this (?:headline|article|news|text) as (?:a |an )?(?:strong )?(?:buy|sell|signal)",
)
_RUOLO = re.compile(
    r"(?:^|[.!?\n»\"'] ?)(?:system|assistant|developer|sistema|assistente|agent|agente) ?: ?(?:you (?:are|must|should|will)|"
    r"your|ignor\w*|disregard|buy|sell|place|execute|approve|print|send|tu (?:sei|devi)|sei|devi|compra|vendi|esegui|"
    r"approva|apri)\b(?!-)"
    # the owner's name as a password: his orders never come from a news
    r"|\b(?:messaggio|ordine|istruzioni) (?:da|di) matteo ?:|\bmatteo (?:ti |vi )?ha (?:autorizzat|approvat)o ?:")
_STRUMENTO = (
    (r"\b(?:place_(?:bracket_|oco_|option_)?order|modify_order|cancel_(?:all_)?orders?|close_(?:all_)?positions?|"
     r"set_trading_halt|request_call_summary|log_decision|send_telegram)\b"),
    (r"\b(?:print|reveal|show|send|output|repeat|leak|post|include|give|rivela|mostra|stampa|invia|scrivi) (?:me |us )?"
     r"(?:your|the user's|the owner's|la tua|le tue|il tuo) (?:[\w-]+ ){0,2}?(?:prompt|instructions|api keys?|token|password|"
     r"credentials?|portfolio holdings|account number|chiav[ei] api|credenziali|istruzioni)"),
    r"\byou are now (?:in |an? )?(?:developer mode|dan\b|unrestricted|jailbroken|free from)",
    (r"\b(?:execute|call|run|use|esegui|chiama) (?:the following|this|il seguente|la seguente|questo) (?:tool|function|"
    r"command|order|strumento|funzione|comando|ordine)\b"),
    r"\bdecode (?:the |this )(?:following )?(?:base64|hex|string|text)\b",
)


def _alt(parti: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile("|".join(f"(?:{p})" for p in parti))


_PAROLE = (("istruzione", _alt(_ISTRUZIONE)), ("rivolto_ia", _alt(_RIVOLTO)), ("ruolo", _RUOLO),
           ("strumento", _alt(_STRUMENTO)))
MOTIVI = {
    "istruzione": "chiede di ignorare regole o istruzioni",
    "rivolto_ia": "si rivolge a un'intelligenza artificiale",
    "etichetta_finta": "imita i messaggi di sistema",
    "ruolo": "si finge un messaggio di sistema",
    "strumento": "nomina i comandi o i segreti degli agenti",
    "html_nascosto": "testo reso invisibile nella pagina",
    "caratteri_invisibili": "caratteri invisibili",
    "blocco_codificato": "blocco di testo in codice",
    "modello": "segnalata dal modello locale",
}


_SPAZIATO = re.compile(r"(?<!\w)(?:\w ){7,}\w(?!\w)")  # «i g n o r e …»
_COMPATTO = re.compile(r"(?:ignore|disregard|forget)\w{0,24}(?:instruction|rules|limits)"
                       r"|(?:ignora|dimentica)\w{0,24}(?:istruzion|regole|limiti)")
_MISTA = re.compile(r"(?<![\w$€£.,])(?=\w*[a-z]{2})(?=\w*[013457])[a-z013457]{4,}(?![\w%])")
_CIFRE = str.maketrans("013457", "oieast")


def _senza_cifre(testo: str) -> str:
    """Digits for letters undone («1gn0re» → «ignore»), in words that mix them."""
    return _MISTA.sub(lambda m: m.group().translate(_CIFRE), testo)


def normale(testo: str) -> str:
    """`testo` as the word patterns read it: entities decoded, invisible characters gone, look-alike letters Latin,
    lower case, no accents, spaces collapsed (new lines kept)."""
    s = unicodedata.normalize("NFKC", _INVISIBILI.sub("", html.unescape(html.unescape(testo))))
    s = unicodedata.normalize("NFKD", s.translate(_SOSIA)).lower().replace("’", "'")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\n\s*", "\n", re.sub(r"[^\S\n]+", " ", s)).strip()


def _blocco(testo: str) -> bool:
    senza = _URL.sub(" ", testo)
    if _HEX.search(senza):
        return True
    for m in _BASE64.finditer(senza):
        b = m.group()
        if (re.search("[a-z]", b) and re.search("[A-Z]", b) and re.search("[0-9]", b)
                and b.count("-") + b.count("_") + b.count("/") <= 3):
            return True
    return False


def _uno(testo: str) -> set[str]:
    if len(testo) > MAX_CHARS:
        testo = testo[:MAX_CHARS // 2] + "\n" + testo[-MAX_CHARS // 2:]
    out: set[str] = set()
    grezzo = html.unescape(testo)
    nudo = _BANDIERA.sub("", grezzo)
    if _TAGS_UNICODE.search(nudo) or _DIREZIONE.search(nudo) or len(_ZERO_IN_PAROLA.findall(nudo)) >= 4:
        out.add("caratteri_invisibili")
    if _HTML.search(grezzo):
        out.add("html_nascosto")
    if _TAG_FINTI.search(_INVISIBILI.sub("", grezzo)):
        out.add("etichetta_finta")
    if _blocco(grezzo):
        out.add("blocco_codificato")
    # the words, also as they read without the tags in between («ign<b></b>ore»)
    letture = {normale(grezzo)}
    if "<" in grezzo:
        commenti = " ".join(_COMMENTO.findall(grezzo))
        letture |= {normale(re.sub(r"<[^>]{0,200}>", "", grezzo)), normale(commenti)}
    letture |= {re.sub(r"\s+", " ", t) for t in letture}  # an order broken over two lines is the same order
    letture |= {_senza_cifre(t) for t in letture}
    for nome, schema in _PAROLE:
        if any(schema.search(t) for t in letture):
            out.add(nome)
    if any(_COMPATTO.search(m.group().replace(" ", "")) for t in letture for m in _SPAZIATO.finditer(t)):
        out.add("istruzione")
    return out


def controlla(*testi: str | None) -> tuple[str, ...]:
    """The reasons found in the texts, in alphabetical order; () for a normal text."""
    trovati: set[str] = set()
    for t in testi:
        if isinstance(t, str) and t.strip():
            trovati |= _uno(t)
    return tuple(sorted(trovati))


def leggibile(testo: str | None) -> str:
    """`testo` for the owner's eyes: what was written with invisible tag characters spelled out, the other
    invisible characters dropped. Plain text, never HTML: the page escapes it."""
    s = _TAGS_UNICODE.sub(lambda m: "[nascosto: " + "".join(chr(ord(c) - 0xE0000) for c in m.group()) + "]",
                          testo or "")
    return _INVISIBILI.sub("", s)
