"""Testes de integração do adaptador contra o mock local (T-07)."""

from __future__ import annotations

import pytest
import requests
from pydantic import ValidationError

from extrator.adapters import ADAPTERS, get_adapter
from extrator.adapters.mock_portal import MockPortalAdapter
from extrator.errors import ConfigError, ParseError, SourceUnavailableError
from extrator.mock_server.app import MockServer
from extrator.models import EditalRecord


class CountingSession(requests.Session):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def get(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        self.calls += 1
        return super().get(*args, **kwargs)


@pytest.fixture()
def adapter(base_url: str):
    with MockPortalAdapter(
        base_url=base_url, retry_backoff_s=0.0, timeout_s=5.0
    ) as instance:
        yield instance


def test_primeira_pagina_extrai_seis_itens(
    adapter: MockPortalAdapter, base_url: str, dataset: dict
) -> None:
    page = adapter.first_page()

    assert page.page_number == 1
    assert page.http_status == 200
    assert len(page.items) == 6
    assert page.has_next is True
    assert page.total_pages == 2
    assert [item["natural_key"] for item in page.items] == [
        record["natural_key"] for record in dataset["records"][:6]
    ]

    primeiro = page.items[0]
    assert primeiro["natural_key"] == "ED-2026-0001"
    assert primeiro["titulo"] == "Aquisicao de equipamentos"
    assert primeiro["orgao"] == "Secretaria de Educacao"
    assert primeiro["modalidade"] == "PREGAO_ELETRONICO"
    assert primeiro["data_publicacao"] == "2026-01-02"
    assert primeiro["data_encerramento"] == "2026-01-20"
    assert primeiro["valor_estimado_cents"] == 150000
    assert primeiro["situacao"] == "aberto"
    assert primeiro["url_detalhe"] == f"{base_url}/editais/ED-2026-0001"

    # O dicionário cru é aceito pelo modelo estrito do T-05.
    record = EditalRecord(**primeiro)
    assert record.natural_key == "ED-2026-0001"


def test_paginacao_completa_extrai_doze_itens_em_duas_paginas(
    adapter: MockPortalAdapter,
) -> None:
    page = adapter.first_page()
    items = list(page.items)
    pages = 1

    while page.has_next:
        page = adapter.fetch_page(page.page_number + 1)
        items.extend(page.items)
        pages += 1

    assert pages == 2
    assert len(items) == 12
    assert len({item["natural_key"] for item in items}) == 12
    assert page.page_number == 2
    assert page.has_next is False
    assert page.total_pages == 2


def test_pagina_alem_do_intervalo_e_vazia(adapter: MockPortalAdapter) -> None:
    page = adapter.fetch_page(3)

    assert page.http_status == 200
    assert page.items == []
    assert page.has_next is False


def test_fail_500_esgota_tres_tentativas_e_levanta_fonte_indisponivel(
    base_url: str,
) -> None:
    session = CountingSession()
    adapter = MockPortalAdapter(
        base_url=base_url, retry_backoff_s=0.0, session=session
    )
    try:
        with pytest.raises(SourceUnavailableError):
            adapter.fetch_page(1, extra_params={"fail": "500"})
        assert session.calls == 3
    finally:
        adapter.close()


def test_fail_malformed_levanta_parse_error(adapter: MockPortalAdapter) -> None:
    with pytest.raises(ParseError):
        adapter.fetch_page(1, extra_params={"fail": "malformed"})


def test_http_4xx_nao_e_repetido(base_url: str) -> None:
    session = CountingSession()
    adapter = MockPortalAdapter(
        base_url=base_url, retry_backoff_s=0.0, session=session
    )
    try:
        with pytest.raises(SourceUnavailableError):
            adapter.fetch_page(1, extra_params={"page": "abc"})
        assert session.calls == 1
    finally:
        adapter.close()


def test_falha_de_pagina_do_dataset_v4_levanta_fonte_indisponivel(
    mock_server: MockServer, base_url: str
) -> None:
    mock_server.set_dataset("v4")
    adapter = MockPortalAdapter(base_url=base_url, retry_backoff_s=0.0)
    try:
        with pytest.raises(SourceUnavailableError):
            adapter.fetch_page(2)
    finally:
        adapter.close()


def test_registro_invalido_do_v3_chega_cru_e_e_rejeitado_pelo_modelo(
    mock_server: MockServer, adapter: MockPortalAdapter
) -> None:
    mock_server.set_dataset("v3")

    items = []
    page = adapter.first_page()
    items.extend(page.items)
    while page.has_next:
        page = adapter.fetch_page(page.page_number + 1)
        items.extend(page.items)

    assert len(items) == 13
    invalido = next(item for item in items if item["natural_key"] == "ED-2026-0099")
    assert invalido["titulo"] == ""
    with pytest.raises(ValidationError):
        EditalRecord(**invalido)


def test_registry_tem_apenas_o_mock_e_instancia_por_nome() -> None:
    assert set(ADAPTERS) == {"mock-portal", "pncp"}

    adapter = get_adapter("mock-portal", base_url="http://127.0.0.1:9999")
    try:
        assert isinstance(adapter, MockPortalAdapter)
        assert adapter.source_id == "mock-portal"
    finally:
        adapter.close()

    with pytest.raises(ConfigError):
        get_adapter("inexistente")


def test_segunda_pagina_extrai_seis_itens_e_nao_tem_proxima(
    adapter: MockPortalAdapter, dataset: dict
) -> None:
    page = adapter.fetch_page(2)

    assert page.page_number == 2
    assert page.has_next is False
    assert page.total_pages == 2
    assert len(page.items) == 6
    assert [item["natural_key"] for item in page.items] == [
        record["natural_key"] for record in dataset["records"][6:12]
    ]


def test_dataset_v2_reflete_inclusao_alteracao_e_remocao(
    mock_server: MockServer, adapter: MockPortalAdapter
) -> None:
    assert mock_server.set_dataset("v2")["records"]

    items = []
    page = adapter.first_page()
    items.extend(page.items)
    while page.has_next:
        page = adapter.fetch_page(page.page_number + 1)
        items.extend(page.items)

    por_chave = {item["natural_key"]: item for item in items}
    assert len(items) == 12
    assert "ED-2026-0003" not in por_chave
    assert "ED-2026-0013" in por_chave
    assert por_chave["ED-2026-0001"]["titulo"] == (
        "Aquisicao de equipamentos de laboratorio"
    )
    assert por_chave["ED-2026-0001"]["valor_estimado_cents"] == 175000


def test_url_detalhe_e_absoluta_e_sem_fragmento(
    adapter: MockPortalAdapter, base_url: str
) -> None:
    url = adapter.first_page().items[0]["url_detalhe"]

    assert isinstance(url, str)
    assert url == f"{base_url}/editais/ED-2026-0001"
    assert "#" not in url


def test_pagina_zero_e_rejeitada_antes_do_http(adapter: MockPortalAdapter) -> None:
    with pytest.raises(ValueError):
        adapter.fetch_page(0)


def test_metadados_da_pagina_vazia_e_do_total(
    adapter: MockPortalAdapter,
) -> None:
    page = adapter.fetch_page(99)

    assert page.page_number == 99
    assert page.http_status == 200
    assert page.items == []
    assert page.has_next is False
    assert page.total_pages == 2
