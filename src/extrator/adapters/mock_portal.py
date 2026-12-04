"""Adaptador do servidor HTML local de teste (T-07 / RF-03).

Fonte única acoplada nesta fase: ``mock_server`` em ``127.0.0.1:8765``.
O adaptador faz HTTP com timeout e retentativas, parsing por ``data-field`` /
``data-natural-key``, paginação por ``rel=next`` e normaliza os valores que
dependem do formato da fonte (modalidade, moeda e URL relativa).
"""

from __future__ import annotations

import time
import unicodedata
from collections.abc import Mapping
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from bs4.element import Tag

from ..errors import ParseError, SourceUnavailableError
from ..models import parse_brl_cents
from .base import PageResult

__all__ = ["FIELDS", "MockPortalAdapter"]

DEFAULT_SOURCE_ID = "mock-portal"
DEFAULT_BASE_URL = "http://127.0.0.1:8765"

FIELDS: tuple[str, ...] = (
    "natural_key",
    "titulo",
    "orgao",
    "modalidade",
    "data_publicacao",
    "data_encerramento",
    "valor_estimado",
    "situacao",
    "url_detalhe",
)

# Rótulos aceitos na fonte → valor do enum interno (§11).
_MODALIDADE_MAP = {
    "PREGAO_ELETRONICO": "PREGAO_ELETRONICO",
    "PREGAO ELETRONICO": "PREGAO_ELETRONICO",
    "PREGÃO ELETRÔNICO": "PREGAO_ELETRONICO",
    "PREGÃO ELETRÓNICO": "PREGAO_ELETRONICO",
    "CONCORRENCIA": "CONCORRENCIA",
    "CONCORRÊNCIA": "CONCORRENCIA",
    "DISPENSA": "DISPENSA",
    "INEXIGIBILIDADE": "INEXIGIBILIDADE",
}


def _label(value: str) -> str:
    """NFC + maiúsculas + espaços colapsados, para casar o mapa de rótulos."""

    text = unicodedata.normalize("NFC", value).strip().upper()
    return " ".join(text.split())


def _translate_modalidade(value: str) -> str:
    text = unicodedata.normalize("NFC", value).strip()
    return _MODALIDADE_MAP.get(_label(text), text)


