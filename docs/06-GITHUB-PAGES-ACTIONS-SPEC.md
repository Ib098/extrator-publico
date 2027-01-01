# 06 — Especificação Técnica: Exportador Estático, GitHub Actions e GitHub Pages

**Projeto:** `extrator-publico` (evolução brownfield)  
**Status:** Proposta da Onda 1 para validação do usuário antes da Onda 2  
**Base normativa:** `docs/02-ARQUITETURA.md`, `docs/schema.sql`, `docs/04-SECURITY-AUDIT.md`, `docs/05-PNCP-ADAPTER-SPEC.md`  
**Stack travada:** Python 3.12 (`pydantic`, `requests`, `sqlite3` WAL, `pytest`), HTML/CSS/JS estático puro, YAML (GitHub Actions). Zero React/Node/Docker/serviços pagos.

---

## 1. Diagnóstico Brownfield do Estado Atual

A leitura direta de `src/extrator/`, `config/settings.toml` e `tests/` identificou quatro fatos concretos que condicionam o contrato desta evolução:

1. **Campo `uf` ainda não existe no banco nem no modelo:** `edital` (`0001_init.sql`), `EditalRecord` (`models.py`, com `extra="forbid"`) e `PNCPAdapter._parse_item()` (`adapters/pncp.py`) não possuem `uf`. A API do PNCP retorna a UF em `unidadeOrgao.ufSigla` (e `unidadeOrgao.uf` em exemplos de spec).
2. **Status `updated` é derivado, não coluna de estado:** a tabela `edital` restringe `status IN ('active', 'removed')` por `CHECK` e triggers. Alterações são registradas incrementando `row_version` (`>= 2`), atualizando `updated_at` e gravando `change_type='update'`/`'restore'` em `edital_history`.
3. **Acoplamentos em testes existentes a preservar:**
   - `tests/unit/test_canonical.py` exige exatamente 9 campos em `CANONICAL_FIELDS`;
   - `tests/unit/test_config.py` valida valores exatos de `config/settings.toml` e rejeita chaves desconhecidas em `[adapters.*]`;
   - `tests/unit/test_cli.py` e `tests/integration/test_db.py` verificam que `0001_init.sql` é cópia byte a byte de `docs/schema.sql` e atualmente assertam `schema_version == 1`.
4. **Atenção operacional no `PNCPAdapter` contra a API real do PNCP:** em produção, `GET /api/consulta/v1/contratacoes/publicacao` exige datas no formato `AAAAMMDD` e parâmetro `codigoModalidadeContratacao`, retorna paginação na raiz do JSON e pode devolver `objetoCompra` acima de 300 caracteres (limite atual de `EditalRecord.titulo`). Veja a Seção 6 (Decisões Pendentes).

---

## 2. Contrato do Exportador Estático (`site/data.json`)

### 2.1 Módulo e Ponto de Integração

- **Novo módulo:** `src/extrator/exporter.py` (apenas stdlib Python: `sqlite3`, `json`, `os`, `tempfile`, `pathlib`, `datetime`; zero novas dependências em `requirements.txt`).
- **Novo subcomando na CLI (`src/extrator/cli.py`):**
  ```bash
  python -m extrator export --db data/extrator.db --output site/data.json [--source pncp] [--pretty]
  ```
- **Por que subcomando dedicado (`export`) em vez de embutir em `run`:**
  - Mantém `cmd_run` desacoplado e fiel à responsabilidade única (ingestão → gate → remoções);
  - Permite reexportar `site/data.json` a partir do banco sem acionar a API do PNCP;
  - Permite ao GitHub Actions exportar mesmo quando `run` encerrar com exit code `3` (sucesso parcial com gate fechado).
- **Saída stdout do comando `export`:**
  ```json
  {"output": "site/data.json", "source": "pncp", "total": 125, "counts": {"active": 110, "updated": 10, "removed": 5}, "last_updated_at": "2026-12-31T09:05:12.345Z"}
  ```
- **Exit codes:** `0` sucesso; `2` argumentos inválidos; `5` banco ausente, erro SQLite ou erro de escrita em disco.

### 2.2 Garantias de Segurança e Confiabilidade do Exportador

- **Conexão somente leitura obrigatória:** abrir o SQLite com os mesmos pragmas defensivos de `verify_db`:
  `PRAGMA query_only = ON`, `PRAGMA trusted_schema = OFF`, `PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout = 5000`.
