# Especificação Contratual do Adaptador `pncp`

**Projeto:** extrator-publico — Fase 2
**Base:** `docs/01-PRD.md`, `docs/02-ARQUITETURA.md`, `docs/schema.sql`
**Status:** Proposta para validação do CTO antes de iniciar implementação

---

## 1. Visão Geral

O adaptador `pncp` consumirá a **API pública de consultas do PNCP** (Portal Nacional de Contratações Públicas) para extrair editais/contratações públicas, mapeando os campos para o mesmo `EditalRecord` da Fase 1 e persistindo no SQLite WAL sem alterar o núcleo do motor (Adapter Pattern, RF-10).

- **Fonte:** API REST pública, sem autenticação (aberta)
- **Protocolo:** HTTPS, JSON
- **Base URL:** `https://pncp.gov.br/api/consulta/v1`
- **Paginação:** Offset/limit (`pagina` + `tamanhoPagina`)
- **Filtros principais:** `dataInicial`, `dataFinal`, `uf`, `codigoModalidade`, `orgaoEntidade`

---

## 2. Endpoints da API PNCP

### 2.1 Endpoint Principal — Consulta por Publicação

```
GET https://pncp.gov.br/api/consulta/v1/contratacoes/publicacao
```

**Parâmetros de consulta obrigatórios:**
| Parâmetro | Tipo | Descrição | Exemplo |
|---|---|---|---|
| `dataInicial` | string (YYYY-MM-DD) | Data inicial da publicação | `2024-01-01` |
| `dataFinal` | string (YYYY-MM-DD) | Data final da publicação | `2024-01-31` |

**Parâmetros opcionais:**
| Parâmetro | Tipo | Default | Descrição |
|---|---|---|---|
| `pagina` | integer ≥ 1 | `1` | Número da página (1-indexed) |
| `tamanhoPagina` | integer 1–50 | `10` | Itens por página (máx. 50) |
| `uf` | string (2 chars) | — | Sigla da UF (ex.: `SP`, `RJ`) |
| `codigoModalidade` | integer | — | Código da modalidade (1=Pregão Eletrônico, 2=Concorrência, 3=Dispensa, 4=Inexigibilidade, etc.) |
| `orgaoEntidade` | string | — | CNPJ do órgão (somente números) |
| `valorMinimo` | number | — | Valor mínimo estimado |
| `valorMaximo` | number | — | Valor máximo estimado |

**Resposta de sucesso (200):**
```json
{
  "data": [
    {
      "numeroControlePNCP": "12345678901234567890",
      "anoCompra": 2024,
      "sequencialCompra": 1,
      "objetoCompra": "Aquisição de equipamentos de informática",
      "orgaoEntidade": {
        "cnpj": "12345678000190",
        "razaoSocial": "Secretaria de Educação",
        "poder": "EXECUTIVO",
        "esfera": "ESTADUAL"
      },
      "modalidadeId": 1,
      "modalidadeNome": "Pregão Eletrônico",
      "modoDisputaId": 1,
      "modoDisputaNome": "Aberto",
      "valorTotalEstimado": 150000.00,
      "valorTotalHomologado": null,
      "dataPublicacaoPncp": "2024-01-15T10:30:00",
      "dataAberturaProposta": "2024-01-20T09:00:00",
      "dataEncerramentoProposta": "2024-01-25T17:00:00",
      "situacaoCompraId": 1,
      "situacaoCompraNome": "Publicado",
      "informacaoComplementar": "Entrega em 30 dias",
      "linkSistemaOrigem": "https://www.comprasnet.gov.br/...",
      "linkProcessoEletronico": "https://www.pncp.gov.br/...",
      "unidadeOrgao": {
        "uf": "SP",
        "municipio": "São Paulo",
        "codigoIbge": "3550308"
      },
      "usuarioNome": "João Silva",
      "amparoLegal": { "id": 1, "nome": "Lei 14.133/2021" }
    }
  ],
  "paginacao": {
    "paginaAtual": 1,
    "tamanhoPagina": 10,
    "totalPaginas": 5,
    "totalRegistros": 47,
    "temProxima": true,
    "temAnterior": false
  }
}
```

### 2.2 Endpoint Alternativo — Consulta Geral (sem filtro de data obrigatório)

```
GET https://pncp.gov.br/api/consulta/v1/contratacoes
```

