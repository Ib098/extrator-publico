"""Servidor HTML local de teste (fixture), conforme arquitetura secao 9.

Nao e API do produto: existe apenas para validar o adaptador e o motor em
127.0.0.1. Rotas, codigos e atributos `data-*` sao o contrato normativo.
"""

from __future__ import annotations

import argparse
import json
import math
import threading
from html import escape
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

DATASET_DIR = Path(__file__).resolve().parent / "datasets"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_DATASET = "v1"

FIELDS: tuple[str, ...] = (
    "natural_key",
    "titulo",
    "orgao",
    "modalidade",
    "data_publicacao",
    "data_encerramento",
    "valor_estimado",
    "situacao",
    "url_detalhe",
)

MALFORMED_HTML = (
    '<table id="editais" data-page="1" data-total-pages="2">'
    "<thead><tr><th>Edital</th><th>Orgao</th></tr></thead>"
    '<tbody><tr data-natural-key="ED-2026-0001">'
    '<td data-field="natural_key">ED-2026-0001</td>'
    '<td data-field="titulo">Aquisicao de equipamentos'
)


class DatasetError(Exception):
    """Dataset ausente ou malformado."""


def load_datasets(dataset_dir: str | Path | None = None) -> dict[str, dict[str, Any]]:
    """Carrega todos os `vN.json` do diretorio de fixtures."""

    directory = Path(dataset_dir) if dataset_dir is not None else DATASET_DIR
    datasets: dict[str, dict[str, Any]] = {}
    for path in sorted(directory.glob("v*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise DatasetError(f"dataset invalido {path}: {exc}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("records"), list):
            raise DatasetError(f"dataset invalido {path}: falta 'records'")
        page_size = data.get("page_size")
        if not isinstance(page_size, int) or isinstance(page_size, bool) or page_size < 1:
            raise DatasetError(f"dataset invalido {path}: 'page_size' deve ser >= 1")
        data.setdefault("fail_pages", {})
        datasets[path.stem] = data
    if not datasets:
        raise DatasetError(f"nenhum dataset encontrado em {directory}")
    return datasets


def page_count(dataset: dict[str, Any]) -> int:
    """Numero de paginas de um dataset (0 quando vazio)."""

    records = dataset["records"]
    page_size = dataset["page_size"]
    return math.ceil(len(records) / page_size) if records else 0


def _rows_html(records: list[dict[str, Any]]) -> str:
    rows: list[str] = []
    for record in records:
        cells = "".join(
            f'<td data-field="{field}">{escape(str(record.get(field, "")))}</td>'
            for field in FIELDS
        )
        key = escape(str(record.get("natural_key", "")))
        rows.append(f'<tr data-natural-key="{key}">{cells}</tr>')
    return "\n".join(rows)


def render_listing(dataset: dict[str, Any], page_number: int) -> str:
    """HTML normativo da listagem paginada."""

    records = dataset["records"]
    page_size = dataset["page_size"]
    total_pages = page_count(dataset)
    start = (page_number - 1) * page_size
    page_records = records[start : start + page_size] if page_number >= 1 else []

    next_link = ""
    if page_number < total_pages:
        next_link = (
            f'<nav><a rel="next" href="/editais?page={page_number + 1}">Proxima</a></nav>'
        )

    return (
        "<!doctype html>\n<html lang=\"pt-BR\"><head><meta charset=\"utf-8\">"
        "<title>Editais</title></head><body>\n"
        f'<table id="editais" data-page="{page_number}" data-total-pages="{total_pages}">\n'
        "<thead><tr><th>Edital</th><th>Titulo</th><th>Orgao</th><th>Modalidade</th>"
        "<th>Publicacao</th><th>Encerramento</th><th>Valor</th><th>Situacao</th>"
        "<th>Detalhe</th></tr></thead>\n"
        f"<tbody>\n{_rows_html(page_records)}\n</tbody>\n</table>\n"
        f"{next_link}\n</body></html>\n"
    )


def render_detail(record: dict[str, Any]) -> str:
    """HTML simples da pagina de detalhe de um edital."""

    key = escape(str(record.get("natural_key", "")))
    rows = "".join(
        f'<tr><th>{escape(field)}</th><td data-field="{field}">'
        f"{escape(str(record.get(field, '')))}</td></tr>"
        for field in FIELDS
    )
    return (
        "<!doctype html>\n<html lang=\"pt-BR\"><head><meta charset=\"utf-8\">"
        f"<title>{key}</title></head><body>\n"
        f'<h1 data-natural-key="{key}">{key}</h1>\n'
        f"<table>{rows}</table>\n</body></html>\n"
    )


class MockRequestHandler(BaseHTTPRequestHandler):
    server: "MockServer"
    protocol_version = "HTTP/1.1"

    # Mantem a saida dos testes limpa.
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    # -- infraestrutura -----------------------------------------------------

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, status: int, body: str) -> None:
        encoded = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _current(self) -> tuple[str, dict[str, Any]]:
        return self.server.current_dataset()

    def _state(self, name: str, dataset: dict[str, Any]) -> dict[str, Any]:
        return {
            "dataset": name,
            "records": len(dataset["records"]),
            "pages": page_count(dataset),
        }

    # -- rotas --------------------------------------------------------------

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlsplit(self.path)
        path = parsed.path

        if path == "/healthz":
            name, dataset = self._current()
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "dataset": name,
                    "records": len(dataset["records"]),
                },
            )
            return

        if path == "/__admin/state":
            name, dataset = self._current()
            self._send_json(HTTPStatus.OK, self._state(name, dataset))
            return

        if path == "/editais":
            self._handle_listing(parse_qs(parsed.query))
            return

        if path.startswith("/editais/"):
            self._handle_detail(unquote(path[len("/editais/") :]))
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlsplit(self.path)
        if parsed.path != "/__admin/dataset":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length > 65536:
                self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "payload too large"})
                return
            raw = self.rfile.read(length) if length > 0 else b""
            body = json.loads(raw.decode("utf-8")) if raw else None
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
            return

        if not isinstance(body, dict) or not isinstance(body.get("dataset"), str):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
            return

        name = body["dataset"]
        if name not in self.server.datasets:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
            return

        dataset = self.server.set_dataset(name)
        self._send_json(HTTPStatus.OK, self._state(name, dataset))

    # -- handlers -----------------------------------------------------------

    def _handle_listing(self, query: dict[str, list[str]]) -> None:
        name, dataset = self._current()

        raw_page = query.get("page", ["1"])[0]
        try:
            page_number = int(raw_page)
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_page"})
            return
        if page_number < 1:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_page"})
            return

        fail = query.get("fail", [None])[0]
        if fail is None:
            fail = dataset.get("fail_pages", {}).get(str(page_number))

        if fail == "500":
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "simulated_failure"})
            return
        if fail == "malformed":
            self._send_html(HTTPStatus.OK, MALFORMED_HTML)
            return

        self._send_html(HTTPStatus.OK, render_listing(dataset, page_number))

    def _handle_detail(self, natural_key: str) -> None:
        _name, dataset = self._current()
        for record in dataset["records"]:
            if record.get("natural_key") == natural_key:
                self._send_html(HTTPStatus.OK, render_detail(record))
                return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})