- **Escrita atômica:** gravar em arquivo temporário no mesmo diretório de `--output` e substituir via `os.replace()`.
- **Saneamento de URL:** exportar `link_oficial` apenas se começar com `http://` ou `https://` (caso contrário `null`).
- **Privacidade / menor superfície:** nunca exportar caminhos locais do banco, `config_hash`, `extraction_error`, `raw_payload` ou dados pessoais.

### 2.3 Regra de Derivação de `status` e `uf`

| Condição no SQLite (`edital`) | `status` no `site/data.json` | Significado no painel |
|---|---|---|
| `edital.status = 'removed'` | `"removed"` | Ausente em coleta completa com gate aberto (soft delete) |
| `edital.status = 'active'` e `edital.row_version > 1` | `"updated"` | Vigente com alteração/retificação detectada após a 1ª coleta |
| `edital.status = 'active'` e `edital.row_version = 1` | `"active"` | Vigente sem alterações desde a 1ª coleta |

**Estratégia para o campo `uf` (decisão para validação antes da Onda 2):**
- **Alternativa A (Recomendada — `uf` estruturado ponta a ponta):**
  - Adicionar `uf: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")` em `EditalRecord` (default `None` preserva 100% de `test_models.py` e `MockPortalAdapter`; `CANONICAL_FIELDS` permanece com os 9 campos originais para não quebrar `test_canonical.py` nem invalidar hashes).
  - Extrair `unidadeOrgao.ufSigla` (com fallback `unidadeOrgao.uf`) em `PNCPAdapter._parse_item()`, validando contra as 27 siglas brasileiras válidas.
  - Criar migração aditiva `src/extrator/migrations/0002_add_uf.sql` (`ALTER TABLE edital ADD COLUMN uf TEXT CHECK (uf IS NULL OR length(uf) = 2);` + `CREATE INDEX IF NOT EXISTS ix_edital_uf ON edital(uf);` + `schema_version = 2`), **sem modificar** `0001_init.sql` nem `docs/schema.sql`.
  - Atualizar `persistence.py` para gravar `uf` em `INSERT`/`UPDATE`.
  - *Impacto em testes existentes:* apenas 4 testes em `tests/unit/test_cli.py` e `tests/integration/test_db.py` têm `schema_version == 1` fixo e passariam a comparar com `LATEST_SCHEMA_VERSION` (`2`).
- **Alternativa B (Fallback — zero migração de schema):**
  - Manter `schema_version == 1`, `models.py` e `persistence.py` intactos.
  - Exportador tenta extrair UF por heurística de sufixo em `orgao` (ex.: `... SP`, `... MG`) e preenche `null` quando indisponível (impreciso para órgãos federais/municipais sem sigla na razão social).

### 2.4 Esquema JSON de `site/data.json`

```json
{
  "schema_version": 1,
  "generated_at": "2026-12-31T09:05:14.100Z",
  "last_updated_at": "2026-12-31T09:05:12.345Z",
  "source": "pncp",
  "last_run": {
    "status": "completed",
    "finished_at": "2026-12-31T09:05:12.345Z",
    "removal_gate_ok": true,
    "items_valid": 120,
    "items_rejected": 0
  },
  "summary": {
    "total": 125,
    "active": 110,
    "updated": 10,
    "removed": 5
  },
  "facets": {
    "ufs": ["DF", "MG", "RJ", "SP"],
    "modalidades": ["CONCORRENCIA", "DISPENSA", "INEXIGIBILIDADE", "PREGAO_ELETRONICO"],
    "statuses": ["active", "updated", "removed"]
  },
  "records": [
    {
      "natural_key": "12345678000190-1-000001/2026",
      "status": "updated",
      "uf": "SP",
      "modalidade": "PREGAO_ELETRONICO",
      "orgao": "Secretaria de Educação",
      "objeto": "Aquisição de equipamentos de informática",
      "valor_estimado_cents": 15000000,
      "valor_estimado": 150000.0,
      "situacao": "Divulgada no PNCP",
      "data_publicacao": "2026-12-20",
      "data_encerramento": "2027-01-15",
      "link_oficial": "https://pncp.gov.br/app/editais/...",
      "first_seen_at": "2026-12-21T09:00:00.000Z",
      "updated_at": "2026-12-30T09:00:00.000Z",
      "removed_at": null,
      "row_version": 2
    }
  ]
}
```

