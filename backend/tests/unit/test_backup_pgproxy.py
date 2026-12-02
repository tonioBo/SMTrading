"""The `paperclip-db` forwarder: a Unix socket (mode 0600, libpq's name) to a TCP port, and
its exit when the upstream is gone (so the restart policy rejoins a recreated Paperclip)."""

import asyncio
import stat

from smtrading.backup import pgproxy


async def _echo_server() -> tuple[asyncio.AbstractServer, int]:
    async def echo(reader, writer):
        while data := await reader.read(1024):
            writer.write(data.upper())
            await writer.drain()
        writer.close()

    server = await asyncio.start_server(echo, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


async def test_forwards_the_unix_socket_to_the_tcp_port(tmp_path):
    upstream, port = await _echo_server()
    proxy = pgproxy.Proxy(tmp_path / "sock", "127.0.0.1", port)
    server = await proxy.start()
    try:
        assert proxy.path.name == f".s.PGSQL.{port}"
        assert stat.S_IMODE(proxy.path.stat().st_mode) == 0o600
        reader, writer = await asyncio.open_unix_connection(str(proxy.path))
        writer.write(b"select 1")
        await writer.drain()
        assert await asyncio.wait_for(reader.read(100), 5) == b"SELECT 1"
        writer.close()
        assert not proxy.failed.is_set()
    finally:
        server.close()
        upstream.close()


async def test_a_missing_upstream_closes_the_client_and_stops_the_proxy(tmp_path):
    upstream, port = await _echo_server()
    upstream.close()
    await upstream.wait_closed()  # nothing listens on `port` any more
    proxy = pgproxy.Proxy(tmp_path, "127.0.0.1", port)
    server = await proxy.start()
    try:
        reader, _writer = await asyncio.open_unix_connection(str(proxy.path))
        assert await asyncio.wait_for(reader.read(100), 5) == b""
        await asyncio.wait_for(proxy.failed.wait(), 5)
    finally:
        server.close()


async def test_a_leftover_socket_file_is_replaced(tmp_path):
    (tmp_path / ".s.PGSQL.54329").write_text("stale")
    proxy = pgproxy.Proxy(tmp_path, "127.0.0.1", 54329)
    server = await proxy.start()
    try:
        assert stat.S_ISSOCK(proxy.path.stat().st_mode)
    finally:
        server.close()
