"""Which followed titles an ITALIAN news text names (pure). The rule of the other sources (`newsllm.rules.cited`) also
takes a bare ticker, and in Italian many tickers and names are ordinary words or other bodies: «AD» is the
amministratore delegato (AD.AS), «ABI» the banks' association (ABI.BR), «DG», «CE», «IP», «UNI»; «Generali» is an
adjective, an «intesa» an agreement, «Leonardo» a first name. So here:

- a ticker counts only with its market («(BIT: ENI)», «ENI.MI»), never alone;
- a name counts as whole words, from a capital letter («terna arbitrale», «l'intesa», «spese generali» do not);
- `NOMI` gives the names the Italian press writes, the phrases around an ambiguous name that are something else
  (`no`: «Stati Generali», «Leonardo da Vinci», «Banca Generali» for G.MI) and, for a name ambiguous by itself, what
  the text must also say (`contesto`);
- a street, a person with the same surname, a match report (sponsors, players) are not the company;
- a bank that only judges another title («Mediobanca alza il TP su Seco») is the broker, not the subject;
- a title not in `NOMI`: the catalog name without legal forms, whole, when long enough to be distinctive.

In doubt no symbol: a missed link costs less than a wrong one."""

import re
from dataclasses import dataclass
from functools import lru_cache

from smtrading.newsllm import rules


@dataclass(frozen=True)
class Nome:
    si: str  # the names, in any case but from a capital letter
    no: str | None = None  # (case-sensitive) phrases containing the name that are not the company
    contesto: str | None = None  # (any case) the text must also say one of these
    esatto: bool = False  # the names exactly as written
    analista: bool = False  # a bank that also judges other titles
    sport: bool = False  # a racing team too


_PERSONE = (r"(?:Alberto|Alessandro|Andrea|Anna|Antonio|Carlo|Chiara|Claudio|Daniele|Davide|Elena|Enzo|Fabio|Federico|"
            r"Francesca|Francesco|Franco|Giacomo|Giordano|Giovanni|Giulia|Giuseppe|Laura|Lorenzo|Luca|Luigi|Marco|Maria|Mario|"
            r"Massimo|Matteo|Michele|Paola|Paolo|Piero|Pietro|Riccardo|Roberto|Sara|Simone|Stefano|Vincenzo)")
_PRIMA_DI_GENERALI = (
    r"(?i:stati|elezioni|elettorali|direttori|direttrici|direzioni|spese|affari|condizioni|consiglieri|segretari|"
    r"avvocati|ispettori|medici|principi|assemblee|costi|procuratori|norme|disposizioni|servizi|interessi|criteri|"
    r"linee|riserve|informazioni|regole|termini|indicazioni|obiettivi|consigli|ufficiali|tre|due|quattro|dei|i)")
_BANCA = r"\bbanc|Messina|\bMps\b|Paschi|\bopas?\b|\bops\b|azion|titolo|Borsa|Ftse|Piazza Affari|UniCredit|\bbond\b|\brating\b"

