# docs/03-PLANO-TAREFAS.md — Divisão de tarefas de Engenharia

**Projeto:** extrator-publico — Fase 2 (arquitetura) → Fase 3 (codificação)
**Base:** `docs/01-PRD.md`, `docs/02-ARQUITETURA.md`, `docs/schema.sql`
**Regra de liberação:** nenhuma tarefa abaixo inicia antes do aceite do usuário sobre a Fase 2.

---

## 1. Como a fila está dividida

| Senioridade | Recebe | Não recebe |
|---|---|---|
| **Júnior** | tarefas mecânicas, com contrato fechado e teste pronto: bootstrap, config, logging, CLI/init-db, mock server e fixtures, documentação operacional, testes unitários dos próprios módulos | transações, hash canônico, upsert, gate, remoção, migrações |
| **Pleno** | núcleo de dados e regras: modelos Pydantic, hash canônico, camada SQLite, adaptador, pipeline, gate, remoção, E2E | — |

Toda tarefa de Júnior tem: arquivo exato, assinatura de função, exemplo de entrada/saída e teste que deve passar. Dúvida de contrato → parar e perguntar ao Tech Lead, não inventar.

---

## 2. Ondas de execução

```mermaid
gantt
    title Ondas (dias úteis, 1 Pleno + 1 Júnior)
    dateFormat  YYYY-MM-DD
    axisFormat  %d/%m
    section Onda 1
    T-01 Bootstrap            :t1, 2026-12-07, 1d
    T-02 Config               :t2, after t1, 1d
    T-03 Logging JSON         :t3, after t1, 1d
    T-05 Modelos + hash       :t5, after t1, 2d
    T-08 Mock server          :t8, after t1, 2d
    section Onda 2
    T-04 CLI + init-db        :t4, after t2 t3, 1d
    T-06 Camada SQLite        :t6, after t5, 2d
    T-07 Adaptador mock       :t7, after t8, 2d
    T-10 Gate (puro)          :t10, after t5, 1d
    section Onda 3
    T-09 Pipeline + upsert    :t9, after t6 t7, 2d
    T-11 Remoção + histórico  :t11, after t6 t10, 1d
    section Onda 4
    T-12 Testes unitários     :t12, after t4 t7, 1d
    T-13 E2E CA-01..CA-07     :t13, after t9 t11, 2d
    T-14 Operação + README    :t14, after t13, 1d
    T-15 Verify + revisão     :t15, after t13, 1d
```

Caminho crítico: T-01 → T-05 → T-06 → T-09 → T-13 → T-14. Júnior pode trabalhar em T-08 em paralelo desde o dia 1.

---

## 3. Tarefas

### T-01 — Bootstrap do repositório e dependências fixas
**Júnior · 1 dia · sem dependências**
Criar a árvore da §3 da arquitetura, `pyproject.toml`, `requirements.txt` (`pydantic==2.9.2`, `requests==2.32.3`, `beautifulsoup4==4.12.3`), `requirements-dev.txt` (`pytest==8.3.3`, `pytest-cov==5.0.0`), `.python-version` (`3.12.3`), `.gitignore` (`data/`, `logs/`, `__pycache__/`, `.pytest_cache/`, `*.db*`), `README.md` esqueleto e `src/extrator/__init__.py` com `__version__ = "0.1.0"`.
**Pronto quando:** `python -m compileall src` passa e `pip install -r requirements-dev.txt` instala as versões exatas.

### T-02 — Configuração tipada e `config_hash`
**Júnior · 1 dia · T-01**
`config.py`: carregar TOML com `tomllib`, validar faixas (timeout > 0, `max_retries` 0–2, `min_items_for_removal ≥ 1`), expor dataclasses `AppConfig`, `DatabaseConfig`, `ExtractorConfig`, `LoggingConfig`, `AdapterConfig`; erro `ConfigError` com caminho e chave inválida; `config_hash()` com a serialização canônica da §5.2 da arquitetura. Criar `config/settings.toml` exatamente como a §10.3.
**Pronto quando:** testes cobrem TOML válido, chave ausente, tipo errado e hash estável entre execuções.

### T-03 — Logging estruturado JSON
**Júnior · 1 dia · T-01**
`logging_setup.py`: `JsonFormatter` (UTF-8, `ts` UTC com ms, `level`, `event`, `run_id`, `source_id`, extras), `setup_logging(cfg)`, `RotatingFileHandler` + stdout. Catálogo de eventos em constante `EVENTS`. Nunca serializar HTML bruto; truncar payload em 2 KB.
**Pronto quando:** cada linha de `logs/extrator.jsonl` é `json.loads` válido e contém `ts`/`event`.

