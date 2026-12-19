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


# -- the models of the 16 GB card (10/12): whitelist, hybrid thinking, the Windows config --------------------------


def _windows_root():
    from pathlib import Path

    return Path(__file__).resolve().parents[4] / "tools" / "windows" / "llm"


def test_whitelist_is_the_windows_config():
    """Every model llama-swap serves is either a news model (the whitelist) or another use (code, embeddings), and the
    other way round; the default stays 4B; the thinking classes are news models with the right server flags."""
    import yaml

    cfg = yaml.safe_load((_windows_root() / "config.yaml").read_text(encoding="utf-8"))
    assert set(cfg["models"]) == set(client.MODELS) | set(client.OTHER_MODELS)
    assert not set(client.MODELS) & set(client.OTHER_MODELS)
    assert client.MODEL == "qwen3-4b-instruct-2507" and next(iter(client.MODELS)) == client.MODEL
    assert client.HYBRID_THINKING <= set(client.MODELS) and set(client.ALWAYS_REASONING) <= set(client.MODELS)
    assert not client.HYBRID_THINKING & set(client.ALWAYS_REASONING)
    for name, m in cfg["models"].items():
        kind = client.OTHER_MODELS.get(name)
        assert m["ttl"] == 600 and m["checkEndpoint"] == "/health", name
        assert "--host 127.0.0.1" in m["cmd"] and "${PORT}" in m["cmd"], name
        if kind == "trascrizione":  # whisper.cpp's server, on the path the OpenAI clients and the bench call
            assert m["cmd"].startswith("${whisper}") and "--inference-path /v1/audio/transcriptions" in m["cmd"], name
            assert "-m D:/llm/models/ggml-" in m["cmd"] and "CUDA_CACHE_MAXSIZE=4294967296" in m["env"], name
        elif name != client.MODEL:
            assert m["cmd"].startswith("${cuda}") and "-ngl " in m["cmd"], name
        assert ("--reasoning off" in m["cmd"]) == (name in client.HYBRID_THINKING), name
        assert ("--embedding" in m["cmd"]) == (kind == "embedding"), name
        assert ("--mmproj D:/llm/models/" in m["cmd"]) == (kind == "visione"), name
    assert cfg["models"][client.MODEL]["cmd"].startswith("${motore}")
    assert "--reasoning-budget 0" in cfg["models"]["lfm2.5-24b-a2b"]["cmd"]
    assert "qwen3-30b-a3b-instruct-2507" not in cfg["models"] and "qwen3-30b-a3b-instruct-2507" not in client.MODELS
    assert cfg["macros"] == {"motore": "D:/llm/llama.cpp-b13082/llama-server.exe",
                             "cuda": "D:/llm/llama.cpp-b13132-cuda/llama-server.exe",
                             "whisper": "D:/llm/whisper.cpp-b5907-cuda/whisper-server.exe"}


