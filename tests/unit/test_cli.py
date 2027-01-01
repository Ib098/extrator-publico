from __future__ import annotations

import argparse
import io
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from extrator import cli

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_migration_is_exact_copy_of_approved_schema() -> None:
    approved = (PROJECT_ROOT / "docs" / "schema.sql").read_bytes()
    installed = (PROJECT_ROOT / "src" / "extrator" / "migrations" / "0001_init.sql").read_bytes()

    assert installed == approved


def test_init_db_creates_wal_database(temp_db_path: Path) -> None:
    db_path = temp_db_path
    out = io.StringIO()

    code = cli.main(["init-db", "--db", str(db_path)], stdout=out)

    assert code == 0
    assert db_path.is_file()
    payload = json.loads(out.getvalue())
    assert payload == {"db": str(db_path), "schema_version": cli.LATEST_SCHEMA_VERSION}

    connection = sqlite3.connect(db_path)
    try:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert (
            connection.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
            == cli.LATEST_SCHEMA_VERSION
        )
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert {"edital", "edital_history", "run", "run_page", "extraction_error"} <= tables
    finally:
        connection.close()


def test_init_db_is_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "extrator.db"

    assert cli.main(["init-db", "--db", str(db_path)], stdout=io.StringIO()) == 0
    assert cli.main(["init-db", "--db", str(db_path)], stdout=io.StringIO()) == 0

    connection = sqlite3.connect(db_path)
    try:
        assert (
            connection.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0]
            == cli.LATEST_SCHEMA_VERSION
        )
    finally:
        connection.close()


def test_init_db_failure_is_exit_5_and_leaves_no_partial_file(tmp_path: Path) -> None:
    # Um diretorio no lugar do arquivo faz o sqlite3 falhar.
    db_path = tmp_path / "nao-e-banco"
    db_path.mkdir()
    err = io.StringIO()

    code = cli.main(["init-db", "--db", str(db_path)], stderr=err)

    assert code == 5
    assert json.loads(err.getvalue())["error"] == "OperationalError"


def test_invalid_arguments_exit_2() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "extrator", "init-db"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        env={"PYTHONPATH": str(PROJECT_ROOT / "src"), "PATH": "/usr/bin:/bin"},
        timeout=30,
    )

    assert result.returncode == 2
    assert "usage:" in result.stderr.lower()


def _write_test_config(tmp_path: Path, db_path: Path, base_url: str) -> Path:
    log_path = tmp_path / "logs" / "extrator.jsonl"
    cfg_path = tmp_path / "settings.toml"
    cfg_path.write_text(
        f"""[app]
name = "extrator-publico"
version = "0.1.0"
timezone = "America/Sao_Paulo"

[database]
path = "{db_path.as_posix()}"
busy_timeout_ms = 5000

[extractor]
request_timeout_s = 5
max_retries = 1
retry_backoff_s = 0.01
max_pages = 50
min_items_for_removal = 1
removal_max_ratio = 1.0

[logging]
level = "INFO"
file = "{log_path.as_posix()}"
max_bytes = 1048576
backup_count = 1

[adapters.mock_portal]
source_id = "mock-portal"
base_url = "{base_url}"
""",
        encoding="utf-8",
    )
    return cfg_path


def test_verify_empty_initialized_db_returns_ok_true(initialized_db: Path) -> None:
    out = io.StringIO()

    code = cli.main(["verify", "--db", str(initialized_db)], stdout=out)

    assert code == 0
    payload = json.loads(out.getvalue())
    assert payload["ok"] is True
    assert payload["integrity_check"] == "ok"
    assert payload["schema_version"] == cli.LATEST_SCHEMA_VERSION
    assert payload["stuck_runs"] == []
    assert all(v == 0 for v in payload["orphans"].values())


