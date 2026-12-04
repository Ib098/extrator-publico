# 04 — Auditoria de Segurança (AppSec) e Compliance

**Projeto:** `extrator-publico`  
**Escopo:** `~/OpenBot/Shared/extrator-publico` (`src/extrator/`, `scripts/run_local.sh`, `config/settings.toml`, `docs/schema.sql`, `pyproject.toml`, `requirements*.txt`)  
**Data da Auditoria:** 2026-12-04  
**Status de Segurança:** **LIBERADO** (0 achados `[BLOQUEANTE]`; 2 achados `[RECOMENDAÇÃO]`)

---

## 1. Sumário Executivo

A auditoria de segurança de aplicações (AppSec) e conformidade técnica/LGPD/licenças sobre o código-fonte, configurações, esquema SQLite e dependências do projeto `extrator-publico` **não identificou vulnerabilidades bloqueantes**.

Todos os controles críticos previstos em `docs/02-ARQUITETURA.md` e `docs/schema.sql` estão implementados e verificados no código:
- Conexões de escrita/leitura do motor usam `PRAGMA trusted_schema = OFF`, `PRAGMA foreign_keys = ON` e `PRAGMA journal_mode = WAL`;
- O subcomando `verify` opera em conexão dedicada com `PRAGMA query_only = ON`;
- Todas as consultas SQL utilizam *bind parameters* (`?`), sem interpolação de entrada externa;
- O parsing HTML utiliza `BeautifulSoup(..., "html.parser")` com extração estrita de texto/atributos e o servidor mock escapa valores dinâmicos com `html.escape`;
- Não há segredos, tokens ou credenciais em `config/settings.toml`, código-fonte ou scripts, e logs/rejeições aplicam truncamento UTF-8 de `2048` bytes (`2 KB`);
- O `mock_server` restringe seu bind padrão a `127.0.0.1`;
- Triggers SQLite protegem `edital` contra `DELETE` físico e alteração de identidade (`source_id`, `natural_key`), e protegem `edital_history` contra `UPDATE` e `DELETE`;
- Todas as dependências diretas e transitivas possuem licenças permissivas ou compatíveis (`MIT`, `Apache-2.0`, `BSD-3-Clause`, `BSD-2-Clause`, `PSF-2.0`, `MPL-2.0`).

---

## 2. Verificação dos Pontos Críticos da Arquitetura

