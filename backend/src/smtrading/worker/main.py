import asyncio
import contextlib
import logging
import signal
import time
from collections.abc import Awaitable, Callable

import httpx
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker

import smtrading.models  # noqa: F401  (complete mapper registry before any session)
from smtrading import smmesh
from smtrading.autorules.ownership import owned_symbols
from smtrading.backtest.research_runner import ResearchRunner
from smtrading.backtest.runner import BacktestRunner
from smtrading.brokers import etoro_marks
from smtrading.brokers.live.account import register_live_secrets
from smtrading.brokers.live.gate import make_live_client
from smtrading.brokers.live.monitor import LiveMonitor
from smtrading.brokers.live.startup import warn_if_fake_broker
from smtrading.brokers.sync import BrokerSync
from smtrading.brokers.tradability import TradabilityRefresher
from smtrading.common.config import get_settings
from smtrading.common.db import make_engine
from smtrading.common.heartbeat import write_heartbeat
from smtrading.common.logsetup import configure_logging
from smtrading.conferencecall.job import ConferenceCallJob
from smtrading.datasources.warm import DataSourceWarmer
from smtrading.documenti.job import DocumentiJob
from smtrading.engine.processor import OrderProcessor
from smtrading.flow import pulses as flow_pulses
from smtrading.fontieu.job import FontiEuJob
from smtrading.giri.job import GiriJob
from smtrading.goals.alerts import GoalAlerts
from smtrading.goals.plan_closer import PlanCloser
from smtrading.informazioni.job import InformazioniJob
from smtrading.instruments.closures import ClosureRefresher
from smtrading.instruments.liquidity import LiquidityJob
from smtrading.intraday.job import IntradayJob
from smtrading.jobs.scheduler import JobScheduler
from smtrading.lab.nightly import LabNightly
from smtrading.lab.prove_job import LabProveJob
from smtrading.lab.snapshot import LabSnapshotJob
from smtrading.marketdata.router import MarketDataRouter
from smtrading.marketdata.streaming import StreamManager
from smtrading.marketdata.suspect_alarm import SuspectAlarm
from smtrading.marketsportal.alerts import PersonalAlerts
from smtrading.marketsportal.overview import OverviewService
from smtrading.marketsportal.screener import ScreenerJob
from smtrading.marketsportal.yahoo import PortalYahoo
from smtrading.neurograph.barre import NeurographBarsJob
from smtrading.neurograph.job import NeurographExportJob
from smtrading.neurograph.portafoglio import NeurographPortfolioJob
from smtrading.neurograph.raccolta_job import NeurographRaccoltaJob
from smtrading.newsllm.job import NewsLlmJob
from smtrading.newsllm.riassunti import RiassuntiJob
from smtrading.newsllm.traduzioni import TraduzioniJob
from smtrading.paperclip.reader import PaperclipReader
from smtrading.paperclip.watchdog import HandoffWatchdog
from smtrading.podcast.job import PodcastJob
from smtrading.positions.protection import ProtectionAlarm
from smtrading.primadeiconti.job import PrimaDeiContiJob
from smtrading.protezione.job import ProtezioneJob
from smtrading.reconciliation.job import ReconciliationJob
from smtrading.resoconto.job import ResocontoMensileJob
from smtrading.ricerca.lavoro import RicercaJob
from smtrading.sensoripc.job import SensoriPcJob
from smtrading.sentinel import errorlog
from smtrading.sentinel.job import SystemSentinel
from smtrading.storico import runtime as storico
from smtrading.storico.dati_jobs import StoricoDatiJob
from smtrading.storico.jobs import StoricoJob
from smtrading.storico.neurograph import NeurographStoricoJob
from smtrading.telegram.planner import TelegramPlanner
from smtrading.telegram.preopen import PreopenCheck
from smtrading.telegram.sender import OutboxSender
from smtrading.telegram.summaries import SummaryScheduler
from smtrading.telegram.weekly_report import WeeklyReport
from smtrading.umore.job import UmoreJob
from smtrading.watch.evaluator import AlertEvaluator
from smtrading.worker.jobstate import JobRecorder, bind, job_tick
from smtrading.worker.loopwatch import LoopWatch

