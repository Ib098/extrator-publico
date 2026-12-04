"""Testes de integração do pipeline de ingestão (T-09)."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass

import pytest

from extrator.adapters.base import PageResult
from extrator.adapters.mock_portal import MockPortalAdapter
from extrator.db import apply_migrations, connect, transaction
from extrator.engine.persistence import snapshot_json, utc_now
from extrator.engine.pipeline import run_ingestion
from extrator.errors import ParseError
from extrator.mock_server.app import create_server


@pytest.fixture()
def server():
    srv = create_server(host="127.0.0.1", port=0, dataset="v1")
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)


@pytest.fixture()
def base_url(server) -> str:
    host, port = server.server_address
    return f"http://{host}:{port}"


@pytest.fixture()
def conn(tmp_path):
    connection = connect(tmp_path / "extrator.db")
    apply_migrations(connection)
    yield connection
    connection.close()


@pytest.fixture()
def adapter(base_url: str):
    with MockPortalAdapter(
        base_url=base_url, retry_backoff_s=0.0, timeout_s=5.0
    ) as instance:
        yield instance


def run_dataset(conn, adapter, server, dataset: str, **kwargs):
    server.set_dataset(dataset)
    return run_ingestion(conn, adapter, max_pages=20, **kwargs)


def history_count(conn, change_type: str) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM edital_history WHERE change_type = ?", (change_type,)
    ).fetchone()[0]


def test_v1_insere_doze_registros_e_contadores(conn, adapter, server) -> None:
    summary = run_dataset(conn, adapter, server, "v1")

    assert summary.status == "completed"
    assert summary.pages_fetched == 2
    assert summary.pages_expected == 2
    assert summary.pagination_terminated is True
    assert summary.items_fetched == 12
    assert summary.items_valid == 12
    assert summary.items_inserted == 12
    assert summary.items_rejected == 0
    assert summary.failed_pages == 0
    assert summary.page_statuses == ["ok", "ok"]
    assert history_count(conn, "insert") == 12
    assert conn.execute("SELECT COUNT(*) FROM edital").fetchone()[0] == 12

    run = conn.execute("SELECT * FROM run WHERE id = ?", (summary.run_id,)).fetchone()
    assert run["status"] == "completed"
    assert run["items_inserted"] == 12
    assert run["pages_fetched"] == 2


def test_v1_para_v2_mesmo_id_update_insert_e_nenhuma_remocao(conn, adapter, server) -> None:
    run_dataset(conn, adapter, server, "v1")
    antes = conn.execute(
        "SELECT id, content_hash, row_version FROM edital WHERE natural_key = 'ED-2026-0001'"
    ).fetchone()

    summary = run_dataset(conn, adapter, server, "v2")

    assert summary.items_inserted == 1
    assert summary.items_updated == 1
    assert summary.items_unchanged == 10
    assert summary.items_restored == 0
    assert summary.items_rejected == 0
    assert summary.items_valid == 12

    depois = conn.execute(
        "SELECT id, content_hash, row_version, titulo, last_seen_run_id "
        "FROM edital WHERE natural_key = 'ED-2026-0001'"
    ).fetchone()
    assert depois["id"] == antes["id"]  # mesma linha, nunca insert+remove
    assert depois["row_version"] == antes["row_version"] + 1
    assert depois["content_hash"] != antes["content_hash"]
    assert depois["titulo"] == "Aquisicao de equipamentos de laboratorio"
    assert depois["last_seen_run_id"] == summary.run_id

    alterado = conn.execute(
        "SELECT changed_fields FROM edital_history "
        "WHERE edital_id = ? AND change_type = 'update'",
        (antes["id"],),
    ).fetchone()
    changed = json.loads(alterado["changed_fields"])
    assert "titulo" in changed
    assert "valor_estimado_cents" in changed
    assert "orgao" not in changed

    removido_na_fonte = conn.execute(
        "SELECT status, last_seen_run_id FROM edital WHERE natural_key = 'ED-2026-0003'"
    ).fetchone()
    # T-09 não executa a fase B: o ausente continua ativo, mas sem prova de vida.
    assert removido_na_fonte["status"] == "active"
    assert removido_na_fonte["last_seen_run_id"] != summary.run_id

    assert history_count(conn, "update") == 1
    assert history_count(conn, "insert") == 13
    assert history_count(conn, "remove") == 0


def test_reexecutar_v2_sem_mudancas_nao_cria_historico(conn, adapter, server) -> None:
    run_dataset(conn, adapter, server, "v2")
    historico = conn.execute("SELECT COUNT(*) FROM edital_history").fetchone()[0]
    antes = conn.execute(
        "SELECT content_hash, row_version FROM edital WHERE natural_key = 'ED-2026-0001'"
    ).fetchone()

    summary = run_dataset(conn, adapter, server, "v2")

    assert summary.items_unchanged == 12
    assert summary.items_inserted == 0
    assert summary.items_updated == 0
    assert conn.execute("SELECT COUNT(*) FROM edital_history").fetchone()[0] == historico
    depois = conn.execute(
        "SELECT content_hash, row_version FROM edital WHERE natural_key = 'ED-2026-0001'"
    ).fetchone()
    assert depois["content_hash"] == antes["content_hash"]
    assert depois["row_version"] == antes["row_version"]


def test_reativacao_de_removed_restaura_active_e_historico(
    conn, adapter, server
) -> None:
    primeira = run_dataset(conn, adapter, server, "v1")
    alvo = conn.execute(
        "SELECT * FROM edital WHERE natural_key = 'ED-2026-0001'"
    ).fetchone()

    with transaction(conn):
        conn.execute(
            """
            UPDATE edital
               SET status = 'removed', removed_at = ?, removed_run_id = ?,
                   updated_at = ?, row_version = row_version + 1
             WHERE id = ?
            """,
            (utc_now(), primeira.run_id, utc_now(), alvo["id"]),
        )
        conn.execute(
            """
            INSERT INTO edital_history
                (edital_id, run_id, change_type, old_hash, new_hash,
                 changed_fields, snapshot_json)
            VALUES (?, ?, 'remove', ?, ?, '[]', ?)
            """,
            (
                alvo["id"],
                primeira.run_id,
                alvo["content_hash"],
                alvo["content_hash"],
                snapshot_json(conn, alvo["id"]),
            ),
        )

    summary = run_dataset(conn, adapter, server, "v1")

    assert summary.items_restored == 1
    assert summary.items_inserted == 0
    assert summary.items_unchanged == 11
    restaurado = conn.execute(
        "SELECT * FROM edital WHERE natural_key = 'ED-2026-0001'"
    ).fetchone()
    assert restaurado["id"] == alvo["id"]
    assert restaurado["status"] == "active"
    assert restaurado["removed_at"] is None
    assert restaurado["removed_run_id"] is None
    assert restaurado["row_version"] == 3  # insert + remove manual + restore
    restore = conn.execute(
        "SELECT changed_fields FROM edital_history "
        "WHERE edital_id = ? AND change_type = 'restore'",
        (alvo["id"],),
    ).fetchone()
    assert json.loads(restore["changed_fields"]) == []


def test_v3_rejeita_invalido_e_persiste_os_validos(conn, adapter, server) -> None:
    summary = run_dataset(conn, adapter, server, "v3")

    assert summary.items_fetched == 13
    assert summary.items_valid == 12
    assert summary.items_rejected == 1
    assert summary.status == "completed"

    erro = conn.execute("SELECT * FROM extraction_error").fetchone()
    assert erro["error_code"] == "SCHEMA_INVALID"
    assert erro["natural_key"] == "ED-2026-0099"
    assert erro["page_number"] == 3
    assert conn.execute("SELECT COUNT(*) FROM edital").fetchone()[0] == 12


@dataclass
class StaticAdapter:
    source_id: str = "static"
    items: list | None = None
    has_next: bool = False
    total_pages: int | None = 1

    def first_page(self) -> PageResult:
        return PageResult(1, "http://static/1", 200, list(self.items or []), self.has_next, self.total_pages)

    def fetch_page(self, page_number: int) -> PageResult:
        return PageResult(page_number, f"http://static/{page_number}", 200, list(self.items or []), False, self.total_pages)


class FailOnPageTwo(StaticAdapter):
    def first_page(self) -> PageResult:
        return PageResult(1, "http://static/1", 200, list(self.items or []), True, 2)

    def fetch_page(self, page_number: int) -> PageResult:
        raise ParseError("HTML truncado")


class EndlessAdapter(StaticAdapter):
    def first_page(self) -> PageResult:
        return PageResult(1, "http://static/1", 200, list(self.items or []), True, None)

    def fetch_page(self, page_number: int) -> PageResult:
        return PageResult(page_number, f"http://static/{page_number}", 200, list(self.items or []), True, None)


def _item(**overrides):
    base = {
        "natural_key": "ST-2026-0001",
        "titulo": "Registro estático",
        "orgao": "Órgão de Teste",
        "modalidade": "DISPENSA",
        "data_publicacao": "2026-01-01",
        "data_encerramento": None,
        "valor_estimado_cents": 1000,
        "situacao": "aberto",
        "url_detalhe": "https://example.gov.br/st/1",
    }
    return {**base, **overrides}


def test_duplicata_de_chave_no_lote_vira_rejeicao(conn) -> None:
    item = _item()
    adapter = StaticAdapter(items=[item, dict(item)])

    summary = run_ingestion(conn, adapter)

    assert summary.items_valid == 1
    assert summary.items_rejected == 1
    assert summary.duplicate_keys == 1
    assert conn.execute(
        "SELECT error_code FROM extraction_error"
    ).fetchone()["error_code"] == "DUP_NATURAL_KEY"


def test_classificacao_de_rejeicoes_por_codigo(conn) -> None:
    itens = [
        _item(),  # válido
        {k: v for k, v in _item().items() if k != "natural_key"},
        _item(natural_key="ST-2026-0002", data_publicacao="31/01/2026"),
        _item(natural_key="ST-2026-0003", valor_estimado_cents="R$ inválido"),
        _item(natural_key="ST-2026-0004", titulo=""),
    ]
    adapter = StaticAdapter(items=itens)

    summary = run_ingestion(conn, adapter)

    assert summary.items_valid == 1
    assert summary.items_rejected == 4
    codigos = [
        row["error_code"]
        for row in conn.execute(
            "SELECT error_code FROM extraction_error ORDER BY row_index"
        ).fetchall()
    ]
    assert codigos == [
        "MISSING_NATURAL_KEY",
        "VALUE_PARSE_ERROR",
        "VALUE_PARSE_ERROR",
        "SCHEMA_INVALID",
    ]


def test_falha_na_pagina_2_aborta_mas_preserva_pagina_1(conn, adapter, server) -> None:
    summary = run_dataset(conn, adapter, server, "v4")

    assert summary.status == "aborted"
    assert summary.pages_fetched == 1
    assert summary.failed_pages == 1
    assert summary.page_statuses == ["ok", "http_error"]
    assert summary.items_inserted == 6
    assert summary.pagination_terminated is False

    paginas = conn.execute(
        "SELECT page_number, status FROM run_page ORDER BY page_number"
    ).fetchall()
    assert [(row["page_number"], row["status"]) for row in paginas] == [
        (1, "ok"),
        (2, "http_error"),
    ]
    assert conn.execute("SELECT COUNT(*) FROM edital").fetchone()[0] == 6
    run = conn.execute("SELECT status, error_message FROM run WHERE id = ?", (summary.run_id,)).fetchone()
    assert run["status"] == "aborted"
    assert run["error_message"]


def test_parse_error_aborta_e_mantem_pagina_anterior(conn) -> None:
    adapter = FailOnPageTwo(items=[_item()])

    summary = run_ingestion(conn, adapter)

    assert summary.status == "aborted"
    assert summary.page_statuses == ["ok", "parse_error"]
    assert summary.items_inserted == 1
    assert conn.execute("SELECT COUNT(*) FROM edital").fetchone()[0] == 1


def test_max_pages_interrompe_sem_terminar_paginacao(conn) -> None:
    adapter = EndlessAdapter(items=[_item()])

    summary = run_ingestion(conn, adapter, max_pages=2)

    assert summary.pages_fetched == 2
    assert summary.pagination_terminated is False
    assert summary.status == "completed"
    # A mesma chave em duas páginas: a segunda ocorrência é duplicata.
    assert summary.items_valid == 1
    assert summary.duplicate_keys == 1


def test_loga_eventos_de_run_pagina_e_cada_item(conn, adapter, server, caplog) -> None:
    import logging

    caplog.set_level(logging.INFO, logger="extrator")
    summary = run_dataset(conn, adapter, server, "v1")

    eventos = [
        record.event
        for record in caplog.records
        if record.name == "extrator" and hasattr(record, "event")
    ]
    assert eventos[0] == "run_started"
    assert eventos[-1] == "run_finished"
    assert eventos.count("page_fetched") == 2
    assert eventos.count("item_inserted") == 12
    assert all(
        getattr(record, "run_id", None) == summary.run_id
        for record in caplog.records
        if record.name == "extrator" and hasattr(record, "event")
    )
