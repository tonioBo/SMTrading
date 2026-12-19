"""Tipo, ISIN e Paese di un titolo, per scegliere il riquadro. Nulla è indovinato: un titolo che l'anagrafica non
descrive bene resta `DA_CHIARIRE` e il fascicolo esce parziale."""

import re
from dataclasses import dataclass

AZIONE = "Azione"
ETF_UCITS = "ETF UCITS"
ETF_USA = "ETF USA (non UCITS)"
DA_CHIARIRE = "da chiarire"

# i fondi chiusi americani stanno nell'anagrafica con il settore «Finanza», come le banche
_FONDO = re.compile(r"\b(fund|funds|trust)\b", re.IGNORECASE)
_NON_FONDO = re.compile(r"\b(corporation|corp|bancorp|bank|realty|property|properties|mortgage)\b", re.IGNORECASE)

# dati pubblici (justETF, 19/12/2026): da confermare sull'estratto conto
ISIN = {"XDWH.DE": "IE00BM67HK77", "XDWS.DE": "IE00BM67HN09"}

# prefisso ISIN: codice e nome dell'«Elenco Paesi e Territori esteri» (istruzioni 730/2026)
PAESI = {
    "AT": ("008", "Austria"), "BE": ("009", "Belgio"), "CA": ("013", "Canada"), "CH": ("071", "Svizzera"),
    "DE": ("094", "Germania"), "DK": ("021", "Danimarca"), "ES": ("067", "Spagna"), "FI": ("028", "Finlandia"),
    "FR": ("029", "Francia"), "GB": ("031", "Regno Unito"), "IE": ("040", "Irlanda"), "JP": ("088", "Giappone"),
    "LU": ("092", "Lussemburgo"), "NL": ("050", "Paesi Bassi"), "NO": ("048", "Norvegia"), "PT": ("055", "Portogallo"),
    "SE": ("068", "Svezia"), "US": ("069", "Stati Uniti"),
}


@dataclass(frozen=True)
class Titolo:
    symbol: str
    nome: str
    tipo: str
    isin: str | None = None
    stato: str | None = None
    stato_nome: str | None = None


def classifica(symbol: str, nome: str, classe: str, settore: str | None) -> Titolo:
    """`classe` e `settore` sono quelli dell'anagrafica (`instruments`)."""
    isin = ISIN.get(symbol)
    stato, stato_nome = PAESI.get((isin or "")[:2], (None, None))
    if classe not in ("us_equity", "eu_equity") or not settore:
        tipo = DA_CHIARIRE
    elif settore != "ETF":
        fondo = settore == "Finanza" and _FONDO.search(nome) and not _NON_FONDO.search(nome)
        tipo = DA_CHIARIRE if fondo else AZIONE
    elif "UCITS" in nome.upper():
        tipo = ETF_UCITS
    else:
        tipo = ETF_USA if classe == "us_equity" else DA_CHIARIRE
    return Titolo(symbol, nome, tipo, isin, stato, stato_nome)