Aceita os mesmos parâmetros de paginação e filtros, mas `dataInicial`/`dataFinal` são opcionais. **Recomenda-se usar o endpoint de publicação** para extrações incrementais por janela de datas.

### 2.3 Detalhe de Contratação (opcional, para enriquecimento)

```
GET https://pncp.gov.br/api/consulta/v1/contratacoes/{numeroControlePNCP}
```

Retorna objeto único com todos os campos + itens, anexos, etc. **Fora de escopo do MVP** — o adaptador usará apenas a listagem paginada.

---

## 3. Mapeamento PNCP → `EditalRecord`

| `EditalRecord` (modelo interno) | Origem PNCP (JSON) | Transformação |
|---|---|---|
| `natural_key` | `numeroControlePNCP` | String direta (chave natural única do PNCP) |
| `titulo` | `objetoCompra` | `normalize_text()` |
| `orgao` | `orgaoEntidade.razaoSocial` | `normalize_text()` |
| `modalidade` | `modalidadeNome` | `_translate_modalidade_pncp()` → enum `Modalidade` |
| `data_publicacao` | `dataPublicacaoPncp` | Parse ISO → `date` (parte da data apenas) |
| `data_encerramento` | `dataEncerramentoProposta` | Parse ISO → `date` ou `None` |
| `valor_estimado_cents` | `valorTotalEstimado` | `round(valor * 100)` → `int` (centavos) |
| `situacao` | `situacaoCompraNome` | `normalize_text()` |
| `url_detalhe` | `linkProcessoEletronico` ou `linkSistemaOrigem` | URL absoluta, `urldefrag()` |

### 3.1 Tradução de Modalidade (PNCP → Enum Interno)

| `modalidadeNome` (PNCP) | `Modalidade` (interno) |
|---|---|
| Pregão Eletrônico / Pregão Eletronico | `PREGAO_ELETRONICO` |
| Concorrência / Concorrencia | `CONCORRENCIA` |
| Dispensa de Licitação / Dispensa | `DISPENSA` |
| Inexigibilidade de Licitação / Inexigibilidade | `INEXIGIBILIDADE` |
| Outros | Valor original (rejeitado pelo Pydantic se não estiver no enum) |

> **Nota:** O mapeamento deve ser case/accent-insensitive (NFC + upper + collapse spaces), igual ao `mock_portal.py`.

### 3.2 Chave Natural (`natural_key`)

- **Origem:** `numeroControlePNCP` (ex.: `12345678901234567890`)
- **Formato:** 20 dígitos numéricos (padrão PNCP)
- **Validação:** O pattern `^[A-Z0-9][A-Z0-9._/-]{2,63}$` do `EditalRecord` já aceita (são alfanuméricos)

---

## 4. Rate Limiting Conservador

| Parâmetro | Valor | Justificativa |
|---|---|---|
| Requisições por segundo | **1 req/s** | Respeita infraestrutura pública, evita 429 |
| Burst máximo | **3 requisições** | Permite recuperação de retry sem estourar limite |
| Implementação | Token bucket ou `time.sleep(1.0)` entre páginas | Simples, sem dependência extra |

**Configuração em `settings.toml` (nova seção):**
```toml
[adapters.pncp]
source_id = "pncp"
base_url = "https://pncp.gov.br/api/consulta/v1"
rate_limit_rps = 1.0
rate_limit_burst = 3
default_page_size = 50
default_uf = ""              # vazio = todas
default_modalidade = ""      # vazio = todas
```

---

## 5. Timeout e Retentativas com Backoff Exponencial

| Cenário | Tentativas | Backoff | Retentativa? |
|---|---|---|---|
| Timeout de conexão/leitura | 3 (1 original + 2 retries) | 0.5s, 1s, 2s | **Sim** |
| HTTP 5xx (500, 502, 503, 504) | 3 | 0.5s, 1s, 2s | **Sim** |
| HTTP 429 (Too Many Requests) | 3 | 1s, 2s, 4s (respeitar `Retry-After` se houver) | **Sim** |
| HTTP 4xx (400, 401, 403, 404) | 1 | — | **Não** |
| Erro de parsing JSON | 1 | — | **Não** (levanta `ParseError`) |