| Controle Verificado | Evidência (Arquivo:Linha) | Resultado |
|---|---|---|
| `PRAGMA query_only = ON` no `verify` | `src/extrator/cli.py:363` (`verify_db`) | **Conforme** |
| `PRAGMA trusted_schema = OFF` nas conexões | `src/extrator/db.py:62` (`connect`), `docs/schema.sql:18`, `src/extrator/migrations/0001_init.sql:18` | **Conforme** (ver Rec. #1 para `verify_db`) |
| `docs/schema.sql` idêntico à migração | `cmp -s docs/schema.sql src/extrator/migrations/0001_init.sql` (`SCHEMA_IDENTICAL`) | **Conforme** |
| Queries SQL parametrizadas | `src/extrator/cli.py`, `src/extrator/db.py`, `src/extrator/engine/ingest.py`, `persistence.py`, `pipeline.py`, `removal.py` | **Conforme** |
| Parsing HTML seguro | `src/extrator/adapters/mock_portal.py:185` (`BeautifulSoup(html, "html.parser")`), `:225` (`get_text`) | **Conforme** |
| Ausência de segredos em `config/settings.toml` e código | `config/settings.toml:1-26`; busca por padrões de segredos em `src/`, `config/`, `scripts/` sem ocorrências | **Conforme** |
| Truncamento de payload nos logs JSON (2 KB) | `src/extrator/logging_setup.py:19` (`PAYLOAD_LIMIT_BYTES = 2048`), `:68-87` (`truncate_payload`), `:111-120` (`JsonFormatter.format`); `src/extrator/engine/ingest.py:134-140` | **Conforme** |
| Bind do `mock_server` restrito a `127.0.0.1` | `src/extrator/mock_server/app.py:21` (`DEFAULT_HOST = "127.0.0.1"`), `src/extrator/cli.py:472` | **Conforme** (ver Rec. #2) |
| Triggers de imutabilidade em `edital` | `docs/schema.sql:147-159` (`trg_edital_identity_immutable`, `trg_edital_no_hard_delete`), `:162-167` (`trg_edital_soft_delete_timestamps`) | **Conforme** |
| Triggers append-only em `edital_history` | `docs/schema.sql:188-198` (`trg_history_no_update`, `trg_history_no_delete`) | **Conforme** |

---

## 3. Checklist Técnico (OWASP Top 10, Dados Sensíveis e Scripts)

### (a) Busca por segredos e tokens hardcoded
- **Resultado:** Nenhum achado.
- **Evidências:** `config/settings.toml:1-26` contém apenas metadados da aplicação, caminhos locais (`data/extrator.db`, `logs/extrator.jsonl`), parâmetros de timeout/retentativa e `base_url = "http://127.0.0.1:8765"`. A varredura em `src/`, `config/` e `scripts/` por `password`, `secret`, `api_key`, `token`, `bearer`, `authorization` não retornou ocorrências.

### (b) SQL Injection, XSS, SSRF e Path Traversal
- **SQL Injection:** Todas as operações SQL usam placeholders `?`. Em `src/extrator/db.py:60`, `PRAGMA busy_timeout` interpola `int(busy_timeout_ms)` após validação (`busy_timeout_ms < 1` rejeitado em `db.py:46` e tipagem inteira em `config.py:192`). Em `src/extrator/cli.py:341-347`, `_stuck_runs` concatena apenas cláusula literal estática `" AND source_id = ?"` com parâmetro vinculado.
- **XSS / Parsing HTML:** `MockPortalAdapter._parse_page` (`src/extrator/adapters/mock_portal.py:185`) usa o parser padrão `html.parser` do BeautifulSoup e extrai apenas strings (`get_text`) e atributos (`data-field`, `data-natural-key`, `data-total-pages`). No servidor de teste, `render_listing` (`src/extrator/mock_server/app.py:84,87,110`) e `render_detail` (`app.py:122-125,131`) aplicam `html.escape(...)` em todos os valores interpolados.
- **SSRF:** `config.py:255` restringe `base_url` aos esquemas `http://` ou `https://`. `MockPortalAdapter.fetch_page` (`mock_portal.py:139-141`) define `timeout=self.timeout_s` em todas as requisições. Não há endpoint de usuário que receba URLs arbitrárias; o único consumidor é a configuração local.
- **Path Traversal / Execução de Shell:** `scripts/run_local.sh:5` usa `set -euo pipefail`, aspas em todas as expansões de variáveis e passa `HOST`/`PORT` via `sys.argv` ao healthcheck Python embutido (`scripts/run_local.sh:50-56`), evitando injeção em código inline. Não há chamadas a `eval`, `exec`, `pickle`, `yaml.load` ou `subprocess(..., shell=True)` no código-fonte.

### (c) Autenticação e Autorização (IDOR / Controle de Acesso)
- **Aplicabilidade:** Ferramenta CLI local sem API multiusuário ou sessão autenticada em produção. O controle de concorrência local é feito por lock exclusivo `fcntl.flock` (`src/extrator/db.py:158-181`, `src/extrator/cli.py:194`) e índice único `ux_run_running_per_source` (`docs/schema.sql:76-77`).
- **Mock Server:** Destinado exclusivamente a testes locais em `127.0.0.1` (`src/extrator/mock_server/app.py:1-4`).

### (d) CORS e Cabeçalhos de Segurança
- **Aplicabilidade:** O sistema atua como cliente HTTP (`requests.Session`) contra fonte HTML configurada. O `mock_server` não expõe cabeçalhos CORS permissivos (`Access-Control-Allow-Origin: *` ausente em `src/extrator/mock_server/app.py:146-160`).

### (e) Vazamento de Dados Pessoais (PII / LGPD) em Logs e Erros
- **Modelo de Dados e Fixtures:** `EditalRecord` (`src/extrator/models.py:147-155`) e os datasets de teste (`src/extrator/mock_server/datasets/v1.json`) tratam exclusivamente dados públicos institucionais de licitações (chave natural, título, órgão público, modalidade, datas, valor estimado, situação e URL de detalhe), sem coleta de CPF, e-mail, telefone ou dados pessoais identificáveis.
- **Logs e Erros:** `JsonFormatter` (`src/extrator/logging_setup.py:97-121`) e `store_rejection` (`src/extrator/engine/ingest.py:134-140`) limitam strings, payloads e stack traces a `2048` bytes UTF-8 via `truncate_payload`, impedindo crescimento descontrolado ou despejo integral de páginas HTML em `logs/extrator.jsonl` e na tabela `extraction_error`.

### (f) Conformidade de Licenças nas Dependências
Verificação executada diretamente sobre os metadados instalados em `.venv/site-packages` (e `pyproject.toml` / `requirements*.txt`):

| Pacote | Versão | Uso | Licença | Situação |
|---|---|---|---|---|
| `pydantic` | `2.9.2` | Produção | `MIT` | Compatível |
| `pydantic_core` | `2.23.4` | Transitiva (`pydantic`) | `MIT` | Compatível |
| `annotated-types` | `0.8.0` | Transitiva (`pydantic`) | `MIT` | Compatível |
| `typing_extensions` | `4.16.0` | Transitiva (`pydantic`) | `PSF-2.0` | Compatível |
| `requests` | `2.32.3` | Produção | `Apache-2.0` | Compatível |
| `urllib3` | `2.8.0` | Transitiva (`requests`) | `MIT` | Compatível |
| `certifi` | `2026.11.20` | Transitiva (`requests`) | `MPL-2.0` | Compatível |
| `charset-normalizer` | `3.5.3` | Transitiva (`requests`) | `MIT` | Compatível |
| `idna` | `3.21` | Transitiva (`requests`) | `BSD-3-Clause` | Compatível |
| `beautifulsoup4` | `4.12.3` | Produção | `MIT` | Compatível |
| `soupsieve` | `4.1.4` | Transitiva (`beautifulsoup4`) | `MIT` | Compatível |
| `pytest` | `8.3.3` | Desenvolvimento | `MIT` | Compatível |
| `pytest-cov` | `5.0.0` | Desenvolvimento | `MIT` | Compatível |
| `coverage` | `7.18.0` | Transitiva (`pytest-cov`) | `Apache-2.0` | Compatível |
| `pluggy` | `1.7.0` | Transitiva (`pytest`) | `MIT` | Compatível |
| `iniconfig` | `2.3.1` | Transitiva (`pytest`) | `MIT` | Compatível |
| `packaging` | `26.4` | Transitiva (`pytest`) | `Apache-2.0 OR BSD-2-Clause` | Compatível |

Nenhuma dependência possui licença copyleft restritiva (`GPL`/`AGPL`).

---

## 4. Achados Classificados

### Bloqueantes (`[BLOQUEANTE]`)
Nenhum achado bloqueante identificado.

### Recomendações (`[RECOMENDAÇÃO]`)

1. **`[RECOMENDAÇÃO]` — Aplicar `PRAGMA trusted_schema = OFF` na conexão de `verify_db`**
   - **Localização:** `src/extrator/cli.py:360-366` (`verify_db`)
   - **Descrição:** `db.connect` (`src/extrator/db.py:62`) define `PRAGMA trusted_schema = OFF`, mas `verify_db` abre `sqlite3.connect(str(path), timeout=5.0)` diretamente e aplica `PRAGMA query_only = ON`, `PRAGMA foreign_keys = ON` e `PRAGMA busy_timeout = 5000`, omitindo `PRAGMA trusted_schema = OFF`.
   - **Risco / Vetor:** Caso `extrator verify` seja executado contra um arquivo `.db` adulterado por terceiros com triggers ou views maliciosas contendo funções SQL inseguras, `trusted_schema = OFF` adiciona camada extra de contenção (embora `query_only = ON` já bloqueie escritas e o arquivo `.db` seja local).
   - **Recomendação:** Adicionar `connection.execute("PRAGMA trusted_schema = OFF")` logo após `PRAGMA query_only = ON` em `src/extrator/cli.py:363`.

2. **`[RECOMENDAÇÃO]` — Limitar `Content-Length` no `POST /__admin/dataset` do servidor mock**
   - **Localização:** `src/extrator/mock_server/app.py:212-214` (`MockRequestHandler.do_POST`) e `src/extrator/cli.py:472` (`cmd_mock`)
   - **Descrição:** `do_POST` lê `Content-Length` diretamente via `self.rfile.read(length)` sem teto de tamanho, e o subcomando `mock` aceita `--host` via CLI (embora o padrão seja `127.0.0.1`).
   - **Risco / Vetor:** Se o operador iniciar manualmente `extrator mock --host 0.0.0.0`, um cliente na rede poderia enviar um `Content-Length` muito grande no `POST /__admin/dataset`, provocando alocação excessiva de memória.
   - **Recomendação:** Manter a operação do mock exclusivamente em `127.0.0.1` e, em evolução futura, impor teto conservador para `length` (ex.: `65536` bytes) em `do_POST`, retornando `413 Payload Too Large` se excedido.

---

## 5. Parecer Final

- **Status de Segurança:** **LIBERADO**
- **Bloqueantes:** Nenhum (`0`).
- **Conformidade LGPD / Licenças / Arquitetura:** Aprovada.
- **Integridade do workspace:** Nenhum arquivo de código-fonte foi alterado e nenhum arquivo residual foi deixado em `data/` ou `logs/`.
