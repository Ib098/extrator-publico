"""Exportador estático de editais do SQLite para JSON (contrato v1).

Contrato normativo: ``docs/06-GITHUB-PAGES-ACTIONS-SPEC.md`` §2.
Usa apenas biblioteca padrão Python, abre o banco em modo estritamente
somente leitura (``PRAGMA query_only = ON``) e grava o arquivo de saída de
forma atômica (arquivo temporário no mesmo diretório + ``os.replace``).
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

__all__ = [
    "EXPORT_SCHEMA_VERSION",
    "STATUS_ORDER",
    "build_export_payload",
    "derive_status",
    "export_to_json",
    "sanitize_url",
]

EXPORT_SCHEMA_VERSION = 1
STATUS_ORDER: tuple[str, ...] = ("active", "updated", "removed")


def _utc_now() -> str:
    moment = datetime.now(tz=timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def sanitize_url(value: Any) -> str | None:
    """Aceita apenas URLs ``http://`` ou ``https://`` válidas e sem caracteres de controle."""

    if not isinstance(value, str):
        return None
    url = value.strip()
    if not url:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in url):
        return None
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return None
    return url


def derive_status(raw_status: str, row_version: int) -> str:
    """Deriva o status de vitrine a partir de ``edital.status`` e ``row_version``."""

    if raw_status == "removed":
        return "removed"
    if int(row_version) > 1:
        return "updated"
    return "active"


def _connect_readonly(db_path: Path) -> sqlite3.Connection:
    if not db_path.is_file():
        raise FileNotFoundError(f"banco nao encontrado: {db_path}")

    conn = sqlite3.connect(str(db_path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA trusted_schema = OFF")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
    except BaseException:
        conn.close()
        raise
    return conn


def _has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return any(str(row["name"]) == column for row in rows)


def _fetch_last_run(
    conn: sqlite3.Connection, source: str | None
) -> tuple[dict[str, Any] | None, str | None]:
    sql = (
        "SELECT status, started_at, finished_at, removal_gate_ok, "
        "items_valid, items_rejected "
        "FROM run"
    )
    params: tuple[Any, ...] = ()
    if source is not None:
        sql += " WHERE source_id = ?"
        params = (source,)
    sql += " ORDER BY COALESCE(finished_at, started_at) DESC, started_at DESC LIMIT 1"

    row = conn.execute(sql, params).fetchone()
    if row is None:
        return None, None

    gate_raw = row["removal_gate_ok"]
    gate_ok: bool | None = None if gate_raw is None else bool(gate_raw)
    last_updated = row["finished_at"] or row["started_at"]
    return (
        {
            "status": row["status"],
            "finished_at": row["finished_at"],
            "removal_gate_ok": gate_ok,
            "items_valid": int(row["items_valid"]),
            "items_rejected": int(row["items_rejected"]),
        },
        str(last_updated) if last_updated is not None else None,
    )


def build_export_payload(
    conn: sqlite3.Connection,
    *,
    source: str | None = None,
    generated_at: str | None = None,
) -> dict[str, Any]:
    """Constrói o dicionário do contrato JSON v1 a partir de uma conexão aberta."""

    now = generated_at or _utc_now()
    last_run, last_updated_at = _fetch_last_run(conn, source)
    if last_updated_at is None:
        last_updated_at = now

    uf_expr = "uf" if _has_column(conn, "edital", "uf") else "NULL AS uf"
    sql = (
        "SELECT natural_key, status, row_version, "
        f"{uf_expr}, "
        "modalidade, orgao, titulo, valor_estimado_cents, situacao, "
        "data_publicacao, data_encerramento, url_detalhe, "
        "first_seen_at, updated_at, removed_at "
        "FROM edital"
    )
    params: tuple[Any, ...] = ()
    if source is not None:
        sql += " WHERE source_id = ?"
        params = (source,)
    sql += " ORDER BY data_publicacao DESC, updated_at DESC, natural_key ASC"

    counts = {"active": 0, "updated": 0, "removed": 0}
    ufs: set[str] = set()
    modalidades: set[str] = set()
    records: list[dict[str, Any]] = []

    for row in conn.execute(sql, params).fetchall():
        derived = derive_status(str(row["status"]), int(row["row_version"]))
        counts[derived] += 1

        uf_raw = row["uf"]
        uf = str(uf_raw).strip().upper() if isinstance(uf_raw, str) and uf_raw.strip() else None
        if uf is not None:
            ufs.add(uf)

        modalidade = row["modalidade"]
        if isinstance(modalidade, str) and modalidade.strip():
            modalidades.add(modalidade)

        cents_raw = row["valor_estimado_cents"]
        cents = int(cents_raw) if cents_raw is not None else None
        valor_estimado = round(cents / 100.0, 2) if cents is not None else None

        records.append(
            {
                "natural_key": row["natural_key"],
                "status": derived,
                "uf": uf,
                "modalidade": modalidade,
                "orgao": row["orgao"],
                "objeto": row["titulo"],
                "valor_estimado_cents": cents,
                "valor_estimado": valor_estimado,
                "situacao": row["situacao"],
                "data_publicacao": row["data_publicacao"],
                "data_encerramento": row["data_encerramento"],
                "link_oficial": sanitize_url(row["url_detalhe"]),
                "first_seen_at": row["first_seen_at"],
                "updated_at": row["updated_at"],
                "removed_at": row["removed_at"],
                "row_version": int(row["row_version"]),
            }
        )

    return {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "generated_at": now,
        "last_updated_at": last_updated_at,
        "source": source,
        "last_run": last_run,
        "summary": {
            "total": len(records),
            "active": counts["active"],
            "updated": counts["updated"],
            "removed": counts["removed"],
        },
        "facets": {
            "ufs": sorted(ufs),
            "modalidades": sorted(modalidades),
            "statuses": list(STATUS_ORDER),
        },
        "records": records,
    }


def _atomic_write_json(path: Path, payload: dict[str, Any], *, pretty: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(
        payload,
        ensure_ascii=False,
        indent=2 if pretty else None,
        separators=None if pretty else (",", ":"),
        allow_nan=False,
    )
    if pretty:
        serialized += "\n"

    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def export_to_json(
    db_path: str | Path,
    output_path: str | Path,
    *,
    source: str | None = None,
    pretty: bool = False,
) -> dict[str, Any]:
    """Lê o banco em modo somente leitura, grava JSON atomicamente e devolve resumo."""

    db = Path(db_path)
    out = Path(output_path)

    conn = _connect_readonly(db)
    try:
        payload = build_export_payload(conn, source=source)
    finally:
        conn.close()

    _atomic_write_json(out, payload, pretty=pretty)

    summary = payload["summary"]
    return {
        "output": str(out),
        "source": source,
        "total": summary["total"],
        "counts": {
            "active": summary["active"],
            "updated": summary["updated"],
            "removed": summary["removed"],
        },
        "last_updated_at": payload["last_updated_at"],
    }
