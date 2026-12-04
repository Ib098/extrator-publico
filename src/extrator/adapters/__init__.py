"""Registro de adaptadores disponíveis (Adapter Pattern, RF-10).

Adicionar uma fonte é criar uma classe e uma entrada em ``ADAPTERS``; o motor
não conhece nenhum adaptador concreto.
"""

from __future__ import annotations

from .base import Adapter, PageResult
from .mock_portal import MockPortalAdapter
from ..errors import ConfigError

__all__ = ["ADAPTERS", "Adapter", "PageResult", "get_adapter"]

ADAPTERS: dict[str, type[MockPortalAdapter]] = {
    "mock-portal": MockPortalAdapter,
}


def get_adapter(name: str, **kwargs: object) -> Adapter:
    """Instancia o adaptador registrado por ``name``."""

    try:
        adapter_cls = ADAPTERS[name]
    except KeyError as exc:
        raise ConfigError(
            f"adaptador desconhecido: {name!r}; disponíveis: {sorted(ADAPTERS)}"
        ) from exc
    return adapter_cls(**kwargs)  # type: ignore[arg-type]
