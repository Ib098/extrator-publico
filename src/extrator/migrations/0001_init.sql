-- ============================================================================
-- extrator-publico — Esquema SQLite (versão 1)
-- Requisitos: RF-05, RF-06, RF-07, RF-09 + diretrizes de identidade,
--             circuit breaker de remoções e exclusão lógica.
-- Execução: sqlite3 data/extrator.db < docs/schema.sql
-- Garantias no nível do banco:
--   * identidade natural (source_id, natural_key) única e imutável;
--   * content_hash SHA-256 separado da identidade (nunca é chave);
--   * DELETE físico proibido por trigger (soft delete obrigatório);
--   * histórico de mudanças append-only (sem UPDATE/DELETE);
--   * no máximo 1 execução "running" por fonte.
-- ============================================================================

PRAGMA journal_mode = WAL;          -- RF-09 / RNF-05 (persistente no arquivo)
PRAGMA foreign_keys = ON;           -- obrigatório por conexão; repetido no código
PRAGMA synchronous = NORMAL;        -- seguro com WAL, menor custo de I/O
PRAGMA busy_timeout = 5000;         -- espera 5 s por lock do writer único
PRAGMA trusted_schema = OFF;        -- não confiar em schema de terceiros

BEGIN IMMEDIATE;

-- ---------------------------------------------------------------------------
-- 0. Versionamento do esquema
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS schema_version (
    version      INTEGER PRIMARY KEY,
    description  TEXT    NOT NULL,
    applied_at   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- ---------------------------------------------------------------------------
-- 1. Fontes (uma linha por adaptador/fonte lógica)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS source (
    id          TEXT PRIMARY KEY,                     -- ex.: 'mock-portal'
    adapter     TEXT NOT NULL,                        -- classe/entrada do adaptador
    base_url    TEXT,
    enabled     INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0,1)),
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

-- ---------------------------------------------------------------------------
-- 2. Execuções (uma linha por rodada do motor) — base do circuit breaker
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS run (
    id                    TEXT PRIMARY KEY,           -- UUID4
    source_id             TEXT NOT NULL REFERENCES source(id) ON DELETE RESTRICT,
    status                TEXT NOT NULL CHECK (status IN ('running','completed','aborted','failed')),
    started_at            TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    finished_at           TEXT,
    pages_expected        INTEGER CHECK (pages_expected IS NULL OR pages_expected >= 0),
    pages_fetched         INTEGER NOT NULL DEFAULT 0 CHECK (pages_fetched >= 0),
    pagination_terminated INTEGER NOT NULL DEFAULT 0 CHECK (pagination_terminated IN (0,1)),
    items_fetched         INTEGER NOT NULL DEFAULT 0 CHECK (items_fetched >= 0),
    items_valid           INTEGER NOT NULL DEFAULT 0 CHECK (items_valid >= 0),
    items_inserted        INTEGER NOT NULL DEFAULT 0 CHECK (items_inserted >= 0),
    items_updated         INTEGER NOT NULL DEFAULT 0 CHECK (items_updated >= 0),
    items_restored        INTEGER NOT NULL DEFAULT 0 CHECK (items_restored >= 0),
    items_unchanged       INTEGER NOT NULL DEFAULT 0 CHECK (items_unchanged >= 0),
    items_rejected        INTEGER NOT NULL DEFAULT 0 CHECK (items_rejected >= 0),
    -- Gate de remoções: só é 1 quando todas as condições foram satisfeitas.
    removal_gate_ok       INTEGER CHECK (removal_gate_ok IS NULL OR removal_gate_ok IN (0,1)),
    removal_gate_reason   TEXT,                       -- motivos separados por ';'
    removal_scan_executed INTEGER NOT NULL DEFAULT 0 CHECK (removal_scan_executed IN (0,1)),
    items_removed         INTEGER NOT NULL DEFAULT 0 CHECK (items_removed >= 0),
    config_hash           TEXT,                       -- SHA-256 da config efetiva
    app_version           TEXT,
    error_message         TEXT,
    -- Coerência: gate fechado => varredura não executada; gate aberto => executada.
    CHECK (removal_gate_ok IS NOT 1 OR removal_scan_executed IN (0,1)),
    CHECK (removal_gate_ok IS NOT 0 OR removal_scan_executed = 0),
    CHECK (status <> 'running' OR finished_at IS NULL)
);

