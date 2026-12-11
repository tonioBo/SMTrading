"""What is kept of a post, and what is searched (pure).

- `excerpt`: at most EXCERPT_MAX characters of the text, without @handles, u/users, links or line breaks: never the
  author, never a way back to a person.
- `fingerprint`: sha256 of «source|the post's id at the source»: the duplicate check without keeping the id.
- `search_terms`: the cashtag of the symbol's base ticker (suffix of the exchange dropped, a class letter as «.B»,
  a crypto pair as its coin); for a listing outside the US the company's short name too, in quotes."""

import hashlib
import re

EXCERPT_MAX = 280
_HANDLE = re.compile(r"(?<![\w$])@[\w.\-]+")
_USER = re.compile(r"(?<![\w])/?u/[\w\-]+", re.IGNORECASE)
_LINK = re.compile(r"(https?://\S+|www\.\S+)", re.IGNORECASE)
_SPACE = re.compile(r"\s+")
_LEGAL = re.compile(r"[,.]?\s+(inc|corp|corporation|co|ltd|plc|s\.?p\.?a|n\.?v|s\.?a|ag|se|group|holding|holdings)"
                    r"\.?$", re.IGNORECASE)
_CRYPTO_QUOTES = ("-USD", "-EUR", "-USDT")


def excerpt(text: str) -> str:
    t = _LINK.sub(" ", text or "")
    t = _HANDLE.sub(" ", t)
    t = _USER.sub(" ", t)
    t = _SPACE.sub(" ", t).strip()
    t = re.sub(r"\s+([,.;:!?])", r"\1", t)
    if len(t) > EXCERPT_MAX:
        t = t[:EXCERPT_MAX - 1].rstrip() + "…"
    return t


def fingerprint(source: str, post_id: str) -> str:
    return hashlib.sha256(f"{source}|{post_id}".encode()).hexdigest()


def _short_name(name: str) -> str:
    n = name.strip()
    for _ in range(3):
        m = _LEGAL.sub("", n).strip().rstrip(",").strip()
        if m == n:
            break
        n = m
    return n


def search_terms(symbol: str, name: str | None) -> list[str]:
    sym = symbol.strip().upper()
    for q in _CRYPTO_QUOTES:
        if sym.endswith(q):
            return [f"${sym[: -len(q)]}"]
    if "." in sym:  # an exchange's suffix: ENI.MI, BNP.PA
        base = sym.split(".", 1)[0]
        terms = [f"${base}"]
        short = _short_name(name) if name else ""
        if short:
            terms.append(f'"{short}"')
        return terms
    return [f"${sym.replace('-', '.')}"]
