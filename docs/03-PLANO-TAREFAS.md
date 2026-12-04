# docs/03-PLANO-TAREFAS.md — Divisão de Tarefas de Engenharia (Atualizado Fase 2)

**Projeto:** extrator-publico — Fase 2 (adaptador PNCP + ajustes AppSec) → Fase 3 (codificação)
**Base:** `docs/01-PRD.md`, `docs/02-ARQUITETURA.md`, `docs/schema.sql`, `docs/05-PNCP-ADAPTER-SPEC.md`
**Regra de liberação:** nenhuma tarefa abaixo inicia antes do aceite do usuário sobre a Fase 2.

---

## 1. Como a Fila Está Dividida

| Senioridade | Recebe | Não Recebe |
|---|---|---|
| **Júnior** | tarefas mecânicas, com contrato fechado e teste pronto: fixtures, mock server, documentação operacional, testes unitários dos próprios módulos, ajustes pontuais de config/segurança | transações, hash canônico, upsert, gate, remoção, migrações, adaptador PNCP (lógica de HTTP/parsing) |
| **Pleno** | núcleo de dados e regras: adaptador PNCP (HTTP, retry, parsing, mapeamento), pipeline, gate, remoção, E2E, revisão final | — |

Toda tarefa de Júnior tem: arquivo exato, assinatura de função, exemplo de entrada/saída e teste que deve passar. Dúvida de contrato → parar e perguntar ao Tech Lead, não inventar.

---

## 2. Ondas de Execução (Fase 2)

```mermaid
gantt
    title Ondas Fase 2 (dias úteis, 1 Pleno + 1 Júnior)
    dateFormat  YYYY-MM-DD
    axisFormat  %d/%m
    section Onda 1 - Preparação
    T-16 Fixtures PNCP         :t16, 2026-12-09, 1d
    T-17 Ajuste AppSec verify  :t17, after t16, 1d
    T-18 Ajuste AppSec mock    :t18, after t16, 1d
    section Onda 2 - Adaptador PNCP
    T-19 PNCPAdapter (Pleno)   :t19, after t16, 3d
    T-20 Registry + Config     :t20, after t19, 1d
    section Onda 3 - Testes
    T-21 Testes Unit/Int PNCP  :t21, after t19, 2d
    T-22 Testes E2E PNCP       :t22, after t21, 1d
    section Onda 4 - Doc
    T-23 README + Doc PNCP     :t23, after t22, 1d
```

Caminho crítico: T-16 → T-19 → T-21 → T-22 → T-23. Júnior trabalha em T-17/T-18/T-23 em paralelo.

---

## 3. Tarefas da Fase 2

### T-16 — Fixtures de Teste PNCP (Gravação Offline)
**Júnior · 1 dia · Depende: especificação aprovada**

Gravar respostas reais (ou mockadas fielmente) da API PNCP em `tests/fixtures/pncp/` para testes **sem internet**.

**Arquivos a criar:**
```
tests/fixtures/pncp/
├── page_1_success.json       # 50 itens, temProxima=true, totalPaginas=3
├── page_2_success.json       # 50 itens, temProxima=true
├── page_3_last.json          # 12 itens, temProxima=false, totalPaginas=3
├── page_empty.json           # data=[], temProxima=false
├── error_429_rate_limit.json # HTTP 429 com Retry-After
├── error_500_server.json     # HTTP 500
├── error_400_bad_request.json# HTTP 400
├── malformed_json.json       # JSON inválido
├── modalidades_variadas.json # itens com todas modalidades
├── valores_e_datas.json      # casos de borda: valor null, data null, URLs relativas
└── duplicata_natural_key.json# dois itens com mesmo numeroControlePNCP
```

**Conteúdo de cada fixture:** JSON idêntico à resposta da API (estrutura da §2.1 da spec).
**Validação:** `python -m pytest tests/unit/test_pncp_fixtures.py -q` (teste que só carrega e valida schema dos fixtures).

**Pronto quando:** fixtures cobrem todos os cenários da §13 da spec; testes de carregamento passam.

---