### T-04 — CLI, exit codes e `init-db`
**Júnior · 1 dia · T-02, T-03**
`cli.py` + `__main__.py` com `argparse` e subcomandos `init-db`, `run`, `mock`, `verify`. `init-db` aplica `src/extrator/migrations/0001_init.sql` e imprime `{"db": "...", "schema_version": 1}`. Mapear exceções para exit codes 2/3/4/5 conforme §10.2. `run` e `verify` podem entrar como stub que levanta `NotImplementedError` nesta tarefa.
**Pronto quando:** `init-db` cria banco com `PRAGMA journal_mode=wal`; argumento inválido retorna 2.

### T-05 — Modelo Pydantic, normalização e hash canônico
**Pleno · 2 dias · T-01**
`models.py`: `EditalRecord` da §11, normalização (NFC, espaços, datas ISO, URL absoluta), conversão de moeda `R$ 1.234,56` → `123456` em função separada do adaptador (`parse_brl_cents`). `canonical.py`: `canonical_payload(record) -> dict`, `content_hash(record) -> str` exatamente como a §5.2.
**Testes obrigatórios:** reordenar chaves não muda hash; espaço extra não muda hash; mudar `titulo` muda hash; dois registros de fontes diferentes com mesmo conteúdo têm hash igual; campo extra é rejeitado; `natural_key` inválida é rejeitada.
**Pronto quando:** 100% dos testes de `test_canonical.py` e `test_models.py` passam.

### T-06 — Camada SQLite, migração e transações
**Pleno · 2 dias · T-05**
`db.py`: `connect(path)` com `foreign_keys=ON`, `synchronous=NORMAL`, `busy_timeout` da config, `journal_mode=WAL` verificado; `apply_migrations()`; context manager `transaction(immediate=True)`; `acquire_lock(data/.lock)` com `fcntl.flock`; recuperação de runs `running` → `aborted` (`process_interrupted`). Copiar `docs/schema.sql` para `migrations/0001_init.sql` sem alterações.
**Pronto quando:** banco novo sobe com `schema_version=1`; dois processos não pegam o lock; rollback em exceção não deixa escrita parcial.

### T-07 — Adaptador base + `MockPortalAdapter`
**Pleno · 2 dias · T-08**
`adapters/base.py` (Protocol `Adapter`, `PageResult`, erros) e `adapters/mock_portal.py`: `requests.Session` com timeout, até 3 tentativas em timeout/5xx/conexão (backoff 0,5 s e 1 s, sem retry em 4xx), parsing por `data-field`/`data-natural-key`, `rel=next`, `data-total-pages`; tradução de modalidade e `parse_brl_cents`; URL relativa → absoluta. `adapters/__init__.py` com registry.
**Pronto quando:** integração contra o mock extrai 12 itens em 2 páginas; página vazia finaliza; `fail=500` esgota retries e levanta `SourceUnavailableError`; `fail=malformed` levanta `ParseError`.

### T-08 — Servidor mock, fixtures e contrato HTTP
**Júnior · 2 dias · T-01**
`mock_server/app.py` com `http.server.ThreadingHTTPServer` em `127.0.0.1`, rotas e códigos da §9, datasets `v1..v4.json` (v2: 1 incluído, 1 alterado, 1 removido; v3: 1 inválido; v4: página com falha), `POST /__admin/dataset`, `?fail=500` e `?fail=malformed`. HTML exatamente com os atributos `data-*` da §9.
**Pronto quando:** `tests/integration/test_mock_server.py` valida 200/400/404/500 e o HTML obrigatório; servidor sobe em porta efêmera nos testes.

### T-09 — Pipeline de ingestão e persistência incremental
**Pleno · 2 dias · T-05, T-06, T-07**
`engine/ingest.py` + `engine/persistence.py` + `engine/pipeline.py`: fase A página a página com commit, dedupe em memória por `natural_key`, decisão da §5.3 (insert/update/restore/unchanged), histórico com `changed_fields`, atualização de `last_seen_*`, contadores em `run`/`run_page`, rejeições em `extraction_error`, log de cada item. Sem varredura de remoções nesta tarefa.
**Pronto quando:** v1→v2 mantém o mesmo `id` para o registro alterado, `row_version=2`, histórico `update`, nenhum `remove`; reexecutar v1 sem mudanças não altera hash nem cria histórico.

### T-10 — Avaliador do gate de remoções
**Pleno · 1 dia · T-05**
`engine/gate.py`: `evaluate_gate(...) -> GateDecision` puro, condições G1–G9 da §6.2, motivos determinísticos e ordenados, `removal_max_ratio` opcional. Sem banco, sem rede.
**Testes obrigatórios:** cada condição isolada fecha o gate com o motivo correto; todas verdadeiras abre; lote vazio fecha; razão de removidos acima do limite fecha.
**Pronto quando:** tabela-verdade completa coberta em `test_gate.py`.

