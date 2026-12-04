"""Testes unitários de ``models.py`` (T-05)."""

from __future__ import annotations

import unicodedata
from datetime import date

import pytest
from pydantic import ValidationError

from extrator.models import (
    EditalRecord,
    Modalidade,
    normalize_text,
    parse_brl_cents,
)

BASE = {
    "natural_key": "ED-2026-0001",
    "titulo": "Aquisição de equipamentos",
    "orgao": "Secretaria de Educação",
    "modalidade": "PREGAO_ELETRONICO",
    "data_publicacao": "2026-01-02",
    "data_encerramento": "2026-01-20",
    "valor_estimado_cents": 150000,
    "situacao": "aberto",
    "url_detalhe": "https://portais.example.gov.br/editais/ED-2026-0001",
}


def make_record(**overrides: object) -> EditalRecord:
    return EditalRecord(**{**BASE, **overrides})


def test_registro_valido_e_tipos_convertidos() -> None:
    record = make_record()

    assert record.natural_key == "ED-2026-0001"
    assert record.modalidade is Modalidade.PREGAO_ELETRONICO
    assert record.data_publicacao == date(2026, 1, 2)
    assert record.data_encerramento == date(2026, 1, 20)
    assert record.valor_estimado_cents == 150000
    assert str(record.url_detalhe) == BASE["url_detalhe"]


def test_texto_normalizado_em_nfc_e_espacos_colapsados() -> None:
    decomposed = unicodedata.normalize("NFD", "Aquisição   de\u00a0equipamentos")
    record = make_record(titulo=f"  {decomposed}  ")

    assert record.titulo == "Aquisição de equipamentos"
    assert unicodedata.is_normalized("NFC", record.titulo)


def test_orgao_e_situacao_tambem_sao_normalizados() -> None:
    record = make_record(orgao="  Secretaria\tde   Educação ", situacao=" aberto ")

    assert record.orgao == "Secretaria de Educação"
    assert record.situacao == "aberto"


def test_normalize_text_rejeita_nao_texto() -> None:
    with pytest.raises(TypeError):
        normalize_text(123)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "natural_key",
    [
        "ed-2026-0001",       # minúsculas
        "ED",                  # curto demais
        "ED 2026 0001",        # espaço interno não permitido
        "-ED-2026-0001",       # precisa começar alfanumérico
        "ED-2026-0001#",       # caractere fora do alfabeto permitido
        "E" * 65,              # acima de 64 caracteres
    ],
)
def test_natural_key_invalida_e_rejeitada(natural_key: str) -> None:
    with pytest.raises(ValidationError):
        make_record(natural_key=natural_key)


def test_natural_key_minima_valida() -> None:
    assert make_record(natural_key="ED1").natural_key == "ED1"


def test_campo_extra_e_rejeitado() -> None:
    with pytest.raises(ValidationError):
        EditalRecord(**{**BASE, "campo_desconhecido": "x"})


def test_campo_obrigatorio_ausente_e_rejeitado() -> None:
    payload = dict(BASE)
    payload.pop("titulo")

    with pytest.raises(ValidationError):
        EditalRecord(**payload)


@pytest.mark.parametrize(
    "modalidade",
    ["PREGAO", "pregao_eletronico", "CONVITE"],
)
def test_modalidade_invalida_e_rejeitada(modalidade: str) -> None:
    # O adaptador traduz o rótulo; o modelo só aceita o enum interno exato.
    with pytest.raises(ValidationError):
        make_record(modalidade=modalidade)


@pytest.mark.parametrize("data", ["02/01/2026", "2026-13-01", "20260102", "ontem"])
def test_data_nao_iso_e_rejeitada(data: str) -> None:
    with pytest.raises(ValidationError):
        make_record(data_publicacao=data)


def test_datas_nulas_sao_aceitas_onde_o_contrato_permite() -> None:
    record = make_record(data_encerramento=None, valor_estimado_cents=None, url_detalhe=None)

    assert record.data_encerramento is None
    assert record.valor_estimado_cents is None
    assert record.url_detalhe is None


def test_url_relativa_e_rejeitada() -> None:
    with pytest.raises(ValidationError):
        make_record(url_detalhe="/editais/ED-2026-0001")


def test_fragmento_de_url_e_removido() -> None:
    record = make_record(url_detalhe="https://x.example.gov.br/e/1#secao-2")

    assert str(record.url_detalhe) == "https://x.example.gov.br/e/1"


def test_valor_negativo_e_rejeitado() -> None:
    with pytest.raises(ValidationError):
        make_record(valor_estimado_cents=-1)


@pytest.mark.parametrize("campo", ["titulo", "orgao", "situacao"])
def test_tamanhos_minimos_sao_respeitados(campo: str) -> None:
    with pytest.raises(ValidationError):
        make_record(**{campo: "x"})


def test_strict_rejeita_tipos_coagidos() -> None:
    with pytest.raises(ValidationError):
        make_record(titulo=123)
    with pytest.raises(ValidationError):
        make_record(valor_estimado_cents="150000")


@pytest.mark.parametrize(
    ("entrada", "esperado"),
    [
        ("R$ 1.234,56", 123456),
        ("R$ 1.500,00", 150000),
        ("R$ 0,99", 99),
        ("R$\u00a01.000,00", 100000),
        ("1234,56", 123456),
        ("1.234", 123400),
        ("1500.00", 150000),
        ("R$ 10", 1000),
        ("-R$ 10,00", -1000),
        (None, None),
        ("", None),
        ("   ", None),
        (123456, 123456),
    ],
)
def test_parse_brl_cents(entrada: object, esperado: int | None) -> None:
    assert parse_brl_cents(entrada) == esperado  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "entrada",
    ["abc", "R$ 1.234,567", "R$", "1,2,3", True, 1.5],
)
def test_parse_brl_cents_invalido(entrada: object) -> None:
    with pytest.raises(ValueError):
        parse_brl_cents(entrada)  # type: ignore[arg-type]
