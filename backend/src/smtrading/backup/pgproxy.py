"""The compose `paperclip-db` service: `python -m smtrading.backup.pgproxy`.

It runs in the network namespace of the `paperclip` container (`network_mode:
container:paperclip`), where Paperclip's embedded PostgreSQL listens on 127.0.0.1:54329
only, and forwards a Unix socket `<PGPROXY_SOCKET_DIR>/.s.PGSQL.<port>` (the name libpq
looks for with `-h <dir> -p <port>`) to it. The socket lives in a volume mounted by the
`backup` service alone and is mode 0600 for the shared runtime user: no TCP port is opened
on any network, Paperclip's configuration is untouched, and PostgreSQL still asks for its
password. The service holds no secret (no `.env`).

If the upstream cannot be reached the process exits (status 3) after closing the client:
when the `paperclip` container is recreated the old namespace is gone, and the restart
policy starts this service again inside the new one."""

import asyncio
import contextlib
import logging
import os
import signal
import sys
from pathlib import Path

log = logging.getLogger("smtrading.backup.pgproxy")

CHUNK = 64 * 1024
UPSTREAM_FAILED = 3


def socket_path(socket_dir: str | Path, port: int) -> Path:
    return Path(socket_dir) / f".s.PGSQL.{port}"


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(CHUNK):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        with contextlib.suppress(Exception):
            writer.close()


class Proxy:
    def __init__(self, socket_dir: str | Path, host: str, port: int) -> None:
        self.path = socket_path(socket_dir, port)
        self.host, self.port = host, port
        self.failed = asyncio.Event()

    async def handle(self, c_reader: asyncio.StreamReader,
                     c_writer: asyncio.StreamWriter) -> None:
        try:
            u_reader, u_writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port), 10)
        except (OSError, TimeoutError) as e:
            log.error("upstream %s:%s not reachable: %s", self.host, self.port, e)
            c_writer.close()
            self.failed.set()
            return
        await asyncio.gather(_pipe(c_reader, u_writer), _pipe(u_reader, c_writer))

    async def start(self) -> asyncio.AbstractServer:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()  # a leftover of a previous run
        old = os.umask(0o177)
        try:
            server = await asyncio.start_unix_server(self.handle, path=str(self.path))
        finally:
            os.umask(old)
        os.chmod(self.path, 0o600)
        return server


async def run() -> int:
    proxy = Proxy(os.environ.get("PGPROXY_SOCKET_DIR", "/run/paperclip-db"),
                  os.environ.get("PGPROXY_TARGET_HOST", "127.0.0.1"),
                  int(os.environ.get("PGPROXY_TARGET_PORT", "54329")))
    server = await proxy.start()
    log.info("forwarding %s to %s:%s", proxy.path, proxy.host, proxy.port)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(sig, stop.set)
    waits = [asyncio.create_task(stop.wait()), asyncio.create_task(proxy.failed.wait())]
    await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
    for t in waits:
        t.cancel()
    server.close()
    with contextlib.suppress(FileNotFoundError):
        proxy.path.unlink()
    return UPSTREAM_FAILED if proxy.failed.is_set() and not stop.is_set() else 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    sys.exit(asyncio.run(run()))
