"""Testes unitários de ``canonical.py`` (T-05)."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata

import pytest

from extrator.canonical import CANONICAL_FIELDS, canonical_payload, content_hash
from extrator.models import EditalRecord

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


def test_payload_tem_exatamente_os_nove_campos_na_ordem_normativa() -> None:
    payload = canonical_payload(make_record())

    assert len(CANONICAL_FIELDS) == 9
    assert tuple(payload) == CANONICAL_FIELDS
    assert set(payload) == set(CANONICAL_FIELDS)


def test_volateis_e_identidade_de_fonte_ficam_fora_do_payload() -> None:
    payload = canonical_payload(make_record())

    for volatile in (
        "source_id",
        "page_number",
        "row_index",
        "fetched_at",
        "run_id",
        "status",
        "removed_at",
        "row_version",
        "content_hash",
    ):
        assert volatile not in payload


def test_reordenar_chaves_nao_muda_hash() -> None:
    items = list(BASE.items())
    direto = EditalRecord(**dict(items))
    invertido = EditalRecord(**dict(reversed(items)))

    assert canonical_payload(direto) == canonical_payload(invertido)
    assert content_hash(direto) == content_hash(invertido)


def test_espacos_extras_nao_mudam_hash() -> None:
    normal = make_record()
    espacado = make_record(
        titulo="  Aquisição   de\t equipamentos ",
        orgao="Secretaria  de\u00a0 Educação",
    )

    assert content_hash(espacado) == content_hash(normal)


def test_formas_nfc_e_nfd_do_mesmo_texto_nao_mudam_hash() -> None:
    normal = make_record(titulo="Aquisição de equipamentos")
    decomposto = make_record(
        titulo=unicodedata.normalize("NFD", "Aquisição de equipamentos")
    )

    assert content_hash(decomposto) == content_hash(normal)


def test_mudar_titulo_muda_hash() -> None:
    original = make_record()
    alterado = make_record(titulo="Aquisição de equipamentos de informática")

    assert content_hash(alterado) != content_hash(original)


@pytest.mark.parametrize(
    "override",
    [
        {"natural_key": "ED-2026-0002"},
        {"titulo": "Aquisição de mobiliário"},
        {"orgao": "Secretaria de Saúde"},
        {"modalidade": "CONCORRENCIA"},
        {"data_publicacao": "2026-01-03"},
        {"data_encerramento": "2026-01-21"},
        {"valor_estimado_cents": 150001},
        {"situacao": "encerrado"},
        {"url_detalhe": "https://portais.example.gov.br/editais/ED-2026-0001?v=2"},
    ],
)
def test_mudar_qualquer_um_dos_nove_campos_muda_hash(override: dict) -> None:
    assert content_hash(make_record(**override)) != content_hash(make_record())


def test_fontes_diferentes_com_mesmo_conteudo_tem_hash_igual() -> None:
    # O payload não inclui source_id: dois adaptadores que produzam o mesmo
    # conteúdo canônico geram o mesmo hash (RF-06, §5.2).
    fonte_a = make_record()
    fonte_b = make_record()

    assert canonical_payload(fonte_a) == canonical_payload(fonte_b)
    assert content_hash(fonte_a) == content_hash(fonte_b)


def test_hash_e_sha256_hexadecimal_de_64_caracteres() -> None:
    valor = content_hash(make_record())

    assert re.fullmatch(r"[0-9a-f]{64}", valor)


def test_hash_corresponde_ao_json_canonico_manual() -> None:
    record = make_record()
    blob = json.dumps(
        canonical_payload(record),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")

    assert content_hash(record) == hashlib.sha256(blob).hexdigest()


def test_modalidade_e_datas_sao_serializadas_no_formato_canonico() -> None:
    payload = canonical_payload(make_record())

    assert payload["modalidade"] == "PREGAO_ELETRONICO"
    assert isinstance(payload["modalidade"], str)
    assert payload["data_publicacao"] == "2026-01-02"
    assert payload["data_encerramento"] == "2026-01-20"


def test_campos_nulos_sao_estaveis_no_hash() -> None:
    base = make_record(
        data_encerramento=None, valor_estimado_cents=None, url_detalhe=None
    )
    igual = make_record(
        data_encerramento=None, valor_estimado_cents=None, url_detalhe=None
    )

    assert canonical_payload(base)["data_encerramento"] is None
    assert canonical_payload(base)["valor_estimado_cents"] is None
    assert canonical_payload(base)["url_detalhe"] is None
    assert content_hash(igual) == content_hash(base)


def test_fragmento_de_url_nao_entra_no_hash() -> None:
    sem_fragmento = make_record(url_detalhe="https://x.example.gov.br/e/1")
    com_fragmento_a = make_record(url_detalhe="https://x.example.gov.br/e/1#a")
    com_fragmento_b = make_record(url_detalhe="https://x.example.gov.br/e/1#b")

    assert content_hash(com_fragmento_a) == content_hash(sem_fragmento)
    assert content_hash(com_fragmento_b) == content_hash(sem_fragmento)
