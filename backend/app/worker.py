from __future__ import annotations

from redis import Redis
from rq import Queue, Worker

from .config import settings


def main() -> None:
    connection = Redis.from_url(settings.redis_url)
    queue = Queue("tryon", connection=connection)
    worker = Worker([queue], connection=connection, name="vkt-tryon-worker")
    worker.work(with_scheduler=True)


if __name__ == "__main__":
    main()