class MockServer(ThreadingHTTPServer):
    """Servidor multithread com dataset mutavel em memoria."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        datasets: dict[str, dict[str, Any]],
        dataset_name: str,
    ) -> None:
        if dataset_name not in datasets:
            raise DatasetError(f"dataset inexistente: {dataset_name}")
        self.datasets = datasets
        self._dataset_name = dataset_name
        self._lock = threading.Lock()
        super().__init__(server_address, MockRequestHandler)

    def current_dataset(self) -> tuple[str, dict[str, Any]]:
        with self._lock:
            return self._dataset_name, self.datasets[self._dataset_name]

    def set_dataset(self, name: str) -> dict[str, Any]:
        with self._lock:
            self._dataset_name = name
            return self.datasets[name]

    @property
    def dataset_name(self) -> str:
        return self.current_dataset()[0]

    @property
    def dataset(self) -> dict[str, Any]:
        return self.current_dataset()[1]


def create_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    dataset: str = DEFAULT_DATASET,
    dataset_dir: str | Path | None = None,
) -> MockServer:
    """Cria (sem iniciar) o servidor mock em `host:port` (porta 0 = efemera)."""

    datasets = load_datasets(dataset_dir)
    return MockServer((host, port), datasets, dataset)


def serve(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    dataset: str = DEFAULT_DATASET,
    dataset_dir: str | Path | None = None,
) -> None:
    """Sobe o servidor mock e bloqueia ate Ctrl+C."""

    server = create_server(host, port, dataset, dataset_dir)
    print(f"mock server em http://{host}:{server.server_address[1]} (dataset={dataset})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Servidor HTML local de teste")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--dataset", default=DEFAULT_DATASET)
    parser.add_argument("--dataset-dir", default=None)
    args = parser.parse_args(argv)
    serve(args.host, args.port, args.dataset, args.dataset_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
