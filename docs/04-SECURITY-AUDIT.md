# 04 — Auditoria de Segurança (AppSec) e Compliance

**Projeto:** `extrator-publico`  
**Escopo:** `/home/bruno/OpenBotDocker/extrator-publico` (`src/extrator/`, `src/extrator/exporter.py`, `src/extrator/cli.py`, `src/extrator/adapters/pncp.py`, `src/extrator/migrations/0002_add_uf.sql`, `.github/workflows/extrator.yml`, `site/`, `config/settings.toml`, `docs/schema.sql`, `requirements.txt`)  
**Data da Auditoria:** 2026-12-31 (atualizada na Onda 3 — Auditoria AppSec e Compliance da Onda 2: Exportador Estático, GitHub Actions e Vitrine GitHub Pages)  
**Status de Segurança:** **APROVADO COM RESSALVAS** (Onda 2/3: `0` Crítico, `0` Alto, `1` Médio, `4` Baixos, `3` Informativos; Fase 1/2 anterior: LIBERADO)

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
| `PRAGMA trusted_schema = OFF` nas conexões | `src/extrator/db.py:62` (`connect`), `src/extrator/cli.py:364` (`verify_db`, T-17), `docs/schema.sql:18`, `src/extrator/migrations/0001_init.sql:18` | **Conforme** |
| `docs/schema.sql` idêntico à migração | `cmp -s docs/schema.sql src/extrator/migrations/0001_init.sql` (`SCHEMA_IDENTICAL`) | **Conforme** |
| Queries SQL parametrizadas | `src/extrator/cli.py`, `src/extrator/db.py`, `src/extrator/engine/ingest.py`, `persistence.py`, `pipeline.py`, `removal.py` | **Conforme** |
| Parsing HTML seguro | `src/extrator/adapters/mock_portal.py:185` (`BeautifulSoup(html, "html.parser")`), `:225` (`get_text`) | **Conforme** |
| Ausência de segredos em `config/settings.toml` e código | `config/settings.toml:1-26`; busca por padrões de segredos em `src/`, `config/`, `scripts/` sem ocorrências | **Conforme** |
| Truncamento de payload nos logs JSON (2 KB) | `src/extrator/logging_setup.py:19` (`PAYLOAD_LIMIT_BYTES = 2048`), `:68-87` (`truncate_payload`), `:111-120` (`JsonFormatter.format`); `src/extrator/engine/ingest.py:134-140` | **Conforme** |
| Bind do `mock_server` restrito a `127.0.0.1` e teto de payload `POST /__admin/dataset` | `src/extrator/mock_server/app.py:21` (`DEFAULT_HOST = "127.0.0.1"`), `app.py:212-215` (teto `65536` bytes / HTTP 413, T-18), `src/extrator/cli.py:472` | **Conforme** |
| Adaptador `PNCPAdapter` (HTTP, timeouts, retentativas, rate limit, sem segredos/PII) | `src/extrator/adapters/pncp.py:32-36,142-155,213-285,309-349,374-418`, `config/settings.toml:28-30` | **Conforme** |
| Triggers de imutabilidade em `edital` | `docs/schema.sql:147-159` (`trg_edital_identity_immutable`, `trg_edital_no_hard_delete`), `:162-167` (`trg_edital_soft_delete_timestamps`) | **Conforme** |
| Triggers append-only em `edital_history` | `docs/schema.sql:188-198` (`trg_history_no_update`, `trg_history_no_delete`) | **Conforme** |

---

## 3. Checklist Técnico (OWASP Top 10, Dados Sensíveis e Scripts)

### (a) Busca por segredos e tokens hardcoded
- **Resultado:** Nenhum achado.
- **Evidências:** `config/settings.toml:1-30` contém apenas metadados da aplicação, caminhos locais (`data/extrator.db`, `logs/extrator.jsonl`), parâmetros de timeout/retentativa, `base_url = "http://127.0.0.1:8765"` (`mock_portal`) e `base_url = "https://pncp.gov.br/api/consulta/v1"` (`pncp`). Em `src/extrator/adapters/pncp.py:32-36`, `DEFAULT_HEADERS` define apenas `User-Agent`, `Accept` e `Accept-Encoding`. A varredura em `src/`, `src/extrator/adapters/pncp.py`, `config/` e `scripts/` por `password`, `secret`, `api_key`, `token`, `bearer`, `authorization` não retornou ocorrências.

