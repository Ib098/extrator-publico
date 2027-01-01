"""Testes de integração da camada SQLite (T-06)."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from extrator.cli import LATEST_SCHEMA_VERSION
from extrator.db import (
    acquire_lock,
    apply_migrations,
    connect,
    recover_interrupted_runs,
    schema_version,
    transaction,
)
from extrator.errors import LockHeldError

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SRC = PROJECT_ROOT / "src"
MIGRATION = SRC / "extrator" / "migrations" / "0001_init.sql"
SCHEMA = PROJECT_ROOT / "docs" / "schema.sql"


@pytest.fixture()
def db(tmp_path: Path) -> sqlite3.Connection:
    conn = connect(tmp_path / "extrator.db")
    apply_migrations(conn)
    yield conn
    conn.close()


def test_conexao_aplica_pragmas_e_wal(tmp_path: Path) -> None:
    conn = connect(tmp_path / "pragmas.db")
    try:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1  # NORMAL
        assert conn.execute("PRAGMA trusted_schema").fetchone()[0] == 0
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    finally:
        conn.close()


def test_busy_timeout_configuravel(tmp_path: Path) -> None:
    conn = connect(tmp_path / "timeout.db", busy_timeout_ms=1234)
    try:
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 1234
    finally:
        conn.close()


def test_busy_timeout_invalido(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        connect(tmp_path / "x.db", busy_timeout_ms=0)


def test_migracao_cria_schema_version_1(db: sqlite3.Connection) -> None:
    assert schema_version(db) == LATEST_SCHEMA_VERSION

    tabelas = {
        row[0]
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    assert {
        "schema_version",
        "source",
        "run",
        "run_page",
        "edital",
        "edital_history",
        "extraction_error",
    } <= tabelas
    assert (
        db.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0]
        == LATEST_SCHEMA_VERSION
    )


def test_apply_migrations_e_idempotente(db: sqlite3.Connection) -> None:
    assert apply_migrations(db) == LATEST_SCHEMA_VERSION
    assert apply_migrations(db) == LATEST_SCHEMA_VERSION
    assert (
        db.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0]
        == LATEST_SCHEMA_VERSION
    )


def test_migracao_e_copia_fiel_do_schema_aprovado() -> None:
    assert MIGRATION.read_bytes() == SCHEMA.read_bytes()


def test_transaction_commit_persiste(db: sqlite3.Connection) -> None:
    with transaction(db):
        db.execute("INSERT INTO source (id, adapter) VALUES ('s1', 'mock-portal')")

    assert db.execute("SELECT COUNT(*) FROM source").fetchone()[0] == 1


def test_transaction_rollback_nao_deixa_escrita_parcial(db: sqlite3.Connection) -> None:
    with pytest.raises(RuntimeError):
        with transaction(db):
            db.execute("INSERT INTO source (id, adapter) VALUES ('s1', 'mock-portal')")
            raise RuntimeError("falha simulada no meio do lote")

    assert db.execute("SELECT COUNT(*) FROM source").fetchone()[0] == 0


def test_transaction_aninhada_e_rejeitada(db: sqlite3.Connection) -> None:
    with transaction(db):
        with pytest.raises(sqlite3.ProgrammingError):
            with transaction(db):
                pass


def test_lock_exclusivo_bloqueia_outro_processo(tmp_path: Path) -> None:
    lock_path = tmp_path / ".extrator.lock"
    code = (
        "import sys\n"
        "from extrator.db import acquire_lock\n"
        "with acquire_lock(sys.argv[1]):\n"
        "    print('LOCK_OK')\n"
    )
    env = {**os.environ, "PYTHONPATH": str(SRC)}

    with acquire_lock(lock_path):
        bloqueado = subprocess.run(
            [sys.executable, "-c", code, str(lock_path)],
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
        )
        assert bloqueado.returncode != 0
        assert "LOCK_OK" not in bloqueado.stdout

    livre = subprocess.run(
        [sys.executable, "-c", code, str(lock_path)],
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
    )
    assert livre.returncode == 0, livre.stderr
    assert "LOCK_OK" in livre.stdout


def test_acquire_lock_em_processo_ja_bloqueado(tmp_path: Path) -> None:
    lock_path = tmp_path / ".extrator.lock"
    with acquire_lock(lock_path):
        with pytest.raises(LockHeldError):
            with acquire_lock(lock_path):
                pass

    # Liberado ao sair do primeiro contexto.
    with acquire_lock(lock_path):
        pass


def test_recover_interrupted_runs(db: sqlite3.Connection) -> None:
    db.execute("INSERT INTO source (id, adapter) VALUES ('s1', 'mock-portal')")
    db.execute(
        "INSERT INTO run (id, source_id, status) VALUES ('r1', 's1', 'running')"
    )

    assert recover_interrupted_runs(db) == 1

    row = db.execute(
        "SELECT status, finished_at, error_message FROM run WHERE id='r1'"
    ).fetchone()
    assert row["status"] == "aborted"
    assert row["finished_at"] is not None
    assert row["error_message"] == "process_interrupted"
    assert recover_interrupted_runs(db) == 0
