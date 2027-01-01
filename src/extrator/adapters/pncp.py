"""Adaptador para a API pública de consultas do PNCP (T-19 / RF-03).

Consome ``GET /api/consulta/v1/contratacoes/publicacao`` com paginação por
``pagina`` / ``tamanhoPagina`` (respostas com ``numeroPagina``, ``totalPaginas``
e ``paginasRestantes`` ou ``temProxima``), rate limiting conservador, timeout e
retentativas com backoff exponencial.
"""

from __future__ import annotations

import re
import time
import unicodedata
from collections.abc import Mapping
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any
from urllib.parse import urljoin

import requests

from ..errors import ParseError, SourceUnavailableError
from ..models import parse_brl_cents
from .base import PageResult

__all__ = ["DEFAULT_BASE_URL", "DEFAULT_HEADERS", "DEFAULT_SOURCE_ID", "PNCPAdapter"]

DEFAULT_SOURCE_ID = "pncp"
DEFAULT_BASE_URL = "https://pncp.gov.br/api/consulta/v1"
DEFAULT_PAGE_SIZE = 50
DEFAULT_RATE_LIMIT_RPS = 1.0
DEFAULT_LOOKBACK_DAYS = 7
DEFAULT_CODIGO_MODALIDADE = "6"  # Pregão - Eletrônico (obrigatório na API real do PNCP)
_MAX_TITULO_LEN = 300

_VALID_UFS: frozenset[str] = frozenset(
    {
        "AC", "AL", "AM", "AP", "BA", "CE", "DF", "ES", "GO",
        "MA", "MG", "MS", "MT", "PA", "PB", "PE", "PI", "PR",
        "RJ", "RN", "RO", "RR", "RS", "SC", "SE", "SP", "TO",
    }
)

DEFAULT_HEADERS: dict[str, str] = {
    "User-Agent": "extrator-publico/0.1.0 (+https://github.com/extrator-publico/extrator-publico)",
    "Accept": "application/json",
    "Accept-Encoding": "gzip, deflate",
}

_MODALIDADE_SEP_RE = re.compile(r"[\s\-–—_]+")

_MODALIDADE_MAP: dict[str, str] = {
    "PREGAO ELETRONICO": "PREGAO_ELETRONICO",
    "PREGAO PRESENCIAL": "PREGAO_ELETRONICO",
    "PREGAO": "PREGAO_ELETRONICO",
    "CONCORRENCIA": "CONCORRENCIA",
    "CONCORRENCIA ELETRONICA": "CONCORRENCIA",
    "CONCORRENCIA PRESENCIAL": "CONCORRENCIA",
    "DISPENSA": "DISPENSA",
    "DISPENSA DE LICITACAO": "DISPENSA",
    "INEXIGIBILIDADE": "INEXIGIBILIDADE",
    "INEXIGIBILIDADE DE LICITACAO": "INEXIGIBILIDADE",
}


def _label(value: str) -> str:
    """Normaliza rótulo removendo acentos, hífens/underscores e caixa."""

    decomposed = unicodedata.normalize("NFD", value)
    without_accents = "".join(
        ch for ch in decomposed if unicodedata.category(ch) != "Mn"
    )
    cleaned = _MODALIDADE_SEP_RE.sub(" ", without_accents).strip().upper()
    return cleaned


def _translate_modalidade_pncp(value: str) -> str:
    text = unicodedata.normalize("NFC", value).strip()
    return _MODALIDADE_MAP.get(_label(text), text)


def _parse_pncp_date(value: Any) -> str | None:
    """Converte datas ``AAAAMMDD`` ou ISO (``YYYY-MM-DD...``) para ``YYYY-MM-DD``."""

    if value is None:
        return None
    if not isinstance(value, str):
        return str(value)
    text = value.strip()
    if not text:
        return None
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    return text


