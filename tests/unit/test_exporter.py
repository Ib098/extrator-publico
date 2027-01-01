"""Testes unitários offline do exportador estático e compatibilidade PNCP."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import requests

from extrator.adapters.pncp import PNCPAdapter
from extrator.db import apply_migrations, connect
from extrator.exporter import (
    EXPORT_SCHEMA_VERSION,
    _connect_readonly,
    build_export_payload,
    derive_status,
    export_to_json,
    sanitize_url,
)
from extrator.models import EditalRecord


def _seed_source_and_run(
    conn: sqlite3.Connection,
    source_id: str,
    run_id: str,
    *,
    status: str = "completed",
    started_at: str = "2026-12-30T09:00:00.000Z",
    finished_at: str | None = "2026-12-30T09:05:12.345Z",
    removal_gate_ok: int | None = 1,
    items_valid: int = 3,
    items_rejected: int = 0,
) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO source (id, adapter, base_url) VALUES (?, ?, ?)",
        (source_id, source_id, "https://example.org"),
    )
    conn.execute(
        """
        INSERT INTO run
            (id, source_id, status, started_at, finished_at,
             removal_gate_ok, items_valid, items_rejected, config_hash, app_version)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'h', '0.1.0')
        """,
        (
            run_id,
            source_id,
            status,
            started_at,
            finished_at,
            removal_gate_ok,
            items_valid,
            items_rejected,
        ),
    )


def _insert_edital(
    conn: sqlite3.Connection,
    *,
    source_id: str,
    natural_key: str,
    titulo: str,
    orgao: str,
    modalidade: str,
    data_publicacao: str,
    data_encerramento: str | None = None,
    valor_estimado_cents: int | None = None,
    situacao: str = "Divulgada no PNCP",
    url_detalhe: str | None = "https://pncp.gov.br/app/editais/1",
    uf: str | None = None,
    status: str = "active",
    row_version: int = 1,
    removed_at: str | None = None,
    updated_at: str = "2026-12-30T09:00:00.000Z",
    content_hash: str = "a" * 64,
) -> None:
    conn.execute(
        """
        INSERT INTO edital
            (source_id, natural_key, titulo, orgao, modalidade,
             data_publicacao, data_encerramento, valor_estimado_cents,
             situacao, url_detalhe, uf, content_hash, status,
             removed_at, first_seen_at, last_seen_at, updated_at, row_version)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            source_id,
            natural_key,
            titulo,
            orgao,
            modalidade,
            data_publicacao,
            data_encerramento,
            valor_estimado_cents,
            situacao,
            url_detalhe,
            uf,
            content_hash,
            status,
            removed_at,
            "2026-12-21T09:00:00.000Z",
            "2026-12-30T09:00:00.000Z",
            updated_at,
            row_version,
        ),
    )


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "extrator.db"
    conn = connect(path)
    try:
        apply_migrations(conn)
    finally:
        conn.close()
    return path


def test_banco_vazio_gera_json_valido(db_path: Path, tmp_path: Path) -> None:
    output = tmp_path / "out" / "data.json"
    summary = export_to_json(db_path, output, source="pncp", pretty=True)

    assert summary["total"] == 0
    assert summary["counts"] == {"active": 0, "updated": 0, "removed": 0}
    assert summary["source"] == "pncp"
    assert output.is_file()

    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["schema_version"] == EXPORT_SCHEMA_VERSION
    assert payload["last_updated_at"] == payload["generated_at"]
    assert payload["last_run"] is None
    assert payload["records"] == []
    assert payload["summary"] == {"total": 0, "active": 0, "updated": 0, "removed": 0}
    assert payload["facets"] == {
        "ufs": [],
        "modalidades": [],
        "statuses": ["active", "updated", "removed"],
    }


