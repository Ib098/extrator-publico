"""Pipeline da fase A: páginas → validação → upsert incremental (T-09).

A fase B (remoções) é intencionalmente separada (``engine.removal``) e só é
chamada depois que o gate é avaliado. Aqui cada página é uma transação:
contadores, ``run_page`` e registros ficam duráveis juntos.
"""

from __future__ import annotations

import logging
import sqlite3
import time
import uuid
from dataclasses import asdict, dataclass

from .. import __version__
from ..adapters.base import Adapter
from ..db import recover_interrupted_runs, transaction
from ..errors import ParseError, SourceUnavailableError
from ..logging_setup import LOGGER_NAME, truncate_payload
from .ingest import duplicate_rejection, store_rejection, validate_item
from .persistence import persist_record, utc_now

__all__ = ["RunSummary", "run_ingestion"]


@dataclass(frozen=True, slots=True)
class RunSummary:
    """Resumo da fase A, usado pelo CLI, pelo gate e pelos testes E2E."""

    run_id: str
    source_id: str
    status: str
    pages_fetched: int
    pages_expected: int | None
    pagination_terminated: bool
    items_fetched: int
    items_valid: int
    items_inserted: int
    items_updated: int
    items_restored: int
    items_unchanged: int
    items_rejected: int
    duplicate_keys: int
    failed_pages: int
    page_statuses: list[str]
    duration_ms: int

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _log(
    logger: logging.Logger,
    level: int,
    event: str,
    *,
    run_id: str,
    source_id: str,
    **fields: object,
) -> None:
    logger.log(
        level,
        event,
        extra={"event": event, "run_id": run_id, "source_id": source_id, **fields},
    )


def _ensure_source(conn: sqlite3.Connection, source_id: str, adapter: Adapter) -> None:
    conn.execute(
        """
        INSERT INTO source (id, adapter, base_url)
        VALUES (?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            adapter = excluded.adapter,
            base_url = excluded.base_url
        """,
        (
            source_id,
            type(adapter).__name__,
            getattr(adapter, "base_url", None),
        ),
    )


def _persist_counters(
    conn: sqlite3.Connection,
    run_id: str,
    counters: dict[str, int],
    *,
    pages_expected: int | None,
    pagination_terminated: bool,
) -> None:
    conn.execute(
        """
        UPDATE run
           SET pages_expected = ?, pages_fetched = ?, pagination_terminated = ?,
               items_fetched = ?, items_valid = ?, items_inserted = ?,
               items_updated = ?, items_restored = ?, items_unchanged = ?,
               items_rejected = ?
         WHERE id = ?
        """,
        (
            pages_expected,
            counters["pages_fetched"],
            1 if pagination_terminated else 0,
            counters["items_fetched"],
            counters["items_valid"],
            counters["items_inserted"],
            counters["items_updated"],
            counters["items_restored"],
            counters["items_unchanged"],
            counters["items_rejected"],
            run_id,
        ),
    )