def test_vulkan_install_drops_the_cuda_block():
    """install.ps1 -Motore vulkan (the default: today nothing changes) removes the block «solo cuda» and the `cuda`
    macro: what is left is valid YAML with only the 4B model (same regexes as the script). Every model file the
    config names (each part of a split one) has its size and SHA-256 in the script, and each model block is one the
    script can leave out when its file is missing."""
    import re

    import yaml

    text = (_windows_root() / "config.yaml").read_text(encoding="utf-8")
    ps = (_windows_root() / "install.ps1").read_bytes().decode("utf-8-sig")
    assert '[ValidateSet("vulkan", "cuda")]' in ps and '[string]$Motore = "vulkan"' in ps
    assert '[string]$CudaDir = "D:\\llm\\llama.cpp-b13132-cuda"' in ps
    assert 'vulkan = "D:\\llm\\llama.cpp-b13082\\llama-server.exe"' in ps
    assert '$text.Replace("cuda: D:/llm/llama.cpp-b13132-cuda/llama-server.exe"' in ps
    block = r"\r?\n[ \t]*# --- solo cuda: inizio.*?# --- solo cuda: fine[^\r\n]*"
    assert "$cudaBlock = '(?s)" + block + "'" in ps
    macros = r"(?m)^[ \t]*(cuda|whisper): .*\r?\n"
    assert "-replace '" + macros + "', ''" in ps
    vulkan = re.sub(macros, "", re.sub(block, "", text, flags=re.DOTALL))
    cfg = yaml.safe_load(vulkan)
    assert list(cfg["models"]) == [client.MODEL] and list(cfg["macros"]) == ["motore"]
    assert "${cuda}" not in vulkan and "${whisper}" not in vulkan
    models = re.compile(r"(?ms)^  ([A-Za-z0-9._-]+):\r?\n    cmd: >-\r?\n.*?^    ttl: \d+[^\r\n]*\r?\n")
    assert "$block = '" + models.pattern + "'" in ps
    assert [m.group(1) for m in models.finditer(text)] == list(yaml.safe_load(text)["models"])
    assert "'[A-Za-z]:/[^\\s\"'']+\\.(exe|gguf|bin)'" in ps  # whisper.cpp's models are .bin
    files = re.findall(r"D:/llm/models/(\S+\.(?:gguf|bin))", text)
    assert {"ggml-large-v3-turbo.bin", "ggml-large-v3.bin", "Qwen3VL-8B-Instruct-Q8_0.gguf",
            "mmproj-Qwen3VL-8B-Instruct-F16.gguf"} <= set(files)
    for f in files:
        parts = re.match(r"(.*)-00001-of-(\d{5})\.gguf$", f)
        for name in ([f"{parts.group(1)}-{i:05d}-of-{parts.group(2)}.gguf" for i in range(1, int(parts.group(2)) + 1)]
                     if parts else [f]):
            assert re.search(rf'"{re.escape(name)}" = @\(\d+, "[0-9a-f]{{64}}"\)', ps), name


def test_install_pins_whisper_and_the_downloads():
    """whisper.cpp comes from its official release, zip SHA-256 pinned; every file -Scarica may download comes from
    Hugging Face at a fixed commit and has a known size and SHA-256 (checked before the file is used)."""
    import re

    ps = (_windows_root() / "install.ps1").read_bytes().decode("utf-8-sig")
    assert '[string]$WhisperDir = "D:\\llm\\whisper.cpp-b5907-cuda"' in ps
    assert "releases/download/b5907/$WhisperAsset" in ps and '"whisper-bin-win-cuda-12.4.0-x64.zip"' in ps
    assert '$WhisperZipSha256 = "34f872ce724ca1ff0a4afca481853e5ee74250f8cb22153e499f953562846039"' in ps
    assert '$text.Replace("whisper: D:/llm/whisper.cpp-b5907-cuda/whisper-server.exe"' in ps
    sources = dict(re.findall(r'^    "([^"]+)" = "(https://[^"]+)"$', ps, flags=re.MULTILINE))
    assert set(sources) == {"Qwen3VL-8B-Instruct-Q8_0.gguf", "mmproj-Qwen3VL-8B-Instruct-F16.gguf",
                            "ggml-large-v3-turbo.bin", "ggml-large-v3.bin"}
    for name, url in sources.items():
        assert re.fullmatch(rf"https://huggingface\.co/[\w.-]+/[\w.-]+/resolve/[0-9a-f]{{40}}/{re.escape(name)}", url)
        assert re.search(rf'"{re.escape(name)}" = @\(\d+, "[0-9a-f]{{64}}"\)', ps), name


