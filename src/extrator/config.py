"""Carregamento e validacao da configuracao TOML do extrator.

Contrato: docs/02-ARQUITETURA.md secao 10.3. O hash da configuracao usa a
serializacao canonica JSON da secao 5.2 (SHA-256).
"""

from __future__ import annotations

import hashlib
import json
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_CONFIG_PATH = Path("config/settings.toml")

_LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
_TOP_LEVEL_KEYS = frozenset({"app", "database", "extractor", "logging", "adapters"})


class ConfigError(Exception):
    """Configuracao ausente, invalida ou com tipo incorreto."""

    def __init__(self, message: str, *, path: str | None = None, key: str | None = None):
        self.path = path
        self.key = key
        location = f"{path}: " if path else ""
        super().__init__(f"{location}{message}")


@dataclass(frozen=True)
class AppConfig:
    name: str
    version: str
    timezone: str


@dataclass(frozen=True)
class DatabaseConfig:
    path: str
    busy_timeout_ms: int


@dataclass(frozen=True)
class ExtractorConfig:
    request_timeout_s: int
    max_retries: int
    retry_backoff_s: float
    max_pages: int
    min_items_for_removal: int
    removal_max_ratio: float


@dataclass(frozen=True)
class LoggingConfig:
    level: str
    file: str
    max_bytes: int
    backup_count: int


@dataclass(frozen=True)
class AdapterConfig:
    source_id: str
    base_url: str


@dataclass(frozen=True)
class Config:
    """Configuracao efetiva completa, com um adaptador por entrada."""

    app: AppConfig
    database: DatabaseConfig
    extractor: ExtractorConfig
    logging: LoggingConfig
    adapters: dict[str, AdapterConfig] = field(default_factory=dict)


def _require_table(data: dict[str, Any], name: str, path: str) -> dict[str, Any]:
    value = data.get(name)
    if value is None:
        raise ConfigError(f"secao obrigatoria ausente: [{name}]", path=path, key=name)
    if not isinstance(value, dict):
        raise ConfigError(f"[{name}] deve ser uma tabela TOML", path=path, key=name)
    return value


def _check_unknown(table: dict[str, Any], allowed: frozenset[str] | set[str], section: str, path: str) -> None:
    for key in table:
        if key not in allowed:
            raise ConfigError(
                f"chave desconhecida: '{section}.{key}'", path=path, key=f"{section}.{key}"
            )


def _get(table: dict[str, Any], section: str, key: str, path: str) -> Any:
    if key not in table:
        raise ConfigError(
            f"chave obrigatoria ausente: '{section}.{key}'",
            path=path,
            key=f"{section}.{key}",
        )
    return table[key]


def _str(table: dict[str, Any], section: str, key: str, path: str) -> str:
    value = _get(table, section, key, path)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(
            f"'{section}.{key}' deve ser uma string nao vazia",
            path=path,
            key=f"{section}.{key}",
        )
    return value.strip()