### (b) SQL Injection, XSS, SSRF e Path Traversal
- **SQL Injection:** Todas as operações SQL usam placeholders `?`. Em `src/extrator/db.py:60`, `PRAGMA busy_timeout` interpola `int(busy_timeout_ms)` após validação (`busy_timeout_ms < 1` rejeitado em `db.py:46` e tipagem inteira em `config.py:192`). Em `src/extrator/cli.py:341-347`, `_stuck_runs` concatena apenas cláusula literal estática `" AND source_id = ?"` com parâmetro vinculado.
- **XSS / Parsing HTML:** `MockPortalAdapter._parse_page` (`src/extrator/adapters/mock_portal.py:185`) usa o parser padrão `html.parser` do BeautifulSoup e extrai apenas strings (`get_text`) e atributos (`data-field`, `data-natural-key`, `data-total-pages`). No servidor de teste, `render_listing` (`src/extrator/mock_server/app.py:84,87,110`) e `render_detail` (`app.py:122-125,131`) aplicam `html.escape(...)` em todos os valores interpolados.
- **SSRF / Resiliência HTTP (`mock_portal` e `pncp`):** `config.py:255` restringe `base_url` aos esquemas `http://` ou `https://`. `MockPortalAdapter.fetch_page` (`mock_portal.py:139-141`) e `PNCPAdapter.fetch_page` (`src/extrator/adapters/pncp.py:213-218`) aplicam `timeout=self.timeout_s` em todas as requisições. Em `PNCPAdapter`: `max_retries` é limitado a `0..2` (`pncp.py:148-149`), rate limit é aplicado por `_wait_rate_limit` (`pncp.py:309-315`, padrão `1.0` req/s), erros `404` encerram paginação sem erro (`pncp.py:232-240`), `429` e `5xx` aplicam backoff exponencial respeitando `Retry-After` numérico (`pncp.py:111-119,242-274`), outros `4xx` falham imediatamente sem retentativa (`pncp.py:276-279`) e JSON malformado/inesperado levanta `ParseError` (`pncp.py:320-360`). Não há endpoint de usuário que receba URLs arbitrárias.
- **Path Traversal / Execução de Shell:** `scripts/run_local.sh:5` usa `set -euo pipefail`, aspas em todas as expansões de variáveis e passa `HOST`/`PORT` via `sys.argv` ao healthcheck Python embutido (`scripts/run_local.sh:50-56`), evitando injeção em código inline. Não há chamadas a `eval`, `exec`, `pickle`, `yaml.load` ou `subprocess(..., shell=True)` no código-fonte.

### (c) Autenticação e Autorização (IDOR / Controle de Acesso)
- **Aplicabilidade:** Ferramenta CLI local sem API multiusuário ou sessão autenticada em produção. O controle de concorrência local é feito por lock exclusivo `fcntl.flock` (`src/extrator/db.py:158-181`, `src/extrator/cli.py:194`) e índice único `ux_run_running_per_source` (`docs/schema.sql:76-77`).
- **Mock Server:** Destinado exclusivamente a testes locais em `127.0.0.1` (`src/extrator/mock_server/app.py:1-4`).

### (d) CORS e Cabeçalhos de Segurança
- **Aplicabilidade:** O sistema atua como cliente HTTP (`requests.Session`) contra fonte HTML configurada. O `mock_server` não expõe cabeçalhos CORS permissivos (`Access-Control-Allow-Origin: *` ausente em `src/extrator/mock_server/app.py:146-160`).

