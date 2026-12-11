"""Charts for the «visione» use, drawn from our daily closes (Pillow, already a dependency of fpdf2): the price in
blue, its 20-day moving average in orange, no labels with the answer. `domande` gives the known answers."""

import io
from typing import Any

LARGHEZZA, ALTEZZA, MARGINE = 640, 360, 30
FINESTRA = 60  # days on the chart
MEDIA = 20
SOGLIA_TENDENZA = 0.03  # |last/first - 1| below it: no question on the trend (ambiguous)
SOGLIA_MEDIA = 0.01  # |last/average - 1| below it: no question on the average


def media_mobile(chiusure: list[float], n: int) -> list[float | None]:
    out: list[float | None] = []
    for i in range(len(chiusure)):
        out.append(sum(chiusure[i - n + 1:i + 1]) / n if i >= n - 1 else None)
    return out


def disegna(prezzi: list[float], media: list[float | None]) -> bytes:
    """A PNG: the price line and the average line on a white ground with a light grid."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (LARGHEZZA, ALTEZZA), "white")
    d = ImageDraw.Draw(img)
    vals = [*prezzi, *(m for m in media if m is not None)]
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or 1.0

    def xy(i: int, v: float) -> tuple[float, float]:
        x = MARGINE + i * (LARGHEZZA - 2 * MARGINE) / max(1, len(prezzi) - 1)
        y = ALTEZZA - MARGINE - (v - lo) * (ALTEZZA - 2 * MARGINE) / span
        return x, y

    for k in range(5):
        y = MARGINE + k * (ALTEZZA - 2 * MARGINE) / 4
        d.line([(MARGINE, y), (LARGHEZZA - MARGINE, y)], fill=(225, 225, 225), width=1)
    pts = [xy(i, m) for i, m in enumerate(media) if m is not None]
    if len(pts) > 1:
        d.line(pts, fill=(255, 140, 0), width=3)
    d.line([xy(i, v) for i, v in enumerate(prezzi)], fill=(20, 80, 200), width=3)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def domande(chiusure: list[float]) -> tuple[list[float], list[float | None], dict[str, Any]] | None:
    """(prices on the chart, average on the chart, known answers) for the last FINESTRA days of `chiusure` (which
    holds MEDIA-1 more days for the average); None when both questions would be ambiguous."""
    if len(chiusure) < FINESTRA + MEDIA - 1:
        return None
    mm = media_mobile(chiusure, MEDIA)[-FINESTRA:]
    prezzi = chiusure[-FINESTRA:]
    atteso: dict[str, Any] = {}
    cambio = prezzi[-1] / prezzi[0] - 1
    if abs(cambio) >= SOGLIA_TENDENZA:
        atteso["tendenza"] = "sale" if cambio > 0 else "scende"
    ultima = mm[-1]
    if ultima and abs(prezzi[-1] / ultima - 1) >= SOGLIA_MEDIA:
        atteso["rispetto_media"] = "sopra" if prezzi[-1] > ultima else "sotto"
    return (prezzi, mm, atteso) if atteso else None
