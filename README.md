# extrator-publico

Motor local, agendável, para extrair dados tabulares paginados de portais
públicos, validar cada registro com Pydantic e persistir de forma incremental
em SQLite (WAL). A fonte é plugável por adaptadores: conta com `mock-portal`
(servidor HTML local de teste) e `pncp` (API pública de consultas do PNCP).

- **Inserções:** só quando a identidade `(source_id, natural_key)` ainda não existe.
- **Alterações:** detectadas por SHA-256 do conteúdo canônico, atualizando a mesma linha.
- **Remoções:** soft delete (`status='removed'`), com snapshot em `edital_history`, e só após um gate de segurança.
- **Execução:** 100% local, sem serviço pago, sem Docker obrigatório.

Documentação de referência: `docs/01-PRD.md`, `docs/02-ARQUITETURA.md`,
`docs/schema.sql` e `docs/03-PLANO-TAREFAS.md`.

---

## 1. Requisitos

| Componente | Versão |
|---|---|
| Ubuntu (VM local) | 22.04+ |
| Python | 3.12.3 |
| SQLite (stdlib) | 3.45.1 |
| Pydantic | 2.9.2 |
| requests | 2.32.3 |
| beautifulsoup4 | 4.12.3 |
| pytest | 8.3.3 |

Nenhum serviço externo é necessário. O mock escuta apenas em `127.0.0.1`.

---

## 2. Instalação

### 2.1 Caminho normal (com `python3-venv`)

```bash
cd ~/OpenBot/Shared/extrator-publico
python3.12 -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt
pip install -e . --no-deps
```

O `pip install -e .` deixa o comando `python -m extrator` disponível sem
`PYTHONPATH`. A instalação de dependências usa versões exatas (`==`). Sem
instalar o pacote, use `export PYTHONPATH="$PWD/src"` antes dos comandos.

Confira:

```bash
python -c "import sys; print(sys.version)"
python -m extrator --help
```

### 2.2 VM sem `python3-venv`/`ensurepip`

Esta VM não possui `python3-venv` nem `ensurepip`, e o `sudo` pode não estar
disponível. Nesse caso, use o Python do sistema e instale as dependências em
um diretório local do projeto:

```bash
cd ~/OpenBot/Shared/extrator-publico
mkdir -p .venv/site-packages

# Se o pip do sistema existir:
python3 -m pip install --target .venv/site-packages -r requirements-dev.txt

# Se nem o pip existir, instale-o primeiro no usuário:
# curl -sS https://bootstrap.pypa.io/get-pip.py -o /tmp/get-pip.py
# python3 /tmp/get-pip.py --user
# python3 -m pip install --target .venv/site-packages -r requirements-dev.txt

export PYTHONPATH="$PWD/.venv/site-packages:$PWD/src"
python3 -m extrator --help
```

Com esse modo, mantenha `PYTHONPATH` definido em cada terminal, cron ou unit do
systemd. O script `scripts/run_local.sh` já configura esse caminho sozinho.

---

## 3. Configuração

O arquivo `config/settings.toml` é a configuração efetiva:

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
max_retries = 2
retry_backoff_s = 0.5
max_pages = 200
min_items_for_removal = 1
removal_max_ratio = 1.0

[logging]
level = "INFO"
file = "logs/extrator.jsonl"
max_bytes = 10485760
backup_count = 5

[adapters.mock_portal]
source_id = "mock-portal"
base_url = "http://127.0.0.1:8765"