### (e) Vazamento de Dados Pessoais (PII / LGPD) em Logs e Erros
- **Modelo de Dados, Adaptador PNCP e Fixtures:** `EditalRecord` (`src/extrator/models.py:147-155`), `PNCPAdapter._parse_item` (`src/extrator/adapters/pncp.py:374-418`) e os datasets de teste (`src/extrator/mock_server/datasets/v1.json` e `tests/fixtures/pncp/`) tratam exclusivamente dados públicos institucionais de licitações (chave natural `numeroControlePNCP`, título `objetoCompra`, órgão público `orgaoEntidade.razaoSocial`, modalidade, datas, valor estimado, situação e URL de detalhe), sem coleta de CPF, e-mail, telefone ou dados pessoais identificáveis. As mensagens de exceção de `PNCPAdapter` expõem apenas a URL do endpoint público e o código HTTP/erro, sem despejo de payloads sensíveis.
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

### Recomendações (`[RECOMENDAÇÃO]`) — Histórico Resolvido

1. **`[RESOLVIDA — T-17]` — `PRAGMA trusted_schema = OFF` na conexão de `verify_db`**
   - **Localização:** `src/extrator/cli.py:363-366` (`verify_db`)
   - **Validação:** Confirmado `connection.execute("PRAGMA trusted_schema = OFF")` imediatamente após `PRAGMA query_only = ON` em `src/extrator/cli.py:364`.

2. **`[RESOLVIDA — T-18]` — Limitar `Content-Length` no `POST /__admin/dataset` do servidor mock**
   - **Localização:** `src/extrator/mock_server/app.py:212-215` (`MockRequestHandler.do_POST`)
   - **Validação:** Confirmada validação `if length > 65536:` retornando `HTTPStatus.PAYLOAD_TOO_LARGE` (`413`) com `{"error": "payload too large"}` antes de `self.rfile.read(length)`. Manter a recomendação operacional de executar o `mock_server` apenas em `127.0.0.1`.

---

## 5. Parecer Final

- **Status de Segurança:** **LIBERADO**
- **Bloqueantes:** Nenhum (`0`).
- **Conformidade LGPD / Licenças / Arquitetura:** Aprovada (incluindo T-17, T-18 e `src/extrator/adapters/pncp.py`, que utiliza apenas stdlib + `requests` `Apache-2.0`).
- **Integridade do workspace:** Código-fonte preservado em modo somente leitura; apenas `docs/04-SECURITY-AUDIT.md` atualizado e diretórios `data/` e `logs/` confirmados vazios (limpos).

---

## 6. Auditoria Onda 2/3 — Exportador Estático, GitHub Actions e Vitrine GitHub Pages (2026-12-31)

**Escopo auditado (estritamente somente leitura):**
- `src/extrator/exporter.py`
- `src/extrator/cli.py` (subcomando `export`)
- `src/extrator/adapters/pncp.py`
- `src/extrator/migrations/0002_add_uf.sql` (e integridade com `0001_init.sql` / `docs/schema.sql`)
- `.github/workflows/extrator.yml`
- `site/.nojekyll`, `site/index.html`, `site/styles.css`, `site/app.js`
- Apoio de conformidade (somente leitura): `src/extrator/models.py`, `src/extrator/engine/persistence.py`, `.gitignore`, `requirements.txt`, `docs/06-GITHUB-PAGES-ACTIONS-SPEC.md`

### 6.1 Matriz de Evidências por Ponto de Foco

