from __future__ import annotations

import io
import json
import logging
from pathlib import Path

from extrator.config import LoggingConfig
from extrator.logging_setup import (
    EVENTS,
    PAYLOAD_LIMIT_BYTES,
    JsonFormatter,
    setup_logging,
    truncate_payload,
)


def _cfg(tmp_path: Path) -> LoggingConfig:
    return LoggingConfig(
        level="INFO",
        file=str(tmp_path / "logs" / "extrator.jsonl"),
        max_bytes=1024 * 1024,
        backup_count=2,
    )


def test_events_catalog() -> None:
    assert "run_started" in EVENTS
    assert "item_rejected" in EVENTS
    assert "removal_scan_skipped" in EVENTS
    assert len(EVENTS) == 13


def test_json_log_line_has_mandatory_fields(tmp_path: Path) -> None:
    logger = setup_logging(_cfg(tmp_path), stream=io.StringIO())

    logger.info(
        "item inserido",
        extra={
            "event": "run_started",
            "run_id": "run-123",
            "source_id": "mock-portal",
        },
    )
    for handler in logger.handlers:
        handler.flush()

    lines = (tmp_path / "logs" / "extrator.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["level"] == "INFO"
    assert record["event"] == "run_started"
    assert record["run_id"] == "run-123"
    assert record["source_id"] == "mock-portal"
    assert record["ts"].endswith("Z")
    assert "." in record["ts"]

    for handler in logger.handlers:
        handler.close()
    logger.handlers.clear()


def test_manager_truncates_payload() -> None:
    truncated = truncate_payload("x" * 5000)

    assert len(truncated.encode("utf-8")) <= PAYLOAD_LIMIT_BYTES
    assert truncated.endswith("[truncated]")


def test_formatter_truncates_large_extra() -> None:
    formatter = JsonFormatter()
    record = logging.LogRecord(
        name="extrator",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="falhou",
        args=(),
        exc_info=None,
    )
    record.event = "item_rejected"
    record.run_id = "run-1"
    record.source_id = "mock-portal"
    record.payload = "a" * 10_000

    payload = json.loads(formatter.format(record))

    assert len(payload["payload"].encode("utf-8")) <= PAYLOAD_LIMIT_BYTES
    assert payload["event"] == "item_rejected"


def test_mandatory_fields_exist_mesmo_sem_extras(tmp_path: Path) -> None:
    logger = setup_logging(_cfg(tmp_path), stream=io.StringIO())
    logger.info("sem extras", extra={"event": "run_started"})
    for handler in logger.handlers:
        handler.flush()

    record = json.loads(
        (tmp_path / "logs" / "extrator.jsonl").read_text(encoding="utf-8").splitlines()[0]
    )
    assert record["event"] == "run_started"
    assert record["run_id"] is None
    assert record["source_id"] is None
    assert set(("ts", "level", "event", "run_id", "source_id")) <= set(record)


def test_setup_logging_accepts_full_config(tmp_path: Path) -> None:
    from dataclasses import replace

    from extrator.config import load_config

    project_root = Path(__file__).resolve().parents[2]
    cfg = load_config(project_root / "config" / "settings.toml")
    cfg = replace(cfg, logging=_cfg(tmp_path))

    logger = setup_logging(cfg, stream=io.StringIO())
    logger.info("ok", extra={"event": "run_started", "run_id": "r1", "source_id": "s1"})
    for handler in logger.handlers:
        handler.flush()

    assert (tmp_path / "logs" / "extrator.jsonl").is_file()


def test_level_filters_below_configured(tmp_path: Path) -> None:
    cfg = LoggingConfig(
        level="WARNING",
        file=str(tmp_path / "logs" / "extrator.jsonl"),
        max_bytes=1024 * 1024,
        backup_count=1,
    )
    logger = setup_logging(cfg, stream=io.StringIO())

    logger.debug("ignorado", extra={"event": "run_started"})
    logger.info("ignorado", extra={"event": "run_started"})
    logger.warning("mantido", extra={"event": "fatal_error"})
    for handler in logger.handlers:
        handler.flush()

    lines = (tmp_path / "logs" / "extrator.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["level"] == "WARNING"


def test_truncate_payload_preserves_valid_utf8() -> None:
    truncated = truncate_payload("á" * 3000)

    raw = truncated.encode("utf-8")
    assert len(raw) <= PAYLOAD_LIMIT_BYTES
    assert raw.decode("utf-8") == truncated
    assert truncated.endswith("[truncated]")


def test_truncate_payload_serializes_dict_as_json() -> None:
    truncated = truncate_payload({"b": 2, "a": 1})

    assert json.loads(truncated) == {"a": 1, "b": 2}


def test_exception_is_logged_in_error_field(tmp_path: Path) -> None:
    logger = setup_logging(_cfg(tmp_path), stream=io.StringIO())
    try:
        raise ValueError("falha simulada")
    except ValueError:
        logger.error(
            "erro",
            exc_info=True,
            extra={"event": "fatal_error", "run_id": "r1", "source_id": "s1"},
        )
    for handler in logger.handlers:
        handler.flush()

    record = json.loads(
        (tmp_path / "logs" / "extrator.jsonl").read_text(encoding="utf-8").splitlines()[0]
    )
    assert "ValueError: falha simulada" in record["error"]


def test_setup_logging_replaces_previous_handlers(tmp_path: Path) -> None:
    logger = setup_logging(_cfg(tmp_path), stream=io.StringIO())
    logger = setup_logging(_cfg(tmp_path), stream=io.StringIO())

    assert len(logger.handlers) == 2