[adapters.pncp]
source_id = "pncp"
base_url = "https://pncp.gov.br/api/consulta/v1"
```

- `max_retries = 2` significa até 3 tentativas por página.
- `removal_max_ratio = 1.0` desliga a proteção extra por proporção de removidos.
- `config_hash` (SHA-256 do JSON canônico da config) é gravado em cada `run`.
- Não coloque segredos nesse arquivo.

Validação de faixas e tipos é feita no start. Config inválida encerra com
exit code **5** e uma mensagem indicando o arquivo e a chave.

---

## 4. Inicializar o banco

```bash
python -m extrator init-db --db data/extrator.db
```

Saída:

```json
{"db": "data/extrator.db", "schema_version": 1}
```

O comando aplica `src/extrator/migrations/0001_init.sql` (cópia fiel de
`docs/schema.sql`), ativa WAL e é idempotente: pode ser executado novamente.

---

## 5. Subir o servidor mock

Em um terminal:

```bash
python -m extrator mock --host 127.0.0.1 --port 8765 --dataset v1
```

Verifique:

```bash
curl -s http://127.0.0.1:8765/healthz
curl -s http://127.0.0.1:8765/__admin/state
```

Datasets de teste:

| Dataset | Conteúdo |
|---|---|
| `v1` | 12 editais, 2 páginas (carga inicial) |
| `v2` | 12 editais: 1 alterado, 1 removido e 1 incluído em relação ao `v1` |
| `v3` | 13 editais: 1 registro inválido para exercitar rejeição/gate fechado |
| `v4` | 12 editais, com a página 2 retornando HTTP 500 |

Trocar o dataset em tempo de execução:

```bash
curl -X POST http://127.0.0.1:8765/__admin/dataset \
  -H 'Content-Type: application/json' \
  -d '{"dataset":"v2"}'
```

Também há injeção de falha para testes: `?fail=500` e `?fail=malformed` na
listagem.

---

## 6. Executar uma coleta

### 6.1 Fonte local (`mock-portal`)

Com o mock no ar, em outro terminal:

```bash
python -m extrator run --source mock-portal --db data/extrator.db
```

### 6.2 Fonte PNCP (`pncp`)

O adaptador `PNCPAdapter` (`src/extrator/adapters/pncp.py`) está registrado sob
a chave `"pncp"` em `ADAPTERS` (`src/extrator/adapters/__init__.py`) e lê o
bloco `[adapters.pncp]` de `config/settings.toml`. Ele consome o endpoint
`/api/consulta/v1/contratacoes/publicacao` com paginação por `numeroPagina` /
`totalPaginas` / `paginasRestantes`, rate limiting conservador, timeout e
retentativas com backoff exponencial, mapeando os itens para `EditalRecord`.

```bash
python -m extrator run --source pncp --db data/extrator.db
```

Opcionalmente informe a config: `--config config/settings.toml`.

A CLI imprime um resumo JSON em stdout. Exemplo ilustrativo (os números variam
conforme o dataset e o estado do banco):

```json
{"run_id":"...","status":"completed","pages":2,"fetched":12,"valid":12,
 "inserted":12,"updated":0,"unchanged":0,"rejected":0,
 "removal_gate_ok":true,"removed":0,"duration_ms":842}
```

Campos principais:

| Campo | Significado |
|---|---|
| `pages` / `fetched` | páginas visitadas / linhas recebidas |
| `valid` / `rejected` | registros aceitos / rejeitados pelo schema |
| `inserted` | identidades novas |
| `updated` | mesma identidade com `content_hash` diferente |
| `unchanged` | mesma identidade e mesmo hash |
| `removed` | marcados como removidos após o gate abrir |
| `removal_gate_ok` | `false` significa que a varredura de remoções foi abortada |

Ciclo de demonstração:

1. `run` com `v1` → 12 inseridos.
2. Troque o mock para `v2` e rode de novo → 1 atualizado, 1 removido, 1 inserido.
3. Volte para `v1` e rode → o removido reaparece com `status='active'` e histórico `restore`.

---

## 7. Exit codes

| Código | Significado | Ação recomendada |
|---|---|---|
| `0` | execução completa; gate aberto ou sem remoções a marcar | sucesso |
| `2` | erro de uso/argumentos (argparse) | corrigir comando |
| `3` | sucesso parcial: válidos persistidos, mas houve rejeições/falha; gate fechado | investigar aviso |
| `4` | falha de fonte (HTTP/parsing/paginação); run abortada, gate fechado | alertar |
| `5` | falha fatal local: config, schema, lock, disco ou comando não implementado | alertar |

Cron/systemd devem tratar `0` como sucesso, `3` como aviso e `4`/`5` como
incidente.

---

## 8. Logs

- Arquivo: `logs/extrator.jsonl` (rotativo: 10 MiB, 5 backups).
- Também é emitido em stdout, uma linha JSON por evento.
- Campos obrigatórios: `ts` (UTC com milissegundos), `level`, `event`,
  `run_id`, `source_id`.

```bash
tail -f logs/extrator.jsonl
python - <<'PY'
import json
for line in open("logs/extrator.jsonl", encoding="utf-8"):
    event = json.loads(line)
    print(event["ts"], event["level"], event["event"])
