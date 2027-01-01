"""Modelo de registro de edital e normalização de valores (T-05).

Contrato normativo: ``docs/02-ARQUITETURA.md`` §5.2 (payload canônico) e §11
(modelo Pydantic). Este módulo não conhece HTTP, banco nem o motor: apenas
valida e normaliza o dicionário cru entregue pelos adaptadores.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from enum import Enum
from typing import Any
from urllib.parse import urldefrag

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

__all__ = [
    "EditalRecord",
    "Modalidade",
    "normalize_text",
    "parse_brl_cents",
]

# Espaços Unicode (inclui NBSP) colapsados para um único espaço ASCII.
_WHITESPACE_RE = re.compile(r"\s+")
# Formato monetário brasileiro: R$ 1.234,56 (aceita também 1234.56).
_CURRENCY_RE = re.compile(r"(?i)r\$")
_NUMBER_RE = re.compile(r"^[+-]?\d[\d.,]*$")

NATURAL_KEY_PATTERN = r"^[A-Z0-9][A-Z0-9._/-]{2,63}$"


def normalize_text(value: str) -> str:
    """Normaliza texto: Unicode NFC, ``strip`` e espaços internos colapsados.

    A mesma regra vale para todos os campos textuais do payload canônico
    (§5.2), de modo que variações invisíveis de HTML não mudem o hash.
    """
    if not isinstance(value, str):
        raise TypeError(f"texto esperado, recebido {type(value).__name__}")
    return _WHITESPACE_RE.sub(" ", unicodedata.normalize("NFC", value).strip())


def parse_brl_cents(value: str | int | None) -> int | None:
    """Converte valor monetário em centavos inteiros.

    Exemplos: ``"R$ 1.234,56"`` → ``123456``; ``"R$ 1.500,00"`` → ``150000``;
    ``None`` ou string vazia → ``None``. A conversão fica fora do adaptador
    (§5.2), que apenas entrega o texto bruto da célula.

    Levanta ``ValueError`` para valor não numérico ou com mais de duas casas
    decimais, permitindo que a ingestão registre ``VALUE_PARSE_ERROR``.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("valor monetário booleano não é aceito")
    if isinstance(value, int):
        return value
    if not isinstance(value, str):
        raise ValueError(
            f"valor monetário deve ser texto ou inteiro, recebido {type(value).__name__}"
        )

    text = normalize_text(value)
    if not text:
        return None

    text = _CURRENCY_RE.sub("", text)
    text = _WHITESPACE_RE.sub("", text)
    if not text:
        raise ValueError("valor monetário vazio após remover o símbolo da moeda")
    if not _NUMBER_RE.match(text):
        raise ValueError(f"valor monetário inválido: {value!r}")

    sign = ""
    if text[0] in "+-":
        sign, text = text[0], text[1:]

    decimal_sep: str | None
    if "," in text and "." in text:
        # O último separador é o decimal; o outro é o de milhar.
        decimal_sep = "," if text.rfind(",") > text.rfind(".") else "."
    elif "," in text:
        decimal_sep = ","
    elif "." in text:
        if text.count(".") > 1:
            decimal_sep = None
        else:
            last_group = text.rsplit(".", 1)[1]
            decimal_sep = "." if len(last_group) in (1, 2) else None
    else:
        decimal_sep = None

    if decimal_sep is None:
        integer_part, fraction_part = text.replace(".", "").replace(",", ""), ""
    else:
        thousands_sep = "," if decimal_sep == "." else "."
        integer_part, fraction_part = text.rsplit(decimal_sep, 1)
        integer_part = integer_part.replace(thousands_sep, "")
        fraction_part = fraction_part.replace(thousands_sep, "")

    if not integer_part.isdigit() or (fraction_part and not fraction_part.isdigit()):
        raise ValueError(f"valor monetário inválido: {value!r}")
    if len(fraction_part) > 2:
        raise ValueError(
            f"valor monetário com mais de duas casas decimais: {value!r}"
        )

    try:
        amount = Decimal(f"{integer_part or '0'}.{fraction_part or '0'}")
    except InvalidOperation as exc:  # pragma: no cover - protegido pelo regex
        raise ValueError(f"valor monetário inválido: {value!r}") from exc

    if sign == "-":
        amount = -amount
    cents = (amount * 100).to_integral_value(rounding=ROUND_HALF_UP)
    return int(cents)


class Modalidade(str, Enum):
    """Enum interno de modalidade (§11); o adaptador traduz o rótulo da fonte."""

    PREGAO_ELETRONICO = "PREGAO_ELETRONICO"
    CONCORRENCIA = "CONCORRENCIA"
    DISPENSA = "DISPENSA"
    INEXIGIBILIDADE = "INEXIGIBILIDADE"


class EditalRecord(BaseModel):
    """Registro validado de um edital (contrato §11).

    ``extra="forbid"`` rejeita campos fora do contrato; ``strict=True`` impede
    coerções silenciosas de tipo. Strings são normalizadas (NFC + espaços) e
    datas ISO são convertidas para ``date`` explicitamente.
    """

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        strict=True,
    )

    natural_key: str = Field(pattern=NATURAL_KEY_PATTERN)
    titulo: str = Field(min_length=3, max_length=300)
    orgao: str = Field(min_length=2, max_length=200)
    modalidade: Modalidade
    data_publicacao: date
    data_encerramento: date | None
    valor_estimado_cents: int | None = Field(ge=0)
    situacao: str = Field(min_length=2, max_length=40)
    url_detalhe: HttpUrl | None
    uf: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")

    @field_validator("natural_key", "titulo", "orgao", "situacao", mode="before")
    @classmethod
    def _normalize_text_fields(cls, value: Any) -> Any:
        if value is None:
            return value
        if isinstance(value, str):
            return normalize_text(value)
        return value

    @field_validator("modalidade", mode="before")
    @classmethod
    def _parse_modalidade(cls, value: Any) -> Any:
        if isinstance(value, Modalidade) or value is None:
            return value
        if isinstance(value, str):
            label = normalize_text(value)
            try:
                return Modalidade[label]
            except KeyError as exc:
                raise ValueError(
                    f"modalidade inválida: {value!r}; esperado um de "
                    f"{', '.join(item.value for item in Modalidade)}"
                ) from exc
        return value

    @field_validator("data_publicacao", "data_encerramento", mode="before")
    @classmethod
    def _parse_iso_date(cls, value: Any) -> Any:
        if value is None or isinstance(value, date):
            return value
        if not isinstance(value, str):
            return value
        text = normalize_text(value)
        try:
            parsed = date.fromisoformat(text)
        except ValueError as exc:
            raise ValueError(
                f"data inválida: {value!r}; esperado o formato YYYY-MM-DD"
            ) from exc
        if parsed.isoformat() != text:
            raise ValueError(
                f"data inválida: {value!r}; esperado o formato YYYY-MM-DD"
            )
        return parsed

    @field_validator("uf", mode="before")
    @classmethod
    def _normalize_uf(cls, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str):
            text = normalize_text(value).upper()
            return text or None
        return value

    @field_validator("url_detalhe", mode="before")
    @classmethod
    def _normalize_url(cls, value: Any) -> Any:
        if value is None:
            return None
        if not isinstance(value, str):
            # HttpUrl é um alias Annotated e não permite isinstance; objetos
            # Url já validados são convertidos para texto.
            value = str(value)
        # URL absoluta sem fragmento (§5.2, item 4).
        return urldefrag(normalize_text(value))[0]