### T-17 — Ajuste AppSec: `PRAGMA trusted_schema = OFF` no `verify_db`
**Júnior · 1 dia · Depende: T-16 (pode iniciar em paralelo)**

**Arquivo:** `src/extrator/cli.py:360-366` (função `verify_db`)

**Mudança:** Adicionar `connection.execute("PRAGMA trusted_schema = OFF")` logo após `PRAGMA query_only = ON`.

**Antes:**
```python
connection.execute("PRAGMA query_only = ON")
connection.execute("PRAGMA foreign_keys = ON")
connection.execute("PRAGMA busy_timeout = 5000")
```

**Depois:**
```python
connection.execute("PRAGMA query_only = ON")
connection.execute("PRAGMA trusted_schema = OFF")
connection.execute("PRAGMA foreign_keys = ON")
connection.execute("PRAGMA busy_timeout = 5000")
```

**Teste:** `tests/unit/test_cli.py` — verificar que `verify_db` abre conexão com o pragma (pode mockar `sqlite3.connect`).

**Pronto quando:** `pytest tests/unit/test_cli.py -q` verde; recomendação AppSec atendida.

---

### T-18 — Ajuste AppSec: Teto de `Content-Length` no `mock_server`
**Júnior · 1 dia · Depende: T-16 (pode iniciar em paralelo)**

**Arquivo:** `src/extrator/mock_server/app.py:212-214` (método `do_POST`)

**Mudança:** Limitar `Content-Length` a **64 KB (65536 bytes)** no endpoint `POST /__admin/dataset`. Retornar `413 Payload Too Large` se excedido.

**Implementação:**
```python
MAX_CONTENT_LENGTH = 65536  # 64 KB

def do_POST(self):
    if self.path != "/__admin/dataset":
        self.send_error(404)
        return
    content_length = int(self.headers.get("Content-Length", 0))
    if content_length > MAX_CONTENT_LENGTH:
        self.send_error(413, "Payload Too Large")
        return
    # ... resto do código existente
```

**Teste:** `tests/integration/test_mock_server.py` — POST com body > 64 KB retorna 413.

**Pronto quando:** `pytest tests/integration/test_mock_server.py -q` verde; recomendação AppSec atendida.

---

### T-19 — Implementação do `PNCPAdapter` (Núcleo)
**Pleno · 3 dias · Depende: T-16 (fixtures prontas)**

**Arquivo novo:** `src/extrator/adapters/pncp.py`

**Requisitos (conforme `docs/05-PNCP-ADAPTER-SPEC.md`):**
1. Implementa `Adapter` Protocol (`source_id`, `fetch_page`, `first_page`)
2. HTTP com `requests.Session`, timeout 30s, até 3 tentativas (backoff 0.5s/1s/2s)
3. Retry em: timeout, connection error, HTTP 5xx, HTTP 429 (respeitar `Retry-After`)
4. **Não** retry em HTTP 4xx
5. Rate limiting: 1 req/s (token bucket ou `time.sleep(1.0)` entre páginas)
6. Headers: `User-Agent` identificável, `Accept: application/json`, `Accept-Encoding: gzip`
7. Parsing JSON da resposta → lista de dicts crus (campos da §3 da spec)
8. Tradução de `modalidadeNome` → enum `Modalidade` (NFC + upper + collapse)
9. Conversão `valorTotalEstimado` (float) → `valor_estimado_cents` (int, centavos)
10. Datas ISO → `date` (parte da data apenas)
11. URLs → absolutas sem fragmento (`urldefrag`)
12. Paginação: `pagina` + `tamanhoPagina`; `has_next = paginacao.temProxima`; `total_pages = paginacao.totalPaginas`
13. Filtros configuráveis: `dataInicial`, `dataFinal`, `uf`, `codigoModalidade`, `orgaoEntidade`
14. Erros: `SourceUnavailableError` (rede/HTTP 5xx/429 esgotado), `ParseError` (JSON inválido/estrutura inesperada)

