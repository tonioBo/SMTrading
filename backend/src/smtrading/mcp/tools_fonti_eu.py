"""get_news_europa: the European sources' news (smtrading.fontieu, uso 5) with the local model's Italian translation.

Read only, from SMTrading's own database and Redis: no source and no model is called. Same class as the other data
reads: a valid agent (run_tool), no portfolio permission. The translation and the linked symbols are prepared by the
local model: information, never an order signal."""

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult
from sqlalchemy import text

from smtrading.fontieu import fonti, traduzione
from smtrading.fontieu.raccolta import PROVIDER
from smtrading.fontieu.settings import load_feed_ir
from smtrading.mcp.runtime import ToolCtx, run_tool
from smtrading.mcp.tools_storico_dati import _invalid, _iso, _limit, _range
from smtrading.newsllm import agenti as news_agenti

MAX_NEWS = 200
DAYS = 7
NOTE = ("Fonti ufficiali europee nella lingua originale (`title`); `traduzione` è preparata dal modello locale: "
        "confrontala con il titolo originale e apri il link prima di agire. Informazione, non un ordine. Vuoto: "
        "nessuna notizia letta nel periodo (le fonti si accendono da «Elaborazioni GPU»).")


async def _sources(ctx: ToolCtx) -> dict[str, str]:
    """code → the name stored as `news_items.source`."""
    return {f.codice: f.nome for f in list(fonti.FONTI_BASE) + await load_feed_ir(ctx.session)}


async def _news(ctx: ToolCtx, symbol: Any, source: Any, language: Any, since: Any, until: Any, limit: Any) -> dict:
    start, end = _range(since, until, DAYS)
    n = _limit(limit, 50, MAX_NEWS)
    where = ["n.provider = :p", "n.published_at >= :a", "n.published_at < :b"]
    params: dict[str, Any] = {"p": PROVIDER, "a": start, "b": end, "n": n + 1}
    sym = None
    if symbol is not None and str(symbol).strip():
        if not isinstance(symbol, str):
            raise _invalid("symbol", 'symbol: un simbolo, es. "ENEL.MI"')
        sym = symbol.strip().upper()
        where.append("n.symbols @> ARRAY[CAST(:sym AS varchar)]")
        params["sym"] = sym
    if source is not None and str(source).strip():
        src = str(source).strip()
        name = (await _sources(ctx)).get(src.lower()) or src
        where.append("lower(n.source) = :src")
        params["src"] = name.lower()
    if language is not None and str(language).strip():
        where.append("lower(n.language) = :lang")
        params["lang"] = str(language).strip().lower()
    rows = (await ctx.session.execute(text(
        "SELECT n.id, n.title, n.source, n.published_at, n.first_seen_at, n.link, n.symbols, n.language, n.country "
        f"FROM news_items n WHERE {' AND '.join(where)} ORDER BY n.published_at DESC, n.id DESC LIMIT :n"),
        params)).all()
    ids = [r.id for r in rows[:n]]
    cards = await news_agenti.by_news_ids(ctx.session, ids)
    trads = await traduzione.letture(ctx.redis, ids) if ctx.redis is not None else {}
    items = []
    for r in rows[:n]:
        item: dict[str, Any] = {"published_at": _iso(r.published_at), "title": r.title, "language": r.language,
                                "country": r.country, "source": r.source, "link": r.link,
                                "symbols": list(r.symbols or []), "first_seen_at": _iso(r.first_seen_at)}
        t = trads.get(r.id)
        if t and t.get("esito") == "ok":
            item["traduzione"] = {k: t.get(k) for k in ("titolo_it", "sommario_it", "simboli_modello", "modello",
                                                         "tradotta_at") if t.get(k) is not None}
        if r.id in cards:
            item[news_agenti.FIELD] = cards[r.id]
        items.append(item)
    return {"symbol": sym, "from": start.isoformat(), "to": end.isoformat(), "count": len(items),
            "truncated": len(rows) > n, "items": items, "note": NOTE}


def register(mcp: MCPServer) -> None:
    @mcp.tool(structured_output=False)
    async def get_news_europa(
        symbol: str | None = None, source: str | None = None, language: str | None = None,
        since: str | None = None, until: str | None = None, limit: int | str | None = 50,
    ) -> CallToolResult:
        """News from the official European sources SMTrading reads for the European account (ECB, company press
        releases…), in their original language, newest first: headline, language, country, source, link, symbols.
        `traduzione` {titolo_it, sommario_it, simboli_modello, modello, tradotta_at} when the local model has
        translated it into Italian (a model's work: compare with the original headline); `classificazione` when
        the news model has read it. Filters: `symbol` (e.g. "ENEL.MI"), `source` (code or name), `language`
        ("it", "en", "de"…), `since` / `until` (dates or ISO timestamps; default the last 7 days), `limit` 1-200
        (default 50). Read only; information, never an order signal."""
        params = {"symbol": symbol, "source": source, "language": language, "since": since, "until": until,
                  "limit": limit}
        return await run_tool("get_news_europa", params,
                              lambda ctx: _news(ctx, symbol, source, language, since, until, limit))
