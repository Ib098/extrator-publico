"""Testes de integração offline do adaptador PNCP com SQLite WAL (T-21)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import requests

from extrator.adapters.pncp import PNCPAdapter
from extrator.db import apply_migrations, connect
from extrator.engine.pipeline import run_ingestion

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "pncp"


def load_fixture_bytes(name: str) -> bytes:
    return (FIXTURES_DIR / name).read_bytes()


def make_response(
    status_code: int,
    body: bytes,
    *,
    url: str = "https://pncp.gov.br/api/consulta/v1/contratacoes/publicacao",
) -> requests.Response:
    response = requests.Response()
    response.status_code = status_code
    response._content = body
    response.url = url
    response.encoding = "utf-8"
    return response


class PagedFixtureSession(requests.Session):
    """Sessão offline que roteia cada ``pagina`` para sua fixture correspondente."""

    def __init__(self, pages: dict[int, str]) -> None:
        super().__init__()
        self._pages = dict(pages)
        self.requested_pages: list[int] = []

    def get(self, url: str, **kwargs: Any) -> requests.Response:  # type: ignore[override]
        params = kwargs.get("params") or {}
        page = int(params.get("pagina", 1))
        self.requested_pages.append(page)
        fixture_name = self._pages.get(page)
        if fixture_name is None:
            return make_response(404, b"{}", url=url)
        return make_response(200, load_fixture_bytes(fixture_name), url=url)


@pytest.fixture()
def conn(tmp_path: Path):
    connection = connect(tmp_path / "pncp_integration.db")
    apply_migrations(connection)
    yield connection
    connection.close()


def _make_adapter(session: requests.Session) -> PNCPAdapter:
    return PNCPAdapter(
        source_id="pncp",
        base_url="https://pncp.gov.br/api/consulta/v1",
        retry_backoff_s=0.0,
        rate_limit_rps=0.0,
        data_inicial="2026-01-01",
        data_final="2026-03-31",
        session=session,
    )


def test_paginacao_completa_tres_paginas_persiste_trinta_e_dois_editais(conn) -> None:
    session = PagedFixtureSession(
        {
            1: "page_1_success.json",
            2: "page_2_success.json",
            3: "page_3_last.json",
        }
    )

    with _make_adapter(session) as adapter:
        summary = run_ingestion(conn, adapter, max_pages=10)

    assert session.requested_pages == [1, 2, 3]
    assert summary.status == "completed"
    assert summary.pages_fetched == 3
    assert summary.pages_expected == 3
    assert summary.pagination_terminated is True
    assert summary.items_fetched == 32
    assert summary.items_valid == 32
    assert summary.items_inserted == 32
    assert summary.items_rejected == 0
    assert summary.failed_pages == 0
    assert summary.page_statuses == ["ok", "ok", "ok"]

    total_rows = conn.execute("SELECT COUNT(*) FROM edital").fetchone()[0]
    assert total_rows == 32


def test_idempotencia_sqlite_wal_em_reexecucao(conn) -> None:
    journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert str(journal_mode).lower() == "wal"

    pages = {
        1: "page_1_success.json",
        2: "page_2_success.json",
        3: "page_3_last.json",
    }

    with _make_adapter(PagedFixtureSession(pages)) as adapter1:
        first_run = run_ingestion(conn, adapter1, max_pages=10)

    assert first_run.status == "completed"
    assert first_run.items_inserted == 32
    assert first_run.items_unchanged == 0

    with _make_adapter(PagedFixtureSession(pages)) as adapter2:
        second_run = run_ingestion(conn, adapter2, max_pages=10)

    assert second_run.status == "completed"
    assert second_run.pages_fetched == 3
    assert second_run.items_fetched == 32
    assert second_run.items_inserted == 0
    assert second_run.items_updated == 0
    assert second_run.items_unchanged == 32
    assert second_run.items_rejected == 0

    assert conn.execute("SELECT COUNT(*) FROM edital").fetchone()[0] == 32
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM edital_history WHERE change_type = 'insert'"
        ).fetchone()[0]
        == 32
    )


def test_deduplicacao_por_numero_controle_pncp(conn) -> None:
    session = PagedFixtureSession({1: "duplicata_natural_key.json"})

    with _make_adapter(session) as adapter:
        summary = run_ingestion(conn, adapter, max_pages=10)

    assert summary.status == "completed"
    assert summary.pages_fetched == 1
    assert summary.items_fetched == 2
    assert summary.items_inserted == 1
    assert summary.duplicate_keys == 1
    assert summary.items_rejected == 1

    rows = conn.execute(
        "SELECT natural_key, titulo FROM edital WHERE source_id = 'pncp'"
    ).fetchall()
    assert len(rows) == 1
    assert rows[0]["natural_key"] == "ED-2026-0036"
    assert rows[0]["titulo"] == "Primeiro edital duplicado"
