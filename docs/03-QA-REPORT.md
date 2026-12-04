# docs/03-QA-REPORT.md — Relatório de Auditoria de QA (Fase 4)

**Projeto:** `extrator-publico`  
**Diretório auditado:** `~/OpenBot/Shared/extrator-publico`  
**Referências:** `docs/01-PRD.md`, `docs/02-ARQUITETURA.md`, `docs/schema.sql`  
**Veredito:** **APROVADO**

---

## 1. Resumo Executivo

- **Suíte automatizada (`.venv/bin/python -m pytest -q`):** **201 testes coletados e aprovados** (`[100%]`, exit code `0`).
- **Critérios de Aceite (CA-01 a CA-07):** todos aderentes e validados em execução E2E real e nos testes automatizados.
- **Requisitos Funcionais (RF-01 a RF-10):** todos atendidos sem itens fora de escopo.
- **Diretrizes Obrigatórias (1, 2 e 3):** todas cumpridas e protegidas tanto na camada de motor quanto por `CHECK` constraints e `TRIGGER`s no SQLite.
- **CLI e Operação:** exit codes `0`, `3`, `4` e `5` validados em terminal real; `verify` validado em banco íntegro (`ok: true`, exit `0`) e em cenários de anomalia (fonte ausente e `run` presa em `running`, ambos `ok: false`, exit `5`); `./scripts/run_local.sh` validado em execuções repetidas e transição de datasets (`v1 -> v1 -> v2 -> v1`).
- **Higiene do workspace:** nenhum código de produção foi alterado; diretórios `data/` e `logs/` permaneceram vazios após a auditoria (todas as execuções usaram `/tmp/qa_*` com limpeza automática).

---

## 2. Evidências da Suíte Automatizada

Comando executado em `~/OpenBot/Shared/extrator-publico`:

```bash
.venv/bin/python -m pytest -q
```

- Resultado: `201` testes coletados, `100%` aprovados, **exit code `0`**.
- Os 15 testes E2E de `tests/e2e/test_acceptance.py` cobrem `CA-01` a `CA-07`, Diretrizes 1, 2 e 3 e concorrência (`LockHeldError` -> exit `5`).

---

## 3. Validação em Terminal (DB/CONFIG temporários)

### 3.1 Exit Codes da CLI (`0`, `3`, `4`, `5`)

Executado via `.venv/bin/python -m extrator` contra servidor mock em porta efêmera (`127.0.0.1:34403`) e banco/config temporários:

| Cenário | Comando / Dataset | Exit Code Esperado | Exit Code Obtido | Resumo Observado |
|---|---|---|---|---|
| Inicialização | `init-db --db "$DB"` | `0` | `0` | `{"db": "...", "schema_version": 1}` |
| Coleta limpa (`v1`) | `run --source mock-portal` | `0` | `0` | `status="completed"`, `pages=2`, `fetched=12`, `valid=12`, `inserted=12`, `removal_gate_ok=true`, `removed=0` |
| Rejeição parcial (`v3`) | `POST /__admin/dataset` -> `v3` + `run` | `3` | `3` | `status="completed"`, `pages=3`, `fetched=13`, `valid=12`, `unchanged=12`, `rejected=1` (`ED-2026-0099`, `SCHEMA_INVALID`), `removal_gate_ok=false`, `removal_gate_reason="VALIDATION_REJECTIONS"`, `removed=0` |
| Falha HTTP na página 2 (`v4`) | `POST /__admin/dataset` -> `v4` + `run` | `4` | `4` | `status="aborted"`, `pages=1`, `fetched=6`, `valid=6`, `unchanged=6`, `removal_gate_ok=false`, `removal_gate_reason="PAGINATION_NOT_TERMINATED;PAGE_COUNT_MISMATCH;HTTP_ERROR;RUN_ABORTED"`, `removed=0` |
| Config ausente | `run --config .../nao_existe.toml` | `5` | `5` | `{"error": "ConfigError", "message": "..."}` |

### 3.2 Subcomando `cli verify` (Somente Leitura)

Executado com `PRAGMA query_only = ON` verificado no código (`src/extrator/cli.py`):