def _insert_run_page(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    page_number: int,
    url: str | None,
    http_status: int | None,
    status: str,
    items_count: int,
    error_message: str | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO run_page
            (run_id, page_number, url, http_status, status, attempts,
             items_count, error_message)
        VALUES (?, ?, ?, ?, ?, 1, ?, ?)
        """,
        (
            run_id,
            page_number,
            url,
            http_status,
            status,
            items_count,
            truncate_payload(error_message) if error_message else None,
        ),
    )


def run_ingestion(
    conn: sqlite3.Connection,
    adapter: Adapter,
    *,
    source_id: str | None = None,
    run_id: str | None = None,
    max_pages: int = 200,
    config_hash: str | None = None,
    app_version: str | None = None,
    logger: logging.Logger | None = None,
) -> RunSummary:
    """Executa a fase A completa e devolve o resumo da run.

    Não executa a varredura de remoções: o chamador avalia o gate
    (``engine.gate``) e, se aberto, chama ``engine.removal``.
    """

    if max_pages < 1:
        raise ValueError("max_pages deve ser >= 1")
    sid = source_id or adapter.source_id
    rid = run_id or str(uuid.uuid4())
    log = logger or logging.getLogger(LOGGER_NAME)
    started = time.monotonic()

    counters = {
        "pages_fetched": 0,
        "items_fetched": 0,
        "items_valid": 0,
        "items_inserted": 0,
        "items_updated": 0,
        "items_restored": 0,
        "items_unchanged": 0,
        "items_rejected": 0,
    }
    duplicate_keys = 0
    failed_pages = 0
    page_statuses: list[str] = []
    seen: set[str] = set()
    pages_expected: int | None = None
    pagination_terminated = False
    status = "completed"
    abort_message: str | None = None

    _ensure_source(conn, sid, adapter)
    recovered = recover_interrupted_runs(conn)
    with transaction(conn):
        conn.execute(
            """
            INSERT INTO run (id, source_id, status, app_version, config_hash)
            VALUES (?, ?, 'running', ?, ?)
            """,
            (rid, sid, app_version or __version__, config_hash),
        )

    _log(
        log,
        logging.INFO,
        "run_started",
        run_id=rid,
        source_id=sid,
        max_pages=max_pages,
        recovered_runs=recovered,
    )

    page_number = 1
    try:
        while True:
            try:
                page = (
                    adapter.first_page()
                    if page_number == 1
                    else adapter.fetch_page(page_number)
                )
            except (SourceUnavailableError, ParseError) as exc:
                failed = (
                    "http_error"
                    if isinstance(exc, SourceUnavailableError)
                    else "parse_error"
                )
                page_statuses.append(failed)
                failed_pages += 1
                status = "aborted"
                abort_message = f"página {page_number}: {exc}"
                with transaction(conn):
                    _insert_run_page(
                        conn,
                        run_id=rid,
                        page_number=page_number,
                        url=None,
                        http_status=None,
                        status=failed,
                        items_count=0,
                        error_message=str(exc),
                    )
                _log(
                    log,
                    logging.WARNING,
                    "page_failed",
                    run_id=rid,
                    source_id=sid,
                    page=page_number,
                    status=failed,
                    error=str(exc),
                )
                break

            if page.total_pages is not None and pages_expected is None:
                pages_expected = page.total_pages

            counters["pages_fetched"] += 1
            counters["items_fetched"] += len(page.items)
            page_status = "empty" if not page.items else "ok"
            page_statuses.append(page_status)
            pending_logs: list[tuple[int, str, dict[str, object]]] = []

            with transaction(conn):
                for row_index, raw in enumerate(page.items):
                    record, rejection = validate_item(raw)

                    if record is not None and record.natural_key in seen:
                        rejection = duplicate_rejection(raw, record.natural_key)
                        record = None

                    if rejection is not None:
                        counters["items_rejected"] += 1
                        if rejection.error_code == "DUP_NATURAL_KEY":
                            duplicate_keys += 1
                        store_rejection(
                            conn,
                            run_id=rid,
                            page_number=page_number,
                            row_index=row_index,
                            rejection=rejection,
                        )
                        pending_logs.append(
                            (
                                logging.WARNING,
                                "item_rejected",
                                {
                                    "page": page_number,
                                    "natural_key": rejection.natural_key,
                                    "error_code": rejection.error_code,
                                },
                            )
                        )
                        continue

                    assert record is not None  # validado acima
                    seen.add(record.natural_key)
                    outcome = persist_record(
                        conn,
                        record,
                        source_id=sid,
                        run_id=rid,
                        now=utc_now(),
                    )
                    counters["items_valid"] += 1
                    counters[f"items_{outcome.action}"] += 1
                    pending_logs.append(
                        (
                            logging.INFO,
                            f"item_{outcome.action}",
                            {
                                "page": page_number,
                                "natural_key": record.natural_key,
                                "old_hash": outcome.old_hash,
                                "new_hash": outcome.new_hash,
                                "changed_fields": outcome.changed_fields,
                            },
                        )
                    )

                _insert_run_page(
                    conn,
                    run_id=rid,
                    page_number=page_number,
                    url=page.url,
                    http_status=page.http_status,
                    status=page_status,
                    items_count=len(page.items),
                )
                _persist_counters(
                    conn,
                    rid,
                    counters,
                    pages_expected=pages_expected,
                    pagination_terminated=False,
                )

            for level, event, fields in pending_logs:
                _log(
                    log,
                    level,
                    event,
                    run_id=rid,
                    source_id=sid,
                    **fields,
                )
            _log(
                log,
                logging.INFO,
                "page_fetched",
                run_id=rid,
                source_id=sid,
                page=page_number,
                items=len(page.items),
                has_next=page.has_next,
            )

            if not page.has_next:
                pagination_terminated = True
                break
            if page_number >= max_pages:
                pagination_terminated = False
                break
            page_number += 1

    except BaseException as exc:
        try:
            with transaction(conn):
                conn.execute(
                    """
                    UPDATE run
                       SET status = 'failed', finished_at = ?, error_message = ?
                     WHERE id = ?
                    """,
                    (utc_now(), truncate_payload(str(exc)), rid),
                )
        except Exception:  # pragma: no cover - evita mascarar a falha original
            pass
        _log(
            log,
            logging.ERROR,
            "fatal_error",
            run_id=rid,
            source_id=sid,
            error=str(exc),
        )
        raise

    with transaction(conn):
        conn.execute(
            """
            UPDATE run
               SET status = ?, finished_at = ?,
                   pages_expected = ?, pages_fetched = ?,
                   pagination_terminated = ?, items_fetched = ?,
                   items_valid = ?, items_inserted = ?, items_updated = ?,
                   items_restored = ?, items_unchanged = ?, items_rejected = ?,
                   error_message = COALESCE(?, error_message)
             WHERE id = ?
            """,
            (
                status,
                utc_now(),
                pages_expected,
                counters["pages_fetched"],
                1 if pagination_terminated else 0,
                counters["items_fetched"],
                counters["items_valid"],
                counters["items_inserted"],
                counters["items_updated"],
                counters["items_restored"],
                counters["items_unchanged"],
                counters["items_rejected"],
                truncate_payload(abort_message) if abort_message else None,
                rid,
            ),
        )

    duration_ms = int((time.monotonic() - started) * 1000)
    summary = RunSummary(
        run_id=rid,
        source_id=sid,
        status=status,
        pages_fetched=counters["pages_fetched"],
        pages_expected=pages_expected,
        pagination_terminated=pagination_terminated,
        items_fetched=counters["items_fetched"],
        items_valid=counters["items_valid"],
        items_inserted=counters["items_inserted"],
        items_updated=counters["items_updated"],
        items_restored=counters["items_restored"],
        items_unchanged=counters["items_unchanged"],
        items_rejected=counters["items_rejected"],
        duplicate_keys=duplicate_keys,
        failed_pages=failed_pages,
        page_statuses=page_statuses,
        duration_ms=duration_ms,
    )
    _log(
        log,
        logging.INFO,
        "run_finished",
        run_id=rid,
        source_id=sid,
        status=status,
        pages=counters["pages_fetched"],
        fetched=counters["items_fetched"],
        valid=counters["items_valid"],
        inserted=counters["items_inserted"],
        updated=counters["items_updated"],
        restored=counters["items_restored"],
        unchanged=counters["items_unchanged"],
        rejected=counters["items_rejected"],
        duplicate_keys=duplicate_keys,
        duration_ms=duration_ms,
    )
    return summary