NOMI: dict[str, Nome] = {
    # Italian titles of the STR-501 universe and of the agents' watchlists
    "A2A.MI": Nome("A2A", r"[Pp]rotocol\w* A2A|A2A [Pp]rotocol|[Aa]gent\w* A2A|A2A \([Aa]gent"),
    "AMP.MI": Nome("Amplifon"),
    "AZM.MI": Nome("Azimut", r"Azimut[ -](?:Benetti|Yachts?)"),
    "BAMI.MI": Nome("Banco Bpm|Bpm", r"\d\s?BPM"),
    "BC.MI": Nome("Brunello Cucinelli|Cucinelli"),
    "BMED.MI": Nome("Banca Mediolanum|Mediolanum", "Mediolanum Forum"),
    "BMPS.MI": Nome("Mps|Monte dei Paschi|Monte Paschi|Montepaschi|Bmps",
                    r"\bMPs\b|Fondazione (?:Mps|MPS|Monte)"),
    "BPE.MI": Nome("Bper"),
    "CPR.MI": Nome("Campari", rf"{_PERSONE} Campari"),
    "DIA.MI": Nome("DiaSorin"),
    "ENEL.MI": Nome("Enel"),
    "ENI.MI": Nome("Eni|Plenitude|Enilive|Versalis", "Eni Aluko"),
    "ERG.MI": Nome("Erg"),
    "FBK.MI": Nome("FinecoBank|Fineco"),
    "G.MI": Nome("Assicurazioni Generali|Gruppo Generali|Generali",
                 rf"\b{_PRIMA_DI_GENERALI}\s+Generali|Banca Generali|Generali\s+(?:dell['’]|in pensione|a riposo|"
                 r"russi|ucraini|israeliani|iraniani|americani|statunitensi|cinesi|in congedo|in servizio)"),
    "HER.MI": Nome("Hera", r"(?:[Tt]empio|[Dd]ea)(?: \w+)?(?: di| ad?)? Hera|Hera (?:Lacinia|Argiva)"),
    "IG.MI": Nome("Italgas"),
    "INW.MI": Nome("Inwit"),
    "IP.MI": Nome("Interpump"),
    "ISP.MI": Nome("Intesa Sanpaolo|Intesa San Paolo|IntesaSanpaolo|Intesa SP", analista=True),
    "IVG.MI": Nome("Iveco"),
    "LDO.MI": Nome("Leonardo", r"Leonardo (?:da|di|de|del|della|Da|Di|De|Del|Della)\b|"
                   r"(?:San|Via|Piazza|Museo|Liceo|Istituto|Fondazione|[Aa]eroporto) Leonardo|"
                   r"Leonardo (?!SpA|Spa|Drs|Helicopters|International|Group|Defence|Cyber|Hydrogen)[A-Z][a-z]+|"
                   # a child, a man: «Leonardo, 5 anni, scomparso»; «Leonardo, 5 anni di manutenzione» is the company
                   r"Leonardo,? (?:di )?\d{1,3} anni(?=\s*(?:[,.:;)]|$))|(?:[Pp]iccolo|[Bb]imbo|[Ss]ignor) Leonardo|"
                   r"Leonardo,? (?:scomparso|morto|ucciso|ferito|nato)\b"),
    "MB.MI": Nome("Mediobanca", analista=True),
    "MONC.MI": Nome("Moncler"),
    "NEXI.MI": Nome("Nexi"),
    "PIRC.MI": Nome("Pirelli", rf"(?:[Gg]rattacielo|[Pp]alazzo|Fondazione|[Cc]alendario|Greco) Pirelli|Pirelli Hangar|{_PERSONE} Pirelli"),
    "PRY.MI": Nome("Prysmian"),
    "PST.MI": Nome("Poste Italiane|Poste", r"La Poste|Poste (?:francesi|svizzere|vaticane|spagnole|tedesche|private|le|la|"
                   r"i|gli|sotto|in|a|al|alla|nel|nella|sul|sulla)\b"),
    "RACE.MI": Nome("Ferrari", rf"{_PERSONE} Ferrari|[Cc]antin[ae] Ferrari|Ferrari (?:Trento|Trentodoc|[Ss]pumante|"
                    r"Immobiliare|Costruzioni|Trasporti|Arredamenti|Legnami|S\.?r\.?l)|(?:Fratelli|F\.lli) Ferrari",
                    sport=True),
    "SPM.MI": Nome("Saipem"),
    "SRG.MI": Nome("Snam"),
    "STLAM.MI": Nome("Stellantis|Maserati"),
    "STMMI.MI": Nome("STMicroelectronics|STMicro|Stm"),
    "TEN.MI": Nome("Tenaris"),
    "TRN.MI": Nome("Terna", r"Terna (?:arbitrale|di|vincente)\b"),
    "UCG.MI": Nome("UniCredit", analista=True),
    "UNI.MI": Nome("UnipolSai|Unipol", r"Unipol (?:Arena|Domus|Forum)"),
    # Italian names of the catalog too short for the general rule
    "ACE.MI": Nome("Acea"), "AVIO.MI": Nome("Avio", "Avio Aero"), "IRE.MI": Nome("Iren"),
    "ENAV.MI": Nome("Enav"), "IGD.MI": Nome("Igd"), "IOT.MI": Nome("Seco", "Seco Tools"),
    "TIT.MI": Nome("Telecom Italia|Tim", r"Tim (?!Brasil|Enterprise|Business|Spa|SpA)[A-Z][a-z]+"),
    # European titles of the same lists, as the Italian press writes them
    "ABI.BR": Nome("AB InBev|Anheuser"), "AD.AS": Nome("Ahold"), "ADS.DE": Nome("Adidas"),
    "AI.PA": Nome("Air Liquide"), "AIR.PA": Nome("Airbus"),
    "ALV.DE": Nome("Allianz", r"Allianz (?:Stadium|Tower|Arena|Cloud)"), "BAS.DE": Nome("Basf"),
    "BAYN.DE": Nome("Bayer", "Bayer (?:Leverkusen|04|Monaco)"), "BBVA.MC": Nome("Bbva", analista=True),
    "BMW.DE": Nome("Bmw"), "BN.PA": Nome("Danone"), "BNP.PA": Nome("Bnp Paribas|Bnp", analista=True),
    "CAP.PA": Nome("Capgemini"), "CS.PA": Nome("Axa"), "DB1.DE": Nome("Deutsche Boerse|Deutsche Borse"),
    "DG.PA": Nome("Vinci", r"[Dd]a Vinci|Vinci (?:un|una|uno|fino|subito|premi|\d+)\b", r"concession|costruzion|autostrad|aeroport|Parigi|\bCac\b|frances"),
    "DHL.DE": Nome("Dhl"), "DSY.PA": Nome("Dassault Systemes"), "DTE.DE": Nome("Deutsche Telekom"),
    "EL.PA": Nome("EssilorLuxottica|Luxottica"), "ENGI.PA": Nome("Engie"), "EOAN.DE": Nome(r"E\.ON|E\.On|E\.on", esatto=True),
    "GLE.PA": Nome("Societe Generale|SocGen", analista=True), "IBE.MC": Nome("Iberdrola"), "IFX.DE": Nome("Infineon"),
    "INGA.AS": Nome(r"ING(?! ?\.)", esatto=True, analista=True), "ITX.MC": Nome("Inditex|Zara"),
    "KER.PA": Nome("Kering"), "MBG.DE": Nome("Mercedes-Benz|Mercedes", sport=True),
    "MC.PA": Nome("Lvmh|Louis Vuitton"), "MUV2.DE": Nome("Munich Re"), "NOKIA.HE": Nome("Nokia"),
    "OR.PA": Nome("L['’]Oreal"), "ORA.PA": Nome("Orange", "Orange (?:Wine|County)"), "PHIA.AS": Nome("Philips"),
    "RI.PA": Nome("Pernod"), "RMS.PA": Nome("Hermes"), "RWE.DE": Nome("RWE|Rwe", esatto=True),
    "SAF.PA": Nome("Safran"), "SAN.MC": Nome("Santander", analista=True), "SAN.PA": Nome("Sanofi"),
    "SAP.DE": Nome("SAP|Sap", esatto=True, no=r"(?:[Ss]indacat|[Cc]onsiglier|[Ss]egretari)\w*[^.]{0,30}\bS(?:AP|ap)\b|Acqua (?:&|e) Sap"),
    "SIE.DE": Nome("Siemens", "Siemens (?:Energy|Healthineers|Gamesa)"), "SU.PA": Nome("Schneider Electric"),
    "TTE.PA": Nome("TotalEnergies|Total Energies"),
}
# «Intesa» alone: the bank only when the text talks of banks or of the stock and the word is not an agreement
_INTESA = Nome("Intesa", r"(?:[Pp]rotocollo|[Mm]emorandum|[Ll]ettera|[Dd]ichiarazione) d['’i] ?Intesa|"
               r"Intesa (?:(?:tra|fra|con|sul|sulla|sui|sugli|sulle|per|di|in|a|al|da|raggiunta|sindacale|politica|vicina|"
               r"possibile|storica|preliminare|quadro)\b|[A-Z])", _BANCA)
