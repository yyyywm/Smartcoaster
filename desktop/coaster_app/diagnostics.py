"""Bounded local logs for investigating weigh-ins and reminder decisions."""
from contextlib import contextmanager
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path


LOG = logging.getLogger("smartcoaster")
LOG.addHandler(logging.NullHandler())


@contextmanager
def diagnostic_logging(directory: Path, *, demo: bool):
    path = directory / ("demo.log" if demo else "coaster.log")
    try:
        directory.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(path, maxBytes=1024 * 1024, backupCount=2, encoding="utf-8")
    except OSError:
        # An unavailable log directory should not stop reminders or record keeping.
        yield None
        return
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s %(message)s", datefmt="%Y-%m-%dT%H:%M:%S%z"))
    previous_level = LOG.level
    LOG.setLevel(logging.INFO)
    LOG.addHandler(handler)
    try:
        yield path
    finally:
        LOG.removeHandler(handler)
        LOG.setLevel(previous_level)
        handler.close()