1. **Banco íntegro (`--source mock-portal`):**
   - Exit code: **`0`**
   - Resultado: `"ok": true`, `"schema_version": 1`, `"integrity_check": "ok"`, `"counts": {"source": 1, "run": 1, "run_page": 2, "edital": 12, "edital_active": 12, "edital_removed": 0, "edital_history": 12, "extraction_error": 0}`, `"orphans"` todos `0`, `"stuck_runs": []`, todos os `checks` `true`.
2. **Fonte ausente (`--source fonte-inexistente`):**
   - Exit code: **`5`**
   - Resultado: `"ok": false`, `"checks.source_found": false`.
3. **Execução presa (`status = 'running'` inserida em `run`):**
   - Exit code: **`5`**
   - Resultado: `"ok": false`, `"stuck_runs": [{"id": "stuck-1", "source_id": "mock-portal", "started_at": "..."}]`, `"checks.no_stuck_runs": false`.

### 3.3 Repetibilidade de `./scripts/run_local.sh` e Fluxo `v1 -> v1 -> v2 -> v1`

Executado 4 vezes seguidas sobre o mesmo banco temporário (porta efêmera `127.0.0.1:36889`), sem alterar o repositório:

1. **Execução #1 (`DATASET=v1`):** exit `0` — `inserted=12, updated=0, restored=0, unchanged=0, removed=0`.
2. **Execução #2 (`DATASET=v1` repetido):** exit `0` — `inserted=0, updated=0, restored=0, unchanged=12, removed=0` (idempotência confirmada).
3. **Execução #3 (`DATASET=v2`):** exit `0` — `inserted=1` (`ED-2026-0013`), `updated=1` (`ED-2026-0001`), `unchanged=10`, `removed=1` (`ED-2026-0003`), `removal_gate_ok=true`.
4. **Execução #4 (`DATASET=v1` novamente):** exit `0` — `updated=1` (`ED-2026-0001`), `restored=1` (`ED-2026-0003` reativado), `unchanged=10`, `removed=1` (`ED-2026-0013`).

Estado final inspecionado no SQLite após as 4 execuções:
- `PRAGMA journal_mode` = **`wal`**
- `edital` total = `13` (`v_edital_ativo` = `12`)
- `edital_history` por tipo: `insert=13`, `update=2`, `remove=2`, `restore=1`
- `ED-2026-0001`: mesmo `id=1`, `row_version=3`, `status='active'`
- `ED-2026-0003`: mesmo `id=3`, `row_version=3`, `status='active'`, `removed_at=None`

### 3.4 Logs Estruturados JSONL

Verificadas **49 linhas** no arquivo `.jsonl` gerado durante a bateria de testes da CLI: todas são objetos JSON válidos contendo os campos obrigatórios `ts`, `level`, `event`, `run_id` e `source_id`.

---

## 4. Matriz de Aderência (PRD, Arquitetura e Diretrizes)

### 4.1 Critérios de Aceite (CA-01 a CA-07)

| Critério | Descrição Resumida | Status | Evidência |
|---|---|---|---|
| **CA-01** | Extração paginada do mock na VM e inserção em SQLite | Aprovado | `run` `v1` (2 páginas, 12 inseridos, exit `0`) + `test_ca01_v1_primeira_run_persiste_doze_ativos` |
| **CA-02** | Alteração de conteúdo detectada por SHA-256 gera `update` na mesma linha | Aprovado | `v1 -> v2` (`ED-2026-0001` manteve `id=1`, `row_version=2/3`) + `test_ca02_v1_para_v2_gera_update_mesmo_id_e_row_version_2` |
| **CA-03** | Registro ausente com gate aberto é marcado como `removed` | Aprovado | `v1 -> v2` (`ED-2026-0003` marcado `removed`, `edital_history` `remove`) + `test_ca03_gate_aberto_marca_ausente_como_removed` |
| **CA-04** | Inválido Pydantic é rejeitado em log/tabela sem abortar válidos | Aprovado | `v3` (`12` válidos persistidos, `1` rejeitado `SCHEMA_INVALID`, exit `3`, `0` remoções) + `test_ca04_v3_invalido_persiste_validos_e_fecha_gate` |
| **CA-05** | `PRAGMA journal_mode` retorna `wal` | Aprovado | `PRAGMA journal_mode = wal` confirmado no SQLite após `run_local.sh` + `test_ca05_journal_mode_wal_persistente` |
| **CA-06** | Logs em JSON estruturado com timestamp e evento | Aprovado | 49 linhas JSONL válidas com `ts`, `level`, `event`, `run_id`, `source_id` + `test_ca06_logs_sao_json_com_ts_e_event` |
| **CA-07** | Único adaptador acoplado é `mock-portal` via Adapter Pattern | Aprovado | `test_ca07_registry_apenas_mock_e_motor_nao_importa_adaptador` |

