-- ============================================================================
-- extrator-publico — Migração 0002: coluna opcional uf na tabela edital
-- Preserva 0001_init.sql e docs/schema.sql intactos.
-- ============================================================================

BEGIN IMMEDIATE;

ALTER TABLE edital
    ADD COLUMN uf TEXT CHECK (uf IS NULL OR length(uf) = 2);

CREATE INDEX IF NOT EXISTS ix_edital_uf ON edital(uf);

INSERT OR IGNORE INTO schema_version (version, description)
VALUES (2, 'adiciona coluna opcional uf e indice ix_edital_uf na tabela edital');

COMMIT;