**Configuração:**
```toml
[extractor]
request_timeout_s = 30          # PNCP pode ser lento
max_retries = 2                 # 3 tentativas totais
retry_backoff_s = 0.5           # base para backoff exponencial
```

> O adaptador deve respeitar header `Retry-After` (segundos) quando HTTP 429/503.

---

## 6. Headers Necessários

```python
DEFAULT_HEADERS = {
    "User-Agent": "extrator-publico/0.1.0 (+https://github.com/seu-org/extrator-publico)",
    "Accept": "application/json",
    "Accept-Encoding": "gzip, deflate",
}
```

- `User-Agent` identificável (boa prática para APIs públicas)
- `Accept: application/json` (a API responde JSON)
- `Accept-Encoding` para compressão (reduz banda)

---

## 7. Autenticação

**Nenhuma.** A API de consultas do PNCP é **pública e aberta** (não requer API key, token ou OAuth).

---

## 8. Estratégia de Paginação

**Tipo:** Offset/limit baseada em página (`pagina` + `tamanhoPagina`)

**Controle de fim:**
- Campo `paginacao.temProxima` (boolean) na resposta
- Campo `paginacao.totalPaginas` (integer) para validação
- Campo `paginacao.totalRegistros` (integer) para log/métrica

**Algoritmo:**
```python
page = 1
while True:
    result = fetch_page(page)
    yield result
    if not result.has_next:
        break
    page += 1
    rate_limiter.wait()  # 1 req/s
```

**Limite de segurança:** `max_pages = 200` (configurável, default da arquitetura) — evita loop infinito se API retornar `temProxima=true` incorretamente.

---

## 9. Filtros Recomendados para Uso Operacional

| Filtro | Uso Recomendado |
|---|---|
| `dataInicial` / `dataFinal` | **Obrigatório** — janela de extração incremental (ex.: última execução até agora) |
| `uf` | Opcional — restringir a um estado (ex.: `SP`) |
| `codigoModalidade` | Opcional — filtrar por modalidade específica |
| `orgaoEntidade` | Opcional — CNPJ do órgão (somente números) |
| `valorMinimo` / `valorMaximo` | Opcional — faixa de valor |

**Estratégia de extração incremental sugerida:**
- Primeira execução: `dataInicial=2023-01-01`, `dataFinal=hoje`
- Execuções subsequentes: `dataInicial=última_data_publicacao_processada`, `dataFinal=hoje`
- O motor já possui `run.started_at` e `run_page.fetched_at` para rastreamento

---

## 10. Tratamento de Erros HTTP

| Status Code | Ação do Adaptador |
|---|---|
| 200 | Parse JSON, validar estrutura, retornar `PageResult` |
| 400 | `SourceUnavailableError` (parâmetros inválidos — bug de config) |
| 401/403 | `SourceUnavailableError` (inesperado — API pública) |
| 404 | Página além do total → `PageResult(items=[], has_next=False, total_pages=page-1)` |
| 429 | Retry com backoff + `Retry-After` |
| 500/502/503/504 | Retry com backoff exponencial |
| Outros 5xx | Retry com backoff exponencial |
| Timeout/ConnectionError | Retry com backoff exponencial |

**Estrutura de erro da API PNCP (exemplo):**
```json
{
  "timestamp": "2024-01-15T10:30:00",
  "status": 400,
  "error": "Bad Request",
  "message": "Parâmetro 'dataInicial' é obrigatório",
  "path": "/api/consulta/v1/contratacoes/publicacao"
}
```

---

## 11. Contrato do `PageResult` para o Adaptador PNCP

```python
@dataclass(frozen=True, slots=True)
class PageResult:
    page_number: int           # número da página (1-indexed)
    url: str                   # URL completa chamada
    http_status: int           # 200, 404, etc.
    items: list[dict]          # lista de dicts crus (campos da seção 3)
    has_next: bool             # paginacao.temProxima
    total_pages: int | None    # paginacao.totalPaginas (None se ausente)
```

**Campos de cada `item` (dict cru) — correspondem à seção 3:**
```python
{
    "natural_key": str,           # numeroControlePNCP
    "titulo": str,                # objetoCompra
    "orgao": str,                 # orgaoEntidade.razaoSocial
    "modalidade": str,            # modalidadeNome (será traduzido p/ enum)
    "data_publicacao": str,       # dataPublicacaoPncp (YYYY-MM-DD)
    "data_encerramento": str|None,# dataEncerramentoProposta (YYYY-MM-DD)
    "valor_estimado_cents": int,  # round(valorTotalEstimado * 100)
    "situacao": str,              # situacaoCompraNome
    "url_detalhe": str|None,      # linkProcessoEletronico ou linkSistemaOrigem
}
```

