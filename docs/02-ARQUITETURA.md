# docs/02-ARQUITETURA.md — Projeto extrator-publico (Fase 2)

**Status:** proposta para validação do usuário. Nenhuma codificação deve começar antes do aceite.
**Base:** `docs/01-PRD.md` (aprovado) — RF-01 a RF-10, RNF-01 a RNF-08, CA-01 a CA-07.
**Contratos normativos deste documento:** `docs/schema.sql` (banco) e as seções 7 a 11 (interfaces).
**Plano de execução:** `docs/03-PLANO-TAREFAS.md`.

---

## 1. Resumo das decisões

| Decisão | Escolha | Motivo |
|---|---|---|
| Linguagem | Python 3.12.3 (fixo) | RNF-03; disponível na VM Ubuntu |
| Execução | CLI `python -m extrator` + cron/systemd timer | RF-01, sem serviço pago |
| HTTP | `requests` | dependência pequena e estável |
| Parsing HTML | `beautifulsoup4` (parser `html.parser`, stdlib) | sem compilador, sem `lxml` |
| Validação | `pydantic` v2, `extra="forbid"` | RF-04 / RNF-04 |
| Banco | SQLite (stdlib `sqlite3`), WAL | RF-09 / RNF-05 |
| Identidade | `(source_id, natural_key)` único | diretriz 1 |
| Mudança de conteúdo | SHA-256 do payload canônico | RF-06 |
| Remoções | varredura em duas fases + gate | RF-07 + diretriz 2 |
| Exclusão | `status='removed'` + `removed_at` + histórico | diretriz 3 |
| Concorrência | 1 writer, `flock` + índice único de run ativa | evita remoção por corrida |
| API REST / GUI | fora de escopo (PRD §4) | não introduzir complexidade |

Sem microserviços, sem fila, sem broker, sem Docker obrigatório, sem serviço externo.

---

## 2. Stack e versões fixas

`requirements.txt` (produção):

```
pydantic==2.9.2
requests==2.32.3
beautifulsoup4==4.12.3
```

`requirements-dev.txt`:

```
-r requirements.txt
pytest==8.3.3
pytest-cov==5.0.0
```

| Componente | Versão | Observação |
|---|---|---|
| Python | 3.12.3 | `tomllib`, `sqlite3` 3.45.1, `zoneinfo` na stdlib |
| SQLite | 3.45.1 (embutido) | WAL, `strftime`, triggers |
| Pydantic | 2.9.2 | modo `strict` nos tipos, `extra="forbid"` |
| requests | 2.32.3 | timeouts explícitos, sem sessão persistente entre runs |
| beautifulsoup4 | 4.12.3 | `html.parser` (sem dependência binária) |
| pytest | 8.3.3 | testes unitários/integração/E2E |

Regras: versões exatas (`==`), sem faixas; `pip install -r requirements.txt`; Python fixado em `.python-version` e verificado no start (`sys.version_info[:3] == (3,12,3)`, aviso se divergir).

---

## 3. Árvore de diretórios exata