def test_derivacao_status_e_mapeamento_campos(db_path: Path) -> None:
    assert derive_status("active", 1) == "active"
    assert derive_status("active", 2) == "updated"
    assert derive_status("removed", 1) == "removed"
    assert derive_status("removed", 3) == "removed"

    conn = connect(db_path)
    try:
        _seed_source_and_run(conn, "pncp", "run-1")
        _insert_edital(
            conn,
            source_id="pncp",
            natural_key="KEY-ACTIVE",
            titulo="Compra de computadores",
            orgao="Secretaria de Educação",
            modalidade="PREGAO_ELETRONICO",
            data_publicacao="2026-12-20",
            data_encerramento="2027-01-15",
            valor_estimado_cents=15000000,
            url_detalhe="https://pncp.gov.br/app/editais/active",
            uf="SP",
            status="active",
            row_version=1,
        )
        _insert_edital(
            conn,
            source_id="pncp",
            natural_key="KEY-UPDATED",
            titulo="Serviço de limpeza",
            orgao="Prefeitura de BH",
            modalidade="DISPENSA",
            data_publicacao="2026-12-25",
            valor_estimado_cents=25050,
            url_detalhe="http://pncp.gov.br/app/editais/updated",
            uf="MG",
            status="active",
            row_version=2,
        )
        _insert_edital(
            conn,
            source_id="pncp",
            natural_key="KEY-REMOVED",
            titulo="Obra escolar",
            orgao="Ministério",
            modalidade="CONCORRENCIA",
            data_publicacao="2026-12-10",
            valor_estimado_cents=None,
            url_detalhe="https://pncp.gov.br/app/editais/removed",
            uf=None,
            status="removed",
            row_version=2,
            removed_at="2026-12-30T09:05:00.000Z",
        )
        payload = build_export_payload(conn, source="pncp", generated_at="2026-12-31T00:00:00.000Z")
    finally:
        conn.close()

    assert payload["last_updated_at"] == "2026-12-30T09:05:12.345Z"
    assert payload["last_run"] == {
        "status": "completed",
        "finished_at": "2026-12-30T09:05:12.345Z",
        "removal_gate_ok": True,
        "items_valid": 3,
        "items_rejected": 0,
    }
    assert payload["summary"] == {"total": 3, "active": 1, "updated": 1, "removed": 1}
    assert payload["facets"]["ufs"] == ["MG", "SP"]
    assert payload["facets"]["modalidades"] == [
        "CONCORRENCIA",
        "DISPENSA",
        "PREGAO_ELETRONICO",
    ]
    assert [r["natural_key"] for r in payload["records"]] == [
        "KEY-UPDATED",
        "KEY-ACTIVE",
        "KEY-REMOVED",
    ]
    first = payload["records"][0]
    assert first["status"] == "updated"
    assert first["uf"] == "MG"
    assert first["objeto"] == "Serviço de limpeza"
    assert first["valor_estimado_cents"] == 25050
    assert first["valor_estimado"] == 250.5
    assert first["link_oficial"] == "http://pncp.gov.br/app/editais/updated"


def test_saneamento_url_rejeita_esquemas_nao_http(db_path: Path) -> None:
    assert sanitize_url("https://pncp.gov.br/x") == "https://pncp.gov.br/x"
    assert sanitize_url("http://example.com/a") == "http://example.com/a"
    assert sanitize_url("http://") is None
    assert sanitize_url("https://") is None
    assert sanitize_url("https://evil.test\r\nX-Test: 1") is None
    assert sanitize_url("https://evil.test/\x00a") is None
    assert sanitize_url("javascript:alert(1)") is None
    assert sanitize_url("data:text/html,<script>") is None
    assert sanitize_url("ftp://example.com/file") is None
    assert sanitize_url("   ") is None
    assert sanitize_url(None) is None

    conn = connect(db_path)
    try:
        _seed_source_and_run(conn, "pncp", "run-1")
        _insert_edital(
            conn,
            source_id="pncp",
            natural_key="KEY-JS-URL",
            titulo="Teste saneamento",
            orgao="Orgao Teste",
            modalidade="DISPENSA",
            data_publicacao="2026-12-20",
            url_detalhe="javascript:alert(1)",
        )
        payload = build_export_payload(conn, source="pncp")
    finally:
        conn.close()

    assert payload["records"][0]["link_oficial"] is None