> Campos ausentes na resposta ficam **ausentes no dict** (não `None`). O Pydantic validará e rejeitará se obrigatórios faltarem.

---

## 12. Exemplo de Configuração Completa (`settings.toml`)

```toml
[adapters.pncp]
source_id = "pncp"
base_url = "https://pncp.gov.br/api/consulta/v1"
rate_limit_rps = 1.0
rate_limit_burst = 3
default_page_size = 50
default_uf = ""              # ex.: "SP" para filtrar São Paulo
default_modalidade = ""      # ex.: "1" para Pregão Eletrônico
default_data_inicial = "2023-01-01"  # janela inicial padrão
```

---

## 13. Testes com Fixtures Gravadas (Sem Internet no pytest)

**Estratégia:** Gravar respostas reais da API (ou mockadas fielmente) em `tests/fixtures/pncp/` e usar `responses` ou `requests-mock` para interceptar HTTP nos testes.

**Arquivos de fixture sugeridos:**
```
tests/fixtures/pncp/
├── page_1_success.json       # resposta normal página 1
├── page_2_success.json       # resposta página 2
├── page_last.json            # última página (temProxima=false)
├── page_empty.json           # página vazia (data=[], temProxima=false)
├── error_429.json            # rate limit
├── error_500.json            # erro servidor
├── error_400.json            # parâmetros inválidos
└── malformed.json            # JSON inválido / estrutura inesperada
```

**Cobertura de testes obrigatória:**
1. Paginação completa (múltiplas páginas → `has_next=False`)
2. Página vazia finaliza corretamente
3. Rate limit (429) → retry → sucesso
4. Erro 5xx → retry → sucesso
5. Erro 4xx → falha imediata (`SourceUnavailableError`)
6. Timeout → retry → sucesso
7. Parsing de modalidades diversas → enum correto
8. Valores monetários → centavos inteiros
9. Datas ISO → `date` objects
10. URL relativa/absoluta → absoluta sem fragmento
11. Registro duplicado na mesma página → `DUP_NATURAL_KEY`
12. Registro com campo obrigatório ausente → `MISSING_NATURAL_KEY` / `SCHEMA_INVALID`

---

## 14. Rastreabilidade aos Requisitos (RF-01 a RF-10)

| RF | Como é Atendido pelo Adaptador PNCP |
|---|---|
| RF-01 | CLI `python -m extrator run --source pncp` agendável via cron/systemd |
| RF-02 | N/A (mock server é separado; PNCP é fonte real) |
| RF-03 | Novo adaptador via Protocol `Adapter` (mesmo padrão do `mock_portal`) |
| RF-04 | `EditalRecord` valida estrito; rejeições em `extraction_error` |
| RF-05 | `persistence.py` insere apenas novas identidades |
| RF-06 | `canonical.py` SHA-256 detecta alteração de conteúdo |
| RF-07 | Gate + `removal.py` detecta ausências entre runs |
| RF-08 | `logging_setup.py` JSON com `event=item_inserted/updated/rejected` |
| RF-09 | `db.py` `journal_mode=WAL` |
| RF-10 | Registry `ADAPTERS["pncp"] = PNCPAdapter`; motor intocado |

---

## 15. Checklist de Pronto para Implementação

- [ ] Especificação aprovada pelo CTO
- [ ] `docs/03-PLANO-TAREFAS.md` atualizado com tarefas da Fase 2
- [ ] Fixtures de teste gravadas em `tests/fixtures/pncp/`
- [ ] `PNCPAdapter` implementado em `src/extrator/adapters/pncp.py`
- [ ] Registro em `src/extrator/adapters/__init__.py`
- [ ] Configuração em `config/settings.toml`
- [ ] Testes unitários/integração passando (sem internet)
- [ ] `README.md` atualizado com instruções do adaptador `pncp`
- [ ] Ajustes AppSec: `PRAGMA trusted_schema = OFF` no `verify_db`, teto `Content-Length` no `mock_server`

---

**Fim da Especificação Contratual — Aguardando Validação do CTO**