```
extrator-publico/
├── docs/
│   ├── 01-PRD.md
│   ├── 02-ARQUITETURA.md
│   ├── 03-PLANO-TAREFAS.md
│   └── schema.sql
├── config/
│   └── settings.toml
├── src/
│   └── extrator/
│       ├── __init__.py            # __version__
│       ├── __main__.py            # entrypoint: main()
│       ├── cli.py                 # argparse, exit codes, comandos
│       ├── config.py              # TOML -> dataclasses, config_hash
│       ├── logging_setup.py       # JSON formatter, rotação, eventos
│       ├── errors.py              # exceções de domínio
│       ├── models.py              # EditalRecord (Pydantic) + normalização
│       ├── canonical.py           # payload canônico + sha256
│       ├── db.py                  # conexão, pragmas, migrações, transações
│       ├── migrations/
│       │   └── 0001_init.sql      # cópia versionada de docs/schema.sql
│       ├── adapters/
│       │   ├── __init__.py        # registry get_adapter()
│       │   ├── base.py            # Protocol Adapter + PageResult
│       │   └── mock_portal.py     # primeiro adaptador (RF-03/RF-10)
│       ├── engine/
│       │   ├── __init__.py
│       │   ├── pipeline.py        # orquestra as duas fases
│       │   ├── ingest.py          # fase A: páginas -> registros
│       │   ├── persistence.py     # insert/update/restore/unchanged
│       │   ├── gate.py            # avaliação pura do circuit breaker
│       │   └── removal.py         # fase B: soft delete + histórico
│       └── mock_server/
│           ├── __init__.py
│           ├── app.py             # http.server, rotas, injeção de falha
│           └── datasets/
│               ├── v1.json
│               ├── v2.json
│               └── v3.json
├── tests/
│   ├── conftest.py
│   ├── unit/
│   │   ├── test_canonical.py
│   │   ├── test_models.py
│   │   ├── test_gate.py
│   │   ├── test_config.py
│   │   └── test_logging.py
│   ├── integration/
│   │   ├── test_persistence.py
│   │   ├── test_removal.py
│   │   ├── test_adapter_mock.py
│   │   └── test_mock_server.py
│   └── e2e/
│       └── test_acceptance.py     # CA-01 a CA-07
├── data/                          # gitignored: extrator.db, -wal, -shm, .lock
├── logs/                          # gitignored: extrator.jsonl
├── .gitignore
├── .python-version
├── pyproject.toml                # empacotamento + config pytest
├── requirements.txt
├── requirements-dev.txt
└── README.md
```

`pyproject.toml`: `[project] requires-python = "==3.12.*"`, `[tool.pytest.ini_options] testpaths=["tests"]`, `addopts="-q"`.

---

## 4. Componentes e fluxo

```mermaid
flowchart LR
    CLI[cli.py] --> CFG[config.py]
    CLI --> PIPE[engine/pipeline.py]
    PIPE --> ADP[adapters/mock_portal.py]
    ADP -->|GET /editais?page=N| MOCK[mock_server/app.py]
    PIPE --> ING[engine/ingest.py]
    ING --> MOD[models.py + canonical.py]
    ING --> PER[engine/persistence.py]
    PER --> DB[(SQLite WAL)]
    ING --> GATE[engine/gate.py]
    GATE -->|gate aberto| REM[engine/removal.py]
    REM --> DB
    GATE -->|gate fechado| LOG[logging JSON]
    PER --> LOG
```

Responsabilidades:

| Componente | Faz | Não faz |
|---|---|---|
| `cli.py` | parse de args, escolhe adaptador, define exit code | regra de negócio |
| `config.py` | carrega/valida TOML, calcula `config_hash` | I/O de rede |
| `adapters/*` | HTTP + HTML → `PageResult` de dicts crus | validar Pydantic, tocar banco |
| `models.py` | validação estrita, normalização | persistência |
| `canonical.py` | payload canônico + SHA-256 | decidir insert/update |
| `persistence.py` | insert/update/restore/unchanged + histórico | detectar remoções |
| `gate.py` | função pura: evidências → `GateDecision` | escrever no banco |
| `removal.py` | soft delete transacional + histórico | buscar páginas |
| `db.py` | conexão, pragmas, migração, transação | SQL de domínio |

---

## 5. Identidade vs. conteúdo (diretriz 1)

### 5.1 Chaves

- **Identidade:** `UNIQUE (source_id, natural_key)`. `natural_key` vem do atributo `data-natural-key` da linha (ex.: `ED-2026-0001`), nunca do índice da página.
- **Conteúdo:** `content_hash CHAR(64)` = SHA-256 do payload canônico. Não é chave, não é único, não substitui a identidade.
- Consequência: o mesmo edital alterado continua sendo **a mesma linha** (`id` interno estável); gera `UPDATE` + histórico `update`, jamais `INSERT` + `remove`.

### 5.2 Payload canônico (algoritmo normativo)