-- No máximo uma execução ativa por fonte (evita remoção por concorrência).
CREATE UNIQUE INDEX IF NOT EXISTS ux_run_running_per_source
    ON run(source_id) WHERE status = 'running';

CREATE INDEX IF NOT EXISTS ix_run_source_started ON run(source_id, started_at DESC);

-- ---------------------------------------------------------------------------
-- 3. Páginas visitadas na execução (prova de cobertura para o gate)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS run_page (
    run_id        TEXT NOT NULL REFERENCES run(id) ON DELETE CASCADE,
    page_number   INTEGER NOT NULL CHECK (page_number >= 1),
    url           TEXT,
    http_status   INTEGER,
    status        TEXT NOT NULL CHECK (status IN ('ok','http_error','parse_error','empty')),
    attempts      INTEGER NOT NULL DEFAULT 1 CHECK (attempts >= 1 AND attempts <= 3),
    items_count   INTEGER NOT NULL DEFAULT 0 CHECK (items_count >= 0),
    error_message TEXT,
    fetched_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    PRIMARY KEY (run_id, page_number)
);

-- ---------------------------------------------------------------------------
-- 4. Registros extraídos — IDENTIDADE ≠ CONTEÚDO
--    source_id + natural_key = identidade (chave natural)
--    content_hash            = SHA-256 do conteúdo canônico (não é chave)
--    Atualização = UPDATE na mesma linha (+ histórico). Nunca delete+insert.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS edital (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id             TEXT    NOT NULL REFERENCES source(id) ON DELETE RESTRICT,
    natural_key           TEXT    NOT NULL,           -- ex.: 'ED-2026-0001'
    -- Conteúdo extraído (campos do contrato do adaptador)
    titulo                TEXT    NOT NULL CHECK (length(trim(titulo)) > 0),
    orgao                 TEXT    NOT NULL CHECK (length(trim(orgao)) > 0),
    modalidade            TEXT    NOT NULL,
    data_publicacao       TEXT    CHECK (data_publicacao IS NULL OR
                                  data_publicacao GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    data_encerramento     TEXT    CHECK (data_encerramento IS NULL OR
                                  data_encerramento GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
    valor_estimado_cents  INTEGER CHECK (valor_estimado_cents IS NULL OR valor_estimado_cents >= 0),
    situacao              TEXT    NOT NULL,
    url_detalhe           TEXT,
    -- Conteúdo
    content_hash          TEXT    NOT NULL CHECK (length(content_hash) = 64 AND
                                  content_hash NOT GLOB '*[^0-9a-f]*'),
    hash_algorithm        TEXT    NOT NULL DEFAULT 'sha256' CHECK (hash_algorithm = 'sha256'),
    -- Estado / exclusão lógica (RF-07). Nunca há DELETE físico.
    status                TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active','removed')),
    removed_at            TEXT,
    removed_run_id        TEXT    REFERENCES run(id) ON DELETE RESTRICT,
    -- Ciclo de vida
    first_seen_at         TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    first_seen_run_id     TEXT    REFERENCES run(id) ON DELETE RESTRICT,
    last_seen_at          TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    last_seen_run_id      TEXT    REFERENCES run(id) ON DELETE RESTRICT,
    updated_at            TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    row_version           INTEGER NOT NULL DEFAULT 1 CHECK (row_version >= 1),
    -- Identidade natural única por fonte.
    CONSTRAINT uq_edital_identity UNIQUE (source_id, natural_key),
    -- Soft delete coerente: removed <=> removed_at preenchido.
    CHECK ((status = 'removed' AND removed_at IS NOT NULL) OR
           (status = 'active'  AND removed_at IS NULL))
);

CREATE INDEX IF NOT EXISTS ix_edital_source_status
    ON edital(source_id, status);
CREATE INDEX IF NOT EXISTS ix_edital_last_seen_run
    ON edital(source_id, last_seen_run_id);
-- content_hash NÃO é único: dois registros distintos podem ter conteúdo igual.

-- Atualizações só podem tocar conteúdo/estado; identidade é imutável.
CREATE TRIGGER IF NOT EXISTS trg_edital_identity_immutable
BEFORE UPDATE OF source_id, natural_key ON edital
WHEN OLD.source_id <> NEW.source_id OR OLD.natural_key <> NEW.natural_key
BEGIN
    SELECT RAISE(ABORT, 'identidade imutavel: source_id/natural_key nao podem mudar');
END;

-- Exclusão física proibida (diretriz 3).
CREATE TRIGGER IF NOT EXISTS trg_edital_no_hard_delete
BEFORE DELETE ON edital
BEGIN
    SELECT RAISE(ABORT, 'delete fisico proibido: marque status=removed');
END;

-- Remoção exige timestamp; reativação limpa o timestamp.
CREATE TRIGGER IF NOT EXISTS trg_edital_soft_delete_timestamps
BEFORE UPDATE OF status ON edital
WHEN NEW.status = 'removed' AND NEW.removed_at IS NULL
BEGIN
    SELECT RAISE(ABORT, 'status=removed exige removed_at');
END;

-- ---------------------------------------------------------------------------
-- 5. Histórico de mudanças (auditoria append-only) — diretriz 3
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS edital_history (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    edital_id     INTEGER NOT NULL REFERENCES edital(id) ON DELETE RESTRICT,
    run_id        TEXT    REFERENCES run(id) ON DELETE RESTRICT,
    change_type   TEXT    NOT NULL CHECK (change_type IN
                      ('insert','update','remove','restore','unchanged')),
    old_hash      TEXT    CHECK (old_hash IS NULL OR length(old_hash) = 64),
    new_hash      TEXT    CHECK (new_hash IS NULL OR length(new_hash) = 64),
    changed_fields TEXT,                              -- JSON array de nomes de campos
    snapshot_json TEXT    NOT NULL,                   -- linha completa após a mudança (JSON)
    changed_at    TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE INDEX IF NOT EXISTS ix_history_edital ON edital_history(edital_id, changed_at DESC);
CREATE INDEX IF NOT EXISTS ix_history_run    ON edital_history(run_id, change_type);

CREATE TRIGGER IF NOT EXISTS trg_history_no_update
BEFORE UPDATE ON edital_history
BEGIN
    SELECT RAISE(ABORT, 'historico e append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_history_no_delete
BEFORE DELETE ON edital_history
BEGIN
    SELECT RAISE(ABORT, 'historico e append-only');
END;

-- ---------------------------------------------------------------------------
-- 6. Rejeições de validação Pydantic (RF-04) — também alimentam o gate
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS extraction_error (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id         TEXT    NOT NULL REFERENCES run(id) ON DELETE CASCADE,
    page_number    INTEGER NOT NULL CHECK (page_number >= 1),
    row_index      INTEGER CHECK (row_index IS NULL OR row_index >= 0),
    natural_key    TEXT,                              -- quando legível no HTML
    error_code     TEXT    NOT NULL,                  -- SCHEMA_INVALID, DUP_NATURAL_KEY, ...
    error_message  TEXT    NOT NULL,
    raw_payload    TEXT,                              -- JSON do que foi raspado (sem segredos)
    pydantic_errors TEXT,                             -- JSON de e.errors()
    created_at     TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);

CREATE INDEX IF NOT EXISTS ix_error_run ON extraction_error(run_id, error_code);

-- ---------------------------------------------------------------------------
-- 7. Visões de leitura
-- ---------------------------------------------------------------------------
CREATE VIEW IF NOT EXISTS v_edital_ativo AS
SELECT * FROM edital WHERE status = 'active';

CREATE VIEW IF NOT EXISTS v_run_resumo AS
SELECT r.id, r.source_id, r.status, r.started_at, r.finished_at,
       r.pages_fetched, r.items_fetched, r.items_valid, r.items_rejected,
       r.items_inserted, r.items_updated, r.items_restored, r.items_removed,
       r.removal_gate_ok, r.removal_gate_reason, r.removal_scan_executed
FROM run r;

INSERT OR IGNORE INTO schema_version (version, description)
VALUES (1, 'esquema inicial: identidade natural, soft delete, historico, gate de remocoes');

COMMIT;
