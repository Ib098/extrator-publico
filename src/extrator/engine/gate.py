"""Avaliador puro do gate de remoções (T-10).

Implementa as condições G1–G9 de ``docs/02-ARQUITETURA.md`` §6.2 sem banco,
sem rede e sem efeitos colaterais. A saída é determinística: os motivos saem
sempre na ordem canônica de ``GATE_REASONS``.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

__all__ = [
    "GATE_REASONS",
    "GateDecision",
    "evaluate_gate",
]

# Ordem normativa dos motivos (arquitetura §6.2 + proteção de proporção).
GATE_REASONS: tuple[str, ...] = (
    "PAGINATION_NOT_TERMINATED",
    "PAGE_COUNT_MISMATCH",
    "HTTP_ERROR",
    "PARSE_ERROR",
    "VALIDATION_REJECTIONS",
    "DUPLICATE_KEYS",
    "EMPTY_BATCH",
    "RUN_ABORTED",
    "REMOVAL_RATIO_EXCEEDED",
)

_KNOWN_PAGE_STATUSES = frozenset({"ok", "empty", "http_error", "parse_error"})


@dataclass(frozen=True, slots=True)
class GateDecision:
    """Resultado imutável do gate: aberto somente com ``reasons`` vazio."""

    ok: bool
    reasons: list[str]

    def __bool__(self) -> bool:  # pragma: no cover - conveniência
        return self.ok


def _non_negative(name: str, value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} deve ser inteiro >= 0")
    return value


def evaluate_gate(
    *,
    pagination_terminated: bool,
    pages_fetched: int,
    pages_expected: int | None = None,
    page_statuses: Iterable[str] = (),
    items_rejected: int = 0,
    duplicate_keys: int = 0,
    items_valid: int = 0,
    run_completed: bool = True,
    min_items_for_removal: int = 1,
    removal_max_ratio: float = 1.0,
    items_removed_candidate: int = 0,
    items_active: int = 0,
) -> GateDecision:
    """Avalia G1–G9 e devolve ``GateDecision(ok, reasons)``.

    Parâmetros
    ----------
    pagination_terminated: bool
        G1 — a última página não tinha ``rel=next``.
    pages_fetched / pages_expected:
        G2 — ``pages_expected`` ``None`` significa "fonte não informa" e a
        comparação é dispensada (G1 continua obrigatória).
    page_statuses:
        Status de ``run_page`` conforme o schema (``ok``, ``empty``,
        ``http_error``, ``parse_error``); status desconhecido é erro de uso.
    items_rejected / duplicate_keys:
        G6 e G7 — rejeições Pydantic e chaves naturais duplicadas no lote.
    items_valid / min_items_for_removal:
        G8 — lote mínimo para autorizar remoções (padrão 1).
    run_completed:
        G9 — a run terminou como ``completed``.
    removal_max_ratio:
        Proteção opcional; ``1.0`` desliga. Fecha se a fração de candidatos a
        remoção sobre os ativos ultrapassar o limite.
    """

    _non_negative("pages_fetched", pages_fetched)
    _non_negative("items_rejected", items_rejected)
    _non_negative("duplicate_keys", duplicate_keys)
    _non_negative("items_valid", items_valid)
    _non_negative("min_items_for_removal", min_items_for_removal)
    _non_negative("items_removed_candidate", items_removed_candidate)
    _non_negative("items_active", items_active)
    if pages_expected is not None:
        _non_negative("pages_expected", pages_expected)
    if not 0.0 <= float(removal_max_ratio) <= 1.0:
        raise ValueError("removal_max_ratio deve estar entre 0.0 e 1.0")

    statuses = list(page_statuses)
    unknown = set(statuses) - _KNOWN_PAGE_STATUSES
    if unknown:
        raise ValueError(f"status de página desconhecido: {sorted(unknown)}")

    reasons: list[str] = []

    # G1
    if not pagination_terminated:
        reasons.append("PAGINATION_NOT_TERMINATED")
    # G2
    if pages_expected is not None and pages_fetched != pages_expected:
        reasons.append("PAGE_COUNT_MISMATCH")
    # G3/G4
    if any(status == "http_error" for status in statuses):
        reasons.append("HTTP_ERROR")
    # G3/G5
    if any(status == "parse_error" for status in statuses):
        reasons.append("PARSE_ERROR")
    # G6
    if items_rejected != 0:
        reasons.append("VALIDATION_REJECTIONS")
    # G7
    if duplicate_keys != 0:
        reasons.append("DUPLICATE_KEYS")
    # G8
    if items_valid < min_items_for_removal:
        reasons.append("EMPTY_BATCH")
    # G9
    if not run_completed:
        reasons.append("RUN_ABORTED")
    # Proteção opcional de proporção (fração de removidos sobre ativos).
    if removal_max_ratio < 1.0 and items_removed_candidate > 0:
        denominator = max(items_active, items_removed_candidate)
        ratio = items_removed_candidate / denominator
        if ratio > removal_max_ratio:
            reasons.append("REMOVAL_RATIO_EXCEEDED")

    return GateDecision(ok=not reasons, reasons=reasons)