**Assinatura do construtor:**
```python
def __init__(
    self,
    *,
    source_id: str = "pncp",
    base_url: str = "https://pncp.gov.br/api/consulta/v1",
    timeout_s: float = 30.0,
    max_retries: int = 2,
    retry_backoff_s: float = 0.5,
    rate_limit_rps: float = 1.0,
    default_page_size: int = 50,
    default_data_inicial: str | None = None,
    default_data_final: str | None = None,
    default_uf: str = "",
    default_modalidade: str = "",
    default_orgao_entidade: str = "",
    session: requests.Session | None = None,
) -> None:
```

**Método `fetch_page(page_number, extra_params=None)`:**
- `extra_params` permite injetar `dataInicial`, `dataFinal`, etc. por página (para testes)
- Constrói URL: `{base_url}/contratacoes/publicacao`
- Parâmetros base: `pagina`, `tamanhoPagina` + filtros default + `extra_params`

**Pronto quando:**
- `pytest tests/integration/test_adapter_pncp.py -q` verde (usando fixtures T-16)
- Extrai todas as páginas de um dataset mockado
- Retry/backoff/rate-limit funcionam nos testes
- Mapeamento de campos produz dicts compatíveis com `EditalRecord`

---

### T-20 — Registro no Registry + Configuração `settings.toml`
**Pleno · 1 dia · Depende: T-19**

**Arquivos:**
1. `src/extrator/adapters/__init__.py` — adicionar `PNCPAdapter` ao `ADAPTERS`
2. `config/settings.toml` — adicionar seção `[adapters.pncp]`

**`__init__.py`:**
```python
from .pncp import PNCPAdapter
# ...
ADAPTERS: dict[str, type[MockPortalAdapter | PNCPAdapter]] = {
    "mock-portal": MockPortalAdapter,
    "pncp": PNCPAdapter,
}
```

**`settings.toml` (adicionar ao final):**
```toml
[adapters.pncp]
source_id = "pncp"
base_url = "https://pncp.gov.br/api/consulta/v1"
rate_limit_rps = 1.0
rate_limit_burst = 3
default_page_size = 50
default_data_inicial = "2023-01-01"
default_data_final = ""          # vazio = hoje (resolvido no CLI)
default_uf = ""
default_modalidade = ""
default_orgao_entidade = ""
```

**Pronto quando:** `get_adapter("pncp", ...)` instancia corretamente; CLI aceita `--source pncp`.

---

### T-21 — Testes Unitários/Integração do Adaptador PNCP
**Júnior · 2 dias · Depende: T-19**

**Arquivos:**
- `tests/unit/test_adapter_pncp.py` (unitários: parsing, mapeamento, tradução modalidade, conversão valor/data)
- `tests/integration/test_adapter_pncp.py` (integração: HTTP mockado com fixtures, paginação, retry, rate limit)

**Cobertura obrigatória (conforme §13 da spec):**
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
11. Registro duplicado na mesma página → `DUP_NATURAL_KEY` (detectado no motor)
12. Registro com campo obrigatório ausente → `MISSING_NATURAL_KEY` / `SCHEMA_INVALID`

**Padrão de teste:** Usar `responses` ou `requests-mock` para interceptar `requests.Session.get` e retornar fixtures de `tests/fixtures/pncp/`. **Zero acesso à internet.**

**Pronto quando:** `pytest tests/unit/test_adapter_pncp.py tests/integration/test_adapter_pncp.py -q` verde (2 execuções seguidas).

---

### T-22 — Testes E2E com Adaptador PNCP (Mockado)
**Pleno · 1 dia · Depende: T-21**

**Arquivo:** `tests/e2e/test_pncp_acceptance.py`

**Cenários:**
1. **Run completa v1:** 3 páginas mockadas → 112 itens válidos → `exit 0`, `inserted=112`, `gate_ok=true`, `removed=0`
2. **Run v2 (alteração):** 1 item alterado (valor/título) → `updated=1`, `row_version=2`, histórico `update`
3. **Run v3 (remoção):** 5 itens ausentes → gate aberto → `removed=5`, histórico `remove`
4. **Run com rejeição:** 1 item inválido (modalidade desconhecida) → `rejected=1`, `exit 3`, gate fechado, zero remoções
5. **Run com falha HTTP:** página 2 retorna 500 → retries esgotados → `exit 4`, gate fechado