def test_filtro_source_isola_registros_e_last_run(db_path: Path) -> None:
    conn = connect(db_path)
    try:
        _seed_source_and_run(
            conn, "pncp", "run-pncp", finished_at="2026-12-30T10:00:00.000Z", items_valid=1
        )
        _seed_source_and_run(
            conn, "mock-portal", "run-mock", finished_at="2026-12-31T10:00:00.000Z", items_valid=5
        )
        _insert_edital(
            conn,
            source_id="pncp",
            natural_key="PNCP-1",
            titulo="Edital PNCP",
            orgao="Orgao PNCP",
            modalidade="PREGAO_ELETRONICO",
            data_publicacao="2026-12-20",
            uf="DF",
        )
        _insert_edital(
            conn,
            source_id="mock-portal",
            natural_key="MOCK-1",
            titulo="Edital Mock",
            orgao="Orgao Mock",
            modalidade="DISPENSA",
            data_publicacao="2026-12-21",
            uf="RJ",
        )
        payload = build_export_payload(conn, source="pncp")
    finally:
        conn.close()

    assert payload["summary"] == {"total": 1, "active": 1, "updated": 0, "removed": 0}
    assert payload["last_updated_at"] == "2026-12-30T10:00:00.000Z"
    assert payload["last_run"]["items_valid"] == 1
    assert [r["natural_key"] for r in payload["records"]] == ["PNCP-1"]


def test_readonly_e_escrita_atomica_sem_tmp_residual(db_path: Path, tmp_path: Path) -> None:
    conn = _connect_readonly(db_path)
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("INSERT INTO source (id, adapter) VALUES ('x', 'x')")
    finally:
        conn.close()

    out_dir = tmp_path / "export_dir"
    output = out_dir / "data.json"
    export_to_json(db_path, output)

    files = sorted(p.name for p in out_dir.iterdir())
    assert files == ["data.json"]


def test_pncp_adapter_api_real_params_uf_raiz_e_titulo_longo() -> None:
    long_objeto = "A" * 350
    captured: dict[str, Any] = {}

    class CapturingSession(requests.Session):
        def get(self, url: str, **kwargs: Any) -> requests.Response:  # type: ignore[override]
            captured["url"] = url
            captured["params"] = kwargs.get("params")
            resp = requests.Response()
            resp.status_code = 200
            resp.url = url
            resp.encoding = "utf-8"
            resp._content = json.dumps(
                {
                    "data": [
                        {
                            "numeroControlePNCP": "12345678000190-1-000001/2026",
                            "objetoCompra": long_objeto,
                            "orgaoEntidade": {"razaoSocial": "Prefeitura Teste"},
                            "unidadeOrgao": {"ufSigla": "sp"},
                            "modalidadeNome": "Pregão - Eletrônico",
                            "dataPublicacaoPncp": "2026-12-20T08:00:00",
                            "valorTotalEstimado": 1000.5,
                            "situacaoCompraNome": "Divulgada no PNCP",
                        }
                    ],
                    "totalPaginas": 1,
                    "paginasRestantes": 0,
                }
            ).encode("utf-8")
            return resp

    with PNCPAdapter(
        data_inicial="2026-12-20",
        data_final="2026-12-27",
        rate_limit_rps=0.0,
        retry_backoff_s=0.0,
        session=CapturingSession(),
    ) as adapter:
        page = adapter.first_page()

    assert captured["params"]["dataInicial"] == "20261220"
    assert captured["params"]["dataFinal"] == "20261227"
    assert captured["params"]["codigoModalidadeContratacao"] == "6"
    assert page.total_pages == 1
    assert page.has_next is False
    item = page.items[0]
    assert item["uf"] == "SP"
    assert len(str(item["titulo"])) == 300
    assert str(item["titulo"]).endswith("…")

    record = EditalRecord(**item)
    assert record.uf == "SP"
