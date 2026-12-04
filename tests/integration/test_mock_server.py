from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest
from bs4 import BeautifulSoup

from extrator.mock_server.app import FIELDS, MockServer, page_count

REQUEST_TIMEOUT = 5


def _request(url: str, method: str = "GET", body: bytes | None = None) -> tuple[int, str, bytes]:
    request = urllib.request.Request(url, data=body, method=method)
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            return response.status, response.headers.get("Content-Type", ""), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("Content-Type", ""), exc.read()


def _json(url: str, method: str = "GET", body: bytes | None = None) -> tuple[int, dict]:
    status, _content_type, raw = _request(url, method, body)
    return status, json.loads(raw.decode("utf-8"))


def _post_dataset(base_url: str, name: str) -> tuple[int, dict]:
    return _json(
        f"{base_url}/__admin/dataset",
        method="POST",
        body=json.dumps({"dataset": name}).encode("utf-8"),
    )


def test_healthz_and_state(mock_server: MockServer, base_url: str) -> None:

    status, health = _json(f"{base_url}/healthz")
    assert status == 200
    assert health == {"status": "ok", "dataset": "v1", "records": 12}

    status, state = _json(f"{base_url}/__admin/state")
    assert status == 200
    assert state == {"dataset": "v1", "records": 12, "pages": 2}


def test_listing_page_one(mock_server: MockServer, base_url: str) -> None:

    status, content_type, raw = _request(f"{base_url}/editais?page=1")
    assert status == 200
    assert content_type.startswith("text/html")

    soup = BeautifulSoup(raw, "html.parser")
    table = soup.find("table", id="editais")
    assert table is not None
    assert table["data-page"] == "1"
    assert table["data-total-pages"] == "2"

    rows = soup.select("tbody tr[data-natural-key]")
    assert len(rows) == 6
    assert rows[0]["data-natural-key"] == "ED-2026-0001"
    cells = {cell["data-field"]: cell.get_text(strip=True) for cell in rows[0].find_all("td")}
    assert set(cells) == set(FIELDS)
    assert cells["natural_key"] == "ED-2026-0001"
    assert cells["valor_estimado"] == "R$ 1.500,00"
    assert cells["url_detalhe"] == "/editais/ED-2026-0001"

    next_link = soup.find("a", rel="next")
    assert next_link is not None
    assert next_link["href"] == "/editais?page=2"


def test_listing_last_page_has_no_next(mock_server: MockServer, base_url: str) -> None:

    status, _content_type, raw = _request(f"{base_url}/editais?page=2")
    assert status == 200
    soup = BeautifulSoup(raw, "html.parser")
    assert len(soup.select("tbody tr[data-natural-key]")) == 6
    assert soup.find("a", rel="next") is None


def test_page_out_of_range_is_empty_not_error(mock_server: MockServer, base_url: str) -> None:

    status, _content_type, raw = _request(f"{base_url}/editais?page=99")
    assert status == 200
    soup = BeautifulSoup(raw, "html.parser")
    assert soup.select("tbody tr[data-natural-key]") == []
    assert soup.find("a", rel="next") is None


@pytest.mark.parametrize("page", ["abc", "0", "-1"])
def test_invalid_page_returns_400(
    mock_server: MockServer, base_url: str, page: str
) -> None:

    status, payload = _json(f"{base_url}/editais?page={page}")
    assert status == 400
    assert payload == {"error": "invalid_page"}


def test_detail_route(mock_server: MockServer, base_url: str) -> None:

    status, content_type, raw = _request(f"{base_url}/editais/ED-2026-0001")
    assert status == 200
    assert content_type.startswith("text/html")
    soup = BeautifulSoup(raw, "html.parser")
    assert soup.find(attrs={"data-natural-key": "ED-2026-0001"}) is not None
    assert "Aquisicao de equipamentos" in raw.decode("utf-8")

    status, payload = _json(f"{base_url}/editais/ED-9999-0000")
    assert status == 404
    assert payload == {"error": "not_found"}


def test_switch_dataset_v2(mock_server: MockServer, base_url: str) -> None:

    status, payload = _post_dataset(base_url, "v2")
    assert status == 200
    assert payload == {"dataset": "v2", "records": 12, "pages": 2}

    _, _content_type, raw = _request(f"{base_url}/editais?page=1")
    soup = BeautifulSoup(raw, "html.parser")
    first_row = soup.select_one("tbody tr[data-natural-key]")
    assert first_row is not None
    titulo = first_row.select_one('td[data-field="titulo"]')
    assert titulo is not None
    assert titulo.get_text(strip=True) == "Aquisicao de equipamentos de laboratorio"

    _, _content_type, raw2 = _request(f"{base_url}/editais?page=2")
    soup2 = BeautifulSoup(raw2, "html.parser")
    keys = {row["data-natural-key"] for row in soup2.select("tbody tr[data-natural-key]")}
    assert "ED-2026-0013" in keys

    all_keys: set[str] = set()
    for page in (1, 2):
        _, _ct, page_raw = _request(f"{base_url}/editais?page={page}")
        all_keys.update(
            row["data-natural-key"]
            for row in BeautifulSoup(page_raw, "html.parser").select("tbody tr[data-natural-key]")
        )
    assert "ED-2026-0003" not in all_keys
    assert len(all_keys) == 12


def test_admin_dataset_errors(mock_server: MockServer, base_url: str) -> None:

    status, payload = _json(
        f"{base_url}/__admin/dataset", method="POST", body=b"{nao-e-json"
    )
    assert status == 400
    assert payload == {"error": "invalid_json"}

    status, payload = _post_dataset(base_url, "v99")
    assert status == 404
    assert payload == {"error": "not_found"}


def test_admin_dataset_payload_too_large_returns_413(
    mock_server: MockServer, base_url: str
) -> None:
    status, payload = _json(
        f"{base_url}/__admin/dataset", method="POST", body=b"x" * 65537
    )
    assert status == 413
    assert payload == {"error": "payload too large"}


def test_failure_injection_500_and_malformed(mock_server: MockServer, base_url: str) -> None:

    status, payload = _json(f"{base_url}/editais?page=1&fail=500")
    assert status == 500
    assert payload == {"error": "simulated_failure"}

    status, _content_type, raw = _request(f"{base_url}/editais?page=1&fail=malformed")
    assert status == 200
    text = raw.decode("utf-8")
    assert "data-field=" in text
    assert "</table>" not in text


def test_unknown_route_returns_404(mock_server: MockServer, base_url: str) -> None:

    status, payload = _json(f"{base_url}/nao-existe")
    assert status == 404
    assert payload == {"error": "not_found"}


def test_fixtures_v3_and_v4(mock_server: MockServer, base_url: str) -> None:

    status, payload = _post_dataset(base_url, "v3")
    assert status == 200
    assert payload == {"dataset": "v3", "records": 13, "pages": 3}
    assert page_count(mock_server.datasets["v3"]) == 3
    invalid = [
        record
        for record in mock_server.datasets["v3"]["records"]
        if record["natural_key"] == "ED-2026-0099"
    ]
    assert len(invalid) == 1
    assert invalid[0]["titulo"] == ""

    status, payload = _post_dataset(base_url, "v4")
    assert status == 200
    assert payload == {"dataset": "v4", "records": 12, "pages": 2}
    status, payload = _json(f"{base_url}/editais?page=2")
    assert status == 500
    assert payload == {"error": "simulated_failure"}