log = logging.getLogger("smtrading.worker")

HEARTBEAT_INTERVAL_S = 10
RESTART_DELAY_S = 5
# the stall watch of `supervise` (guasto 16/12): how often a job given `stall_s` is looked at, and how long a stalled
# job is given to end once cancelled before it is left behind and a new one started
STALL_CHECK_S = 10
STALL_CANCEL_WAIT_S = 10
# the jobs that report a pass every second or so (order processor, alert evaluator): no pass for this long and the job
# is restarted; well above the processor's DRAIN_STUCK_S (120 s), above which it stops reporting its passes
MONEY_LOOP_STALL_S = 300
HEALTH_FIRST_DELAY_S = 30
HEALTH_INTERVAL_S = 300
# the alerting jobs (protection alarm, goal alerts, plan closer, pre-open check, hand-off
# watchdog, broker reconciliation, weekly PDF report, system sentinel, intraday, the
# nightly export to Sestante, the nightly lab signals) wait
# STARTUP_DELAY_S after the worker start and until the api health endpoint answers, so a
# deploy restart fires nothing; after STARTUP_MAX_WAIT_S they start anyway (fail open)
STARTUP_DELAY_S = 180
STARTUP_POLL_S = 10
STARTUP_MAX_WAIT_S = 900
STARTUP_HEALTH_TIMEOUT_S = 5
API_HEALTH_URL = "http://api:8000/health"


async def heartbeat(redis) -> None:
    while True:
        try:
            await write_heartbeat(redis)
        except Exception:
            # Retry on the next tick: a Redis outage must not kill the worker.
            log.warning("heartbeat write failed; retrying in %ss", HEARTBEAT_INTERVAL_S,
                        exc_info=True)
        await asyncio.sleep(HEARTBEAT_INTERVAL_S)


async def health_checks(router) -> None:
    """Health-check every enabled connector: first after 30s, then every 300s."""
    await asyncio.sleep(HEALTH_FIRST_DELAY_S)
    while True:
        try:
            results = await router.check_health()
            log.info("connector health: %s", results)
            await job_tick()
        except Exception:
            log.warning("connector health check failed; retrying in %ss", HEALTH_INTERVAL_S,
                        exc_info=True)
        await asyncio.sleep(HEALTH_INTERVAL_S)