| Área / Controle | Evidência (Arquivo:Linha / Teste Empírico) | Situação |
|---|---|---|
| **GitHub Actions — Menor privilégio (`permissions`)** | `.github/workflows/extrator.yml:13-16` define `contents: read`, `pages: write`, `id-token: write` (sem `contents: write`, sem PAT). Escopo está no nível do workflow e não restrito ao job `deploy`. | **Parcial (Achado Baixo #1)** |
| **GitHub Actions — Expressões `${{ ... }}` (Script Injection)** | Únicas expressões em `extrator.yml:41,87` (`github.run_id` em `with.key`) e `:100` (`steps.deployment.outputs.page_url` em `environment.url`). Zero `${{ ... }}` em blocos `run:`; triggers apenas `schedule` e `workflow_dispatch` sem inputs externos. | **Conforme** |
| **GitHub Actions — Pinning de actions** | Todas as 7 actions são oficiais `actions/*` (`extrator.yml:25,28,38,84,90,93,104`), porém referenciadas por tags major mutáveis (`@v3`/`@v4`/`@v5`) em vez de SHA de 40 caracteres. | **Parcial (Achado Baixo #2)** |
| **GitHub Actions — Cache e exit codes** | `concurrency.cancel-in-progress: false` (`extrator.yml:9-11`); `exit 0` e `exit 3` seguem para `verify` → `export` → `PRAGMA wal_checkpoint(TRUNCATE)` → `cache/save` → `deploy`; `exit 4`/`5`/demais abortam sem sobrescrever cache ou Pages (`extrator.yml:49-88`). | **Conforme** *(Info #1)* |
| **Frontend — Proteção contra XSS** | Varredura em `site/index.html`, `site/styles.css`, `site/app.js`: zero ocorrências de `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write`, `eval(`, `new Function`, timers com string. Renderização 100% via `document.createElement` + `textContent` (`site/app.js:256-261,322,344-347,381-499`); `statusKey` validado contra `STATUS_LABELS` com `hasOwnProperty` (`site/app.js:181-187,475`). | **Conforme** *(Baixo #3 para CSP)* |
| **Frontend — Validação de URLs e `noopener noreferrer`** | `isSafeHttpUrl` (`site/app.js:97-113`) usa `new URL(trimmed)` e exige `http:`/`https:`. Testado em Node: bloqueou `javascript:`, `JaVaScRiPt:`, `\x01javascript:`, `data:`, `vbscript:`, `//evil.com` e `http://`. Todos os links `target="_blank"` possuem `rel="noopener noreferrer"` (`site/app.js:484-486`, `site/index.html:175-178`). | **Conforme** |
| **Frontend — Zero CDNs / scripts externos** | `site/index.html:8-9` carrega apenas `./styles.css` e `./app.js`; `site/styles.css` usa apenas fontes do sistema (zero `@import`/`url()`); `site/app.js:618` faz apenas `fetch("./data.json", { cache: "no-store" })`. | **Conforme** |
| **Exportação CSV — *CSV Formula Injection*** | `sanitizeCsvCell` (`site/app.js:189-198`) prefixa `'` para `=`, `+`, `-`, `@`, `\t`, `\r` na posição 0, mas falha quando precedidos por espaço (`" =1+1"`, `"  +cmd"`, `"\u00A0=1+1"`) ou quebra de linha inicial (`"\n=1+1"`). | **Ressalva (Achado Médio #1)** |
| **SQLite — Somente leitura (`exporter.py`)** | `_connect_readonly` (`src/extrator/exporter.py:59-74`) aplica `PRAGMA query_only = ON`, `PRAGMA trusted_schema = OFF`, `PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout = 5000`. Verificado empiricamente em banco temporário: `query_only=1`, `trusted_schema=0`, `foreign_keys=1`; `DELETE FROM schema_version` bloqueado com `sqlite3.OperationalError: attempt to write a readonly database`. | **Conforme** |
| **SQLite — SQL Injection e Migração `0002_add_uf.sql`** | Queries parametrizadas com `?` em `exporter.py`, `cli.py`, `persistence.py`; `0002_add_uf.sql:1-16` é aditiva em transação `BEGIN IMMEDIATE ... COMMIT` com `CHECK (uf IS NULL OR length(uf) = 2)`; `cmp -s docs/schema.sql src/extrator/migrations/0001_init.sql` confirmado idêntico; triggers de imutabilidade preservadas. | **Conforme** *(Info #2)* |
| **Exportador — Escrita atômica e saneamento de URL** | `_atomic_write_json` (`exporter.py:207-232`) usa `allow_nan=False`, `tempfile.mkstemp` no diretório destino, `flush` + `os.fsync`, `os.replace` e limpeza de `.tmp` em erro (zero `.tmp` residuais em teste empírico). `sanitize_url` (`exporter.py:37-46`) bloqueia `javascript:`/`data:`, mas aceita `"http://"` sem host e `\r\n`. | **Parcial (Achado Baixo #4)** |
| **Privacidade / LGPD / Credenciais / Dependências** | Varredura nos arquivos alvo sem ocorrências de PATs, chaves privadas, tokens, senhas, CPF ou e-mails pessoais. `data.json` omite caminhos locais, `config_hash`, `extraction_error` e `raw_payload`. `.gitignore:8` ignora `site/data.json`. `requirements.txt:1-3` inalterado (zero novas dependências). | **Conforme** |

---

### 6.2 Achados Classificados por Severidade (Onda 2/3)

#### Crítico
Nenhum achado crítico identificado.

#### Alto
Nenhum achado alto identificado.

#### Médio

1. **`[MÉDIO]` — Bypass parcial de *CSV Formula Injection* com espaços ou quebra de linha iniciais**
   - **Localização:** `site/app.js:189-198` (`sanitizeCsvCell`)
   - **Evidência:** A regex `/^[=+\-@\t\r]/` testa apenas o primeiro caractere sem cobrir `\n` inicial nem espaços em branco (ASCII ou Unicode) precedendo operadores de fórmula. Teste empírico executado diretamente sobre a função de `site/app.js`:
     - `"=1+1"` → `"'=1+1"` (mitigado)
     - `" =1+1"` → `" =1+1"` (sem apóstrofo)
     - `"  +cmd"` → `"  +cmd"` (sem apóstrofo)
     - `"\n=1+1"` → `"\"\n=1+1\""` (sem apóstrofo)
     - `"\u00A0=1+1"` → `"\u00A0=1+1"` (sem apóstrofo)
   - **Risco e atenuante:** Planilhas como LibreOffice Calc e importadores do Excel podem ignorar espaços/quebras iniciais e interpretar a célula como fórmula. Na pipeline atual, `EditalRecord` (`src/extrator/models.py:34-43,157-164`) aplica `normalize_text()` (`.strip()` + colapso de `\s+`), mitigando a exploração via ingestão padrão do banco; porém, o frontend é a fronteira de exportação CSV e não deve depender apenas da higienização upstream.
   - **Correção mínima:** Em `site/app.js:191`, substituir `if (/^[=+\-@\t\r]/.test(text))` por:
     ```js
     if (/^[\t\r\n]|^\s*[=+\-@]/.test(text)) {
     ```

#### Baixo

2. **`[BAIXO]` — Permissões `pages: write` e `id-token: write` herdadas pelo job `extract` e `persist-credentials` padrão no checkout**
   - **Localização:** `.github/workflows/extrator.yml:13-16,24-25`
   - **Evidência:** `permissions` está no nível raiz do workflow, expondo `pages: write` e `id-token: write` (emissão de token OIDC) ao job `extract`, que executa `pip install` e chamadas HTTP externas. Além disso, `actions/checkout@v4` não define `persist-credentials: false`.
   - **Correção mínima:** Declarar `permissions: { contents: read }` no nível raiz, adicionar `with: { persist-credentials: false }` em `actions/checkout`, e mover `pages: write` + `id-token: write` para o bloco `permissions:` do job `deploy` (mantendo `contents: read` no `extract`).

3. **`[BAIXO]` — Actions do GitHub referenciadas por tags mutáveis em vez de commit SHA imutável**
   - **Localização:** `.github/workflows/extrator.yml:25,28,38,84,90,93,104`
   - **Evidência:** Uso de `@v4`, `@v5` e `@v3` nas 7 actions `actions/*`. Embora sejam actions oficiais do GitHub, tags de versão major são mutáveis (risco de cadeia de suprimentos).
   - **Correção mínima:** Fixar cada action pelo SHA completo de 40 caracteres com a tag em comentário (ex.: `uses: actions/checkout@<40-hex-sha> # v4`).

4. **`[BAIXO]` — Ausência de meta tags defensivas `Content-Security-Policy` e `Referrer-Policy` no HTML estático**
   - **Localização:** `site/index.html:1-10`
   - **Evidência:** Como o GitHub Pages não permite configurar cabeçalhos HTTP de resposta, não há política CSP ativa no documento. Não há sink XSS presente no código atual, mas a ausência reduz defesa em profundidade contra regressões futuras.
   - **Correção mínima:** Adicionar no `<head>` de `site/index.html`:
     ```html
     <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none';">
     <meta name="referrer" content="no-referrer">
     ```

5. **`[BAIXO]` — `sanitize_url` no exportador aceita URLs sem host (`http://`) e caracteres de controle (`\r\n`)**
   - **Localização:** `src/extrator/exporter.py:37-46`
   - **Evidência:** A função checa apenas `url.lower().startswith(("http://", "https://"))`. Em teste empírico com Python, `sanitize_url("http://")` retornou `'http://'` e `sanitize_url("https://pncp.gov.br/a\r\nInjected")` preservou `\r\n`. O risco efetivo é atenuado por `EditalRecord.url_detalhe` (`HttpUrl`) na ingestão e por `isSafeHttpUrl` (`new URL()`) no navegador.
   - **Correção mínima:** Validar com `urllib.parse.urlsplit(url)` exigindo `parsed.scheme in ("http", "https")`, `bool(parsed.netloc)` e rejeitando caracteres de controle (`any(ord(c) < 32 or ord(c) == 127 for c in url)`).

#### Informativo

6. **`[INFORMATIVO]` — Checkpoint WAL inline no workflow sem verificação de retorno `busy == 0` nem `PRAGMA trusted_schema = OFF`**
   - **Localização:** `.github/workflows/extrator.yml:70-81`
   - **Evidência:** O script inline apenas imprime `wal_checkpoint: row`. Embora rode imediatamente após `verify` em processo único, recomenda-se adicionar `conn.execute("PRAGMA trusted_schema = OFF")` e `assert row is not None and row[0] == 0, f"checkpoint ocupado: {row}"` antes de persistir o cache.

7. **`[INFORMATIVO]` — Interpolação de nome de tabela em `_has_column` (`PRAGMA table_info`)**
   - **Localização:** `src/extrator/exporter.py:77-79`
   - **Evidência:** `conn.execute(f"PRAGMA table_info({table})")` é seguro hoje pois é chamado apenas com literal constante `"edital"` (`exporter.py:125`), mas pode ser trocado por `SELECT name FROM pragma_table_info(?)` com bind parameter `?` para eliminar o padrão de f-string em SQL.

8. **`[INFORMATIVO]` — `PNCPAdapter._absolute_url` permite esquemas não-HTTP via `urljoin`**
   - **Localização:** `src/extrator/adapters/pncp.py:472-478`
   - **Evidência:** Caso a API do PNCP devolva um link com esquema não-HTTP (ex.: `javascript:` ou `ftp:`), `urljoin` preserva esse esquema. A barreira de segurança não falha porque `EditalRecord.url_detalhe` (`HttpUrl`) rejeita o item, porém essa rejeição incrementa `items_rejected` e fecha o gate de remoções. Validar o esquema resultante em `_absolute_url` (retornando `None` quando não for `http://`/`https://`) melhora a resiliência operacional.

---

### 6.3 Conformidade com a Especificação (`docs/06-GITHUB-PAGES-ACTIONS-SPEC.md`) e LGPD

- **Privacidade / LGPD:** **Conforme.** Todos os dados coletados (`pncp.py`), persistidos (`0002_add_uf.sql`, `persistence.py`), exportados (`exporter.py`) e renderizados (`site/app.js`) referem-se estritamente a dados públicos institucionais de licitações do PNCP, sem dados pessoais identificáveis (PII), sem credenciais e sem vazamento de metadados locais.
- **Imutabilidade e integridade do banco:** **Conforme.** `0001_init.sql` preservado idêntico a `docs/schema.sql`; `0002_add_uf.sql` puramente aditivo; `exporter.py` estritamente somente leitura (`PRAGMA query_only = ON`, `PRAGMA trusted_schema = OFF`).
- **Stack travada e dependências:** **Conforme.** Zero dependências externas novas em Python (`requirements.txt` intacto) e zero CDNs/frameworks no frontend estático.
- **Limitação de inspeção:** Ambiente sem `.venv` / `pydantic` instalado impossibilitou a execução da suíte completa `pytest -v` neste container (inspeção estática integral + testes empíricos diretos com Python stdlib e Node executados sobre todos os arquivos do escopo).

---

### 6.4 Veredito Final (Onda 2/3)

- **Veredito:** **APROVADO COM RESSALVAS**
- **Resumo numérico:** `0` Crítico | `0` Alto | `1` Médio | `4` Baixos | `3` Informativos.
- **Condição recomendada (não bloqueante para entrega, recomendada antes ou logo após publicação):**
  1. Endurecer a regex de *CSV Formula Injection* em `site/app.js:191` (`/^[\t\r\n]|^\s*[=+\-@]/`) — correção trivial de 1 linha (**Médio #1**).
  2. Aplicar o pacote de hardening de defesa em profundidade (**Baixos #2–#5**): escopo de `permissions` por job + `persist-credentials: false`, SHA pinning no workflow, `<meta http-equiv="Content-Security-Policy">` em `site/index.html` e `urlsplit` em `exporter.py:sanitize_url`.
- **Integridade do modo somente leitura:** Nenhum arquivo em `src/`, `tests/`, `site/`, `.github/`, `config/` ou raiz foi alterado durante esta auditoria; somente `docs/04-SECURITY-AUDIT.md` foi atualizado.

---

### 6.5 Adendo — Revalidação Pós-Correção `modalidadeNome` (`pncp.py`, 2026-12-31)

**Escopo revalidado (estritamente somente leitura):**
- `src/extrator/adapters/pncp.py:11,50-79` (`import re`, `_MODALIDADE_SEP_RE`, `_MODALIDADE_MAP`, `_label`, `_translate_modalidade_pncp`)
- `tests/unit/test_pncp_adapter.py:114-143` (testes parametrizados de variações reais e preservação de modalidades desconhecidas)

**Evidências verificadas:**
1. **Ausência de ReDoS (`_MODALIDADE_SEP_RE`, `pncp.py:50`):** a expressão `re.compile(r"[\s\-–—_]+")` possui classe única com quantificador simples `+`, sem quantificadores aninhados, alternâncias sobrepostas ou *lookarounds* (complexidade linear `O(n)`). Em teste empírico em memória sobre 100.000+ caracteres adversariais (`" -–—_\t\n" * 20000 + "X"`, `"-" * 100000 + "!"`, `"Pregão" + (" - " * 30000) + "Inválido"`, `"a\u0301" * 50000`), o tempo de execução foi `7,77–15,66 ms`, confirmando ausência de *backtracking* catastrófico.
2. **Integridade da allowlist (`_MODALIDADE_MAP`, `pncp.py:52-79`):** todas as 10 chaves mapeiam estritamente para os 4 valores canônicos do enum `Modalidade` (`PREGAO_ELETRONICO`, `CONCORRENCIA`, `DISPENSA`, `INEXIGIBILIDADE`) por busca exata em dicionário (nunca por substring). Em teste empírico contra 11 entradas desconhecidas/maliciosas (SQLi, XSS, fórmula CSV, *null byte*, modalidades fora do escopo e strings vazias/separadores), nenhuma foi mapeada para a allowlist — todas retornam o texto original para rejeição explícita em `EditalRecord._parse_modalidade` (`src/extrator/models.py:166-179`).
3. **Dependências, segredos e regressões:** apenas `import re` (stdlib) adicionado em `pncp.py:11`; zero novas dependências externas, zero credenciais/PII em `pncp.py` e `test_pncp_adapter.py` e zero alterações em controles de segurança existentes.

**Veredito da Revalidação:**
- **Delta `pncp.py` / `test_pncp_adapter.py`:** **APROVADO** (`0` novos achados de segurança).
- **Status consolidado da Onda 2/3:** mantido **APROVADO COM RESSALVAS** com os mesmos achados pendentes documentados na Seção 6.2 (`0` Crítico, `0` Alto, `1` Médio em `site/app.js:191`, `4` Baixos, `3` Informativos).
