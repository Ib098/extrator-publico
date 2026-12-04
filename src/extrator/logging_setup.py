"""Logging estruturado em JSON (stdout + arquivo rotativo).

Contrato: docs/02-ARQUITETURA.md secao 10.4. Uma linha JSON por evento, com
`ts` UTC em milissegundos, `level`, `event`, `run_id` e `source_id`.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, TextIO

from .config import Config, LoggingConfig

PAYLOAD_LIMIT_BYTES = 2048
LOGGER_NAME = "extrator"

# Catalogo normativo de eventos (arquitetura secao 10.4).
EVENTS: tuple[str, ...] = (
    "run_started",
    "page_fetched",
    "page_failed",
    "item_inserted",
    "item_updated",
    "item_restored",
    "item_unchanged",
    "item_rejected",
    "removal_gate_evaluated",
    "removal_scan_skipped",
    "item_removed",
    "run_finished",
    "fatal_error",
)

_STANDARD_ATTRS = frozenset(
    {
        "name",
        "msg",
        "args",
        "levelname",
        "levelno",
        "pathname",
        "filename",
        "module",
        "exc_info",
        "exc_text",
        "stack_info",
        "lineno",
        "funcName",
        "created",
        "msecs",
        "relativeCreated",
        "thread",
        "threadName",
        "processName",
        "process",
        "taskName",
        "message",
        "asctime",
    }
)


def truncate_payload(value: Any, limit: int = PAYLOAD_LIMIT_BYTES) -> str:
    """Serializa e corta um payload em no maximo `limit` bytes UTF-8."""

    if isinstance(value, bytes):
        text = value.decode("utf-8", errors="replace")
    elif isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
        except (TypeError, ValueError):
            text = str(value)

    encoded = text.encode("utf-8")
    if len(encoded) <= limit:
        return text
    marker = "...[truncated]"
    budget = max(0, limit - len(marker.encode("utf-8")))
    cut = encoded[:budget].decode("utf-8", errors="ignore")
    return cut + marker


class JsonFormatter(logging.Formatter):
    """Formata cada registro como uma linha JSON."""

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        moment = datetime.fromtimestamp(record.created, tz=timezone.utc)
        return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": self.formatTime(record),
            "level": record.levelname,
            "event": getattr(record, "event", None) or record.getMessage(),
            "run_id": getattr(record, "run_id", None),
            "source_id": getattr(record, "source_id", None),
        }

        for key, value in record.__dict__.items():
            if key in _STANDARD_ATTRS or key in payload:
                continue
            if key.startswith("_"):
                continue
            if isinstance(value, str):
                payload[key] = truncate_payload(value)
            elif isinstance(value, (bytes, dict, list, tuple)):
                payload[key] = truncate_payload(value)
            else:
                payload[key] = value

        if record.exc_info:
            payload["error"] = truncate_payload(self.formatException(record.exc_info))

        return json.dumps(payload, ensure_ascii=False, default=str)


def _resolve_logging_config(cfg: Config | LoggingConfig) -> LoggingConfig:
    if isinstance(cfg, Config):
        return cfg.logging
    return cfg


def setup_logging(
    cfg: Config | LoggingConfig,
    *,
    stream: TextIO | None = None,
) -> logging.Logger:
    """Configura o logger `extrator` com stdout e arquivo rotativo.

    Idempotente: chamadas repetidas substituem os handlers anteriores em vez de
    duplicar linhas.
    """

    log_cfg = _resolve_logging_config(cfg)
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.getLevelName(log_cfg.level))
    logger.propagate = False

    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()

    formatter = JsonFormatter()

    console = logging.StreamHandler(stream if stream is not None else sys.stdout)
    console.setFormatter(formatter)
    logger.addHandler(console)

    log_path = Path(log_cfg.file)
    if log_path.parent and str(log_path.parent) != ".":
        log_path.parent.mkdir(parents=True, exist_ok=True)

    file_handler = RotatingFileHandler(
        log_path,
        maxBytes=log_cfg.max_bytes,
        backupCount=log_cfg.backup_count,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    return logger


def get_logger(name: str | None = None) -> logging.Logger:
    """Retorna o logger da aplicacao ou um filho nomeado."""

    if name:
        return logging.getLogger(f"{LOGGER_NAME}.{name}")
    return logging.getLogger(LOGGER_NAME)