Campos, nesta lista, todos normalizados:

```
natural_key, titulo, orgao, modalidade, data_publicacao,
data_encerramento, valor_estimado_cents, situacao, url_detalhe
```

Normalização antes do hash:

1. Unicode NFC; `strip`; espaços internos colapsados (`\s+` → um espaço).
2. `data_*`: string `YYYY-MM-DD` ou `null`.
3. `valor_estimado_cents`: inteiro ou `null` (o adaptador converte `R$ 1.500,00` → `150000`).
4. `url_detalhe`: URL absoluta sem fragmento, ou `null`.
5. `modalidade`: valor do enum interno (o adaptador traduz o rótulo da fonte).

Serialização:

```python
payload = {...}  # exatamente os 9 campos acima
blob = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                  separators=(",", ":"), allow_nan=False).encode("utf-8")
content_hash = hashlib.sha256(blob).hexdigest()   # 64 hex minúsculos
```

**Excluídos do hash** (voláteis ou operacionais): `page_number`, `row_index`, `fetched_at`, cabeçalhos HTTP, `run_id`, `status`, `removed_at`, timestamps, `row_version`, o próprio hash.

Propriedades testáveis:
- reordenar campos do HTML ou mudar espaços não muda o hash;
- mudar qualquer um dos 9 campos muda o hash;
- dois editais distintos com conteúdo idêntico têm hashes iguais e **duas linhas** (hash não é identidade).

### 5.3 Decisão por registro (fase A)

```
SELECT * FROM edital WHERE source_id=:s AND natural_key=:k
├── não existe .......... INSERT (status=active) + history('insert')
├── existe, status=removed → UPDATE campos, status=active,
│                            removed_at=NULL + history('restore')
├── existe, hash difere ... UPDATE campos, row_version+1 + history('update')
└── existe, hash igual .... UPDATE last_seen_at/last_seen_run_id
                             (sem histórico; conta items_unchanged)
```

Em todos os caminhos de "existe", `last_seen_run_id = run atual` é gravado — é isso que protege o registro da varredura de remoções.

Duplicata da mesma chave dentro do lote: a primeira ocorrência é processada, as seguintes viram rejeição `DUP_NATURAL_KEY`, contam em `items_rejected` e fecham o gate (dados ambíguos não podem autorizar remoção).

---

## 6. Circuit breaker de remoções (diretriz 2)

### 6.1 Duas fases, um gate

- **Fase A — ingestão:** percorre todas as páginas, valida, persiste página a página (commit por página). Rejeições não interrompem os válidos (RF-04).
- **Fase B — remoções:** só executa se o gate abrir. Caso contrário, **nenhum** registro é marcado como removido neste ciclo.

### 6.2 Condições do gate (todas obrigatórias)

| # | Condição | Evidência |
|---|---|---|
| G1 | Paginação terminou explicitamente (sem `rel=next`) | `run.pagination_terminated=1` |
| G2 | Todas as páginas previstas foram buscadas | `pages_fetched = pages_expected` (ou limite não atingido) |
| G3 | Toda página com `status='ok'` ou `'empty'` | `run_page` |
| G4 | Zero erro HTTP/network após retries | `run_page.status <> 'http_error'` |
| G5 | Zero erro de parsing | `run_page.status <> 'parse_error'` |
| G6 | Zero rejeições Pydantic no lote | `run.items_rejected = 0` |
| G7 | Zero duplicatas de chave natural | rejeições `DUP_NATURAL_KEY = 0` |
| G8 | Lote não vazio (`items_valid >= min_items_for_removal`, default 1) | contador |
| G9 | Run não abortada | `run.status='completed'` |

`GateDecision(ok: bool, reasons: list[str])`, função pura em `engine/gate.py`, sem I/O. Motivos possíveis: `PAGINATION_NOT_TERMINATED`, `PAGE_COUNT_MISMATCH`, `HTTP_ERROR`, `PARSE_ERROR`, `VALIDATION_REJECTIONS`, `DUPLICATE_KEYS`, `EMPTY_BATCH`, `RUN_ABORTED`.