def test_verify_detects_missing_db_missing_source_and_stuck_run(
    tmp_path: Path, initialized_db: Path
) -> None:
    missing_err = io.StringIO()
    assert cli.main(["verify", "--db", str(tmp_path / "missing.db")], stderr=missing_err) == 5

    no_source_out = io.StringIO()
    assert (
        cli.main(
            ["verify", "--db", str(initialized_db), "--source", "mock-portal"],
            stdout=no_source_out,
        )
        == 5
    )
    no_source_payload = json.loads(no_source_out.getvalue())
    assert no_source_payload["ok"] is False
    assert no_source_payload["checks"]["source_found"] is False

    conn = sqlite3.connect(initialized_db)
    try:
        conn.execute(
            "INSERT INTO source (id, adapter, base_url) VALUES ('mock-portal', 'mock-portal', 'http://127.0.0.1:8765')"
        )
        conn.execute(
            "INSERT INTO run (id, source_id, status, config_hash, app_version) VALUES ('run-stuck', 'mock-portal', 'running', 'h', '0.1.0')"
        )
        conn.commit()
    finally:
        conn.close()

    stuck_out = io.StringIO()
    assert (
        cli.main(
            ["verify", "--db", str(initialized_db), "--source", "mock-portal"],
            stdout=stuck_out,
        )
        == 5
    )
    stuck_payload = json.loads(stuck_out.getvalue())
    assert stuck_payload["ok"] is False
    assert stuck_payload["checks"]["no_stuck_runs"] is False
    assert len(stuck_payload["stuck_runs"]) == 1


def test_run_unknown_source_returns_exit_5(tmp_path: Path, temp_db_path: Path) -> None:
    cfg_path = _write_test_config(tmp_path, temp_db_path, "http://127.0.0.1:8765")
    err = io.StringIO()

    code = cli.main(
        ["run", "--source", "desconhecida", "--db", str(temp_db_path), "--config", str(cfg_path)],
        stderr=err,
    )

    assert code == 5
    assert json.loads(err.getvalue())["error"] == "ConfigError"


def test_run_and_verify_end_to_end_exit_codes(
    tmp_path: Path, temp_db_path: Path, mock_server, base_url: str
) -> None:
    cfg_path = _write_test_config(tmp_path, temp_db_path, base_url)
    assert cli.main(["init-db", "--db", str(temp_db_path)], stdout=io.StringIO()) == 0

    mock_server.set_dataset("v1")
    out_v1 = io.StringIO()
    code_v1 = cli.main(
        ["run", "--source", "mock-portal", "--db", str(temp_db_path), "--config", str(cfg_path)],
        stdout=out_v1,
    )
    assert code_v1 == 0
    summary_v1 = json.loads(out_v1.getvalue())
    assert summary_v1["status"] == "completed"
    assert summary_v1["inserted"] == 12
    assert summary_v1["removal_gate_ok"] is True
    assert summary_v1["removed"] == 0

    mock_server.set_dataset("v2")
    out_v2 = io.StringIO()
    code_v2 = cli.main(
        ["run", "--source", "mock-portal", "--db", str(temp_db_path), "--config", str(cfg_path)],
        stdout=out_v2,
    )
    assert code_v2 == 0
    summary_v2 = json.loads(out_v2.getvalue())
    assert summary_v2["updated"] >= 1
    assert summary_v2["removed"] == 1

    mock_server.set_dataset("v3")
    out_v3 = io.StringIO()
    code_v3 = cli.main(
        ["run", "--source", "mock-portal", "--db", str(temp_db_path), "--config", str(cfg_path)],
        stdout=out_v3,
    )
    assert code_v3 == 3
    summary_v3 = json.loads(out_v3.getvalue())
    assert summary_v3["rejected"] == 1
    assert summary_v3["removal_gate_ok"] is False
    assert summary_v3["removed"] == 0

    mock_server.set_dataset("v4")
    out_v4 = io.StringIO()
    code_v4 = cli.main(
        ["run", "--source", "mock-portal", "--db", str(temp_db_path), "--config", str(cfg_path)],
        stdout=out_v4,
    )
    assert code_v4 == 4
    summary_v4 = json.loads(out_v4.getvalue())
    assert summary_v4["status"] == "aborted"
    assert summary_v4["removal_gate_ok"] is False

    verify_out = io.StringIO()
    verify_code = cli.main(
        ["verify", "--db", str(temp_db_path), "--source", "mock-portal"],
        stdout=verify_out,
    )
    assert verify_code == 0
    verify_payload = json.loads(verify_out.getvalue())
    assert verify_payload["ok"] is True
    assert verify_payload["counts"]["edital_active"] == 13
    assert verify_payload["counts"]["edital_removed"] == 0
    assert verify_payload["counts"]["extraction_error"] == 1


def test_exit_code_mapping() -> None:
    from extrator.errors import GateError, LockHeldError, ParseError, SourceUnavailableError

    assert cli.exit_code_for(SourceUnavailableError("x")) == 4
    assert cli.exit_code_for(ParseError("x")) == 4
    assert cli.exit_code_for(GateError("x")) == 3
    assert cli.exit_code_for(LockHeldError("x")) == 5
    assert cli.exit_code_for(RuntimeError("x")) == 5