def _format_pncp_query_date(value: str) -> str:
    """Formata data ``YYYY-MM-DD`` ou ``AAAAMMDD`` para ``AAAAMMDD`` (API real PNCP)."""

    text = value.strip()
    if len(text) == 8 and text.isdigit():
        return text
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        compact = f"{text[:4]}{text[5:7]}{text[8:10]}"
        if compact.isdigit():
            return compact
    return text


def _extract_uf(raw: Mapping[str, Any]) -> str | None:
    """Extrai e valida a sigla UF de ``unidadeOrgao.ufSigla`` ou ``unidadeOrgao.uf``."""

    unidade = raw.get("unidadeOrgao")
    if isinstance(unidade, Mapping):
        candidate = unidade.get("ufSigla") or unidade.get("uf")
        if isinstance(candidate, str):
            sigla = candidate.strip().upper()
            if sigla in _VALID_UFS:
                return sigla
    return None


def _truncate_titulo(text: str) -> str:
    """Preserva textos <= 300 chars e trunca de forma segura textos maiores."""

    if len(text) <= _MAX_TITULO_LEN:
        return text
    return text[: _MAX_TITULO_LEN - 1].rstrip() + "…"


def _parse_pncp_cents(value: Any) -> int | str | None:
    """Converte ``valorTotalEstimado`` (float/int/str/None) em centavos inteiros."""

    if value is None:
        return None
    if isinstance(value, bool):
        return value  # Pydantic rejeita booleano como int estrito.
    if isinstance(value, (int, float)):
        try:
            amount = Decimal(str(value))
        except InvalidOperation:
            return str(value)
        return int((amount * 100).to_integral_value(rounding=ROUND_HALF_UP))
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            return parse_brl_cents(stripped)
        except ValueError:
            return stripped
    return value


def _retry_after_seconds(response: requests.Response) -> float | None:
    raw = response.headers.get("Retry-After")
    if raw is None:
        return None
    try:
        seconds = float(str(raw).strip())
    except ValueError:
        return None
    return max(0.0, seconds)