class MockPortalAdapter:
    """Implementação de ``Adapter`` para o portal mock local."""

    def __init__(
        self,
        *,
        source_id: str = DEFAULT_SOURCE_ID,
        base_url: str = DEFAULT_BASE_URL,
        timeout_s: float = 10.0,
        max_retries: int = 2,
        retry_backoff_s: float = 0.5,
        session: requests.Session | None = None,
    ) -> None:
        if not source_id:
            raise ValueError("source_id não pode ser vazio")
        if not base_url:
            raise ValueError("base_url não pode ser vazia")
        if timeout_s <= 0:
            raise ValueError("timeout_s deve ser > 0")
        if max_retries < 0 or max_retries > 2:
            raise ValueError("max_retries deve estar entre 0 e 2 (3 tentativas)")
        if retry_backoff_s < 0:
            raise ValueError("retry_backoff_s deve ser >= 0")

        self.source_id = source_id
        self.base_url = base_url.rstrip("/")
        self.timeout_s = float(timeout_s)
        self.max_retries = int(max_retries)
        self.retry_backoff_s = float(retry_backoff_s)
        self._owns_session = session is None
        self._session = session or requests.Session()

    # -- ciclo de vida ------------------------------------------------------

    def close(self) -> None:
        if self._owns_session:
            self._session.close()

    def __enter__(self) -> "MockPortalAdapter":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- contrato do adaptador ---------------------------------------------

    def first_page(self) -> PageResult:
        return self.fetch_page(1)

    def fetch_page(
        self,
        page_number: int,
        *,
        extra_params: Mapping[str, str] | None = None,
    ) -> PageResult:
        """Busca uma página; ``extra_params`` existe só para injeção de falha.

        Até ``1 + max_retries`` tentativas em timeout/conexão/HTTP 5xx, com
        backoff exponencial (0,5 s e 1 s por padrão). HTTP 4xx não é repetido.
        """

        if page_number < 1:
            raise ValueError("page_number deve ser >= 1")

        url = f"{self.base_url}/editais"
        params: dict[str, str] = {"page": str(page_number)}
        if extra_params:
            params.update({str(k): str(v) for k, v in extra_params.items()})

        last_error: Exception | None = None
        attempts = self.max_retries + 1
        for attempt in range(attempts):
            try:
                response = self._session.get(
                    url, params=params, timeout=self.timeout_s
                )
            except (requests.Timeout, requests.ConnectionError) as exc:
                last_error = exc
                if attempt + 1 < attempts:
                    time.sleep(self.retry_backoff_s * (2**attempt))
                    continue
                break
            except requests.RequestException as exc:
                raise SourceUnavailableError(
                    f"falha ao buscar {url}: {exc}"
                ) from exc

            if response.status_code >= 500:
                last_error = SourceUnavailableError(
                    f"HTTP {response.status_code} ao buscar {url}"
                )
                if attempt + 1 < attempts:
                    time.sleep(self.retry_backoff_s * (2**attempt))
                    continue
                break
            if response.status_code >= 400:
                raise SourceUnavailableError(
                    f"HTTP {response.status_code} ao buscar {url}"
                )
            return self._parse_page(response, page_number)

        raise SourceUnavailableError(
            f"fonte indisponível após {attempts} tentativa(s): {url}"
        ) from last_error

    # -- parsing ------------------------------------------------------------

    def _parse_page(
        self, response: requests.Response, page_number: int
    ) -> PageResult:
        html = response.text
        if not html or not html.strip():
            raise ParseError(f"resposta vazia em {response.url}")

        # Página truncada (falha de parsing) não tem fechamento da tabela.
        lowered = html.lower()
        if "</table>" not in lowered or "</html>" not in lowered:
            raise ParseError(f"HTML truncado em {response.url}")

        soup = BeautifulSoup(html, "html.parser")
        table = soup.find("table", id="editais")
        if table is None:
            raise ParseError(f"tabela #editais ausente em {response.url}")
        tbody = table.find("tbody")
        if tbody is None:
            raise ParseError(f"tbody ausente em {response.url}")

        total_pages = self._parse_total_pages(table, response.url)
        has_next = soup.select_one('a[rel~="next"]') is not None

        items = [self._parse_row(row) for row in tbody.find_all("tr")]

        return PageResult(
            page_number=page_number,
            url=str(response.url),
            http_status=response.status_code,
            items=items,
            has_next=has_next,
            total_pages=total_pages,
        )

    @staticmethod
    def _parse_total_pages(table: Tag, url: str) -> int | None:
        raw = table.get("data-total-pages")
        if raw is None:
            return None
        try:
            total = int(str(raw).strip())
        except ValueError as exc:
            raise ParseError(f"data-total-pages inválido em {url}: {raw!r}") from exc
        if total < 0:
            raise ParseError(f"data-total-pages negativo em {url}: {total}")
        return total

    def _parse_row(self, row: Tag) -> dict[str, object]:
        cells: dict[str, str] = {}
        for cell in row.find_all("td"):
            field = cell.get("data-field")
            if field in FIELDS:
                cells[str(field)] = cell.get_text(" ", strip=True)

        attribute_key = (row.get("data-natural-key") or "").strip()
        natural_key = attribute_key or cells.get("natural_key", "").strip()

        item: dict[str, object] = {}
        if natural_key:
            item["natural_key"] = natural_key

        if "titulo" in cells:
            item["titulo"] = cells["titulo"]
        if "orgao" in cells:
            item["orgao"] = cells["orgao"]
        if "modalidade" in cells:
            item["modalidade"] = _translate_modalidade(cells["modalidade"])
        if "data_publicacao" in cells:
            item["data_publicacao"] = cells["data_publicacao"]
        if "data_encerramento" in cells:
            item["data_encerramento"] = cells["data_encerramento"] or None
        if "situacao" in cells:
            item["situacao"] = cells["situacao"]
        if "valor_estimado" in cells:
            raw_value = cells["valor_estimado"]
            try:
                item["valor_estimado_cents"] = parse_brl_cents(raw_value)
            except ValueError:
                # Mantém o texto cru para a ingestão classificar como
                # VALUE_PARSE_ERROR sem derrubar os demais registros.
                item["valor_estimado_cents"] = raw_value
        if "url_detalhe" in cells:
            item["url_detalhe"] = self._absolute_url(cells["url_detalhe"])

        return item

    def _absolute_url(self, raw: str) -> str | None:
        value = raw.strip()
        if not value:
            return None
        if value.lower().startswith(("http://", "https://")):
            return value
        return urljoin(f"{self.base_url}/", value)
