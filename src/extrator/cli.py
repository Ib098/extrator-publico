"""CLI do extrator: subcomandos, exit codes, init-db, run e verify.

Exit codes (arquitetura secao 10.2):
0 sucesso; 2 uso/argumentos; 3 sucesso parcial (gate fechado);
4 falha de fonte; 5 falha fatal local.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence, TextIO

from .adapters import get_adapter
from .config import (
    DEFAULT_CONFIG_PATH,
    Config,
    ConfigError,
    config_hash,
    load_config,
)
from .db import MIGRATIONS_DIR, acquire_lock, apply_migrations, connect
from .engine.gate import GateDecision, evaluate_gate
from .engine.pipeline import RunSummary, run_ingestion
from .engine.removal import (
    RemovalResult,
    apply_removals,
    count_removal_candidates,
)
from .errors import GateError, LockHeldError, ParseError, SourceUnavailableError
from .exporter import export_to_json
from .logging_setup import setup_logging
from .mock_server.app import DEFAULT_DATASET, DEFAULT_HOST, DEFAULT_PORT, serve

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_PARTIAL = 3
EXIT_SOURCE_FAILURE = 4
EXIT_FATAL = 5

LOCK_FILE_NAME = ".extrator.lock"


def _latest_migration_version() -> int:
    files = sorted(MIGRATIONS_DIR.glob("[0-9][0-9][0-9][0-9]_*.sql"))
    if not files:
        return 0
    return max(int(path.name[:4]) for path in files)


LATEST_SCHEMA_VERSION = _latest_migration_version()


@dataclass(frozen=True, slots=True)
class CommandResult:
    """Payload JSON e exit code de um subcomando que nao e so sucesso/erro."""

    payload: dict[str, Any]
    exit_code: int


# ---------------------------------------------------------------------------
# init-db
# ---------------------------------------------------------------------------


def init_db(db_path: str | Path) -> dict[str, Any]:
    """Cria/aplica o esquema versionado e devolve o resumo da CLI.

    Usa a mesma camada de ``db.py`` que o motor (pragmas, WAL verificado e
    ``apply_migrations``), mantendo um unico caminho de migracao.
    """

    path = Path(db_path)
    existed = path.exists()
    connection: sqlite3.Connection | None = None
    try:
        connection = connect(path)
        version = apply_migrations(connection)
        journal_mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
        if str(journal_mode).lower() != "wal":
            raise sqlite3.DatabaseError(
                f"journal_mode esperado 'wal', obtido {journal_mode!r}"
            )
    except BaseException:
        if connection is not None:
            connection.close()
        if not existed:
            for candidate in (path, Path(f"{path}-wal"), Path(f"{path}-shm")):
                candidate.unlink(missing_ok=True)
        raise
    else:
        connection.close()

    return {"db": str(path), "schema_version": version}


def cmd_init_db(args: argparse.Namespace) -> dict[str, Any]:
    """Executa `init-db` e retorna o payload JSON de sucesso."""

    return init_db(args.db)


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------


def _adapter_entry(cfg: Config, source: str):
    """Acha a entrada de ``[adapters.*]`` para a fonte pedida na CLI."""

    key = source.strip()
    for name, entry in cfg.adapters.items():
        if key in {name, entry.source_id, name.replace("_", "-")}:
            return entry
    raise ConfigError(
        f"fonte '{key}' nao configurada em [adapters.*]",
        key="adapters",
    )


def _gate_from_summary(
    summary: RunSummary,
    cfg: Config,
    *,
    items_removed_candidate: int,
    items_active: int,
) -> GateDecision:
    return evaluate_gate(
        pagination_terminated=summary.pagination_terminated,
        pages_fetched=summary.pages_fetched,
        pages_expected=summary.pages_expected,
        page_statuses=summary.page_statuses,
        items_rejected=summary.items_rejected,
        duplicate_keys=summary.duplicate_keys,
        items_valid=summary.items_valid,
        run_completed=summary.status == "completed",
        min_items_for_removal=cfg.extractor.min_items_for_removal,
        removal_max_ratio=cfg.extractor.removal_max_ratio,
        items_removed_candidate=items_removed_candidate,
        items_active=items_active,
    )


def _run_payload(
    summary: RunSummary,
    decision: GateDecision,
    removal: RemovalResult,
) -> dict[str, Any]:
    """Resumo JSON da §10.1 (nomes iguais aos do README)."""

    return {
        "run_id": summary.run_id,
        "source_id": summary.source_id,
        "status": summary.status,
        "pages": summary.pages_fetched,
        "fetched": summary.items_fetched,
        "valid": summary.items_valid,
        "inserted": summary.items_inserted,
        "updated": summary.items_updated,
        "restored": summary.items_restored,
        "unchanged": summary.items_unchanged,
        "rejected": summary.items_rejected,
        "duplicate_keys": summary.duplicate_keys,
        "removal_gate_ok": decision.ok,
        "removal_gate_reason": (
            ";".join(decision.reasons) if decision.reasons else None
        ),
        "removed": removal.removed,
        "duration_ms": summary.duration_ms,
    }


def cmd_run(args: argparse.Namespace) -> CommandResult:
    """Executa fase A -> gate -> fase B e devolve resumo + exit code."""

    cfg = load_config(args.config)
    entry = _adapter_entry(cfg, args.source)
    db_path = Path(args.db) if args.db else Path(cfg.database.path)
    logger = setup_logging(cfg.logging)

    max_pages = args.max_pages if args.max_pages is not None else cfg.extractor.max_pages
    timeout_s = (
        args.timeout if args.timeout is not None else cfg.extractor.request_timeout_s
    )
    retry_backoff_s = (
        args.retry_backoff
        if args.retry_backoff is not None
        else cfg.extractor.retry_backoff_s
    )

    adapter = get_adapter(
        entry.source_id,
        source_id=entry.source_id,
        base_url=entry.base_url,
        timeout_s=timeout_s,
        max_retries=cfg.extractor.max_retries,
        retry_backoff_s=retry_backoff_s,
    )
    try:
        with acquire_lock(db_path.parent / LOCK_FILE_NAME):
            connection = connect(
                db_path, busy_timeout_ms=cfg.database.busy_timeout_ms
            )
            try:
                apply_migrations(connection)
                summary = run_ingestion(
                    connection,
                    adapter,
                    max_pages=max_pages,
                    config_hash=config_hash(cfg),
                    app_version=cfg.app.version,
                    logger=logger,
                )
                candidates, active = count_removal_candidates(
                    connection,
                    source_id=summary.source_id,
                    run_id=summary.run_id,
                )
                decision = _gate_from_summary(
                    summary,
                    cfg,
                    items_removed_candidate=candidates,
                    items_active=active,
                )
                removal = apply_removals(
                    connection,
                    run_id=summary.run_id,
                    source_id=summary.source_id,
                    decision=decision,
                    logger=logger,
                    items_rejected=summary.items_rejected,
                    failed_pages=summary.failed_pages,
                )
            finally:
                connection.close()
    finally:
        close = getattr(adapter, "close", None)
        if callable(close):
            close()

    if summary.status == "aborted":
        exit_code = EXIT_SOURCE_FAILURE
    elif summary.status != "completed":
        exit_code = EXIT_FATAL
    elif not decision.ok:
        exit_code = EXIT_PARTIAL
    else:
        exit_code = EXIT_OK

    return CommandResult(_run_payload(summary, decision, removal), exit_code)


# ---------------------------------------------------------------------------
# verify (somente leitura)
# ---------------------------------------------------------------------------


def _scalar(conn: sqlite3.Connection, sql: str, params: Sequence[Any] = ()) -> int:
    row = conn.execute(sql, tuple(params)).fetchone()
    return int(row[0]) if row is not None and row[0] is not None else 0


def _schema_version(conn: sqlite3.Connection) -> int:
    try:
        return _scalar(conn, "SELECT COALESCE(MAX(version), 0) FROM schema_version")
    except sqlite3.OperationalError:
        return 0


def _verify_counts(conn: sqlite3.Connection, source: str | None) -> dict[str, int]:
    if source is not None:
        params = (source,)
        return {
            "source": _scalar(conn, "SELECT COUNT(*) FROM source WHERE id = ?", params),
            "run": _scalar(conn, "SELECT COUNT(*) FROM run WHERE source_id = ?", params),
            "run_page": _scalar(
                conn,
                "SELECT COUNT(*) FROM run_page rp "
                "JOIN run r ON r.id = rp.run_id WHERE r.source_id = ?",
                params,
            ),
            "edital": _scalar(
                conn, "SELECT COUNT(*) FROM edital WHERE source_id = ?", params
            ),
            "edital_active": _scalar(
                conn,
                "SELECT COUNT(*) FROM edital WHERE source_id = ? AND status = 'active'",
                params,
            ),
            "edital_removed": _scalar(
                conn,
                "SELECT COUNT(*) FROM edital WHERE source_id = ? AND status = 'removed'",
                params,
            ),
            "edital_history": _scalar(
                conn,
                "SELECT COUNT(*) FROM edital_history h "
                "JOIN edital e ON e.id = h.edital_id WHERE e.source_id = ?",
                params,
            ),
            "extraction_error": _scalar(
                conn,
                "SELECT COUNT(*) FROM extraction_error ee "
                "JOIN run r ON r.id = ee.run_id WHERE r.source_id = ?",
                params,
            ),
        }

    return {
        "source": _scalar(conn, "SELECT COUNT(*) FROM source"),
        "run": _scalar(conn, "SELECT COUNT(*) FROM run"),
        "run_page": _scalar(conn, "SELECT COUNT(*) FROM run_page"),
        "edital": _scalar(conn, "SELECT COUNT(*) FROM edital"),
        "edital_active": _scalar(
            conn, "SELECT COUNT(*) FROM edital WHERE status = 'active'"
        ),
        "edital_removed": _scalar(
            conn, "SELECT COUNT(*) FROM edital WHERE status = 'removed'"
        ),
        "edital_history": _scalar(conn, "SELECT COUNT(*) FROM edital_history"),
        "extraction_error": _scalar(conn, "SELECT COUNT(*) FROM extraction_error"),
    }


def _verify_orphans(conn: sqlite3.Connection) -> dict[str, int]:
    return {
        "edital_history_without_edital": _scalar(
            conn,
            "SELECT COUNT(*) FROM edital_history h "
            "LEFT JOIN edital e ON e.id = h.edital_id WHERE e.id IS NULL",
        ),
        "edital_history_without_run": _scalar(
            conn,
            "SELECT COUNT(*) FROM edital_history h "
            "LEFT JOIN run r ON r.id = h.run_id "
            "WHERE h.run_id IS NOT NULL AND r.id IS NULL",
        ),
        "run_page_without_run": _scalar(
            conn,
            "SELECT COUNT(*) FROM run_page rp "
            "LEFT JOIN run r ON r.id = rp.run_id WHERE r.id IS NULL",
        ),
    }


def _stuck_runs(conn: sqlite3.Connection, source: str | None) -> list[dict[str, Any]]:
    sql = "SELECT id, source_id, started_at FROM run WHERE status = 'running'"
    params: tuple[Any, ...] = ()
    if source is not None:
        sql += " AND source_id = ?"
        params = (source,)
    sql += " ORDER BY started_at"
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def verify_db(db_path: str | Path, source: str | None = None) -> dict[str, Any]:
    """Inspeciona contagens e invariantes sem escrever no banco.

    ``PRAGMA query_only = ON`` garante que qualquer escrita acidental falhe.
    """

    path = Path(db_path)
    if not path.is_file():
        raise FileNotFoundError(f"banco nao encontrado: {path}")

    connection = sqlite3.connect(str(path), timeout=5.0)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA query_only = ON")
        connection.execute("PRAGMA trusted_schema = OFF")
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")

        integrity = str(connection.execute("PRAGMA integrity_check").fetchone()[0])
        version = _schema_version(connection)

        if version != LATEST_SCHEMA_VERSION:
            checks = {
                "integrity_ok": integrity == "ok",
                "schema_ok": False,
                "orphans_ok": False,
                "no_stuck_runs": False,
                "counts_consistent": False,
            }
            if source is not None:
                checks["source_found"] = False
            return {
                "ok": False,
                "db": str(path),
                "source": source,
                "schema_version": version,
                "expected_schema_version": LATEST_SCHEMA_VERSION,
                "integrity_check": integrity,
                "counts": {},
                "orphans": {},
                "stuck_runs": [],
                "checks": checks,
            }

        counts = _verify_counts(connection, source)
        orphans = _verify_orphans(connection)
        stuck = _stuck_runs(connection, source)

        checks = {
            "integrity_ok": integrity == "ok",
            "schema_ok": version == LATEST_SCHEMA_VERSION,
            "orphans_ok": all(value == 0 for value in orphans.values()),
            "no_stuck_runs": not stuck,
            "counts_consistent": counts["edital"]
            == counts["edital_active"] + counts["edital_removed"],
        }
        if source is not None:
            checks["source_found"] = counts["source"] == 1

        return {
            "ok": all(checks.values()),
            "db": str(path),
            "source": source,
            "schema_version": version,
            "expected_schema_version": LATEST_SCHEMA_VERSION,
            "integrity_check": integrity,
            "counts": counts,
            "orphans": orphans,
            "stuck_runs": stuck,
            "checks": checks,
        }
    finally:
        connection.close()


def cmd_verify(args: argparse.Namespace) -> CommandResult:
    """Executa `verify` e retorna `ok` + exit code 0/5."""

    payload = verify_db(args.db, args.source)
    return CommandResult(payload, EXIT_OK if payload["ok"] else EXIT_FATAL)


# ---------------------------------------------------------------------------
# export (somente leitura)
# ---------------------------------------------------------------------------


def cmd_export(args: argparse.Namespace) -> dict[str, Any]:
    """Exporta registros do SQLite para JSON estático (contrato v1)."""

    return export_to_json(
        args.db,
        args.output,
        source=args.source,
        pretty=args.pretty,
    )


# ---------------------------------------------------------------------------
# mock
# ---------------------------------------------------------------------------


def cmd_mock(args: argparse.Namespace) -> int:
    """Sobe o servidor HTML local de teste."""

    serve(
        host=args.host,
        port=args.port,
        dataset=args.dataset,
        dataset_dir=args.dataset_dir,
    )
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="extrator",
        description="Motor local de extracao de editais publicos",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser(
        "init-db", help="cria o banco e aplica o esquema inicial"
    )
    init_parser.add_argument("--db", required=True, help="caminho do banco SQLite")
    init_parser.set_defaults(handler=cmd_init_db)

    run_parser = subparsers.add_parser("run", help="executa uma coleta")
    run_parser.add_argument("--source", required=True, help="id da fonte/adaptador")
    run_parser.add_argument("--db", default=None, help="caminho do banco SQLite")
    run_parser.add_argument(
        "--config",
        default=str(DEFAULT_CONFIG_PATH),
        help="arquivo TOML de configuracao",
    )
    run_parser.add_argument(
        "--max-pages",
        type=int,
        default=None,
        help="sobrescreve max_pages da configuracao",
    )
    run_parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="sobrescreve request_timeout_s (segundos) da configuracao",
    )
    run_parser.add_argument(
        "--retry-backoff",
        type=float,
        default=None,
        help="sobrescreve retry_backoff_s (segundos) da configuracao",
    )
    run_parser.set_defaults(handler=cmd_run)

    mock_parser = subparsers.add_parser("mock", help="sobe o servidor HTML local de teste")
    mock_parser.add_argument("--host", default=DEFAULT_HOST)
    mock_parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    mock_parser.add_argument("--dataset", default=DEFAULT_DATASET)
    mock_parser.add_argument("--dataset-dir", default=None)
    mock_parser.set_defaults(handler=cmd_mock)

    verify_parser = subparsers.add_parser("verify", help="verifica integridade do banco")
    verify_parser.add_argument("--db", required=True, help="caminho do banco SQLite")
    verify_parser.add_argument("--source", default=None, help="filtra por fonte")
    verify_parser.set_defaults(handler=cmd_verify)

    export_parser = subparsers.add_parser(
        "export", help="exporta editais do banco para JSON estatico"
    )
    export_parser.add_argument("--db", required=True, help="caminho do banco SQLite")
    export_parser.add_argument("--output", required=True, help="arquivo JSON de saida")
    export_parser.add_argument("--source", default=None, help="filtra por fonte")
    export_parser.add_argument(
        "--pretty", action="store_true", help="formata JSON com indentacao"
    )
    export_parser.set_defaults(handler=cmd_export)

    return parser


def exit_code_for(exc: BaseException) -> int:
    """Mapeia uma excecao para o exit code da secao 10.2."""

    if isinstance(exc, (SourceUnavailableError, ParseError)):
        return EXIT_SOURCE_FAILURE
    if isinstance(exc, GateError):
        return EXIT_PARTIAL
    if isinstance(
        exc,
        (
            ConfigError,
            LockHeldError,
            sqlite3.Error,
            OSError,
            NotImplementedError,
        ),
    ):
        return EXIT_FATAL
    return EXIT_FATAL


def main(
    argv: Sequence[str] | None = None,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """Ponto de entrada da CLI; retorna o exit code em vez de encerrar o processo."""

    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        handler = args.handler
        result = handler(args)
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as exc:  # noqa: BLE001 - fronteira da CLI
        code = exit_code_for(exc)
        print(
            json.dumps(
                {"error": type(exc).__name__, "message": str(exc)},
                ensure_ascii=False,
            ),
            file=err,
        )
        return code

    if isinstance(result, CommandResult):
        print(json.dumps(result.payload, ensure_ascii=False), file=out)
        return result.exit_code
    if isinstance(result, dict):
        print(json.dumps(result, ensure_ascii=False), file=out)
        return EXIT_OK
    return int(result) if result is not None else EXIT_OK