**Setup:** Cada teste usa `tmp_path` para banco, `responses` para mockar HTTP do PNCP, fixtures de T-16.

**Pronto quando:** 5 testes E2E passam; `pytest tests/e2e/test_pncp_acceptance.py -q` verde (2 execuções).

---

### T-23 — Atualização do `README.md` com Instruções PNCP
**Júnior · 1 dia · Depende: T-22 (pode iniciar em paralelo após T-20)**

**Seções a adicionar/atualizar no `README.md`:**

1. **Novo adaptador `pncp`** — visão geral, fonte de dados, características
2. **Configuração** — seção `[adapters.pncp]` do `settings.toml` explicada
3. **Execução:**
   ```bash
   # Primeira execução (carga histórica)
   python -m extrator run --source pncp --db data/extrator.db \
     --config config/settings.toml
   
   # Execuções incrementais (janela de datas via config)
   ```
4. **Filtros úteis** — como usar `uf`, `modalidade`, `orgao_entidade`
5. **Rate limiting** — explicação do 1 req/s, como ajustar se necessário
6. **Troubleshooting PNCP** — 429, 5xx, timeout, dados ausentes
7. **Exemplo de agendamento (cron):**
   ```cron
   # Diário às 06:00 - extrai publicações do dia anterior
   0 6 * * * cd /path/extrator-publico && .venv/bin/python -m extrator run \
     --source pncp --db data/extrator.db --config config/settings.toml \
     >> logs/cron.log 2>&1
   ```

**Pronto quando:** `README.md` renderiza corretamente; alguém segue as instruções e roda `run --source pncp` (contra mock local ou fixtures) sem erros.

---

## 4. Resumo da Fila Fase 2

| ID | Tarefa | Dono | Dias | Depende de |
|---|---|---|---|---|
| T-16 | Fixtures PNCP | Júnior | 1 | Spec aprovada |
| T-17 | AppSec: trusted_schema verify | Júnior | 1 | T-16 (paralelo) |
| T-18 | AppSec: Content-Length mock | Júnior | 1 | T-16 (paralelo) |
| T-19 | PNCPAdapter (núcleo) | Pleno | 3 | T-16 |
| T-20 | Registry + Config | Pleno | 1 | T-19 |
| T-21 | Testes Unit/Int PNCP | Júnior | 2 | T-19 |
| T-22 | Testes E2E PNCP | Pleno | 1 | T-21 |
| T-23 | README + Doc PNCP | Júnior | 1 | T-22 (paralelo pós T-20) |

**Esforço Fase 2:** 4 dias Pleno + 5 dias Júnior ≈ **1.5 semanas** com paralelismo.

---

## 5. Definição de Pronto (Vale para Toda Tarefa Fase 2)

1. Código em `src/extrator/` conforme árvore aprovada; nada fora dela.
2. `pytest -q` verde; nenhum teste depende de `data/` ou de internet real.
3. Nenhum `DELETE` em `edital`; nenhuma remoção sem gate aberto.
4. Logs em JSON válido, sem HTML bruto e sem segredo.
5. Tipo/contrato documentado na docstring quando a assinatura não for óbvia.
6. Revisão do Pleno antes de merge; Júnior não altera `engine/` nem `db.py` nem `adapters/pncp.py`.

---

## 6. Fora de Escopo da Fase 2

- Agendamento automático de janelas de data (o CLI recebe datas fixas do config; evolução futura)
- Enriquecimento via endpoint de detalhe `/contratacoes/{numeroControlePNCP}`
- Cache local de respostas PNCP (além do rate limit)
- Métricas/Prometheus/Observabilidade além dos logs JSON atuais
- Qualquer alteração no esquema do banco (`schema.sql` permanece estável)

---

**Próximo passo:** Validação do usuário (CTO) sobre `docs/05-PNCP-ADAPTER-SPEC.md` e este `docs/03-PLANO-TAREFAS.md` atualizado. Somente após o aceite a fila acima é liberada para codificação.