Config opcional `removal_max_ratio` (default `1.0` = desligado): fecha o gate se a fração de removidos ultrapassar o limite, proteção extra contra quebra silenciosa do portal.

### 6.3 Execução da fase B

```sql
BEGIN IMMEDIATE;
SELECT id, content_hash, row_version FROM edital
 WHERE source_id = :source AND status = 'active'
   AND (last_seen_run_id IS NULL OR last_seen_run_id <> :run);

UPDATE edital
   SET status='removed', removed_at=:now, removed_run_id=:run,
       updated_at=:now, row_version=row_version+1
 WHERE id = :id;

INSERT INTO edital_history(edital_id, run_id, change_type, old_hash, new_hash,
                           changed_fields, snapshot_json)
VALUES (:id, :run, 'remove', :old_hash, :old_hash, '[]', :snapshot);
COMMIT;
```

Uma transação para o lote inteiro: ou todas as remoções do ciclo são marcadas, ou nenhuma. `run.removal_gate_ok`, `removal_gate_reason`, `removal_scan_executed` e `items_removed` registram a decisão para auditoria.

Gate fechado: log `removal_scan_skipped` com `reasons`, `items_rejected`, `failed_pages`; exit code 3 se o resto terminou, 4 se houve falha de página.

### 6.4 Recuperação de execução interrompida

- `flock` exclusivo em `data/.extrator.lock` impede duas execuções.
- Índice único parcial `ux_run_running_per_source` reforça no banco.
- No start, runs com `status='running'` de processo morto são marcadas `aborted` (`process_interrupted`) — sem varredura de remoções.

---

## 7. Exclusão lógica e auditoria (diretriz 3)

- Remoção = `status='removed'` + `removed_at` + `removed_run_id`; `row_version+1`.
- Reaparecimento = `status='active'`, `removed_at=NULL`, histórico `restore`.
- **Nunca** `DELETE FROM edital`: trigger `trg_edital_no_hard_delete` aborta.
- `edital_history` é append-only (`trg_history_no_update`, `trg_history_no_delete`) e guarda `snapshot_json` completo, `old_hash`, `new_hash` e `changed_fields` (JSON array).
- `source_id`/`natural_key` são imutáveis (trigger): corrigir identidade exige novo registro auditado, não reescrita silenciosa.
- Consultas operacionais usam `v_edital_ativo`; auditoria usa `edital_history`.

Retenção: sem expurgo no MVP. Um eventual arquivamento futuro será tabela separada, nunca `DELETE`.

---

## 8. Contrato do adaptador (RF-03 / RF-10)

`adapters/base.py`:

```python
@dataclass(frozen=True)
class PageResult:
    page_number: int
    url: str
    http_status: int
    items: list[dict]          # dicts crus, ainda não validados
    has_next: bool
    total_pages: int | None    # None se a fonte não informa

class Adapter(Protocol):
    source_id: str
    def fetch_page(self, page_number: int) -> PageResult: ...
    def first_page(self) -> PageResult: ...
```

Regras:
- Adaptador não importa `models`, `db` nem `engine`; só HTTP + parsing.
- Erros de rede sobem como `SourceUnavailableError`; HTML sem a tabela esperada como `ParseError`.
- `items` usam as chaves do contrato da seção 5.2; campos ausentes ficam de fora e o Pydantic rejeita.
- Registro em `adapters/__init__.py`: `ADAPTERS = {"mock-portal": MockPortalAdapter}`. Adicionar fonte = nova classe + entrada; motor intocado (CA-07).

Erros: `SourceUnavailableError`, `ParseError`, `ConfigError`, `GateError`, `LockHeldError`.

---

## 9. Servidor HTML local de teste (RF-02)

Fixture de teste, ligado somente em `127.0.0.1:8765`. Não é API do produto.

Rotas e códigos exatos:

| Método | Rota | Sucesso | Erros |
|---|---|---|---|
| GET | `/healthz` | 200 `{"status":"ok","dataset":"v1","records":12}` | — |
| GET | `/editais?page=N` | 200 `text/html; charset=utf-8` | 400 `{"error":"invalid_page"}` se `N` não inteiro ≥1; 500 simulado |
| GET | `/editais/{natural_key}` | 200 HTML de detalhe | 404 `{"error":"not_found"}` |
| GET | `/__admin/state` | 200 `{"dataset":"v1","records":12,"pages":2}` | — |
| POST | `/__admin/dataset` `{"dataset":"v2"}` | 200 `{"dataset":"v2","records":13,"pages":2}` | 400 JSON inválido; 404 dataset inexistente |
| qualquer | outra rota | — | 404 `{"error":"not_found"}` |

HTML normativo da listagem:

```html
<table id="editais" data-page="1" data-total-pages="2">
  <thead><tr><th>Edital</th><th>Órgão</th>...</tr></thead>
  <tbody>
    <tr data-natural-key="ED-2026-0001">
      <td data-field="natural_key">ED-2026-0001</td>
      <td data-field="titulo">Aquisição de equipamentos</td>
      <td data-field="orgao">Secretaria de Educação</td>
      <td data-field="modalidade">PREGAO_ELETRONICO</td>
      <td data-field="data_publicacao">2026-01-02</td>
      <td data-field="data_encerramento">2026-01-20</td>
      <td data-field="valor_estimado">R$ 1.500,00</td>
      <td data-field="situacao">aberto</td>
      <td data-field="url_detalhe">/editais/ED-2026-0001</td>
    </tr>
  </tbody>
</table>
<nav><a rel="next" href="/editais?page=2">Próxima</a></nav>
```

- Última página: sem `rel="next"`, `data-total-pages` coerente.
- Página fora do intervalo: 200 com `<tbody></tbody>` e sem `next` (não é erro).
- Injeção de falha (somente teste): `?fail=500` → 500; `?fail=malformed` → 200 com HTML truncado.
- Datasets `v1.json` (12 registros/2 páginas), `v2.json` (1 incluído, 1 alterado, 1 removido), `v3.json` (inclui 1 registro inválido para CA-04) e um `v4.json` com falha de página para o circuit breaker.
- Seleção por `--dataset v1` no comando `mock` ou via `POST /__admin/dataset`.

---

## 10. Contrato de CLI, configuração e logs

### 10.1 Comandos

```
python -m extrator init-db  --db data/extrator.db
python -m extrator run      --source mock-portal --db data/extrator.db [--config config/settings.toml]
python -m extrator mock     --host 127.0.0.1 --port 8765 --dataset v1
python -m extrator verify   --db data/extrator.db [--source mock-portal]
```

`run` imprime um JSON de resumo em stdout:

```json
{"run_id":"...","status":"completed","pages":2,"fetched":12,"valid":12,
 "inserted":9,"updated":2,"unchanged":1,"rejected":0,
 "removal_gate_ok":true,"removed":1,"duration_ms":842}
```

`verify` retorna 200-style JSON com contagens, órfãos de histórico, runs presas e `PRAGMA integrity_check`, sem alterar dados.

### 10.2 Exit codes

| Código | Significado |
|---|---|
| 0 | execução completa, gate aberto (ou sem remoções a marcar) |
| 2 | erro de uso/argumentos |
| 3 | sucesso parcial: válidos persistidos, mas houve rejeições/falha ⇒ gate fechado, remoções não avaliadas |
| 4 | falha de fonte (HTTP/parsing/paginação) ⇒ abortado, gate fechado |
| 5 | falha fatal local: config inválida, schema, lock, disco |

Cron deve tratar 0 como sucesso e alertar em 4/5; 3 é aviso.

### 10.3 `config/settings.toml` (completo)

