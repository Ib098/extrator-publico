"""Conexão SQLite, migrações, transações e lock exclusivo (T-06).

Contrato: ``docs/02-ARQUITETURA.md`` §6.4 e §12. A conexão é aberta em modo
autocommit (``isolation_level=None``) para que as transações sejam explícitas
em ``transaction()``, permitindo commit por página e rollback total em erro.
"""

from __future__ import annotations

import fcntl
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .errors import LockHeldError

__all__ = [
    "DEFAULT_BUSY_TIMEOUT_MS",
    "MIGRATIONS_DIR",
    "acquire_lock",
    "apply_migrations",
    "connect",
    "recover_interrupted_runs",
    "schema_version",
    "transaction",
]

DEFAULT_BUSY_TIMEOUT_MS = 5000
MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def connect(
    path: str | Path,
    *,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
) -> sqlite3.Connection:
    """Abre uma conexão com os pragmas obrigatórios e WAL verificado.

    ``busy_timeout_ms`` é aplicado no driver (``timeout``) e no SQLite
    (``PRAGMA busy_timeout``). Bancos em memória não suportam WAL e são
    aceitos apenas para testes; neles a verificação é dispensada.
    """

    db_path = str(path)
    if busy_timeout_ms < 1:
        raise ValueError("busy_timeout_ms deve ser >= 1")

    if db_path != ":memory:":
        Path(db_path).expanduser().parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(
        db_path,
        timeout=busy_timeout_ms / 1000.0,
        isolation_level=None,
    )
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA trusted_schema = OFF")
        mode_row = conn.execute("PRAGMA journal_mode = WAL").fetchone()
        mode = str(mode_row[0]).lower() if mode_row is not None else ""
        if db_path != ":memory:" and mode != "wal":
            raise sqlite3.OperationalError(
                f"journal_mode WAL não ativado (obtido {mode!r})"
            )
    except BaseException:
        conn.close()
        raise

    return conn


def schema_version(conn: sqlite3.Connection) -> int:
    """Retorna a maior versão aplicada; 0 se a tabela ainda não existe."""

    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_version'"
    ).fetchone()
    if row is None:
        return 0
    current = conn.execute(
        "SELECT COALESCE(MAX(version), 0) FROM schema_version"
    ).fetchone()[0]
    return int(current)


def _migration_files(directory: Path) -> list[Path]:
    files = sorted(directory.glob("[0-9][0-9][0-9][0-9]_*.sql"))
    if not files:
        raise FileNotFoundError(f"nenhuma migração encontrada em {directory}")
    return files


def apply_migrations(
    conn: sqlite3.Connection,
    migrations_dir: str | Path | None = None,
) -> int:
    """Aplica migrações pendentes em ordem e devolve a versão final.

    Idempotente: cada arquivo ``NNNN_*.sql`` só roda se sua versão for maior
    que a atual. ``0001_init.sql`` é a cópia fiel de ``docs/schema.sql`` e já
    contém ``BEGIN IMMEDIATE``/``COMMIT``.
    """

    if conn.in_transaction:
        raise sqlite3.ProgrammingError(
            "apply_migrations exige conexão fora de transação"
        )

    directory = Path(migrations_dir) if migrations_dir is not None else MIGRATIONS_DIR
    current = schema_version(conn)
    for migration in _migration_files(directory):
        try:
            version = int(migration.name[:4])
        except ValueError as exc:  # pragma: no cover - protegido pelo glob
            raise ValueError(f"migração sem versão numérica: {migration}") from exc
        if version <= current:
            continue
        sql = migration.read_text(encoding="utf-8")
        try:
            conn.executescript(sql)
        except BaseException:
            if conn.in_transaction:
                conn.rollback()
            raise
        current = schema_version(conn)
    return current


@contextmanager
def transaction(
    conn: sqlite3.Connection,
    *,
    immediate: bool = True,
) -> Iterator[sqlite3.Connection]:
    """Transação explícita: commit no fim, rollback em qualquer exceção.

    ``immediate=True`` (padrão) toma o lock de escrita logo no início,
    evitando promoção de lock no meio do lote.
    """

    if conn.in_transaction:
        raise sqlite3.ProgrammingError("já existe uma transação aberta")
    conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
    try:
        yield conn
    except BaseException:
        conn.rollback()
        raise
    else:
        conn.commit()


@contextmanager
def acquire_lock(path: str | Path, *, blocking: bool = False) -> Iterator[None]:
    """Lock exclusivo entre processos via ``fcntl.flock`` (arquitetura §6.4).

    O arquivo de lock é mantido no disco (não é removido ao sair) para evitar
    a corrida de inode entre processos concorrentes.
    """

    lock_path = Path(path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(lock_path, "a+", encoding="utf-8")
    flags = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
    try:
        fcntl.flock(handle.fileno(), flags)
    except BlockingIOError as exc:
        handle.close()
        raise LockHeldError(f"lock já adquirido por outro processo: {lock_path}") from exc

    try:
        yield
    finally:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


def recover_interrupted_runs(conn: sqlite3.Connection) -> int:
    """Marca runs ``running`` de processo morto como ``aborted`` (§6.4).

    Deve ser chamada no início da execução, antes de criar a run atual.
    Retorna a quantidade de runs recuperadas.
    """

    cursor = conn.execute(
        """
        UPDATE run
           SET status = 'aborted',
               finished_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
               error_message = COALESCE(error_message, 'process_interrupted')
         WHERE status = 'running'
        """
    )
    return int(cursor.rowcount)