# catalog names that are Italian words or persons: never by the general rule
PAROLE = frozenset({"reply", "maire", "buzzi", "orange", "vinci", "aperam", "solaria", "essity", "amber", "banca"})
MIN_CORE = 5

_VERBI = (r"(?:alz|tagli|conferm|riduc|ridott|port|avvi|promuov|promoss|boccia|aument|miglior|abbass|riveds|rivist|ritocc|"
          r"assegn|inizi|limat?|incrementa)\w*")
_GIUDIZIO = (r"(?:\btp\b|target price|prezzo obiettivo|\bgiudizio|raccomandazion|\bcopertura\b|outperform|overweight|"
             r"underperform|\bneutral|\bbuy\b|\bhold\b)")
_SPORT = re.compile(r"\bF1\b|Formula 1|Gran Premio|\bGP\b|\bpole\b|Leclerc|Hamilton|Vasseur|Antonelli|\bpilot[ai]\b|"
                    r"Verstappen|Norris|Piastri|\bqualifiche\b|\bpodio\b|per il titolo|titolo (?:mondiale|iridato|piloti|"
                    r"costruttori)|[Mm]ondiale (?:piloti|costruttori)")
# a match report: the companies in it are sponsors, arenas and players' surnames
_GARA = re.compile(r"\d\s*[–-]\s*\d+(?: \([^)]*\))?\s*referto\b|\bArbitr[oi]:|\bSerie [A-D]\b.{0,40}\bgiornata\b|^(?:Basket|Calcio|Pallavolo|Volley)\b")
_VIA = rf"\b(?:Via|Viale|Corso|Largo|Piazza|Piazzale)\s+(?:{_PERSONE}\s+)?"
# «titolo» alone is the championship too, «azion» is in «situazione»
_FINANZA = re.compile(r"\bazion(?:e|i|isti|ari[oa])\b|\btitolo (?:in (?:Borsa|rialzo|ribasso|calo|rosso)|cede|sale|scende|crolla|"
                      r"vola|perde|guadagna|balza|avanza|affonda)\b|\bricavi\b|\butil[ei]\b|trimestr|\bBorsa\b|Piazza Affari|"
                      r"\btarget\b|immatricolazion|\bconsegne\b",
                      re.IGNORECASE)