```toml
[app]
name = "extrator-publico"
version = "0.1.0"
timezone = "America/Sao_Paulo"

[database]
path = "data/extrator.db"
busy_timeout_ms = 5000

[extractor]
request_timeout_s = 10
max_retries = 2                 # 3 tentativas totais
retry_backoff_s = 0.5
max_pages = 200
min_items_for_removal = 1
removal_max_ratio = 1.0         # 1.0 = desligado

[logging]
level = "INFO"
file = "logs/extrator.jsonl"
max_bytes = 10485760
backup_count = 5

[adapters.mock_portal]
source_id = "mock-portal"
base_url = "http://127.0.0.1:8765"
```

Sem segredos no arquivo. `config_hash` = SHA-256 do JSON canônico da config efetiva (mesma serialização da seção 5.2), gravado em `run.config_hash`.

### 10.4 Logs JSON (RF-08)

Uma linha JSON por evento, stdout + arquivo rotativo:

```json
{"ts":"2026-12-04T12:00:00.123Z","level":"INFO","event":"item_updated","run_id":"6f1c...","source_id":"mock-portal","natural_key":"ED-2026-0001","page":1,"old_hash":"a1...","new_hash":"b2...","changed_fields":["titulo"]}
```

Campos obrigatórios: `ts` (UTC ISO-8601 com ms), `level`, `event`, `run_id`, `source_id`. Catálogo de eventos: `run_started`, `page_fetched`, `page_failed`, `item_inserted`, `item_updated`, `item_restored`, `item_unchanged`, `item_rejected`, `removal_gate_evaluated`, `removal_scan_skipped`, `item_removed`, `run_finished`, `fatal_error`.

Nunca logar HTML bruto inteiro nem dados pessoais; payload rejeitado é truncado em 2 KB.

---

## 11. Modelo Pydantic e códigos de rejeição

`EditalRecord` (todos os campos obrigatórios salvo indicação):

| Campo | Tipo/regra |
|---|---|
| `natural_key` | `str`, pattern `^[A-Z0-9][A-Z0-9._/-]{2,63}$` |
| `titulo` | `str`, 3–300 |
| `orgao` | `str`, 2–200 |
| `modalidade` | enum `PREGAO_ELETRONICO \| CONCORRENCIA \| DISPENSA \| INEXIGIBILIDADE` |
| `data_publicacao` | `date` (ISO) |
| `data_encerramento` | `date \| None` |
| `valor_estimado_cents` | `int ≥ 0 \| None` |
| `situacao` | `str`, 2–40 |
| `url_detalhe` | `HttpUrl \| None` |

Config: `model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)`.

Códigos gravados em `extraction_error.error_code`:
`ROW_SHAPE_INVALID` (célula ausente), `MISSING_NATURAL_KEY`, `SCHEMA_INVALID` (Pydantic), `DUP_NATURAL_KEY`, `VALUE_PARSE_ERROR` (valor monetário/data). Todos contam em `items_rejected` e fecham o gate.

---

## 12. Banco de dados

Fonte normativa: `docs/schema.sql` (executado por `init-db`, copiado para `src/extrator/migrations/0001_init.sql`).

| Tabela | Papel |
|---|---|
| `source` | fontes/adaptadores |
| `run` | execução, contadores e decisão do gate |
| `run_page` | evidência por página (status, tentativas, itens) |
| `edital` | estado atual, identidade única, hash, soft delete |
| `edital_history` | auditoria append-only com snapshot |
| `extraction_error` | rejeições Pydantic com payload cru |
| `schema_version` | versão do esquema |

Pragmas por conexão: `journal_mode=WAL` (persistente), `foreign_keys=ON`, `synchronous=NORMAL`, `busy_timeout=5000`, `trusted_schema=OFF`.

Invariantes garantidos pelo banco: unicidade `(source_id, natural_key)`, imutabilidade da identidade, proibição de DELETE em `edital`, histórico append-only, coerência `removed` ⇔ `removed_at`, no máximo uma run `running` por fonte.

---

## 13. Estratégia de testes e rastreabilidade