**Regras de serialização e ordenação:**
- `last_updated_at`: `finished_at` (fallback `started_at`) da última linha de `run` (filtrada por `source_id` quando `--source` informado); se não houver runs, igual a `generated_at`.
- `records`: ordenado determinísticamente por `data_publicacao DESC, updated_at DESC, natural_key ASC`.
- `objeto`: proveniente da coluna `edital.titulo` (mapeada de `objetoCompra` no PNCP).
- `valor_estimado_cents`: inteiro em centavos (ou `null`); `valor_estimado`: `round(cents / 100, 2)` (ou `null`).
- `site/data.json` deve ser adicionado ao `.gitignore` para evitar commits de snapshots pesados no histórico Git.

### 2.5 Escopo de Testes do Exportador (`pytest -v`)

Novos arquivos de teste 100% offline (usando `tmp_path`, sem internet, sem tocar `data/` real):
- `tests/unit/test_exporter.py`:
  - Banco vazio gera JSON válido com `records: []`, `summary` zerado e `last_updated_at` preenchido;
  - Derivação correta de `active` (`row_version=1`), `updated` (`row_version>=2`) e `removed` (`status='removed'`);
  - Mapeamento completo dos campos obrigatórios (`uf`, `modalidade`, `orgao`, `objeto`, `valor_estimado_cents`, `valor_estimado`, `link_oficial`);
  - Saneamento de URLs não-HTTP(S) para `null`;
  - Filtro `--source` isola registros e metadados de `last_run` por fonte;
  - Garantia de somente leitura (`PRAGMA query_only = ON`) e escrita atômica (sem deixar `.tmp`).
- `tests/integration/test_export_cli.py`:
  - Ciclo completo offline `init-db` → `run` (v1 → v2, gerando `active`, `updated` e `removed`) → `export` → validação do JSON gerado e exit code `0`;
  - Banco inexistente retorna exit code `5` com erro JSON em `stderr`.

---

## 3. Workflow do GitHub Actions (`.github/workflows/extrator.yml`)

### 3.1 Arquitetura do Pipeline (100% Gratuito, Zero Credenciais Pessoais)

```mermaid
flowchart LR
    T[Cron diário 09:00 UTC / Manual] --> C1[Restore SQLite via actions/cache]
    C1 --> INIT[init-db idempotente]
    INIT --> RUN[run --source pncp]
    RUN -->|exit 0 ou 3| VER[verify --source pncp]
    RUN -->|exit 4 ou 5| FAIL[Falha job / mantém Pages anterior]
    VER --> EXP[export -> site/data.json]
    EXP --> CHK[PRAGMA wal_checkpoint TRUNCATE]
    CHK --> C2[Save SQLite via actions/cache]
    C2 --> ART[upload-pages-artifact: site/]
    ART --> DEP[deploy-pages -> GitHub Pages]
```

### 3.2 Contrato do Workflow

- **Triggers (`on`):**
  - `schedule`: `cron: "0 9 * * *"` (06:00 em `America/Sao_Paulo`, diariamente);
  - `workflow_dispatch`: disparo manual sob demanda (sem necessidade de push).
- **Concorrência:** `group: "extrator-pages"`, `cancel-in-progress: false` (impede corte no meio do checkpoint/deploy).
- **Permissões (menor privilégio — zero PAT, zero escrita em `main`):**
  ```yaml
  permissions:
    contents: read
    pages: write
    id-token: write
  ```
- **Persistência gratuita do SQLite entre runs (para detectar `updated` e `removed`):**
  - Usa `actions/cache/restore@v4` e `actions/cache/save@v4` (100% gratuito, até 10 GB por repositório, sem poluir o histórico Git com binários `.db`).
  - `path: data/extrator.db`
  - `key: extrator-sqlite-pncp-${{ github.run_id }}`
  - `restore-keys: extrator-sqlite-pncp-`
  - **Proteção WAL obrigatória:** após `verify` e `export`, executar `PRAGMA wal_checkpoint(TRUNCATE)` em conexão exclusiva antes de salvar o cache, garantindo que todas as páginas do `-wal` estejam consolidadas no arquivo único `data/extrator.db`.
  - **Cold start gracioso:** se o cache não existir (1ª execução ou expiração após >7 dias sem rodar), `init-db` cria um banco novo automaticamente sem falhar o workflow.
- **Política de Exit Codes no Actions:**
  - `exit 0`: coleta íntegra, gate aberto → verifica, exporta, faz checkpoint, salva cache e publica no Pages.
  - `exit 3` (sucesso parcial, gate fechado): registra `::warning::`, verifica, exporta (mantendo `last_run.removal_gate_ok: false` visível no painel), faz checkpoint, salva cache e publica no Pages.
  - `exit 4` (falha HTTP/parse da fonte) ou `exit 5` (erro fatal local): interrompe o job com erro, **não** sobrescreve o cache nem o GitHub Pages (preserva a última vitrine saudável publicada).
