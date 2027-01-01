"""Persistência incremental da fase A (T-09).

Decisão normativa em ``docs/02-ARQUITETURA.md`` §5.3:

* identidade ausente → INSERT + histórico ``insert``;
* identidade existe e está ``removed`` → UPDATE + ``restore`` (reativação);
* identidade existe e o hash mudou → UPDATE + ``update``;
* identidade existe e o hash é igual → só ``last_seen_*``, sem histórico.

Este módulo não abre transação: quem chama (``engine.pipeline``) define o
limite transacional por página.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import sqlite3

from ..canonical import CANONICAL_FIELDS, canonical_payload, content_hash
from ..models import EditalRecord

__all__ = [
    "PersistOutcome",
    "persist_record",
    "snapshot_json",
    "utc_now",
]


@dataclass(frozen=True, slots=True)
class PersistOutcome:
    """Resultado de um registro processado na fase A."""

    action: str  # inserted | updated | restored | unchanged
    edital_id: int
    old_hash: str | None
    new_hash: str
    changed_fields: list[str]


def utc_now() -> str:
    """Timestamp UTC no formato do schema: ``YYYY-MM-DDTHH:MM:SS.mmmZ``."""

    moment = datetime.now(tz=timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def snapshot_json(conn: sqlite3.Connection, edital_id: int) -> str:
    """Serializa a linha completa de ``edital`` para o histórico."""

    row = conn.execute("SELECT * FROM edital WHERE id = ?", (edital_id,)).fetchone()
    if row is None:  # pragma: no cover - protegido pelo fluxo de persistência
        raise LookupError(f"edital {edital_id} não encontrado para snapshot")
    return json.dumps(
        dict(row), ensure_ascii=False, sort_keys=True, default=str
    )


def _content_values(record: EditalRecord, new_hash: str) -> dict[str, Any]:
    return {
        "titulo": record.titulo,
        "orgao": record.orgao,
        "modalidade": record.modalidade.value,
        "data_publicacao": record.data_publicacao.isoformat(),
        "data_encerramento": (
            record.data_encerramento.isoformat()
            if record.data_encerramento is not None
            else None
        ),
        "valor_estimado_cents": record.valor_estimado_cents,
        "situacao": record.situacao,
        "url_detalhe": (
            str(record.url_detalhe) if record.url_detalhe is not None else None
        ),
        "uf": record.uf,
        "content_hash": new_hash,
    }


def _old_canonical(row: sqlite3.Row) -> dict[str, object]:
    return {
        "natural_key": row["natural_key"],
        "titulo": row["titulo"],
        "orgao": row["orgao"],
        "modalidade": row["modalidade"],
        "data_publicacao": row["data_publicacao"],
        "data_encerramento": row["data_encerramento"],
        "valor_estimado_cents": row["valor_estimado_cents"],
        "situacao": row["situacao"],
        "url_detalhe": row["url_detalhe"],
    }


def _changed_fields(old: dict[str, object], new: dict[str, object]) -> list[str]:
    return [field for field in CANONICAL_FIELDS if old.get(field) != new.get(field)]


def _history(
    conn: sqlite3.Connection,
    *,
    edital_id: int,
    run_id: str,
    change_type: str,
    old_hash: str | None,
    new_hash: str,
    changed_fields: list[str],
    snapshot: str,
) -> None:
    conn.execute(
        """
        INSERT INTO edital_history
            (edital_id, run_id, change_type, old_hash, new_hash,
             changed_fields, snapshot_json)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            edital_id,
            run_id,
            change_type,
            old_hash,
            new_hash,
            json.dumps(changed_fields, ensure_ascii=False),
            snapshot,
        ),
    )


