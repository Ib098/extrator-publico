from __future__ import annotations

from pathlib import Path

import pytest

from extrator.config import ConfigError, config_hash, load_config

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SETTINGS = PROJECT_ROOT / "config" / "settings.toml"


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "settings.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_load_valid_settings() -> None:
    cfg = load_config(SETTINGS)

    assert cfg.app.name == "extrator-publico"
    assert cfg.app.version == "0.1.0"
    assert cfg.app.timezone == "America/Sao_Paulo"
    assert cfg.database.path == "data/extrator.db"
    assert cfg.database.busy_timeout_ms == 5000
    assert cfg.extractor.request_timeout_s == 10
    assert cfg.extractor.max_retries == 2
    assert cfg.extractor.retry_backoff_s == 0.5
    assert cfg.extractor.max_pages == 200
    assert cfg.extractor.min_items_for_removal == 1
    assert cfg.extractor.removal_max_ratio == 1.0
    assert cfg.logging.level == "INFO"
    assert cfg.logging.file == "logs/extrator.jsonl"
    assert cfg.logging.max_bytes == 10485760
    assert cfg.logging.backup_count == 5
    assert cfg.adapters["mock_portal"].source_id == "mock-portal"
    assert cfg.adapters["mock_portal"].base_url == "http://127.0.0.1:8765"


def test_missing_key_reports_section_and_key(tmp_path: Path) -> None:
    text = SETTINGS.read_text(encoding="utf-8").replace("busy_timeout_ms = 5000\n", "")
    path = _write(tmp_path, text)

    with pytest.raises(ConfigError) as excinfo:
        load_config(path)

    message = str(excinfo.value)
    assert str(path) in message
    assert "database.busy_timeout_ms" in message


def test_wrong_type_reports_key(tmp_path: Path) -> None:
    text = SETTINGS.read_text(encoding="utf-8").replace(
        "request_timeout_s = 10", 'request_timeout_s = "10"'
    )
    path = _write(tmp_path, text)

    with pytest.raises(ConfigError) as excinfo:
        load_config(path)

    assert "extractor.request_timeout_s" in str(excinfo.value)


def test_out_of_range_rejected(tmp_path: Path) -> None:
    text = SETTINGS.read_text(encoding="utf-8").replace("max_retries = 2", "max_retries = 3")
    path = _write(tmp_path, text)

    with pytest.raises(ConfigError, match="extractor.max_retries"):
        load_config(path)


def test_unknown_key_rejected(tmp_path: Path) -> None:
    text = SETTINGS.read_text(encoding="utf-8").replace(
        'timezone = "America/Sao_Paulo"',
        'timezone = "America/Sao_Paulo"\nnao_existe = 1',
    )
    path = _write(tmp_path, text)

    with pytest.raises(ConfigError, match="app.nao_existe"):
        load_config(path)


def test_config_hash_is_stable_and_sensitive(tmp_path: Path) -> None:
    cfg_a = load_config(SETTINGS)
    cfg_b = load_config(SETTINGS)

    assert config_hash(cfg_a) == config_hash(cfg_b)
    assert len(config_hash(cfg_a)) == 64

    text = SETTINGS.read_text(encoding="utf-8").replace(
        'timezone = "America/Sao_Paulo"', 'timezone = "UTC"'
    )
    cfg_c = load_config(_write(tmp_path, text))

    assert config_hash(cfg_c) != config_hash(cfg_a)


def test_missing_file_reports_path(tmp_path: Path) -> None:
    missing = tmp_path / "nao-existe.toml"

    with pytest.raises(ConfigError) as excinfo:
        load_config(missing)

    assert str(missing) in str(excinfo.value)
    assert excinfo.value.path == str(missing)


def test_malformed_toml_reports_path(tmp_path: Path) -> None:
    path = _write(tmp_path, "[app\nname = 'x'")

    with pytest.raises(ConfigError, match="TOML invalido"):
        load_config(path)


def test_missing_section_reports_section(tmp_path: Path) -> None:
    # A secao [adapters.*] fica no fim do arquivo; removê-la deixa um TOML valido.
    text = SETTINGS.read_text(encoding="utf-8").split("[adapters.mock_portal]", 1)[0]
    path = _write(tmp_path, text)

    with pytest.raises(ConfigError, match="adapters"):
        load_config(path)


def test_invalid_timezone_is_rejected(tmp_path: Path) -> None:
    text = SETTINGS.read_text(encoding="utf-8").replace(
        'timezone = "America/Sao_Paulo"', 'timezone = "America/NaudeExiste"'
    )

    with pytest.raises(ConfigError, match="app.timezone"):
        load_config(_write(tmp_path, text))


def test_boolean_is_not_accepted_as_integer(tmp_path: Path) -> None:
    text = SETTINGS.read_text(encoding="utf-8").replace(
        "max_retries = 2", "max_retries = true"
    )

    with pytest.raises(ConfigError, match="extractor.max_retries"):
        load_config(_write(tmp_path, text))


def test_adapter_base_url_loses_trailing_slash(tmp_path: Path) -> None:
    text = SETTINGS.read_text(encoding="utf-8").replace(
        'base_url = "http://127.0.0.1:8765"',
        'base_url = "http://127.0.0.1:8765/"',
    )

    cfg = load_config(_write(tmp_path, text))

    assert cfg.adapters["mock_portal"].base_url == "http://127.0.0.1:8765"


def test_config_hash_changes_with_database_path(tmp_path: Path) -> None:
    base = load_config(SETTINGS)
    text = SETTINGS.read_text(encoding="utf-8").replace(
        'path = "data/extrator.db"', 'path = "data/outro.db"'
    )

    assert config_hash(load_config(_write(tmp_path, text))) != config_hash(base)
