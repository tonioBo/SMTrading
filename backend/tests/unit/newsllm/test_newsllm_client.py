"""The `local_llm` connector: llama-swap on the Windows PC (chat, running models, health), quick and quiet when the
PC does not answer."""

import json

import httpx
import pytest

from smtrading.datasources.base import DATA_SOURCES
from smtrading.newsllm import client
from smtrading.newsllm.client import LlmUnavailable, LocalLlm


def make(handler, config=None) -> LocalLlm:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return LocalLlm(config or {}, http)


def test_registered_with_defaults():
    assert DATA_SOURCES["local_llm"] is LocalLlm
    src = make(lambda r: httpx.Response(200))
    assert src.base_url == "http://host.docker.internal:8091"
    assert src.model == "qwen3-4b-instruct-2507" and src.timeout_s == 60.0
    assert make(lambda r: httpx.Response(200), {"timeout_s": "abc"}).timeout_s == 60.0
    custom = make(lambda r: httpx.Response(200), {"base_url": "http://x:1/", "model": "m", "timeout_s": "20"})
    assert (custom.base_url, custom.model, custom.timeout_s) == ("http://x:1", "m", 20.0)
    assert LocalLlm.optional_config_fields == ("base_url", "model", "timeout_s")


async def test_chat_returns_content_and_seconds():
    seen = {}

    def handler(r: httpx.Request) -> httpx.Response:
        seen["url"], seen["body"] = str(r.url), json.loads(r.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"a":1}'}}]})

    src = make(handler)
    text, seconds = await src.chat({"model": "qwen3-4b-instruct-2507", "messages": []})
    assert text == '{"a":1}' and seconds >= 0
    assert seen["url"] == "http://host.docker.internal:8091/v1/chat/completions"
    assert src.outcome == (True, None)


async def test_chat_connect_error_is_unavailable_fast():
    def handler(r):
        raise httpx.ConnectError("refused")

    src = make(handler)
    with pytest.raises(LlmUnavailable) as e:
        await src.chat({"model": "m", "messages": []})
    assert "host.docker" not in str(e.value) and src.outcome[0] is False


@pytest.mark.parametrize("response", [httpx.Response(503, text="loading"), httpx.Response(200, json={"x": 1})])
async def test_chat_bad_answer_is_unavailable(response):
    src = make(lambda r: response)
    with pytest.raises(LlmUnavailable):
        await src.chat({"model": "m", "messages": []})


async def test_running_loaded_and_asleep():
    loaded = make(lambda r: httpx.Response(200, json={"running": [{"model": "qwen3-4b-instruct-2507",
                                                                    "state": "ready"}]}))
    assert await loaded.running() == {"raggiungibile": True, "caricato": True}
    asleep = make(lambda r: httpx.Response(200, json={"running": []}))
    assert await asleep.running() == {"raggiungibile": True, "caricato": False}
    odd = make(lambda r: httpx.Response(200, json={"something": "else"}))
    assert await odd.running() == {"raggiungibile": True, "caricato": None}


async def test_running_unreachable_never_raises():
    def handler(r):
        raise httpx.ConnectTimeout("t")

    out = await make(handler).running()
    assert out["raggiungibile"] is False and out["caricato"] is None and out["errore"]


async def test_health_check_reads_health_not_the_model():
    seen = []
    src = make(lambda r: seen.append(r.url.path) or httpx.Response(200, text="OK"))
    await src.health_check()
    assert seen == ["/health"]


def test_connect_timeout_is_short():
    assert client.CONNECT_TIMEOUT_S <= 3


def test_windows_config_matches_the_client():
    """tools/windows/llm: the model id llama-swap serves is the one SMTrading asks for, on the port it calls, with
    the approved flags and ttl; install.ps1 pins v280."""
    from pathlib import Path
    from urllib.parse import urlparse

    import yaml

    from smtrading.newsllm.client import BASE_URL, MODEL

    root = Path(__file__).resolve().parents[4] / "tools" / "windows" / "llm"
    cfg = yaml.safe_load((root / "config.yaml").read_text(encoding="utf-8"))
    m = cfg["models"][MODEL]
    assert m["ttl"] == 600
    assert "-ngl 99 -c 4096 -fa on -ctk q8_0 -ctv q8_0 -ub 256" in m["cmd"]
    assert "--host 127.0.0.1" in m["cmd"] and "${PORT}" in m["cmd"]
    raw = (root / "install.ps1").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")  # UTF-8 with BOM: Windows PowerShell 5.1 reads it right («», à)
    ps = raw.decode("utf-8-sig")
    assert f'$Listen = "127.0.0.1:{urlparse(BASE_URL).port}"' in ps
    assert '$Version = "280"' in ps
    assert "1ae52ba9677996de6397e32adafaaf4eaad7e114730f461bf06997ab2cef8b2c" in ps