PY
```

Payloads rejeitados são truncados em 2 KB; HTML bruto não é gravado.

---

## 9. Banco e arquivos de trabalho

```text
data/extrator.db       banco SQLite (WAL)
data/extrator.db-wal   write-ahead log
data/extrator.db-shm   memória compartilhada do WAL
data/.extrator.lock    lock exclusivo entre execuções
logs/extrator.jsonl    log estruturado
```

O banco nunca sofre `DELETE` físico em `edital`; remoções são lógicas e
auditadas em `edital_history`. Consultas operacionais usam `v_edital_ativo`.

Inspeção rápida:

```bash
sqlite3 data/extrator.db "PRAGMA journal_mode;"
sqlite3 data/extrator.db "SELECT status, COUNT(*) FROM edital GROUP BY status;"
sqlite3 data/extrator.db "SELECT id, natural_key, row_version FROM edital LIMIT 5;"
```

---

## 10. Backup com WAL

Não copie apenas `data/extrator.db` com a aplicação em execução: o WAL pode
conter transações ainda não checkpointadas. Use a API de backup do SQLite:

```bash
mkdir -p backup
sqlite3 data/extrator.db ".backup 'backup/extrator-$(date +%Y%m%d-%H%M%S).db'"
sqlite3 backup/extrator-20261204-120000.db "PRAGMA integrity_check;"
```

Sem o binário `sqlite3`, use a stdlib:

```bash
python - <<'PY'
import sqlite3
from datetime import datetime
from pathlib import Path

destination = Path("backup") / f"extrator-{datetime.now():%Y%m%d-%H%M%S}.db"
destination.parent.mkdir(exist_ok=True)
source = sqlite3.connect("data/extrator.db")
target = sqlite3.connect(destination)
with target:
    source.backup(target)
source.close()
target.close()
print(destination)
PY
```

Restauração: pare as execuções, preserve o banco atual, copie o backup para
`data/extrator.db` e rode `python -m extrator verify --db data/extrator.db`.

---

## 11. Agendamento

### 11.1 Cron (a cada 30 minutos)

```cron
*/30 * * * * cd /var/lib/openbot/OpenBot/Shared/extrator-publico && PYTHONPATH=src .venv/bin/python -m extrator run --source mock-portal --db data/extrator.db >> logs/cron.log 2>&1
```

Use caminhos absolutos no cron; ele não herda o `PATH` nem o venv do shell.
Se o pacote foi instalado com `pip install -e .`, remova `PYTHONPATH=src`.
O mock precisa estar no ar (ou troque a fonte por um portal real no futuro).

### 11.2 systemd timer

`/etc/systemd/system/extrator-publico.service`:

```ini
[Unit]
Description=Extrator publico - coleta agendada
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=openbot
WorkingDirectory=/var/lib/openbot/OpenBot/Shared/extrator-publico
Environment=PYTHONPATH=/var/lib/openbot/OpenBot/Shared/extrator-publico/src
ExecStart=/var/lib/openbot/OpenBot/Shared/extrator-publico/.venv/bin/python -m extrator run --source mock-portal --db data/extrator.db
```

`/etc/systemd/system/extrator-publico.timer`:

```ini
[Unit]
Description=Dispara o extrator a cada 30 minutos

[Timer]
OnCalendar=*:0/30
Persistent=true
RandomizedDelaySec=60

