"""Testes unitários offline do adaptador PNCP usando fixtures gravadas (T-20)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import requests

from extrator.adapters.pncp import PNCPAdapter, _translate_modalidade_pncp
from extrator.errors import ParseError, SourceUnavailableError
from extrator.models import EditalRecord

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "pncp"


def load_fixture_bytes(name: str) -> bytes:
    return (FIXTURES_DIR / name).read_bytes()


def load_fixture_json(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))


def make_response(
    status_code: int,
    body: bytes,
    *,
    url: str = "https://pncp.gov.br/api/consulta/v1/contratacoes/publicacao",
    headers: dict[str, str] | None = None,
) -> requests.Response:
    response = requests.Response()
    response.status_code = status_code
    response._content = body
    response.url = url
    response.encoding = "utf-8"
    if headers:
        response.headers.update(headers)
    return response


class StubSession(requests.Session):
    """Sessão HTTP offline que responde a partir de fixtures locais."""

    def __init__(self, responses: list[requests.Response]) -> None:
        super().__init__()
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def get(self, url: str, **kwargs: Any) -> requests.Response:  # type: ignore[override]
        self.calls.append({"url": url, "params": kwargs.get("params")})
        if not self._responses:
            raise AssertionError("Nenhuma resposta configurada para StubSession.get")
        return self._responses.pop(0)


def _adapter(session: requests.Session, **kwargs: Any) -> PNCPAdapter:
    defaults: dict[str, Any] = {
        "base_url": "https://pncp.gov.br/api/consulta/v1",
        "retry_backoff_s": 0.0,
        "rate_limit_rps": 0.0,
        "data_inicial": "2026-01-01",
        "data_final": "2026-01-31",
        "session": session,
    }
    defaults.update(kwargs)
    return PNCPAdapter(**defaults)


def test_mapeamento_campos_page_1_success() -> None:
    session = StubSession([make_response(200, load_fixture_bytes("page_1_success.json"))])
    with _adapter(session) as adapter:
        page = adapter.first_page()

    assert page.page_number == 1
    assert page.http_status == 200
    assert page.total_pages == 3
    assert page.has_next is True
    assert len(page.items) == 10

    primeiro = page.items[0]
    assert primeiro["natural_key"] == "ED-2026-0001"
    assert primeiro["titulo"] == "Aquisição de equipamentos de informática"
    assert primeiro["orgao"] == "Ministério da Fazenda"
    assert primeiro["modalidade"] == "PREGAO_ELETRONICO"
    assert primeiro["data_publicacao"] == "2026-01-15"
    assert primeiro["data_encerramento"] is None
    assert primeiro["valor_estimado_cents"] == 15000000
    assert primeiro["situacao"] == "Em andamento"
    assert primeiro["url_detalhe"] == "https://pncp.gov.br/edital/0001"

    segundo = page.items[1]
    assert segundo["valor_estimado_cents"] == 32000050

    for item in page.items:
        record = EditalRecord(**item)
        assert record.natural_key.startswith("ED-2026-")


def test_modalidades_variadas_fixture() -> None:
    payload = load_fixture_json("modalidades_variadas.json")
    modalidades = payload["modalidades"]
    traduzidas = [_translate_modalidade_pncp(m) for m in modalidades]

    assert traduzidas == [
        "PREGAO_ELETRONICO",
        "CONCORRENCIA",
        "DISPENSA",
        "INEXIGIBILIDADE",
    ]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Pregão - Eletrônico", "PREGAO_ELETRONICO"),
        ("Pregão – Eletrônico", "PREGAO_ELETRONICO"),
        ("Pregão Eletrônico", "PREGAO_ELETRONICO"),
        ("  pregão   eletronico ", "PREGAO_ELETRONICO"),
        ("Pregão Presencial", "PREGAO_ELETRONICO"),
        ("PREGAO_ELETRONICO", "PREGAO_ELETRONICO"),
        ("Concorrência", "CONCORRENCIA"),
        ("Concorrência - Eletrônica", "CONCORRENCIA"),
        ("Concorrência - Presencial", "CONCORRENCIA"),
        ("CONCORRENCIA", "CONCORRENCIA"),
        ("Dispensa", "DISPENSA"),
        ("Dispensa de Licitação", "DISPENSA"),
        ("DISPENSA", "DISPENSA"),
        ("Inexigibilidade", "INEXIGIBILIDADE"),
        ("Inexigibilidade de Licitação", "INEXIGIBILIDADE"),
        ("INEXIGIBILIDADE", "INEXIGIBILIDADE"),
    ],
)
def test_translate_modalidade_pncp_variacoes_reais(raw: str, expected: str) -> None:
    assert _translate_modalidade_pncp(raw) == expected


def test_translate_modalidade_pncp_desconhecida_preservada() -> None:
    assert _translate_modalidade_pncp("Leilão - Eletrônico") == "Leilão - Eletrônico"
    assert _translate_modalidade_pncp("Modalidade Inexistente") == "Modalidade Inexistente"


def test_modalidades_page_1_mapeadas_corretamente() -> None:
    session = StubSession([make_response(200, load_fixture_bytes("page_1_success.json"))])
    with _adapter(session) as adapter:
        page = adapter.first_page()

    assert [item["modalidade"] for item in page.items[:5]] == [
        "PREGAO_ELETRONICO",
        "CONCORRENCIA",
        "DISPENSA",
        "INEXIGIBILIDADE",
        "PREGAO_ELETRONICO",
    ]


def test_valores_e_datas_nulas_fixture() -> None:
    session = StubSession([make_response(200, load_fixture_bytes("valores_e_datas.json"))])
    with _adapter(session) as adapter:
        page = adapter.first_page()

    assert page.has_next is False
    assert page.total_pages == 1
    assert len(page.items) == 3

    valor_nulo, data_nula, url_vazia = page.items

    assert valor_nulo["natural_key"] == "ED-2026-0033"
    assert valor_nulo["valor_estimado_cents"] is None
    assert valor_nulo["data_publicacao"] == "2026-04-01"
    assert EditalRecord(**valor_nulo).valor_estimado_cents is None

    assert data_nula["natural_key"] == "ED-2026-0034"
    assert "data_publicacao" not in data_nula
    assert data_nula["valor_estimado_cents"] == 25000000
    assert data_nula["url_detalhe"] == "https://pncp.gov.br/edital/0034"

    assert url_vazia["natural_key"] == "ED-2026-0035"
    assert url_vazia["url_detalhe"] is None
    assert EditalRecord(**url_vazia).url_detalhe is None


def test_pagina_vazia_fixture() -> None:
    session = StubSession([make_response(200, load_fixture_bytes("page_empty.json"))])
    with _adapter(session) as adapter:
        page = adapter.fetch_page(3)

    assert page.http_status == 200
    assert page.items == []
    assert page.total_pages == 3
    assert page.has_next is False


def test_http_400_nao_faz_retry_e_levanta_source_unavailable() -> None:
    body = load_fixture_bytes("error_400_bad_request.json")
    session = StubSession([make_response(400, body)])
    with _adapter(session, max_retries=2) as adapter:
        with pytest.raises(SourceUnavailableError, match="HTTP 400"):
            adapter.fetch_page(1)

    assert len(session.calls) == 1


def test_http_429_respeita_retries_e_levanta_source_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleep_calls: list[float] = []
    monkeypatch.setattr("extrator.adapters.pncp.time.sleep", sleep_calls.append)

    fixture_json = load_fixture_json("error_429_rate_limit.json")
    body = load_fixture_bytes("error_429_rate_limit.json")
    headers = {"Retry-After": str(fixture_json["Retry-After"])}
    session = StubSession([make_response(429, body, headers=headers) for _ in range(3)])

    with _adapter(session, max_retries=2) as adapter:
        with pytest.raises(SourceUnavailableError, match="indisponível"):
            adapter.fetch_page(1)

    assert len(session.calls) == 3
    assert sleep_calls == [60.0, 60.0]


def test_http_500_esgota_tres_tentativas_e_levanta_source_unavailable() -> None:
    body = load_fixture_bytes("error_500_server.json")
    session = StubSession([make_response(500, body) for _ in range(3)])

    with _adapter(session, max_retries=2) as adapter:
        with pytest.raises(SourceUnavailableError, match="3 tentativa"):
            adapter.fetch_page(1)

    assert len(session.calls) == 3


def test_json_invalido_levanta_parse_error() -> None:
    body = load_fixture_bytes("malformed_json.json")
    session = StubSession([make_response(200, body)])

    with _adapter(session) as adapter:
        with pytest.raises(ParseError, match="JSON inválido"):
            adapter.fetch_page(1)
