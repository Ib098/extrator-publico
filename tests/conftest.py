"""Fixtures compartilhadas dos testes de apoio (T-12).

Nada aqui depende de `data/` real: banco, servidor e datasets sao temporarios
ou carregados do pacote `extrator.mock_server.datasets`.
"""

from __future__ import annotations

import copy
import logging
import threading
from pathlib import Path
from typing import Iterator

import pytest

from extrator.mock_server.app import DATASET_DIR, MockServer, create_server, load_datasets


@pytest.fixture(autouse=True)
def _isolate_extrator_logger() -> Iterator[None]:
    """Impede que `setup_logging` de um teste vaze handlers/propagacao para outro."""

    logger = logging.getLogger("extrator")

    def reset() -> None:
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()
        logger.setLevel(logging.NOTSET)
        logger.propagate = True
        logger.disabled = False

    reset()
    try:
        yield
    finally:
        reset()


@pytest.fixture()
def temp_db_path(tmp_path: Path) -> Path:
    """Caminho de banco temporario, com diretorio pai já criado."""

    path = tmp_path / "data" / "extrator.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture()
def initialized_db(temp_db_path: Path) -> Path:
    """Banco temporario com o esquema inicial aplicado."""

    from extrator.cli import init_db

    init_db(temp_db_path)
    return temp_db_path


@pytest.fixture(scope="session")
def datasets() -> dict[str, dict]:
    """Todos os datasets de fixture carregados do pacote (v1..v4)."""

    return load_datasets(DATASET_DIR)


@pytest.fixture()
def dataset(datasets: dict[str, dict]) -> dict:
    """Dataset v1 padrao para os testes de apoio."""

    return datasets["v1"]


@pytest.fixture()
def dataset_factory(datasets: dict[str, dict]):
    """Fabrica copias independentes de um dataset pelo nome."""

    def build(name: str) -> dict:
        return copy.deepcopy(datasets[name])

    return build


@pytest.fixture()
def mock_server() -> Iterator[MockServer]:
    """Servidor mock em porta efemera (127.0.0.1:0), encerrado ao final."""

    server = create_server(host="127.0.0.1", port=0, dataset="v1")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture()
def base_url(mock_server: MockServer) -> str:
    host, port = mock_server.server_address
    return f"http://{host}:{port}"