- **Publicação:** `actions/configure-pages@v5` → `actions/upload-pages-artifact@v3` (`path: site`) → `actions/deploy-pages@v4` no job `deploy` (`environment: github-pages`).

---

## 4. Página Web Estática (`site/`)

### 4.1 Arquivos Estáticos Puros

```text
site/
├── .nojekyll      # desativa Jekyll no GitHub Pages (deploy direto e rápido)
├── index.html     # estrutura semântica pt-BR e acessível
├── styles.css     # layout responsivo mobile-first, badges WCAG AA
├── app.js         # fetch("./data.json"), filtros, paginação, CSV seguro
└── data.json      # gerado em build/runtime (gitignored)
```

Sem frameworks, sem transpiler, sem dependências externas de CDN.

### 4.2 Requisitos Funcionais da Interface

1. **Cabeçalho direto:**
   - Título `<h1>`: `Painel de Editais Públicos — PNCP`.
   - Selo de última atualização: `Última atualização: DD/MM/AAAA HH:mm (Horário de Brasília)` formatado a partir de `last_updated_at` via `Intl.DateTimeFormat("pt-BR", { timeZone: "America/Sao_Paulo", ... })`.
   - Aviso discreto caso `last_run.removal_gate_ok === false` (ex.: "Última coleta parcial: remoções não avaliadas neste ciclo").
   - Resumo de contagens (Total filtrado / Ativos / Atualizados / Removidos).
2. **Barra de filtros e exportação CSV:**
   - **Palavra-chave:** busca instantânea (com debounce leve ~150 ms), case-insensitive e sem acentos (`normalize("NFD").replace(/[\u0300-\u036f]/g, "")`) em `objeto`, `orgao`, `natural_key` e `situacao`.
   - **UF:** `<select>` populado a partir de `facets.ufs` + opção `Todas` (e `Não informada` quando houver registros com `uf: null`).
   - **Modalidade:** `<select>` com `Todas`, `Pregão Eletrônico`, `Concorrência`, `Dispensa`, `Inexigibilidade`.
   - **Status:** `<select>` com `Todos`, `Ativo`, `Atualizado`, `Removido`.
   - **Ações:** botão secundário `Limpar filtros` e botão principal `Baixar planilha filtrada (.csv)`.
3. **Exportação CSV client-side:**
   - Exporta **todos os registros filtrados** (independente da página atual da tabela);
   - Encoding UTF-8 com BOM (`\uFEFF`) e separador `;` (abre corretamente com acentos no Excel em pt-BR);
   - Colunas: `Chave PNCP;Status;UF;Modalidade;Órgão;Objeto;Valor Estimado (BRL);Situação;Data Publicação;Data Encerramento;Link Oficial;Atualizado Em`;
   - **Proteção AppSec contra CSV Formula Injection:** prefixar com apóstrofo (`'`) células de texto que comecem por `=`, `+`, `-`, `@`, `\t` ou `\r`.
   - Nome do arquivo: `editais-pncp-YYYY-MM-DD.csv`.
4. **Listagem responsiva:**
   - Tabela em telas largas e layout em cartões legíveis em mobile (`@media (max-width: 768px)`);
   - Paginação client-side (50 itens por página) para manter a página fluida;
   - **Proteção AppSec contra XSS:** renderização estrita via `document.createElement` + `textContent` (proibido `innerHTML` com dados do JSON); links externos validados (`https:`/`http:`) com `target="_blank" rel="noopener noreferrer"`;
   - Estados claros para: carregando, nenhum resultado para os filtros, base vazia e falha ao carregar `data.json`.
5. **Bloco `<details>` recolhível em linguagem simples:**
   - `<summary>`: `Sobre este painel: como funciona, o que significa cada status e limitações`
   - Três subseções diretas:
     - **O que funciona aqui:** coleta diária automatizada no PNCP, filtros combinados, acesso ao link oficial e download dos dados filtrados em `.csv`.
     - **Significado de cada status:** explicação clara de **Ativo**, **Atualizado** e **Removido** (sem exclusão definitiva).
     - **Limitações:** atualização diária (não em tempo real), recorte temporal da consulta, dependência da disponibilidade da API pública do PNCP, eventual reinício da linha de base caso o cache gratuito do GitHub Actions expire (>7 dias sem execução) e caráter informativo (valide sempre no link oficial do PNCP).
