"""Entry point of the `ricerca` container: `python -m smtrading.ricerca.main`. Only the database and Redis (env
SMT_DATABASE_URL, SMT_REDIS_URL): no secrets, no market-data provider, no broker."""

import asyncio
import logging
import os

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker

from smtrading.common.db import make_engine
from smtrading.ricerca.notte import RicercaNotturna


async def main() -> None:
    engine = make_engine(os.environ["SMT_DATABASE_URL"])
    redis = Redis.from_url(os.environ["SMT_REDIS_URL"])
    try:
        await RicercaNotturna(async_sessionmaker(engine, expire_on_commit=False), redis).run()
    finally:
        await redis.aclose()
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    asyncio.run(main())
