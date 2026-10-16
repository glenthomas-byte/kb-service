"""structlog setup: JSON lines in production, readable in a terminal."""
import logging
import sys

import structlog

_configured = False


def configure(level: str = "INFO", json: bool = True) -> None:
    global _configured
    logging.basicConfig(level=level, stream=sys.stderr, format="%(message)s")
    processors = [structlog.contextvars.merge_contextvars, structlog.processors.add_log_level,
                  structlog.processors.TimeStamper(fmt="iso", utc=True)]
    processors.append(structlog.processors.JSONRenderer() if json else structlog.dev.ConsoleRenderer())
    structlog.configure(processors=processors,
                        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(level)))
    _configured = True


def get_logger(name: str):
    if not _configured:
        configure(json=False)
    return structlog.get_logger(name)
