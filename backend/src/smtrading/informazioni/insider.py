"""Uso 7, «internal dealing» (idea 35), USA only: the SEC Form 4 of the titles we hold or watch, through the
`sec_edgar` connector already used (its User-Agent, pacing and limits). A Form 4 is structured XML: it is read by
CODE, not by the model (exact numbers, no load on the card). Europe: no source already used (CONSOB's are not in
SMTrading): not done. No 13F.

`parse_form4` reads the non-derivative transactions: who, role (officer title, «consigliere», «socio oltre 10%»),
date, code (CODICI: P open-market purchase, S sale, A grant, M exercise, F tax withholding, G gift…), shares, price,
shares owned after, and whether the sale follows a Rule 10b5-1 plan (the `aff10b5One` box when the form has it,
else a footnote naming the rule without denying it): a planned sale says less than a purchase on the open market."""

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from smtrading.marketdata.providers.rssnews import _FeedError, _refuse_declarations

CODICI: dict[str, str] = {
    "P": "acquisto sul mercato", "S": "vendita sul mercato", "A": "assegnazione (premio, compenso)",
    "M": "esercizio di opzioni o diritti", "F": "azioni trattenute per le tasse", "G": "donazione",
    "D": "cessione all'emittente", "C": "conversione", "X": "esercizio di opzioni", "J": "altro",
    "W": "eredità", "I": "operazione discrezionale", "V": "operazione dichiarata volontariamente",
}
_PIANO = re.compile(r"10b5-1", re.IGNORECASE)
# a footnote that denies the plan («not made pursuant to a Rule 10b5-1 plan», «not under …»)
_NON_PIANO = re.compile(r"\bnot\b[^.]{0,60}10b5-1", re.IGNORECASE)
_XSL = re.compile(r"/xslF345X\d+/", re.IGNORECASE)


@dataclass(frozen=True)
class Operazione:
    chiave: str
    simbolo: str
    persona: str
    ruolo: str | None
    data: date
    depositato: date | None
    codice: str
    acquisito: bool | None
    azioni: Decimal | None
    prezzo: Decimal | None
    dopo: Decimal | None
    piano_10b5_1: bool
    titolo_strumento: str | None
    link: str


def xml_link(link: str) -> str | None:
    """The raw XML of a Form 4 from the primary document's link (EDGAR serves it rendered under xslF345X..); None when
    the link is not an XML document."""
    if not link.lower().endswith(".xml"):
        return None
    return _XSL.sub("/", link)


def _text(el: ET.Element | None, path: str) -> str | None:
    if el is None:
        return None
    v = el.findtext(path)
    v = " ".join(v.split()) if v else ""
    return v or None


def _flag(el: ET.Element | None, path: str) -> bool:
    return (_text(el, path) or "").lower() in ("1", "true")


def _dec(v: str | None) -> Decimal | None:
    try:
        return Decimal(v) if v else None
    except InvalidOperation:
        return None


def _date(v: str | None) -> date | None:
    try:
        return date.fromisoformat(v[:10]) if v else None
    except ValueError:
        return None


def _ruolo(rel: ET.Element | None) -> str | None:
    parts = []
    if _flag(rel, "isOfficer"):
        parts.append(_text(rel, "officerTitle") or "dirigente")
    if _flag(rel, "isDirector"):
        parts.append("consigliere")
    if _flag(rel, "isTenPercentOwner"):
        parts.append("socio oltre 10%")
    if _flag(rel, "isOther"):
        parts.append(_text(rel, "otherText") or "altro")
    return ", ".join(parts) or None


def parse_form4(body: bytes, link: str, depositato: date | None) -> list[Operazione]:
    """The non-derivative transactions of a Form 4 (ValueError: not a readable ownership document)."""
    try:
        _refuse_declarations(body)
        root = ET.fromstring(body)
    except (_FeedError, ET.ParseError) as e:
        raise ValueError(f"Form 4 non leggibile: {e}") from None
    if root.tag != "ownershipDocument":
        raise ValueError("non è un Form 4")
    simbolo = (_text(root, "issuer/issuerTradingSymbol") or "").upper()
    owners = root.findall("reportingOwner")
    if not simbolo or not owners:
        raise ValueError("Form 4 senza titolo o senza dichiarante")
    persona = " / ".join(_text(o, "reportingOwnerId/rptOwnerName") or "?" for o in owners)[:200]
    ruolo = _ruolo(owners[0].find("reportingOwnerRelationship"))
    notes = " ".join((f.text or "") for f in root.iter("footnote"))
    box = _text(root, "aff10b5One")
    # the form's box (since 2023) is the filer's statement; without it, a footnote naming the rule and not denying it
    piano = (box.lower() in ("1", "true")) if box is not None else (
        bool(_PIANO.search(notes)) and not _NON_PIANO.search(notes))
    out = []
    for i, tr in enumerate(root.findall("nonDerivativeTable/nonDerivativeTransaction")):
        when = _date(_text(tr, "transactionDate/value"))
        code = (_text(tr, "transactionCoding/transactionCode") or "").upper()[:4]
        if when is None or not code:
            continue
        ad = _text(tr, "transactionAmounts/transactionAcquiredDisposedCode/value")
        out.append(Operazione(
            chiave=f"{link}:{i}"[-120:], simbolo=simbolo, persona=persona, ruolo=ruolo, data=when,
            depositato=depositato, codice=code, acquisito=None if ad not in ("A", "D") else ad == "A",
            azioni=_dec(_text(tr, "transactionAmounts/transactionShares/value")),
            prezzo=_dec(_text(tr, "transactionAmounts/transactionPricePerShare/value")),
            dopo=_dec(_text(tr, "postTransactionAmounts/sharesOwnedFollowingTransaction/value")),
            piano_10b5_1=piano, titolo_strumento=(_text(tr, "securityTitle/value") or "")[:200] or None,
            link=link))
    return out
