"""Contrato do adaptador de fonte (arquitetura §8).

O adaptador só conhece HTTP e parsing: não importa ``db`` nem ``engine`` e
devolve dicionários crus para a validação Pydantic no motor.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ..errors import ParseError, SourceUnavailableError

__all__ = ["Adapter", "PageResult", "ParseError", "SourceUnavailableError"]


@dataclass(frozen=True, slots=True)
class PageResult:
    """Resultado de uma página, ainda sem validação de esquema."""

    page_number: int
    url: str
    http_status: int
    items: list[dict]
    has_next: bool
    total_pages: int | None


class Adapter(Protocol):
    """Interface mínima que toda fonte deve cumprir."""

    source_id: str

    def fetch_page(self, page_number: int) -> PageResult: ...

    def first_page(self) -> PageResult: ...
