"""Unified standard-library logging initialization for Photo Content OS."""

from __future__ import annotations

import logging
import logging.config
import os

from studio.constants import (
    DEFAULT_LOG_DATEFMT,
    DEFAULT_LOG_FORMAT,
    DEFAULT_LOG_LEVEL,
    LOG_LEVEL_ENV_VAR,
    VALID_LOG_LEVELS,
)

_configured = False


def resolve_log_level(level: str | None = None) -> str:
    """Resolve and validate the effective log level name."""

    raw = level if level is not None else os.environ.get(LOG_LEVEL_ENV_VAR, DEFAULT_LOG_LEVEL)
    normalized = raw.strip().upper()
    if normalized not in VALID_LOG_LEVELS:
        raise ValueError(f"Unsupported log level: {raw!r}; expected one of {', '.join(VALID_LOG_LEVELS)}")
    return normalized


def configure_logging(level: str | None = None, *, force: bool = False) -> str:
    """Configure process-wide logging once using logging.config.dictConfig."""

    global _configured
    resolved = resolve_log_level(level)
    if _configured and not force:
        return resolved
    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "formatters": {
                "standard": {
                    "format": DEFAULT_LOG_FORMAT,
                    "datefmt": DEFAULT_LOG_DATEFMT,
                },
            },
            "handlers": {
                "stderr": {
                    "class": "logging.StreamHandler",
                    "level": resolved,
                    "formatter": "standard",
                    "stream": "ext://sys.stderr",
                },
            },
            "root": {
                "level": resolved,
                "handlers": ["stderr"],
            },
        }
    )
    _configured = True
    return resolved


def ensure_logging_configured(level: str | None = None) -> str:
    """Initialize logging when no root handlers exist yet (preserves test capture handlers)."""

    if logging.getLogger().handlers and not _configured:
        return resolve_log_level(level)
    return configure_logging(level=level, force=False)


def get_logger(name: str) -> logging.Logger:
    """Return a module-scoped standard-library logger."""

    return logging.getLogger(name)
