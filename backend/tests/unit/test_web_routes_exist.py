"""Every `/api/…` path the web app (portal, TV page, TV app) calls exists in the backend,
with the method the web uses.

04/12: a page calling a route that is not there fails quietly (an empty card, a 404 in
the console) and nobody notices for a day. This test reads web/src (tests excluded),
turns each `/api/…` string or template into segments (`${…}` = any segment) and looks
for a backend route with the same shape and method."""
import re
from pathlib import Path

import pytest

WEB_SRC = Path(__file__).resolve().parents[3] / "web" / "src"
OPENERS = ('"/api/', "'/api/", "`/api/")
METHOD_RE = re.compile(r"method:\s*([^,}\n]+)")
VERB_RE = re.compile(r"""["'](GET|POST|PUT|PATCH|DELETE)["']""")
CALL_END_RE = re.compile(r"apiFetch|tvGet|usePoll|request\(|\n\s*\n")


def _scan(text: str, start: int, quote: str) -> tuple[str, int]:
    """The path from `start` (just after the opening quote): `${…}` → X, stops at the
    closing quote, `?`, `#` or a space outside a template. Returns (path, end index)."""
    out, i = [], start
    while i < len(text):
        c = text[i]
        if quote == "`" and text.startswith("${", i):
            depth, i = 1, i + 2
            while i < len(text) and depth:
                if text[i] == "{":
                    depth += 1
                elif text[i] == "}":
                    depth -= 1
                i += 1
            out.append("\x00")  # a template expression
            continue
        if c == quote or c in "?# \n":
            break
        out.append(c)
        i += 1
    return "".join(out), i


def _shape(raw: str) -> tuple[str, ...]:
    segs = raw.split("/")
    shaped = []
    for n, s in enumerate(segs):
        if s == "\x00":
            shaped.append("*")
        elif "\x00" in s:
            if n == len(segs) - 1 and s.endswith("\x00") and not s.startswith("\x00"):
                shaped.append(s.split("\x00")[0])  # `events${qs}`: a query string suffix
            else:
                shaped.append("*")
        else:
            shaped.append(s)
    return tuple(x for x in shaped if x != "")


def web_calls() -> list[tuple[str | None, tuple[str, ...], str]]:
    """(method, path segments, where) of every `/api/` reference in web/src."""
    calls = []
    for f in sorted(WEB_SRC.rglob("*.ts*")):
        if ".test." in f.name or "/test/" in f.as_posix():
            continue
        text = f.read_text(encoding="utf-8")
        for opener in OPENERS:
            pos = 0
            while (k := text.find(opener, pos)) >= 0:
                line_start = text.rfind("\n", 0, k) + 1
                line = text[line_start:k].lstrip()
                raw, end = _scan(text, k + 1, opener[0])
                pos = end
                if line.startswith(("*", "//", "/*")):
                    continue  # a comment naming the route
                tail = text[end:end + 400]
                stop = CALL_END_RE.search(tail)
                m = METHOD_RE.search(tail[: stop.start() if stop else len(tail)])
                # `method: on ? "PUT" : "DELETE"`: both; a variable: any (None)
                methods = VERB_RE.findall(m.group(1)) or [None] if m else ["GET"]
                where = f"{f.relative_to(WEB_SRC)}:{text.count(chr(10), 0, k) + 1}"
                calls.extend((method, _shape(raw), where) for method in methods)
    return calls


def backend_routes() -> set[tuple[str, tuple[str, ...]]]:
    from smtrading.api.main import create_app

    spec = create_app().openapi()
    out = set()
    for path, ops in spec["paths"].items():
        segs = tuple("*" if re.fullmatch(r"\{[^}]+\}", s) else s for s in path.split("/") if s)
        for method in ops:
            out.add((method.upper(), segs))
    return out


def _matches(web: tuple[str, ...], route: tuple[str, ...]) -> bool:
    return len(web) == len(route) and all(w == "*" or r == "*" or w == r for w, r in zip(web, route))


@pytest.mark.skipif(not WEB_SRC.is_dir(), reason="web/src not in this checkout")
def test_every_web_api_call_has_a_backend_route():
    routes = backend_routes()
    calls = web_calls()
    assert len(calls) > 150, "the scanner found too few calls: check OPENERS"
    missing = []
    for method, segs, where in calls:
        same_path = [r for r in routes if _matches(segs, r[1])]
        if not same_path:
            missing.append(f"{where}: {method} /{'/'.join(segs)} (no route)")
        elif method and not any(m == method for m, _ in same_path):
            missing.append(f"{where}: {method} /{'/'.join(segs)} "
                           f"(route has {sorted({m for m, _ in same_path})})")
    assert not missing, "web calls without a backend route:\n" + "\n".join(missing)


def test_shape_of_templates():
    assert _shape("/api/portfolios/\x00/positions") == ("api", "portfolios", "*", "positions")
    assert _shape("/api/flow/events\x00") == ("api", "flow", "events")
    assert _shape("/api/portfolios/\x00/\x00") == ("api", "portfolios", "*", "*")
