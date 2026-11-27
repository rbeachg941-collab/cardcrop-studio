from __future__ import annotations

import logging
import signal
import threading

from .config import get_settings
from .handlers import HANDLERS
from .jobqueue import WorkerPool


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    pool = WorkerPool(HANDLERS, max(1, get_settings().workers))
    pool.start()
    stop.wait()
    pool.stop()


if __name__ == "__main__":
    main()
