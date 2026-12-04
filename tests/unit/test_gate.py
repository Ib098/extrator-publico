"""Testes unitários do gate de remoções (T-10)."""

from __future__ import annotations

import pytest

from extrator.engine.gate import GATE_REASONS, evaluate_gate

BASE = {
    "pagination_terminated": True,
    "pages_fetched": 2,
    "pages_expected": 2,
    "page_statuses": ["ok", "ok"],
    "items_rejected": 0,
    "duplicate_keys": 0,
    "items_valid": 12,
    "run_completed": True,
}


def gate(**overrides: object):
    return evaluate_gate(**{**BASE, **overrides})  # type: ignore[arg-type]


def test_todas_as_condicoes_verdadeiras_abrem_o_gate() -> None:
    decision = gate()

    assert decision.ok is True
    assert decision.reasons == []


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"pagination_terminated": False}, "PAGINATION_NOT_TERMINATED"),
        ({"pages_fetched": 1}, "PAGE_COUNT_MISMATCH"),
        ({"pages_fetched": 3}, "PAGE_COUNT_MISMATCH"),
        ({"page_statuses": ["ok", "http_error"]}, "HTTP_ERROR"),
        ({"page_statuses": ["parse_error"]}, "PARSE_ERROR"),
        ({"items_rejected": 1}, "VALIDATION_REJECTIONS"),
        ({"duplicate_keys": 1}, "DUPLICATE_KEYS"),
        ({"items_valid": 0}, "EMPTY_BATCH"),
        ({"run_completed": False}, "RUN_ABORTED"),
    ],
)
def test_cada_condicao_isolada_fecha_o_gate_com_o_motivo_correto(
    overrides: dict, reason: str
) -> None:
    decision = gate(**overrides)

    assert decision.ok is False
    assert decision.reasons == [reason]


def test_motivos_saem_na_ordem_canonica() -> None:
    decision = gate(
        pagination_terminated=False,
        pages_fetched=1,
        page_statuses=["http_error", "parse_error"],
        items_rejected=3,
        duplicate_keys=2,
        items_valid=0,
        run_completed=False,
    )

    assert decision.reasons == list(GATE_REASONS[:8])
    assert decision.ok is False


def test_pages_expected_none_dispensa_g2_mas_mantem_g1() -> None:
    assert gate(pages_expected=None).ok is True
    assert gate(pages_expected=None, pagination_terminated=False).reasons == [
        "PAGINATION_NOT_TERMINATED",
    ]


def test_lote_vazio_fecha_mesmo_com_tudo_mais_ok() -> None:
    decision = gate(items_valid=0, min_items_for_removal=1)

    assert decision.reasons == ["EMPTY_BATCH"]


def test_min_items_for_removal_configuravel() -> None:
    assert gate(items_valid=2, min_items_for_removal=3).reasons == ["EMPTY_BATCH"]
    assert gate(items_valid=3, min_items_for_removal=3).ok is True


def test_paginas_ok_e_empty_sao_aceitas() -> None:
    assert gate(page_statuses=["ok", "empty"]).ok is True
    assert gate(page_statuses=[]).ok is True


def test_status_de_pagina_desconhecido_e_rejeitado() -> None:
    with pytest.raises(ValueError):
        gate(page_statuses=["timeout"])


@pytest.mark.parametrize(
    ("overrides", "ok"),
    [
        ({"removal_max_ratio": 0.5, "items_removed_candidate": 50, "items_active": 100}, True),
        ({"removal_max_ratio": 0.5, "items_removed_candidate": 51, "items_active": 100}, False),
        ({"removal_max_ratio": 0.5, "items_removed_candidate": 60, "items_active": 100}, False),
        ({"removal_max_ratio": 1.0, "items_removed_candidate": 100, "items_active": 100}, True),
        ({"removal_max_ratio": 0.5, "items_removed_candidate": 1, "items_active": 0}, False),
        ({"removal_max_ratio": 0.5, "items_removed_candidate": 0, "items_active": 100}, True),
    ],
)
def test_protecao_opcional_de_proporcao(overrides: dict, ok: bool) -> None:
    decision = gate(**overrides)

    assert decision.ok is ok
    if not ok:
        assert decision.reasons == ["REMOVAL_RATIO_EXCEEDED"]


def test_razao_fora_do_intervalo_e_rejeitada() -> None:
    with pytest.raises(ValueError):
        gate(removal_max_ratio=1.5)
    with pytest.raises(ValueError):
        gate(removal_max_ratio=-0.1)


@pytest.mark.parametrize(
    "overrides",
    [
        {"pages_fetched": -1},
        {"items_rejected": -1},
        {"duplicate_keys": -1},
        {"items_valid": -1},
        {"pages_expected": -1},
    ],
)
def test_contadores_negativos_sao_rejeitados(overrides: dict) -> None:
    with pytest.raises(ValueError):
        gate(**overrides)