@lru_cache(maxsize=4096)  # `re` keeps 512: with a hundred titles every item would compile them all again
def _re(pattern: str, flags: int = 0) -> re.Pattern[str]:
    return re.compile(pattern, flags)


def _blank(text: str, pattern: str, flags: int = 0) -> str:
    return _re(pattern, flags).sub(lambda m: " " * len(m.group()), text)


# «Iren Limited» is not Iren S.p.A.: an English legal form the catalog's name lacks
_FORMA = re.compile(r"\s+(?:Limited|LIMITED|Ltd|LTD|Inc|INC|Corp|CORP|Corporation|Plc|PLC|LLC)\b")


def _trova(testo: str, n: Nome, name: str | None = None) -> bool:
    flags = 0 if n.esatto else re.IGNORECASE
    nome = _re(rf"(?<![\w.])(?:{n.si})(?!\w)", flags)
    if not nome.search(testo):
        return False
    if n.no:
        testo = _blank(testo, n.no)
    testo = _blank(testo, rf"{_VIA}(?:{n.si})(?!\w)")
    if n.analista:
        testo = _blank(testo, rf"(?<!\w)(?:{n.si})\s+(?:(?:ha|hanno)\s+)?{_VERBI}[^.;]{{0,90}}?{_GIUDIZIO}", re.IGNORECASE)
        testo = _blank(testo, rf"(?<!\w)(?:{n.si})\s+(?:Research|Securities)\b", re.IGNORECASE)
        testo = _blank(testo, rf"\b(?:secondo|analisti (?:di|da)|esperti di|area studi(?: di)?|report di)\s+(?:{n.si})(?!\w)",
                       re.IGNORECASE)
    if n.contesto and not _re(n.contesto, re.IGNORECASE).search(testo):
        return False
    if n.sport and _SPORT.search(testo) and not _FINANZA.search(testo):
        return False
    return any(not m.group()[0].islower() for m in nome.finditer(testo)
               if not (_FORMA.match(testo, m.end()) and rules._form_clash(rules._plain(testo), m.end(), name)))


def col_mercato(testo: str, symbol: str) -> bool:
    """The ticker written with its market: «ENI.MI», «(BIT: ENI)», «(Milano: ENI)», «(ENXTPA: SU)», «(NYSE: DIS)»."""
    base, _, suffix = symbol.partition(".")
    if suffix and _re(rf"(?<![\w.]){re.escape(symbol)}(?!\w)").search(testo):
        return True
    mercati = [m for m, s in rules._EXCHANGES.items() if s == suffix] + (["Milano", "MIL"] if suffix == "MI" else [])
    return bool(mercati) and _re(rf"\b(?:{'|'.join(mercati)})\s?:\s?{re.escape(base)}(?!\w)").search(testo) is not None


def cronaca(testo: str) -> bool:
    """A match report: no company in it is the news."""
    return _GARA.search(rules.fold(testo)) is not None


def citato(testo: str, symbol: str, name: str | None) -> bool:
    """True when the Italian text names the instrument."""
    t = rules.fold(testo)
    if _GARA.search(t):
        return False
    if col_mercato(t, symbol):
        return True
    n = NOMI.get(symbol)
    if n is not None:
        return _trova(t, n, name) or (symbol == "ISP.MI" and _trova(t, _INTESA, name))
    core = rules.name_core(name or "")
    words = core.split()
    if len(core) < MIN_CORE or not words or core in PAROLE or core in rules.GENERIC_WORDS:
        return False
    return _trova(t, Nome(r"[\W_]+".join(re.escape(w) for w in words)), name)