async def test_hybrid_thinking_model_asked_without_thinking_and_think_stripped():
    seen = {}

    def handler(r: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(r.content)
        return httpx.Response(200, json={"choices": [{"message": {
            "content": '<think>\n\n</think>\n\n{"a":1}'}}]})

    text, _ = await make(handler).chat({"model": "qwen3-14b", "messages": [],
                                        "chat_template_kwargs": {"x": 1}})
    assert text == '{"a":1}'
    assert seen["body"]["chat_template_kwargs"] == {"x": 1, "enable_thinking": False}


async def test_instruct_model_body_unchanged_but_think_still_stripped():
    seen = {}

    def handler(r: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(r.content)
        return httpx.Response(200, json={"choices": [{"message": {
            "content": "<think>ragiono a lungo</think> ciao"}}]})

    body = {"model": "qwen3-4b-instruct-2507", "messages": []}
    text, _ = await make(handler).chat(dict(body))
    assert text == "ciao" and seen["body"] == body


def test_strip_thinking():
    assert client.strip_thinking("<THINK>a\nb</think>\n{}") == "{}"
    assert client.strip_thinking('{"motivo": "x"}') == '{"motivo": "x"}'
    assert client.strip_thinking("<|channel>thought\n<channel|>{}") == "{}"  # Gemma 4, thinking off
    harmony = "<|channel|>analysis<|message|>breve<|end|><|start|>assistant<|channel|>final<|message|>{}<|return|>"
    assert client.strip_thinking(harmony) == "{}"  # gpt-oss when its reasoning leaks into the content


def test_always_reasoning_models_get_their_settings_and_room():
    gpt = client.without_thinking({"model": "gpt-oss-20b", "max_tokens": 150, "messages": []})
    assert gpt["chat_template_kwargs"] == {"reasoning_effort": "low"} and gpt["max_tokens"] == 1024
    lfm = client.without_thinking({"model": "lfm2.5-24b-a2b", "max_tokens": 2000})
    assert lfm == {"model": "lfm2.5-24b-a2b", "max_tokens": 2000}
    assert client.without_thinking({"model": "gemma-4-12b-it"})["chat_template_kwargs"] == {"enable_thinking": False}


def test_vram_from_the_llama_server_log():
    log = ("llama_model_loader: loaded meta data with 30 key-value pairs\n"
           "load_tensors:        CUDA0 model buffer size =  1000.00 MiB\n"
           "llama_model_loader: loaded meta data with 40 key-value pairs\n"
           "load_tensors: offloaded 41/41 layers to GPU\n"
           "load_tensors:        CUDA0 model buffer size =  8000.50 MiB\n"
           "load_tensors:   CPU_Mapped model buffer size =   300.00 MiB\n"
           "llama_kv_cache:        CUDA0 KV buffer size =  1360.00 MiB\n"
           "llama_context:      CUDA0 compute buffer size =   500.00 MiB\n")
    assert client.parse_vram(log) == {"model": 8000, "kv": 1360, "compute": 500, "totale": 9860, "strati": "41/41"}
    assert client.parse_vram("nothing") is None


async def test_running_any_loaded_model_counts_and_busy_reads_the_ready_one():
    """llama-swap holds one model at a time; with a model per job the one loaded may be another job's."""
    paths = []

    def handler(r: httpx.Request) -> httpx.Response:
        paths.append(r.url.path)
        if r.url.path == "/running":
            return httpx.Response(200, json={"running": [{"model": "qwen3-14b", "state": "ready"}]})
        return httpx.Response(200, json=[{"is_processing": True}, {"is_processing": False}])

    src = make(handler)  # configured with the 4B default
    assert (await src.running())["caricato"] is True
    assert await src.occupato() == {"occupato": True, "richieste_in_corso": 1}
    assert paths[-1] == "/upstream/qwen3-14b/slots"


# -- the «regista della scheda»: every request takes its turn with its job's name ---------------------------------


def _turns(monkeypatch):
    import contextlib

    from smtrading.newsllm import regista

    seen = []

    @contextlib.asynccontextmanager
    async def turno(redis, lavoro, modello, *, scadenza=None):
        seen.append((redis, lavoro, modello, scadenza))
        yield

    monkeypatch.setattr(regista, "turno", turno)
    return seen


def _ok(r):
    return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})


async def test_chat_takes_its_turn_with_the_job_the_model_of_the_request_and_the_deadline(monkeypatch):
    seen = _turns(monkeypatch)
    http = httpx.AsyncClient(transport=httpx.MockTransport(_ok))
    redis = object()
    src = LocalLlm({"model": "m", "lavoro": "podcast", "scadenza": 123.0}, http, redis)
    assert (await src.chat({"model": "qwen3-14b", "messages": []}))[0] == "ok"
    assert seen == [(redis, "podcast", "qwen3-14b", 123.0)]
    await LocalLlm({"model": "m"}, http, redis).chat({"messages": []})
    assert seen[-1] == (redis, "altro", "m", None)  # no job: still in line, the lowest class