class PNCPAdapter:
    """Implementação de ``Adapter`` para a API pública de consultas do PNCP."""

    def __init__(
        self,
        *,
        source_id: str = DEFAULT_SOURCE_ID,
        base_url: str = DEFAULT_BASE_URL,
        timeout_s: float = 30.0,
        max_retries: int = 2,
        retry_backoff_s: float = 0.5,
        rate_limit_rps: float = DEFAULT_RATE_LIMIT_RPS,
        page_size: int = DEFAULT_PAGE_SIZE,
        data_inicial: str | None = None,
        data_final: str | None = None,
        uf: str | None = None,
        codigo_modalidade: int | str | None = None,
        orgao_entidade: str | None = None,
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
        if rate_limit_rps < 0:
            raise ValueError("rate_limit_rps deve ser >= 0")
        if page_size < 1 or page_size > 50:
            raise ValueError("page_size deve estar entre 1 e 50")

        self.source_id = source_id
        self.base_url = base_url.rstrip("/")
        self.timeout_s = float(timeout_s)
        self.max_retries = int(max_retries)
        self.retry_backoff_s = float(retry_backoff_s)
        self.rate_limit_rps = float(rate_limit_rps)
        self.page_size = int(page_size)

        today = date.today()
        self.data_final = data_final or today.isoformat()
        self.data_inicial = data_inicial or (
            today - timedelta(days=DEFAULT_LOOKBACK_DAYS)
        ).isoformat()
        self.uf = uf.strip().upper() if uf and uf.strip() else None
        if codigo_modalidade is None:
            self.codigo_modalidade: str | None = DEFAULT_CODIGO_MODALIDADE
        else:
            cleaned = str(codigo_modalidade).strip()
            self.codigo_modalidade = cleaned or None
        self.orgao_entidade = (
            orgao_entidade.strip() if orgao_entidade and orgao_entidade.strip() else None
        )

        self._owns_session = session is None
        self._session = session or requests.Session()
        self._last_request_ts: float | None = None

    # -- ciclo de vida ------------------------------------------------------

    def close(self) -> None:
        if self._owns_session:
            self._session.close()

    def __enter__(self) -> PNCPAdapter:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- contrato do adaptador ---------------------------------------------

    def first_page(self) -> PageResult:
        return self.fetch_page(1)

    def fetch_page(self, page_number: int) -> PageResult:
        """Busca uma página do endpoint ``/api/consulta/v1/contratacoes/publicacao``."""

        if page_number < 1:
            raise ValueError("page_number deve ser >= 1")

        url = self._build_endpoint_url()
        params = self._build_params(page_number)

        last_error: Exception | None = None
        attempts = self.max_retries + 1
        for attempt in range(attempts):
            self._wait_rate_limit()
            try:
                response = self._session.get(
                    url,
                    params=params,
                    headers=DEFAULT_HEADERS,
                    timeout=self.timeout_s,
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
            finally:
                self._last_request_ts = time.monotonic()

            if response.status_code == 404:
                return PageResult(
                    page_number=page_number,
                    url=str(response.url),
                    http_status=404,
                    items=[],
                    has_next=False,
                    total_pages=max(0, page_number - 1),
                )

            if response.status_code == 429:
                last_error = SourceUnavailableError(
                    f"HTTP 429 (rate limit) ao buscar {url}"
                )
                if attempt + 1 < attempts:
                    retry_after = _retry_after_seconds(response)
                    wait_s = (
                        retry_after
                        if retry_after is not None
                        else max(1.0, self.retry_backoff_s * (2 ** (attempt + 1)))
                    )
                    time.sleep(wait_s)
                    continue
                break

            if response.status_code >= 500:
                last_error = SourceUnavailableError(
                    f"HTTP {response.status_code} ao buscar {url}"
                )
                if attempt + 1 < attempts:
                    retry_after = (
                        _retry_after_seconds(response)
                        if response.status_code == 503
                        else None
                    )
                    wait_s = (
                        retry_after
                        if retry_after is not None
                        else self.retry_backoff_s * (2**attempt)
                    )
                    time.sleep(wait_s)
                    continue
                break

            if response.status_code >= 400:
                raise SourceUnavailableError(
                    f"HTTP {response.status_code} ao buscar {url}"
                )

            return self._parse_response(response, page_number)

        raise SourceUnavailableError(
            f"fonte indisponível após {attempts} tentativa(s): {url}"
        ) from last_error

    # -- helpers internos ---------------------------------------------------

    def _build_endpoint_url(self) -> str:
        if self.base_url.endswith("/api/consulta/v1"):
            return f"{self.base_url}/contratacoes/publicacao"
        return f"{self.base_url}/api/consulta/v1/contratacoes/publicacao"

    def _build_params(self, page_number: int) -> dict[str, str]:
        params: dict[str, str] = {
            "dataInicial": _format_pncp_query_date(self.data_inicial),
            "dataFinal": _format_pncp_query_date(self.data_final),
            "pagina": str(page_number),
            "tamanhoPagina": str(self.page_size),
        }
        if self.uf:
            params["uf"] = self.uf
        if self.codigo_modalidade:
            params["codigoModalidadeContratacao"] = self.codigo_modalidade
        if self.orgao_entidade:
            params["orgaoEntidade"] = self.orgao_entidade
        return params

    def _wait_rate_limit(self) -> None:
        if self.rate_limit_rps <= 0 or self._last_request_ts is None:
            return
        min_interval = 1.0 / self.rate_limit_rps
        elapsed = time.monotonic() - self._last_request_ts
        if elapsed < min_interval:
            time.sleep(min_interval - elapsed)

    def _parse_response(
        self, response: requests.Response, page_number: int
    ) -> PageResult:
        try:
            payload = response.json()
        except ValueError as exc:
            raise ParseError(f"JSON inválido em {response.url}: {exc}") from exc

        if not isinstance(payload, Mapping):
            raise ParseError(f"resposta JSON inesperada em {response.url}")

        raw_items = payload.get("data")
        if not isinstance(raw_items, list):
            raise ParseError(f"campo 'data' ausente ou inválido em {response.url}")

        paginacao = payload.get("paginacao")
        if paginacao is None:
            # API real do PNCP expõe totalPaginas/paginasRestantes na raiz do JSON.
            paginacao = payload
        elif not isinstance(paginacao, Mapping):
            raise ParseError(f"campo 'paginacao' inválido em {response.url}")

        total_pages = self._parse_total_pages(paginacao, str(response.url))
        has_next = self._parse_has_next(paginacao, page_number, total_pages)

        items = [self._parse_item(entry) for entry in raw_items]
        return PageResult(
            page_number=page_number,
            url=str(response.url),
            http_status=response.status_code,
            items=items,
            has_next=has_next,
            total_pages=total_pages,
        )

    @staticmethod
    def _parse_total_pages(paginacao: Mapping[str, Any], url: str) -> int | None:
        raw = paginacao.get("totalPaginas")
        if raw is None:
            return None
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise ParseError(f"totalPaginas inválido em {url}: {raw!r}")
        if raw < 0:
            raise ParseError(f"totalPaginas negativo em {url}: {raw}")
        return raw

    @staticmethod
    def _parse_has_next(
        paginacao: Mapping[str, Any], page_number: int, total_pages: int | None
    ) -> bool:
        if paginacao.get("paginasRestantes") is not None:
            return int(paginacao["paginasRestantes"]) > 0
        if paginacao.get("temProxima") is not None:
            return bool(paginacao["temProxima"])
        if total_pages is not None:
            return page_number < total_pages
        return False

    def _parse_item(self, raw: Any) -> dict[str, object]:
        if not isinstance(raw, Mapping):
            raise ParseError("item da lista 'data' não é um objeto JSON")

        item: dict[str, object] = {}

        natural_key = raw.get("numeroControlePNCP")
        if isinstance(natural_key, str) and natural_key.strip():
            item["natural_key"] = natural_key.strip()
        elif natural_key is not None and not isinstance(natural_key, str):
            item["natural_key"] = str(natural_key)

        objeto = raw.get("objetoCompra")
        if objeto is not None and str(objeto).strip():
            item["titulo"] = _truncate_titulo(str(objeto).strip())

        orgao_entidade = raw.get("orgaoEntidade")
        if isinstance(orgao_entidade, Mapping):
            razao = orgao_entidade.get("razaoSocial")
            if razao is not None and str(razao).strip():
                item["orgao"] = str(razao).strip()

        modalidade = raw.get("modalidadeNome")
        if modalidade is not None and str(modalidade).strip():
            item["modalidade"] = _translate_modalidade_pncp(str(modalidade))

        data_pub = _parse_pncp_date(raw.get("dataPublicacaoPncp"))
        if data_pub is not None:
            item["data_publicacao"] = data_pub

        item["data_encerramento"] = _parse_pncp_date(
            raw.get("dataEncerramentoProposta")
        )
        item["valor_estimado_cents"] = _parse_pncp_cents(raw.get("valorTotalEstimado"))

        situacao = raw.get("situacaoCompraNome")
        if situacao is not None and str(situacao).strip():
            item["situacao"] = str(situacao).strip()

        raw_url = raw.get("linkProcessoEletronico") or raw.get("linkSistemaOrigem")
        item["url_detalhe"] = (
            self._absolute_url(str(raw_url)) if raw_url is not None else None
        )

        uf = _extract_uf(raw)
        if uf is not None:
            item["uf"] = uf

        return item

    def _absolute_url(self, raw: str) -> str | None:
        value = raw.strip()
        if not value:
            return None
        if value.lower().startswith(("http://", "https://")):
            return value
        return urljoin(f"{self.base_url}/", value)
