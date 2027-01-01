"""Testes de integração offline do subcomando CLI `export`."""

from __future__ import annotations

import io
import json
from pathlib import Path

from extrator import cli
from extrator.exporter import EXPORT_SCHEMA_VERSION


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


def test_export_cli_ciclo_completo_offline(
    tmp_path: Path, temp_db_path: Path, mock_server, base_url: str
) -> None:
    cfg_path = _write_test_config(tmp_path, temp_db_path, base_url)
    output = tmp_path / "site_out" / "data.json"

    assert cli.main(["init-db", "--db", str(temp_db_path)], stdout=io.StringIO()) == 0

    mock_server.set_dataset("v1")
    assert (
        cli.main(
            [
                "run",
                "--source",
                "mock-portal",
                "--db",
                str(temp_db_path),
                "--config",
                str(cfg_path),
            ],
            stdout=io.StringIO(),
        )
        == 0
    )

    mock_server.set_dataset("v2")
    assert (
        cli.main(
            [
                "run",
                "--source",
                "mock-portal",
                "--db",
                str(temp_db_path),
                "--config",
                str(cfg_path),
            ],
            stdout=io.StringIO(),
        )
        == 0
    )

    out = io.StringIO()
    code = cli.main(
        [
            "export",
            "--db",
            str(temp_db_path),
            "--output",
            str(output),
            "--source",
            "mock-portal",
            "--pretty",
        ],
        stdout=out,
    )

    assert code == 0
    cli_summary = json.loads(out.getvalue())
    assert cli_summary["output"] == str(output)
    assert cli_summary["source"] == "mock-portal"
    assert cli_summary["total"] == sum(cli_summary["counts"].values())
    assert cli_summary["counts"]["active"] >= 1
    assert cli_summary["counts"]["updated"] >= 1
    assert cli_summary["counts"]["removed"] == 1

    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["schema_version"] == EXPORT_SCHEMA_VERSION
    assert payload["source"] == "mock-portal"
    assert payload["last_run"]["status"] == "completed"
    assert payload["last_run"]["removal_gate_ok"] is True
    assert payload["summary"]["total"] == cli_summary["total"]
    assert payload["summary"]["removed"] == 1
    assert len(payload["records"]) == cli_summary["total"]


def test_export_cli_banco_inexistente_exit_5(tmp_path: Path) -> None:
    missing_db = tmp_path / "nao_existe.db"
    output = tmp_path / "data.json"
    err = io.StringIO()

    code = cli.main(
        ["export", "--db", str(missing_db), "--output", str(output)],
        stderr=err,
    )

    assert code == 5
    error_payload = json.loads(err.getvalue())
    assert error_payload["error"] == "FileNotFoundError"
    assert not output.exists()