def persist_record(
    conn: sqlite3.Connection,
    record: EditalRecord,
    *,
    source_id: str,
    run_id: str,
    now: str | None = None,
) -> PersistOutcome:
    """Aplica a decisão da §5.3 para um registro já validado.

    A reativação de ``removed`` restaura ``status='active'``, limpa
    ``removed_at``/``removed_run_id`` e grava ``change_type='restore'`` —
    nunca um INSERT novo nem uma remoção falsa.
    """

    timestamp = now or utc_now()
    payload = canonical_payload(record)
    new_hash = content_hash(record)
    content = _content_values(record, new_hash)

    row = conn.execute(
        "SELECT * FROM edital WHERE source_id = ? AND natural_key = ?",
        (source_id, record.natural_key),
    ).fetchone()

    if row is None:
        cursor = conn.execute(
            """
            INSERT INTO edital
                (source_id, natural_key, titulo, orgao, modalidade,
                 data_publicacao, data_encerramento, valor_estimado_cents,
                 situacao, url_detalhe, uf, content_hash, status,
                 first_seen_at, first_seen_run_id,
                 last_seen_at, last_seen_run_id, updated_at, row_version)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active',
                    ?, ?, ?, ?, ?, 1)
            """,
            (
                source_id,
                record.natural_key,
                content["titulo"],
                content["orgao"],
                content["modalidade"],
                content["data_publicacao"],
                content["data_encerramento"],
                content["valor_estimado_cents"],
                content["situacao"],
                content["url_detalhe"],
                content["uf"],
                new_hash,
                timestamp,
                run_id,
                timestamp,
                run_id,
                timestamp,
            ),
        )
        edital_id = int(cursor.lastrowid)
        _history(
            conn,
            edital_id=edital_id,
            run_id=run_id,
            change_type="insert",
            old_hash=None,
            new_hash=new_hash,
            changed_fields=list(CANONICAL_FIELDS),
            snapshot=snapshot_json(conn, edital_id),
        )
        return PersistOutcome(
            "inserted", edital_id, None, new_hash, list(CANONICAL_FIELDS)
        )

    edital_id = int(row["id"])
    old_hash = str(row["content_hash"])
    changed = _changed_fields(_old_canonical(row), payload)

    if row["status"] == "removed":
        conn.execute(
            """
            UPDATE edital
               SET titulo = ?, orgao = ?, modalidade = ?,
                   data_publicacao = ?, data_encerramento = ?,
                   valor_estimado_cents = ?, situacao = ?, url_detalhe = ?,
                   uf = ?, content_hash = ?, status = 'active',
                   removed_at = NULL, removed_run_id = NULL,
                   last_seen_at = ?, last_seen_run_id = ?,
                   updated_at = ?, row_version = row_version + 1
             WHERE id = ?
            """,
            (
                content["titulo"],
                content["orgao"],
                content["modalidade"],
                content["data_publicacao"],
                content["data_encerramento"],
                content["valor_estimado_cents"],
                content["situacao"],
                content["url_detalhe"],
                content["uf"],
                new_hash,
                timestamp,
                run_id,
                timestamp,
                edital_id,
            ),
        )
        _history(
            conn,
            edital_id=edital_id,
            run_id=run_id,
            change_type="restore",
            old_hash=old_hash,
            new_hash=new_hash,
            changed_fields=changed,
            snapshot=snapshot_json(conn, edital_id),
        )
        return PersistOutcome("restored", edital_id, old_hash, new_hash, changed)

    if old_hash != new_hash:
        conn.execute(
            """
            UPDATE edital
               SET titulo = ?, orgao = ?, modalidade = ?,
                   data_publicacao = ?, data_encerramento = ?,
                   valor_estimado_cents = ?, situacao = ?, url_detalhe = ?,
                   uf = ?, content_hash = ?, status = 'active',
                   removed_at = NULL, removed_run_id = NULL,
                   last_seen_at = ?, last_seen_run_id = ?,
                   updated_at = ?, row_version = row_version + 1
             WHERE id = ?
            """,
            (
                content["titulo"],
                content["orgao"],
                content["modalidade"],
                content["data_publicacao"],
                content["data_encerramento"],
                content["valor_estimado_cents"],
                content["situacao"],
                content["url_detalhe"],
                content["uf"],
                new_hash,
                timestamp,
                run_id,
                timestamp,
                edital_id,
            ),
        )
        _history(
            conn,
            edital_id=edital_id,
            run_id=run_id,
            change_type="update",
            old_hash=old_hash,
            new_hash=new_hash,
            changed_fields=changed,
            snapshot=snapshot_json(conn, edital_id),
        )
        return PersistOutcome("updated", edital_id, old_hash, new_hash, changed)

    # Hash igual: apenas prova de vida; sem histórico e sem row_version.
    if content["uf"] is not None and row["uf"] is None:
        conn.execute(
            "UPDATE edital SET last_seen_at = ?, last_seen_run_id = ?, uf = ? WHERE id = ?",
            (timestamp, run_id, content["uf"], edital_id),
        )
    else:
        conn.execute(
            "UPDATE edital SET last_seen_at = ?, last_seen_run_id = ? WHERE id = ?",
            (timestamp, run_id, edital_id),
        )
    return PersistOutcome("unchanged", edital_id, old_hash, new_hash, [])