class StartupGate:
    """Opens once, for every job behind it: STARTUP_DELAY_S after its creation (the worker
    start) and once `url` answers (any HTTP status: the api is up; a 503 only says it is
    degraded). A job restarted by `supervise` later does not wait again. Never past
    `max_wait_s`: the alarms protect money, they are held back, never silenced."""

    def __init__(self, http: httpx.AsyncClient, url: str, *, delay_s: float = STARTUP_DELAY_S,
                 poll_s: float = STARTUP_POLL_S, max_wait_s: float = STARTUP_MAX_WAIT_S,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        self._http, self._url = http, url
        self._delay_s, self._poll_s, self._max_wait_s = delay_s, poll_s, max_wait_s
        self._clock, self._sleep = clock, sleep
        self._started = clock()
        self._open = False
        self._lock = asyncio.Lock()

    def _elapsed(self) -> float:
        return self._clock() - self._started

    async def _api_answers(self) -> bool:
        try:
            await self._http.get(self._url, timeout=STARTUP_HEALTH_TIMEOUT_S)
        except httpx.HTTPError:
            return False
        return True

    async def wait(self) -> None:
        if self._open:
            return
        async with self._lock:
            if self._open:
                return
            if (remaining := self._delay_s - self._elapsed()) > 0:
                await self._sleep(remaining)
            while not await self._api_answers():
                if self._elapsed() >= self._max_wait_s:
                    log.warning("api health not answering after %ss: alerting jobs start "
                                "anyway", self._max_wait_s)
                    break
                await self._sleep(min(self._poll_s,
                                      max(self._max_wait_s - self._elapsed(), 0)))
            self._open = True
            log.info("startup gate open: alerting jobs start")


async def gated(gate: StartupGate, factory: Callable[[], Awaitable[None]]) -> None:
    await gate.wait()
    await factory()


# set by run(): the default recorder of `supervise`
_recorder: JobRecorder | None = None


class JobStalled(Exception):
    """A supervised job with `stall_s` reported no pass for longer (it is cancelled and restarted)."""


async def _run_job(name: str, factory: Callable[[], Awaitable[None]], recorder: JobRecorder | None,
                   stall_s: float | None) -> None:
    """One run of `factory()`, in a task of its own.

    Its own task (guasto 16/12 22:10): a job built on a TaskGroup (order processor, alert evaluator) whose child
    fails asks its parent task to cancel, and on Python 3.12 the group never takes that request back when it was
    already waiting in its exit (its `uncancel()` runs before the wait). In `supervise`'s task that leftover
    request read as «the worker is stopping» and the job ended for good, silently. Here it stays in the job's own
    task, which ends anyway, and `supervise`'s `cancelling()` counts only real cancels.

    With `stall_s` (and a recorder) the job is also watched: no pass (`job_tick`) and no start for longer than
    `stall_s` and it is cancelled, given STALL_CANCEL_WAIT_S to end, and JobStalled is raised."""

    async def body() -> None:
        await factory()

    me = asyncio.current_task()
    job = asyncio.create_task(body(), name=f"job: {name}")  # the context (job_tick's binding) is copied
    try:
        if stall_s is None or recorder is None:
            try:
                await job  # a cancel of supervise cancels the job too
            except asyncio.CancelledError:
                if me is None or me.cancelling() or not job.cancelled():
                    raise
                raise RuntimeError("the job's task was cancelled, not the worker") from None
            return
        while True:
            done, _ = await asyncio.wait([job], timeout=STALL_CHECK_S)
            if done:
                if job.cancelled():  # nobody but this function cancels it while supervise runs
                    raise RuntimeError("the job's task was cancelled, not the worker")
                return job.result()
            idle = recorder.idle_s(name)
            if idle is not None and idle > stall_s:
                job.cancel()
                await asyncio.wait([job], timeout=STALL_CANCEL_WAIT_S)
                raise JobStalled(f"no pass for {idle:.0f} s"
                                 + ("" if job.done() else "; did not end when cancelled, left behind"))
    finally:
        if not job.done():  # supervise cancelled while watching: the job goes with it
            job.cancel()
            await asyncio.wait([job], timeout=STALL_CANCEL_WAIT_S)


async def supervise(name: str, factory: Callable[[], Awaitable[None]],
                    recorder: JobRecorder | None = None, *, stall_s: float | None = None) -> None:
    """Run `factory()` forever: a crash is logged and the job restarted after a delay.

    A cancel that the job turned into an error (e.g. a TaskGroup whose child failed while
    it was being cancelled) still stops the loop instead of being swallowed. With a
    `recorder` every start, crash and exit is recorded (worker.jobstate), and the job's
    own `job_tick()` calls record its passes (default: the worker's recorder, set by run()).
    Each run has a task of its own (`_run_job`); with `stall_s` a job that stops reporting
    its passes for longer is restarted.
    """
    recorder = recorder or _recorder
    task = asyncio.current_task()
    bind(recorder, name)
    while True:
        try:
            if recorder is not None:
                await recorder.started(name)
            await _run_job(name, factory, recorder, stall_s)
            log.warning("%s exited; restarting in %ss", name, RESTART_DELAY_S)
            if recorder is not None:
                await recorder.exited(name)
        except JobStalled as e:
            if task is not None and task.cancelling():
                raise asyncio.CancelledError from None
            log.error("%s stalled (%s); restarting in %ss", name, e, RESTART_DELAY_S)
            if recorder is not None:
                await recorder.crashed(name, e)
        except Exception as e:
            if task is not None and task.cancelling():
                raise asyncio.CancelledError from None
            log.exception("%s crashed; restarting in %ss", name, RESTART_DELAY_S)
            if recorder is not None:
                await recorder.crashed(name, e)
        await asyncio.sleep(RESTART_DELAY_S)


async def register_live_keys(sessionmaker) -> None:
    """The live broker keys are masked in the worker's logs from the start (every
    decrypt registers them again); best-effort: a database not reachable yet does not
    stop the worker."""
    try:
        async with sessionmaker() as session:
            count = await register_live_secrets(session)
        if count:
            log.info("live keys registered for log masking: %s link(s)", count)
    except Exception:
        log.warning("live keys not registered at start", exc_info=True)


async def run() -> None:
    global _recorder
    settings = get_settings()
    redis = Redis.from_url(settings.redis_url)
    engine = make_engine(settings.database_url)
    sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    watch = LoopWatch(loop)  # logs the code that holds the event loop (smtrading.worker.loopwatch)
    watch.start()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(sig, stop.set)
    # ERROR/CRITICAL records per logger, for the system sentinel (flushed to Redis)
    error_counter = errorlog.install("worker")
    try:
        await register_live_keys(sessionmaker)
        await warn_if_fake_broker(sessionmaker, process="worker")
        _recorder = JobRecorder(redis)  # every supervised job's state («Salute del sistema»)
        await _recorder.worker_started()
        async with httpx.AsyncClient() as http:
            router = MarketDataRouter(sessionmaker, redis, http)
            storico.install(sessionmaker, redis, process="worker", settings=settings)
            flow_pulses.install(redis)  # the per-minute totals of the river (flow.pulses)
            etoro_marks.install(redis)  # eToro's position prices, for display (brokers.etoro_marks)
            smmesh.install(redis)  # the bus's list of nodes (rules v4), read by every request to the bus
            gate = StartupGate(http, getattr(settings, "api_health_url", API_HEALTH_URL))
            async with asyncio.TaskGroup() as tg:
                jobs = [
                    tg.create_task(heartbeat(redis)),
                    tg.create_task(errorlog.flusher(redis, error_counter)),
                    tg.create_task(
                        supervise("market closures", lambda: ClosureRefresher(sessionmaker).run())
                    ),
                    tg.create_task(
                        supervise("stream manager",
                                  lambda: StreamManager(router, redis, sessionmaker).run())
                    ),
                    tg.create_task(supervise("health checks", lambda: health_checks(router))),
                    # rules v4: the bus's list of nodes followed (GET /smmesh/v1/directory?watch=1), kept in Redis
                    tg.create_task(supervise("smmesh elenco",
                                             lambda: smmesh.ElencoNodi(sessionmaker, redis, http).run())),
                    tg.create_task(supervise("price quality alarm",
                                             lambda: SuspectAlarm(sessionmaker, redis).run())),
                    tg.create_task(
                        supervise("order processor",
                                  lambda: OrderProcessor(sessionmaker, redis, router).run(),
                                  stall_s=MONEY_LOOP_STALL_S)
                    ),
                    tg.create_task(
                        supervise("alert evaluator",
                                  lambda: AlertEvaluator(sessionmaker, redis, router).run(),
                                  stall_s=MONEY_LOOP_STALL_S)
                    ),
                    tg.create_task(
                        supervise("backtest runner", lambda: BacktestRunner(sessionmaker, router).run())
                    ),
                    tg.create_task(
                        supervise("research runner",
                                  lambda: ResearchRunner(sessionmaker, router).run())
                    ),
                    tg.create_task(
                        supervise("broker sync",
                                  lambda: BrokerSync(sessionmaker, redis, router, http).run())
                    ),
                    tg.create_task(
                        supervise("live monitor",
                                  lambda: LiveMonitor(sessionmaker, qs=router).run())
                    ),
                    tg.create_task(
                        supervise("job scheduler",
                                  lambda: JobScheduler(sessionmaker, router, redis,
                                                       http=http).run())
                    ),
                    tg.create_task(
                        supervise("telegram planner", lambda: TelegramPlanner(sessionmaker, qs=router).run())
                    ),
                    tg.create_task(
                        supervise("telegram sender",
                                  lambda: OutboxSender(sessionmaker, http).run())
                    ),
                    tg.create_task(supervise("telegram summaries",
                                             lambda: SummaryScheduler(sessionmaker, qs=router,
                                                                      redis=redis).run())),
                    tg.create_task(supervise("data source warm-up",
                                             lambda: DataSourceWarmer(sessionmaker, redis).run())),
                    tg.create_task(supervise("paperclip reader",
                                             lambda: PaperclipReader(sessionmaker).run())),
                    tg.create_task(supervise("protection alarm", lambda: gated(
                        gate, lambda: ProtectionAlarm(sessionmaker).run()))),
                    tg.create_task(supervise("goal alerts", lambda: gated(
                        gate, lambda: GoalAlerts(sessionmaker, router).run()))),
                    tg.create_task(supervise("plan closer", lambda: gated(
                        gate, lambda: PlanCloser(sessionmaker, router, redis).run()))),
                    tg.create_task(supervise("pre-open check", lambda: gated(
                        gate, lambda: PreopenCheck(sessionmaker, router, redis).run()))),
                    tg.create_task(supervise("hand-off watchdog", lambda: gated(
                        gate, lambda: HandoffWatchdog(sessionmaker).run()))),
                    tg.create_task(supervise("market screener", lambda: gated(
                        gate, lambda: ScreenerJob(sessionmaker, router, redis).run()))),
                    tg.create_task(supervise("personal price alerts", lambda: gated(
                        gate, lambda: PersonalAlerts(
                            sessionmaker, router, redis, OverviewService(
                                redis, PortalYahoo(redis, sessionmaker))).run()))),
                    tg.create_task(supervise("weekly report", lambda: gated(
                        gate, lambda: WeeklyReport(sessionmaker, router).run()))),
                    tg.create_task(supervise("system sentinel", lambda: gated(
                        gate, lambda: SystemSentinel(sessionmaker, redis).run()))),
                    tg.create_task(supervise("giri", lambda: gated(
                        gate, lambda: GiriJob(sessionmaker, redis, router).run()))),
                    tg.create_task(supervise("broker tradability", lambda: gated(
                        gate, lambda: TradabilityRefresher(sessionmaker, redis, http).run()))),
                    tg.create_task(supervise("intraday", lambda: gated(
                        gate, lambda: IntradayJob(
                            sessionmaker, router, redis, http,
                            exclude_provider=owned_symbols).run()))),
                    tg.create_task(supervise("neurograph export", lambda: gated(
                        gate, lambda: NeurographExportJob(sessionmaker, http).run()))),
                    tg.create_task(supervise("neurograph barre1m", lambda: gated(
                        gate, lambda: NeurographBarsJob(sessionmaker, http, router).run()))),
                    tg.create_task(supervise("neurograph portafoglio", lambda: gated(
                        gate, lambda: NeurographPortfolioJob(sessionmaker, http, router).run()))),
                    tg.create_task(supervise("neurograph raccolta", lambda: gated(
                        gate, lambda: NeurographRaccoltaJob(sessionmaker, http, redis).run()))),
                    tg.create_task(supervise("storico prezzi", lambda: gated(
                        gate, lambda: StoricoJob(sessionmaker, router, redis).run()))),
                    tg.create_task(supervise("storico dati", lambda: gated(
                        gate, lambda: StoricoDatiJob(sessionmaker, router, redis).run()))),
                    tg.create_task(supervise("catalog liquidity", lambda: gated(
                        gate, lambda: LiquidityJob(sessionmaker, redis, http).run()))),
                    tg.create_task(supervise("neurograph storico", lambda: gated(
                        gate, lambda: NeurographStoricoJob(sessionmaker, http, redis).run()))),
                    tg.create_task(supervise("ricerca notturna", lambda: gated(
                        gate, lambda: RicercaJob(sessionmaker, router, redis).run()))),
                    tg.create_task(supervise("laboratorio prove", lambda: gated(
                        gate, lambda: LabProveJob(sessionmaker, router, redis).run()))),
                    tg.create_task(supervise("lab nightly", lambda: gated(
                        gate, lambda: LabNightly(sessionmaker, redis).run()))),
                    tg.create_task(supervise("lab istantanea", lambda: gated(
                        gate, lambda: LabSnapshotJob(sessionmaker, router, redis, settings=settings).run()))),
                    tg.create_task(supervise("notizie modello locale", lambda: gated(
                        gate, lambda: NewsLlmJob(sessionmaker, redis).run()))),
                    tg.create_task(supervise("fonti europee", lambda: gated(
                        gate, lambda: FontiEuJob(sessionmaker, redis).run()))),
                    tg.create_task(supervise("umore social", lambda: gated(
                        gate, lambda: UmoreJob(sessionmaker, redis).run()))),
                    tg.create_task(supervise("riassunti modello locale", lambda: gated(
                        gate, lambda: RiassuntiJob(sessionmaker, redis).run()))),
                    tg.create_task(supervise("documenti societari", lambda: gated(
                        gate, lambda: DocumentiJob(sessionmaker, redis).run()))),
                    tg.create_task(supervise("podcast", lambda: gated(
                        gate, lambda: PodcastJob(sessionmaker, redis, router, http).run()))),
                    tg.create_task(supervise("prima dei conti", lambda: gated(
                        gate, lambda: PrimaDeiContiJob(sessionmaker, redis, router).run()))),
                    tg.create_task(supervise("conference call", lambda: gated(
                        gate, lambda: ConferenceCallJob(sessionmaker, redis).run()))),
                    tg.create_task(supervise("protezione dei testi", lambda: gated(
                        gate, lambda: ProtezioneJob(sessionmaker).run()))),
                    tg.create_task(supervise("traduzione notizie", lambda: gated(
                        gate, lambda: TraduzioniJob(sessionmaker, redis).run()))),
                    tg.create_task(supervise("resoconto mensile", lambda: gated(
                        gate, lambda: ResocontoMensileJob(sessionmaker, redis, router).run()))),
                    tg.create_task(supervise("informazioni", lambda: gated(
                        gate, lambda: InformazioniJob(sessionmaker, redis).run()))),
                    tg.create_task(supervise("sensori pc", lambda: gated(
                        gate, lambda: SensoriPcJob(
                            sessionmaker, http, base_url=getattr(settings, "sensori_url", None)).run()))),
                    tg.create_task(supervise("broker reconciliation", lambda: gated(
                        gate, lambda: ReconciliationJob(
                            sessionmaker, router, http,
                            live_http_factory=lambda link_id: make_live_client(
                                sessionmaker, link_id)).run()))),
                ]
                await stop.wait()
                log.info("shutdown requested")
                for job in jobs:
                    job.cancel()
    finally:
        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(NotImplementedError, RuntimeError):
                loop.remove_signal_handler(sig)
        _recorder = None
        await storico.uninstall()
        errorlog.uninstall(error_counter)
        await redis.aclose()
        await engine.dispose()


if __name__ == "__main__":
    configure_logging(logging.INFO)
    asyncio.run(run())