### 4.2 Requisitos Funcionais (RF-01 a RF-10)

| RF | Requisito | Status | Onde / Como Verificado |
|---|---|---|---|
| **RF-01** | Execução local por CLI e agendável na VM | Aprovado | `python -m extrator {init-db,run,mock,verify}`, `scripts/run_local.sh`, `README.md` |
| **RF-02** | Servidor mock local com paginação e variação (`v1..v4`) | Aprovado | `extrator mock`, `/healthz`, `/__admin/dataset`, datasets `v1`..`v4` |
| **RF-03** | Primeiro adaptador via Adapter Pattern | Aprovado | `src/extrator/adapters/base.py`, `mock_portal.py`, `registry` |
| **RF-04** | Validação estrita Pydantic + registro de rejeições sem parar válidos | Aprovado | `EditalRecord` (`strict=True`, `extra="forbid"`), `extraction_error`, `v3` -> exit `3` |
| **RF-05** | Persistência incremental (apenas novos como `insert`) | Aprovado | `v1` repetido resulta em `inserted=0, unchanged=12` |
| **RF-06** | Detecção de alteração por SHA-256 e `UPDATE` na mesma linha | Aprovado | `content_hash` SHA-256 canônico, `row_version` incrementado, `id` preservado |
| **RF-07** | Detecção de remoções entre execuções | Aprovado | `apply_removals` pós-gate na Fase B |
| **RF-08** | Logs estruturados JSON para extração, validação, persistência e erros | Aprovado | `extrator.jsonl` + stdout verificados |
| **RF-09** | SQLite em modo WAL | Aprovado | `PRAGMA journal_mode = wal` verificado |
| **RF-10** | Desacoplamento motor/fonte | Aprovado | `engine/` sem import de `mock_portal`/`mock_server` |

### 4.3 Três Diretrizes Obrigatórias

| Diretriz | Regra | Status | Evidência |
|---|---|---|---|
| **1. Identidade vs. Conteúdo** | Chave natural `(source_id, natural_key)` imutável e separada de `content_hash` | Aprovado | `trg_edital_identity_immutable` em `docs/schema.sql`; atualização preserva `id` e incrementa `row_version` |
| **2. Circuit Breaker de Remoções** | Remoções só após varredura limpa completa; falhas/rejeições fecham o gate | Aprovado | `v3` (rejeição) e `v4` (HTTP 500 pág. 2) fecharam o gate (`removal_gate_ok=false`, `removed=0`) + testes E2E |
| **3. Exclusão Lógica / Histórico Imutável** | `status='removed'`, `removed_at`, `edital_history` append-only | Aprovado | Triggers `trg_edital_no_hard_delete`, `trg_history_no_update`, `trg_history_no_delete`; `v_edital_ativo` exclui removidos |

---

## 5. Achados e Parecer Final

- **Defeitos Críticos / Altos encontrados:** `0`
- **Defeitos Médios / Baixos encontrados:** `0`
- **Observação operacional (informativa, sem impacto funcional):** na VM atual, devido à ausência de `python3-venv`/`ensurepip`, as dependências foram instaladas em `.venv/site-packages`, o que já está devidamente tratado em `scripts/run_local.sh` e documentado no `README.md`.

**Parecer Final:** **APROVADO** — A entrega atende integralmente aos requisitos do `docs/01-PRD.md`, à especificação de `docs/02-ARQUITETURA.md` e às garantias de `docs/schema.sql`, com 201 testes automatizados verdes e validação end-to-end repetível em terminal.
