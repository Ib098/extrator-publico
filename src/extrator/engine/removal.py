"""Fase B: remoção por soft delete com histórico (T-11 / RF-07).

Só executa com ``GateDecision.ok``. A marcação do lote inteiro acontece em
uma única transação ``BEGIN IMMEDIATE``: qualquer falha desfaz tudo. Nunca
há ``DELETE`` físico em ``edital``; cada remoção ganha uma linha
``edital_history(change_type='remove')`` com snapshot completo.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass

from ..db import transaction
from ..errors import GateError
from ..logging_setup import LOGGER_NAME
from .gate import GateDecision
from .persistence import snapshot_json, utc_now

__all__ = ["RemovalResult", "apply_removals", "count_removal_candidates"]


@dataclass(frozen=True, slots=True)
class RemovalResult:
    """Resultado da fase B para o resumo do CLI e para a auditoria."""

    gate_ok: bool
    reasons: list[str]
    scan_executed: bool
    removed: int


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


def count_removal_candidates(
    conn: sqlite3.Connection,
    *,
    source_id: str,
    run_id: str,
) -> tuple[int, int]:
    """Conta ``(candidatos, ativos)`` para a protecao de proporcao do gate.

    Candidatos sao os ativos sem prova de vida na run atual; ativos e o
    denominador usado pela configuracao ``removal_max_ratio``.
    """

    active = conn.execute(
        "SELECT COUNT(*) FROM edital WHERE source_id = ? AND status = 'active'",
        (source_id,),
    ).fetchone()[0]
    candidates = conn.execute(
        """
        SELECT COUNT(*)
          FROM edital
         WHERE source_id = ?
           AND status = 'active'
           AND (last_seen_run_id IS NULL OR last_seen_run_id <> ?)
        """,
        (source_id, run_id),
    ).fetchone()[0]
    return int(candidates), int(active)


def apply_removals(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    source_id: str,
    decision: GateDecision,
    logger: logging.Logger | None = None,
    now: str | None = None,
    items_rejected: int = 0,
    failed_pages: int = 0,
) -> RemovalResult:
    """Marca como removidos os ativos ausentes na run, se o gate estiver aberto.

    Gate fechado: grava a decisão na run e não toca em nenhum ``edital``.
    Gate aberto: uma transação para o lote; rollback total em falha.
    """

    log = logger or logging.getLogger(LOGGER_NAME)
    timestamp = now or utc_now()

    if not decision.ok:
        reason = ";".join(decision.reasons)
        with transaction(conn):
            cursor = conn.execute(
                """
                UPDATE run
                   SET removal_gate_ok = 0, removal_gate_reason = ?,
                       removal_scan_executed = 0, items_removed = 0
                 WHERE id = ? AND source_id = ?
                """,
                (reason, run_id, source_id),
            )
            if cursor.rowcount == 0:
                raise GateError(f"run {run_id!r} não encontrada para {source_id!r}")

        _log(
            log,
            logging.WARNING,
            "removal_gate_evaluated",
            run_id=run_id,
            source_id=source_id,
            ok=False,
            reasons=decision.reasons,
        )
        _log(
            log,
            logging.WARNING,
            "removal_scan_skipped",
            run_id=run_id,
            source_id=source_id,
            reasons=decision.reasons,
            items_rejected=items_rejected,
            failed_pages=failed_pages,
        )
        return RemovalResult(
            gate_ok=False,
            reasons=list(decision.reasons),
            scan_executed=False,
            removed=0,
        )

    removed_keys: list[str] = []
    with transaction(conn, immediate=True):
        rows = conn.execute(
            """
            SELECT id, natural_key, content_hash
              FROM edital
             WHERE source_id = ?
               AND status = 'active'
               AND (last_seen_run_id IS NULL OR last_seen_run_id <> ?)
            """,
            (source_id, run_id),
        ).fetchall()

        for row in rows:
            edital_id = int(row["id"])
            conn.execute(
                """
                UPDATE edital
                   SET status = 'removed', removed_at = ?,
                       removed_run_id = ?, updated_at = ?,
                       row_version = row_version + 1
                 WHERE id = ?
                """,
                (timestamp, run_id, timestamp, edital_id),
            )
            conn.execute(
                """
                INSERT INTO edital_history
                    (edital_id, run_id, change_type, old_hash, new_hash,
                     changed_fields, snapshot_json)
                VALUES (?, ?, 'remove', ?, ?, '[]', ?)
                """,
                (
                    edital_id,
                    run_id,
                    row["content_hash"],
                    row["content_hash"],
                    snapshot_json(conn, edital_id),
                ),
            )
            removed_keys.append(str(row["natural_key"]))

        cursor = conn.execute(
            """
            UPDATE run
               SET removal_gate_ok = 1, removal_gate_reason = NULL,
                   removal_scan_executed = 1, items_removed = ?
             WHERE id = ? AND source_id = ?
            """,
            (len(removed_keys), run_id, source_id),
        )
        if cursor.rowcount == 0:
            raise GateError(f"run {run_id!r} não encontrada para {source_id!r}")

    _log(
        log,
        logging.INFO,
        "removal_gate_evaluated",
        run_id=run_id,
        source_id=source_id,
        ok=True,
        reasons=[],
        candidates=len(removed_keys),
    )
    for natural_key in removed_keys:
        _log(
            log,
            logging.INFO,
            "item_removed",
            run_id=run_id,
            source_id=source_id,
            natural_key=natural_key,
        )

    return RemovalResult(
        gate_ok=True,
        reasons=[],
        scan_executed=True,
        removed=len(removed_keys),
    )
