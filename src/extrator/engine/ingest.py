"""Validação e rejeições da fase A (T-09 / RF-04).

Converte cada dicionário cru do adaptador em ``EditalRecord`` ou em uma
``Rejection`` com o código da §11, sem interromper o restante da página.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from ..logging_setup import truncate_payload
from ..models import EditalRecord

__all__ = ["Rejection", "duplicate_rejection", "store_rejection", "validate_item"]


@dataclass(frozen=True, slots=True)
class Rejection:
    """Registro recusado na validação, com evidência para ``extraction_error``."""

    natural_key: str | None
    error_code: str
    error_message: str
    raw_payload: Any
    pydantic_errors: str | None = None


_DATE_FIELDS = frozenset({"data_publicacao", "data_encerramento"})


def _value_parse_error(exc: ValidationError) -> bool:
    """Distingue erro de formato de valor (data) de erro de esquema.

    O validador de data do modelo levanta ``ValueError`` (tipo
    ``value_error``), por isso a classificação olha o campo, não o código
    interno do Pydantic.
    """

    for error in exc.errors(include_url=False):
        location = error.get("loc") or ()
        if not location:
            continue
        if str(location[0]) in _DATE_FIELDS:
            return True
    return False


def validate_item(raw: object) -> tuple[EditalRecord | None, Rejection | None]:
    """Valida um item cru; devolve ``(record, None)`` ou ``(None, rejection)``."""

    if not isinstance(raw, dict):
        return None, Rejection(
            natural_key=None,
            error_code="ROW_SHAPE_INVALID",
            error_message=f"item não é um dicionário: {type(raw).__name__}",
            raw_payload=raw,
        )

    natural_key = raw.get("natural_key")
    if not isinstance(natural_key, str) or not natural_key.strip():
        return None, Rejection(
            natural_key=None,
            error_code="MISSING_NATURAL_KEY",
            error_message="registro sem natural_key legível",
            raw_payload=raw,
        )

    # O adaptador mantém o texto cru quando parse_brl_cents falha.
    if isinstance(raw.get("valor_estimado_cents"), str):
        return None, Rejection(
            natural_key=natural_key,
            error_code="VALUE_PARSE_ERROR",
            error_message="valor monetário inválido na fonte",
            raw_payload=raw,
        )

    try:
        record = EditalRecord(**raw)
    except ValidationError as exc:
        errors = exc.errors(include_url=False)
        return None, Rejection(
            natural_key=natural_key,
            error_code=(
                "VALUE_PARSE_ERROR" if _value_parse_error(exc) else "SCHEMA_INVALID"
            ),
            error_message=truncate_payload(str(exc)),
            raw_payload=raw,
            pydantic_errors=truncate_payload(
                json.dumps(errors, ensure_ascii=False, default=str)
            ),
        )
    return record, None


def duplicate_rejection(raw: object, natural_key: str) -> Rejection:
    """Segunda ocorrência da mesma chave natural no lote (fecha o gate)."""

    return Rejection(
        natural_key=natural_key,
        error_code="DUP_NATURAL_KEY",
        error_message=f"chave natural duplicada no lote: {natural_key}",
        raw_payload=raw,
    )


def store_rejection(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    page_number: int,
    row_index: int,
    rejection: Rejection,
) -> None:
    """Grava a rejeição em ``extraction_error`` (payload truncado em 2 KB)."""

    conn.execute(
        """
        INSERT INTO extraction_error
            (run_id, page_number, row_index, natural_key, error_code,
             error_message, raw_payload, pydantic_errors)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            run_id,
            page_number,
            row_index,
            rejection.natural_key,
            rejection.error_code,
            truncate_payload(rejection.error_message),
            truncate_payload(rejection.raw_payload),
            (
                truncate_payload(rejection.pydantic_errors)
                if rejection.pydantic_errors is not None
                else None
            ),
        ),
    )