async def test_a_turn_given_up_is_gpu_busy_an_unavailable_model_that_leaves_the_health_alone(monkeypatch):
    import contextlib

    from smtrading.newsllm import regista

    @contextlib.asynccontextmanager
    async def turno(redis, lavoro, modello, *, scadenza=None):
        raise regista.Rinuncia("banco di prova in corso: il lavoro salta questo giro")
        yield

    monkeypatch.setattr(regista, "turno", turno)
    called = []
    src = LocalLlm({"lavoro": "classificazione"}, httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: called.append(r) or _ok(r))), object())
    with pytest.raises(client.GpuOccupata, match="banco di prova") as e:
        await src.chat({"model": "m", "messages": []})
    assert isinstance(e.value, LlmUnavailable) and src.outcome is None and called == []


def test_no_production_caller_bypasses_the_regista():
    """Every LocalLlm built by hand in the code names its job (the bench's under its exclusive lease), and every one
    built by the gateway gets the Redis client (`use_source` passes it; `gateway.build` must be given it)."""
    import re
    from pathlib import Path

    src_root = Path(client.__file__).resolve().parents[1]
    for path in src_root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for m in re.finditer(r"LocalLlm\(\{([^}]*)\}", text):
            assert '"lavoro"' in m.group(1), f"{path.name}: LocalLlm without its job"
        for m in re.finditer(r"gateway\.build\(LocalLlm,([^)]*)\)", text):
            if ".chat" in text or "chat_timed" in text:
                assert m.group(1).count(",") >= 2, f"{path.name}: gateway.build(LocalLlm) without redis"


def test_models_that_spill_onto_the_cpu_use_4_of_the_6_cores():
    """Owner 11/12: a model with part of its weights in the PC's RAM (`--n-cpu-moe`, or `-ngl` below all layers)
    computes those layers on the processor: at most 4 threads (generation and prompt), so SMTrading keeps 2 cores.
    Models wholly on the GPU are left as they are."""
    import re

    import yaml

    cfg = yaml.safe_load((_windows_root() / "config.yaml").read_text(encoding="utf-8"))
    spilling = []
    for name, m in cfg["models"].items():
        cmd = m["cmd"]
        if cmd.startswith("${whisper}"):
            continue
        ngl = re.search(r"-ngl (\d+)", cmd)
        spills = "--n-cpu-moe" in cmd or (ngl is not None and int(ngl.group(1)) < 99)
        assert ("-t 4 -tb 4" in cmd) == spills, name
        assert len(re.findall(r"(?:^|\s)-t \d", cmd)) == (1 if spills else 0), name
        if spills:
            spilling.append(name)
    assert "qwen3.8-27b" not in spilling  # whole on the GPU since 12/12 (8.3 -> 27.8 tokens/s)
    assert {"qwen3.6-35b-a3b", "qwen3.5-27b", "qwen4-35b-a3b-iq3", "qwen4-35b-a3b-q4",
            "gemma-4-26b-a4b-it", "lfm2.5-24b-a2b"} <= set(spilling)


@pytest.mark.parametrize("model", sorted(client.HYBRID_THINKING))
def test_thinking_is_off_also_on_a_node_that_ignores_the_template_switch(model):
    """19/12: Luca's node ignored `enable_thinking` and spent every token reasoning: empty answers for the jobs on
    gemma. `reasoning_effort: none` is what it reads; the PC's node accepts it too."""
    out = client.without_thinking({"model": model, "max_tokens": 150, "messages": []})
    assert out["reasoning_effort"] == "none"
    assert out["chat_template_kwargs"] == {"enable_thinking": False}
    assert out["max_tokens"] == 150


def test_reasoning_effort_is_not_added_to_the_other_models():
    for model in ("qwen3-4b-instruct-2507", *client.ALWAYS_REASONING):
        assert "reasoning_effort" not in client.without_thinking({"model": model, "messages": []})