def _int(
    table: dict[str, Any],
    section: str,
    key: str,
    path: str,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    value = _get(table, section, key, path)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(
            f"'{section}.{key}' deve ser inteiro", path=path, key=f"{section}.{key}"
        )
    if minimum is not None and value < minimum:
        raise ConfigError(
            f"'{section}.{key}' deve ser >= {minimum}", path=path, key=f"{section}.{key}"
        )
    if maximum is not None and value > maximum:
        raise ConfigError(
            f"'{section}.{key}' deve ser <= {maximum}", path=path, key=f"{section}.{key}"
        )
    return value


def _float(
    table: dict[str, Any],
    section: str,
    key: str,
    path: str,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    value = _get(table, section, key, path)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(
            f"'{section}.{key}' deve ser numerico", path=path, key=f"{section}.{key}"
        )
    number = float(value)
    if minimum is not None and number < minimum:
        raise ConfigError(
            f"'{section}.{key}' deve ser >= {minimum}", path=path, key=f"{section}.{key}"
        )
    if maximum is not None and number > maximum:
        raise ConfigError(
            f"'{section}.{key}' deve ser <= {maximum}", path=path, key=f"{section}.{key}"
        )
    return number


def _parse_app(data: dict[str, Any], path: str) -> AppConfig:
    table = _require_table(data, "app", path)
    _check_unknown(table, {"name", "version", "timezone"}, "app", path)
    timezone = _str(table, "app", "timezone", path)
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ConfigError(
            f"'{'app.timezone'}' invalido: {timezone!r}", path=path, key="app.timezone"
        ) from exc
    return AppConfig(
        name=_str(table, "app", "name", path),
        version=_str(table, "app", "version", path),
        timezone=timezone,
    )


def _parse_database(data: dict[str, Any], path: str) -> DatabaseConfig:
    table = _require_table(data, "database", path)
    _check_unknown(table, {"path", "busy_timeout_ms"}, "database", path)
    return DatabaseConfig(
        path=_str(table, "database", "path", path),
        busy_timeout_ms=_int(table, "database", "busy_timeout_ms", path, minimum=1),
    )


def _parse_extractor(data: dict[str, Any], path: str) -> ExtractorConfig:
    table = _require_table(data, "extractor", path)
    _check_unknown(
        table,
        {
            "request_timeout_s",
            "max_retries",
            "retry_backoff_s",
            "max_pages",
            "min_items_for_removal",
            "removal_max_ratio",
        },
        "extractor",
        path,
    )
    ratio = _float(table, "extractor", "removal_max_ratio", path, minimum=0.0, maximum=1.0)
    return ExtractorConfig(
        request_timeout_s=_int(table, "extractor", "request_timeout_s", path, minimum=1),
        max_retries=_int(table, "extractor", "max_retries", path, minimum=0, maximum=2),
        retry_backoff_s=_float(table, "extractor", "retry_backoff_s", path, minimum=0.0),
        max_pages=_int(table, "extractor", "max_pages", path, minimum=1),
        min_items_for_removal=_int(
            table, "extractor", "min_items_for_removal", path, minimum=1
        ),
        removal_max_ratio=ratio,
    )


def _parse_logging(data: dict[str, Any], path: str) -> LoggingConfig:
    table = _require_table(data, "logging", path)
    _check_unknown(table, {"level", "file", "max_bytes", "backup_count"}, "logging", path)
    level = _str(table, "logging", "level", path).upper()
    if level not in _LOG_LEVELS:
        raise ConfigError(
            f"'logging.level' invalido: {level!r}", path=path, key="logging.level"
        )
    return LoggingConfig(
        level=level,
        file=_str(table, "logging", "file", path),
        max_bytes=_int(table, "logging", "max_bytes", path, minimum=1),
        backup_count=_int(table, "logging", "backup_count", path, minimum=0),
    )


def _parse_adapters(data: dict[str, Any], path: str) -> dict[str, AdapterConfig]:
    value = data.get("adapters")
    if value is None:
        raise ConfigError("secao obrigatoria ausente: [adapters]", path=path, key="adapters")
    if not isinstance(value, dict) or not value:
        raise ConfigError(
            "[adapters] deve conter ao menos um adaptador", path=path, key="adapters"
        )
    adapters: dict[str, AdapterConfig] = {}
    for name, table in value.items():
        section = f"adapters.{name}"
        if not isinstance(table, dict):
            raise ConfigError(f"[{section}] deve ser uma tabela TOML", path=path, key=section)
        _check_unknown(table, {"source_id", "base_url"}, section, path)
        base_url = _str(table, section, "base_url", path)
        if not (base_url.startswith("http://") or base_url.startswith("https://")):
            raise ConfigError(
                f"'{section}.base_url' deve ser URL http(s)", path=path, key=f"{section}.base_url"
            )
        adapters[name] = AdapterConfig(
            source_id=_str(table, section, "source_id", path),
            base_url=base_url.rstrip("/"),
        )
    return adapters


def load_config(path: str | Path = DEFAULT_CONFIG_PATH) -> Config:
    """Carrega e valida `config/settings.toml`, levantando `ConfigError`."""

    config_path = Path(path)
    try:
        raw = config_path.read_bytes()
    except OSError as exc:
        raise ConfigError(f"nao foi possivel ler a configuracao: {exc}", path=str(config_path)) from exc
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ConfigError(f"TOML invalido: {exc}", path=str(config_path)) from exc
    if not isinstance(data, dict):
        raise ConfigError("conteudo TOML invalido", path=str(config_path))

    _check_unknown(data, _TOP_LEVEL_KEYS, "<raiz>", str(config_path))
    return Config(
        app=_parse_app(data, str(config_path)),
        database=_parse_database(data, str(config_path)),
        extractor=_parse_extractor(data, str(config_path)),
        logging=_parse_logging(data, str(config_path)),
        adapters=_parse_adapters(data, str(config_path)),
    )


def config_to_dict(cfg: Config) -> dict[str, Any]:
    """Configuracao efetiva como dicionario serializavel (sem objetos exóticos)."""

    return asdict(cfg)


def config_hash(cfg: Config) -> str:
    """SHA-256 do JSON canonico da configuracao efetiva (secao 5.2)."""

    blob = json.dumps(
        config_to_dict(cfg),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()