| Critério | Teste |
|---|---|
| CA-01 | E2E: mock v1 → 1ª run → `edital` com 12 linhas ativas, contadores |
| CA-02 | E2E: v1 → v2, edital alterado gera `update`, mesmo `id`, `row_version=2` |
| CA-03 | E2E: v1 → v2 sem o registro, gate aberto ⇒ `status='removed'`, histórico `remove` |
| CA-04 | E2E: v3 com registro inválido ⇒ válidos persistidos, exit 3, `extraction_error`, gate fechado, zero remoções |
| CA-05 | `PRAGMA journal_mode` = `wal` |
| CA-06 | cada linha do log é JSON com `ts` e `event` |
| CA-07 | registry contém apenas `mock-portal`; motor não importa `mock_portal` |
| Diretriz 1 | alterar só `titulo`: 1 linha, sem `remove`; hash muda |
| Diretriz 1 | DELETE direto em `edital` levanta `IntegrityError` |
| Diretriz 2 | `?fail=500`, `?fail=malformed`, rejeição e lote vazio ⇒ gate fechado e nenhuma remoção |
| Diretriz 3 | histórico imutável; `removed_at` preenchido; `v_edital_ativo` exclui removidos |
| Concorrência | segunda execução simultânea falha com exit 5 (lock) |

Testes de aceite usam banco temporário (`tmp_path`) e mock em porta efêmera; nenhum teste toca `data/` real.

---

## 14. Cobertura dos requisitos do PRD

| RF | Onde é atendido |
|---|---|
| RF-01 | CLI + cron/systemd; §10.1, tarefa T-14 |
| RF-02 | Mock server com paginação e datasets variáveis; §9, T-08 |
| RF-03 | `MockPortalAdapter` via Protocol; §8, T-07 |
| RF-04 | Pydantic estrito + `extraction_error`, sem interromper válidos; §11, T-05/T-09 |
| RF-05 | INSERT apenas se identidade inexistente; §5.3, T-09 |
| RF-06 | SHA-256 canônico, UPDATE na mesma linha; §5, T-05/T-09 |
| RF-07 | Fase B com gate + soft delete; §6, T-10/T-11 |
| RF-08 | Logs JSON com catálogo de eventos; §10.4, T-03 |
| RF-09 | `journal_mode=WAL`, pragmas; §12, T-06 |
| RF-10 | Adapter Pattern, registry, motor desacoplado; §8, T-07 |
| RNF-01/02 | 100% local, dependências gratuitas; §2 |
| RNF-03/04 | Python 3.12.3 + Pydantic 2.9.2; §2, §11 |
| RNF-05/06 | SQLite WAL + logs JSON; §10.4, §12 |
| RNF-07 | Protocol + registry; §8 |
| RNF-08 | Suíte E2E repetível; §13 |

Nenhum RF fica sem implementação prevista; nenhum item fora de escopo do PRD foi introduzido.

---

## 15. Riscos e limites conhecidos

1. **Apenas o mock é validado.** Portais reais trazem HTML irregular, anti-bot e rate limit; ficam para fase futura, sem mudar o motor.
2. **SQLite tem um writer.** Adequado ao volume local; o `flock` + índice único cobrem a concorrência.
3. **Enum de modalidade é rígido.** Valor novo na fonte vira rejeição — comportamento desejado (gate fecha), ajuste é mudança de contrato, não silenciosa.
4. **Quebra de paginação** pode esconder registros; o gate G1/G2/G8 impede remoção em massa nesse caso.
5. **Relógio:** timestamps em UTC no banco/log; timezone só para exibição.
6. **Sem retenção/expurgo** de removidos no MVP (por design de auditoria).

---

## 16. Critério de pronto da Fase 2

- `docs/02-ARQUITETURA.md`, `docs/schema.sql` e `docs/03-PLANO-TAREFAS.md` aprovados pelo usuário.
- `schema.sql` executa limpo em SQLite 3.45.1 e passa nos testes de invariantes.
- Nenhum código de aplicação criado antes do aceite.