### T-11 — Remoção transacional, soft delete e restauração
**Pleno · 1 dia · T-06, T-10**
`engine/removal.py`: executar somente com `GateDecision.ok`; `BEGIN IMMEDIATE`, seleção por `last_seen_run_id <> run`, updates de soft delete, um `edital_history('remove')` por registro com snapshot, atualização de `run` (`removal_gate_ok`, `removal_gate_reason`, `removal_scan_executed`, `items_removed`); gate fechado grava decisão e loga `removal_scan_skipped`. Restauração no reaparecimento fica coberta pela T-09.
**Pronto quando:** gate fechado não altera nenhum `status`; gate aberto marca exatamente os ausentes; falha no meio faz rollback total; nenhum `DELETE` é emitido.

### T-12 — Testes unitários de apoio
**Júnior · 1 dia · T-04, T-07**
Completar `tests/unit/test_config.py`, `test_logging.py` e `tests/integration/test_adapter_mock.py`; fixtures compartilhadas em `conftest.py` (banco temporário, servidor em porta efêmera, dataset). Não testar regra de negócio (é do Pleno).
**Pronto quando:** `pytest tests/unit tests/integration -q` verde e sem dependência de `data/`.

### T-13 — Testes de aceite CA-01..CA-07 e diretrizes
**Pleno · 2 dias · T-08, T-09, T-11**
`tests/e2e/test_acceptance.py` cobrindo a matriz da §13 da arquitetura, incluindo: identidade vs. conteúdo, circuit breaker nos três modos de falha, soft delete, histórico append-only, DELETE bloqueado, `PRAGMA journal_mode`, log JSON, registry com um adaptador. Cada teste usa `tmp_path` e mock próprio.
**Pronto quando:** todos os CA passam de forma repetível (2 execuções seguidas sem estado residual).

### T-14 — Operação local e agendamento
**Júnior · 1 dia · T-13**
`README.md` final: instalação, `init-db`, subir mock, rodar, interpretar exit codes, localizar logs e banco, exemplo de cron (`*/30 * * * * cd ... && .venv/bin/python -m extrator run ...`) e de `systemd` timer, backup do `.db` com WAL (usar `sqlite3 .backup`). Script `scripts/run_local.sh` com `set -euo pipefail`.
**Pronto quando:** alguém segue o README em VM limpa e chega a uma execução completa com exit 0.

### T-15 — `verify`, observabilidade e revisão final
**Pleno · 1 dia · T-13**
`verify` (contagens, `PRAGMA integrity_check`, históricos órfãos, runs presas), resumo JSON do `run` em stdout, conferência dos campos de log. Revisão de aderência RF-01..RF-10 e das três diretrizes; abrir itens para QA/AppSec.
**Pronto quando:** checklist da §14 da arquitetura assinado e `verify` retorna `ok: true` no banco de aceite.

---

## 4. Resumo da fila

| ID | Tarefa | Dono | Dias | Depende de |
|---|---|---|---|---|
| T-01 | Bootstrap e versões | Júnior | 1 | — |
| T-02 | Config + hash | Júnior | 1 | T-01 |
| T-03 | Logging JSON | Júnior | 1 | T-01 |
| T-04 | CLI + init-db | Júnior | 1 | T-02, T-03 |
| T-05 | Pydantic + hash canônico | Pleno | 2 | T-01 |
| T-06 | SQLite + migração + lock | Pleno | 2 | T-05 |
| T-07 | Adaptador mock | Pleno | 2 | T-08 |
| T-08 | Mock server + fixtures | Júnior | 2 | T-01 |
| T-09 | Pipeline + upsert | Pleno | 2 | T-05, T-06, T-07 |
| T-10 | Gate de remoções | Pleno | 1 | T-05 |
| T-11 | Remoção + histórico | Pleno | 1 | T-06, T-10 |
| T-12 | Testes unitários | Júnior | 1 | T-04, T-07 |
| T-13 | E2E CA-01..CA-07 | Pleno | 2 | T-08, T-09, T-11 |
| T-14 | Operação + README | Júnior | 1 | T-13 |
| T-15 | Verify + revisão | Pleno | 1 | T-13 |

**Esforço:** 12 dias de Pleno + 6 dias de Júnior, ~2 semanas com as duas pessoas em paralelo.

---

## 5. Definição de pronto (vale para toda tarefa)

1. Código em `src/extrator/` conforme a árvore aprovada; nada fora dela.
2. `pytest -q` verde; nenhum teste depende de `data/` ou de porta fixa.
3. Nenhum `DELETE` em `edital`; nenhuma remoção sem gate aberto.
4. Logs em JSON válido, sem HTML bruto e sem segredo.
5. Tipo/contrato documentado na docstring quando a assinatura não for óbvia.
6. Revisão do Pleno antes de merge; Júnior não altera `engine/` nem `db.py`.

## 6. Fora de escopo da Fase 3

Adaptadores de portais reais, API REST, GUI, autenticação, Docker, banco diferente de SQLite, agendamento distribuído. Qualquer um exige novo PRD/arquitetura.

---

**Próximo passo:** validação do usuário sobre `02-ARQUITETURA.md` e `schema.sql`. Somente após o aceite a fila acima é liberada para codificação.