[Install]
WantedBy=timers.target
```

Ativação:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now extrator-publico.timer
systemctl list-timers extrator-publico.timer
journalctl -u extrator-publico.service -n 50 --no-pager
```

No modo 2.2 (sem venv), inclua também
`/var/lib/openbot/OpenBot/Shared/extrator-publico/.venv/site-packages` no
`Environment=PYTHONPATH` do service.

---

## 12. Script de execução local

`scripts/run_local.sh` faz o ciclo mínimo: valida o Python, aplica a migração,
sobe o mock em background, espera o `/healthz` e executa uma coleta,
encerrando o mock ao final.

```bash
./scripts/run_local.sh
```

Variáveis aceitas:

```bash
DB=data/extrator.db DATASET=v1 PORT=8765 CONFIG=config/settings.toml ./scripts/run_local.sh
```

O script usa `set -euo pipefail` e retorna o exit code da coleta. Ele funciona
tanto com `.venv` quanto com o modo `PYTHONPATH` da seção 2.2. Se alterar
`PORT`/`HOST`, ajuste também `[adapters.mock_portal].base_url` em
`config/settings.toml`; a CLI lê a URL do adaptador da configuração.

---

## 13. Testes

```bash
.venv/bin/pytest -v                   # suíte completa (unit, integration e E2E)
pytest tests/unit tests/integration   # testes unitários e de integração
pytest --cov=src/extrator             # cobertura
```

Os testes usam `tmp_path`, fixtures offline em `tests/fixtures/pncp/` (sem
acesso à internet) e mock em porta efêmera; não tocam `data/` nem `logs/` reais.

---

## 14. Estrutura do projeto

```text
config/settings.toml          configuração efetiva
docs/                         PRD, arquitetura, schema e plano
scripts/run_local.sh          ciclo local de demonstração
src/extrator/
  cli.py, __main__.py         CLI e exit codes
  config.py                   TOML tipado + config_hash
  logging_setup.py            JSON logs rotativos
  models.py, canonical.py     validação e hash SHA-256
  db.py, migrations/          SQLite, WAL, transações e schema
  adapters/                   contrato e adaptadores (mock_portal.py, pncp.py)
  engine/                     ingestão, persistência, gate e remoções
  mock_server/                servidor HTML de teste e datasets v1..v4
tests/                        unit, integration e e2e
data/, logs/                  artefatos locais (gitignored)
```

---

## 15. Problemas comuns

| Sintoma | Causa provável | Correção |
|---|---|---|
| `No module named extrator` | pacote não instalado e `PYTHONPATH` ausente | `pip install -e .` ou `export PYTHONPATH="$PWD/src"` |
| `No module named ensurepip` ao criar venv | `python3-venv` ausente | use a seção 2.2 |
| `lock já adquirido` (exit 5) | outra execução em andamento | aguarde ou encerre o processo anterior |
| exit 4 | mock desligado, HTML inválido ou página com 500 | verifique `logs/extrator.jsonl` e o `/healthz` |
| exit 3 | registro rejeitado pelo schema | consulte `extraction_error` e o evento `item_rejected` |
| `database is locked` | writer concorrente | mantenha uma única execução por fonte |
| logs sem linhas | nível acima do evento ou caminho relativo | confira `[logging]` e rode a partir da raiz do projeto |

---

## 16. Referências rápidas

```bash
python -m extrator --help
python -m extrator init-db --db data/extrator.db
python -m extrator mock --dataset v1
python -m extrator run --source mock-portal --db data/extrator.db
python -m extrator run --source pncp --db data/extrator.db
python -m extrator verify --db data/extrator.db
.venv/bin/pytest -v
```

---

## 17. Nota de desenvolvimento

Este projeto foi desenvolvido com auxílio de agentes de IA aliado aos
fundamentos de engenharia de software e estruturas de dados, mantendo contratos
explícitos, validação estrita de entrada, persistência transacional em SQLite
WAL e suíte automatizada de testes offline.
