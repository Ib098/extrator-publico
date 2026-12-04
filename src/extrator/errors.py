"""Exceções de domínio compartilhadas pelo motor (arquitetura §8)."""

from __future__ import annotations

from .config import ConfigError

__all__ = [
    "ConfigError",
    "GateError",
    "LockHeldError",
    "ParseError",
    "SourceUnavailableError",
]


class SourceUnavailableError(Exception):
    """Fonte indisponível: falha de rede, timeout ou HTTP após retentativas."""


class ParseError(Exception):
    """HTML fora do contrato: tabela ausente, truncado ou paginação inválida."""


class GateError(Exception):
    """Gate de remoções usado de forma indevida."""


class LockHeldError(Exception):
    """Outra execução já detém o lock exclusivo do extrator."""
