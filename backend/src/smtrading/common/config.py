from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SMT_", env_file=".env", extra="ignore")

    database_url: str
    redis_url: str
    master_key: str
    tz: str = "Europe/Rome"
    admin_email: str
    admin_password: str
    # e2e only: live adapters talk to the in-memory FakeLiveBroker (the live gate stays on)
    live_fake_broker: bool = False
    # «Istruzioni agenti» seed folder (docs/paperclip-agents); None = the checkout's
    agent_docs_dir: str | None = None
    # where the agents' AGENTS.md files for Paperclip's External mode are written
    agent_docs_export_dir: str = "/agent-instructions"
    # the api health endpoint the worker waits for before its alerting jobs start
    api_health_url: str = "http://api:8000/health"
    # the podcast's voice service (compose service `voce`: Italian TTS, jingles and mix → MP3)
    voce_url: str = "http://voce:8095"
    # the forecasting service on the home PC (tools/windows/previsione: Chronos, TimesFM on the NVIDIA card), for the
    # «banco di prova» (modelli-valuta --previsione-url overrides it), e.g. http://host.docker.internal:8093;
    # None = only the baselines. Transcription needs no setting: llama-swap serves whisper.cpp.
    previsione_url: str | None = None
    # «Sensori del PC»: LibreHardwareMonitor's web server on the Windows host (GET /data.json only), read every 5
    # minutes by the worker job «sensori pc» (smtrading.sensoripc)
    sensori_url: str = "http://host.docker.internal:8085"
    # Sestante's «serie» compartment for get_forecast (e.g. http://192.168.4.4:18088/api/serie
    # over the WireGuard VPN); None = the tool answers PROVIDER_UNAVAILABLE
    neurograph_url: str | None = None
    # Sestante's ingest API for the nightly export of decisions, orders and fills
    # (smtrading.neurograph); no key = the export is off. The key is never logged.
    neurograph_export_url: str = "http://192.168.4.4:18088/api/dati/smtrading"
    neurograph_export_key: SecretStr | None = None
    # Sestante's key for its tools (05/12/2026): sent as «Authorization: Bearer» on every call to the «serie»
    # compartment, so Sestante knows the caller is SMTrading; None = calls go without it (Sestante accepts them
    # until it makes keys mandatory). Never logged nor returned.
    sestante_key: SecretStr | None = None
    # FRED (Federal Reserve Bank of St. Louis), the US part of get_macro: a free key; none =
    # that part answers «non configurato». Never logged nor returned.
    fred_api_key: SecretStr | None = None
    # SEC EDGAR asks every client to name itself: the project's generic name and contact,
    # never a person's data
    sec_user_agent: str = "SMTrading research bot (contact via project)"
    # «Storico dei prezzi» (smtrading.storico): quotes and bars kept in the database, the router's
    # bars read from it first, the nightly backfill; false = everything as before
    storico_prezzi: bool = True
    # the feed of Alpaca's US stock bars for the price history's backfill and evening refresh: "sip" (all US
    # exchanges, free for bars older than 15 minutes; IEX again if the data plan refuses it) or "iex". Its own:
    # the Alpaca connector's "historical_feed" (Sestante «barre1m») is not touched
    storico_feed: str = "sip"
    # the provider's news text kept for the local model (spec 2026-12-10-notizie-ripasso-arricchito): legal API
    # fields only (Finnhub/Alpaca summary, Alpaca/Benzinga content with the connector's news_content), HTML
    # stripped, cut at this many characters (what the model reads; the evaluation may lower it)
    news_text_max_chars: int = 1500


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
