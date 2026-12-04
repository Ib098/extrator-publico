"""Payload canônico e hash SHA-256 de conteúdo (T-05).

Algoritmo normativo em ``docs/02-ARQUITETURA.md`` §5.2: exatamente os nove
campos de conteúdo, normalizados, serializados em JSON canônico
(``sort_keys``, sem espaços, UTF-8) e resumidos em SHA-256 hexadecimal.

Campos voláteis ou operacionais (``page_number``, ``row_index``,
``fetched_at``, ``run_id``, ``status``, ``removed_at``, timestamps,
``row_version`` e ``source_id``/``content_hash``) nunca entram no payload:
o mesmo conteúdo em fontes diferentes produz o mesmo hash.
"""

from __future__ import annotations

import hashlib
import json
from urllib.parse import urldefrag

from .models import EditalRecord, normalize_text

__all__ = ["CANONICAL_FIELDS", "canonical_payload", "content_hash"]

CANONICAL_FIELDS: tuple[str, ...] = (
    "natural_key",
    "titulo",
    "orgao",
    "modalidade",
    "data_publicacao",
    "data_encerramento",
    "valor_estimado_cents",
    "situacao",
    "url_detalhe",
)


def _canonical_url(record: EditalRecord) -> str | None:
    if record.url_detalhe is None:
        return None
    # Defensivo: garante URL absoluta sem fragmento mesmo se o objeto tiver
    # sido construído sem passar pelos validadores do modelo.
    return urldefrag(normalize_text(str(record.url_detalhe)))[0] or None


def canonical_payload(record: EditalRecord) -> dict[str, object]:
    """Retorna os nove campos de conteúdo prontos para serialização (§5.2)."""
    return {
        "natural_key": normalize_text(record.natural_key),
        "titulo": normalize_text(record.titulo),
        "orgao": normalize_text(record.orgao),
        "modalidade": record.modalidade.value,
        "data_publicacao": record.data_publicacao.isoformat(),
        "data_encerramento": (
            record.data_encerramento.isoformat()
            if record.data_encerramento is not None
            else None
        ),
        "valor_estimado_cents": record.valor_estimado_cents,
        "situacao": normalize_text(record.situacao),
        "url_detalhe": _canonical_url(record),
    }


def content_hash(record: EditalRecord) -> str:
    """SHA-256 (64 hex minúsculos) do payload canônico do registro."""
    blob = json.dumps(
        canonical_payload(record),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()