6. **Rodapé discreto:**
   - Link discreto para o código-fonte do projeto no GitHub (`Código-fonte no GitHub`, `target="_blank" rel="noopener noreferrer"`).

---

## 5. Fronteira de Arquivos e Divisão da Onda 2 (Máx. 2 Agentes Simultâneos)

Os dois agentes da Onda 2 operam em fronteiras **100% disjuntas** (zero conflito de arquivos):

| Agente | Escopo | Arquivos sob posse exclusiva | Critério de pronto |
|---|---|---|---|
| **Agente 1 (`@Dev-Backend`)** | Exportador estático, CLI, suporte a `uf` (conforme decisão), testes e workflow Actions | `src/extrator/exporter.py` (novo)<br>`src/extrator/cli.py`<br>`.github/workflows/extrator.yml` (novo)<br>`.gitignore`<br>`tests/unit/test_exporter.py` (novo)<br>`tests/integration/test_export_cli.py` (novo)<br>*(se Alternativa A aprovada)*: `src/extrator/migrations/0002_add_uf.sql` (novo), `src/extrator/models.py`, `src/extrator/adapters/pncp.py`, `src/extrator/engine/persistence.py`, ajuste de versão nos 4 testes de `schema_version` | `.venv/bin/pytest -v` 100% verde (todos os testes antigos + novos); `export` gera JSON conforme §2.4; YAML validado |
| **Agente 2 (`@Dev-Frontend`)** | Vitrine estática responsiva no GitHub Pages | `site/.nojekyll` (novo)<br>`site/index.html` (novo)<br>`site/styles.css` (novo)<br>`site/app.js` (novo) | Consome exatamente o contrato §2.4; filtros + CSV + `<details>` + rodapé GitHub; zero `innerHTML` inseguro; zero dependência externa |

**Onda 3 (Validação final — QA + AppSec):**
- Executar `.venv/bin/pytest -v` completo;
- Gerar `site/data.json` offline a partir do banco de teste e validar a interface + CSV;
- Revisão AppSec (menor privilégio no workflow, `PRAGMA query_only`, ausência de segredos, anti-XSS e anti-CSV-injection).

---

## 6. Riscos e Pontos de Atenção para Validação Antes da Onda 2

1. **Decisão sobre o campo `uf` (Alternativa A vs B):**
   - **Recomendação:** aprovar a **Alternativa A** (migração `0002_add_uf.sql` + campo opcional `uf` em `EditalRecord` + extração de `unidadeOrgao.ufSigla`/`uf` no `PNCPAdapter`), atualizando os 4 asserts literais `schema_version == 1` em `test_db.py`/`test_cli.py` para `LATEST_SCHEMA_VERSION` (mantendo `0001_init.sql`, `docs/schema.sql`, `CANONICAL_FIELDS` e todos os demais testes intocados).
2. **Compatibilidade do `PNCPAdapter` com a API real do PNCP no GitHub Actions:**
   - O adaptador atual foi testado com fixtures offline (`YYYY-MM-DD`, objeto `paginacao`, sem `codigoModalidadeContratacao`, `titulo` max 300 chars e janela padrão de 30 dias). Na API real do PNCP, `/v1/contratacoes/publicacao` exige datas `AAAAMMDD` e `codigoModalidadeContratacao`, pode retornar `objetoCompra` > 300 chars (o que fecharia o gate por `SCHEMA_INVALID`) e janela de 30 dias nacional pode ultrapassar `max_pages = 200`.
   - **Pergunta para validação:** deseja que a Onda 2 inclua ajuste retrocompatível no `PNCPAdapter` (suportando ambos os formatos de resposta para manter 100% das fixtures offline passando, com recorte de janela/modalidades adequado ao cron diário) ou prefere tratar o ajuste fino da API real do PNCP em uma etapa separada após o deploy inicial?
3. **Configuração única no repositório GitHub:**
   - Habilitar **Settings → Pages → Source: GitHub Actions** no repositório e informar a **URL pública do repositório no GitHub** para constar no link discreto do rodapé de `site/index.html`.
4. **Limite do cache gratuito (`actions/cache`):**
   - O cache expira após 7 dias sem acesso; com cron diário ele se renova todos os dias. Caso o workflow fique pausado por mais de 7 dias, a próxima coleta faz *cold start* gracioso (sem erro, reiniciando o histórico de comparação de `updated`/`removed`).
