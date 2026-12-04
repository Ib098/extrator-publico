"""Testes de integração da fase B: remoção transacional (T-11)."""

from __future__ import annotations

import json
import threading

import pytest

from extrator.adapters.mock_portal import MockPortalAdapter
from extrator.db import apply_migrations, connect, transaction
from extrator.engine import removal
from extrator.engine.gate import evaluate_gate
from extrator.engine.pipeline import run_ingestion
from extrator.engine.removal import apply_removals
from extrator.mock_server.app import create_server


@pytest.fixture()
def server():
    srv = create_server(host="127.0.0.1", port=0, dataset="v1")
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)


@pytest.fixture()
def base_url(server) -> str:
    host, port = server.server_address
    return f"http://{host}:{port}"


@pytest.fixture()
def conn(tmp_path):
    connection = connect(tmp_path / "extrator.db")
    apply_migrations(connection)
    yield connection
    connection.close()


@pytest.fixture()
def adapter(base_url: str):
    with MockPortalAdapter(
        base_url=base_url, retry_backoff_s=0.0, timeout_s=5.0
    ) as instance:
        yield instance


def extra_run(conn, run_id: str, source_id: str = "mock-portal") -> None:
    with transaction(conn):
        conn.execute(
            "INSERT INTO run (id, source_id, status) VALUES (?, ?, 'running')",
            (run_id, source_id),
        )


def open_gate(**overrides):
    base = {
        "pagination_terminated": True,
        "pages_fetched": 2,
        "pages_expected": 2,
        "page_statuses": ["ok", "ok"],
        "items_valid": 12,
        "run_completed": True,
    }
    return evaluate_gate(**{**base, **overrides})


def test_gate_aberto_marca_exatamente_os_ausentes(conn, adapter, server) -> None:
    server.set_dataset("v1")
    run_ingestion(conn, adapter)
    server.set_dataset("v2")
    segunda = run_ingestion(conn, adapter)

    result = apply_removals(
        conn,
        run_id=segunda.run_id,
        source_id="mock-portal",
        decision=open_gate(),
    )

    assert result.gate_ok is True
    assert result.scan_executed is True
    assert result.removed == 1

    removidos = conn.execute(
        "SELECT natural_key, status, removed_at, removed_run_id, row_version "
        "FROM edital WHERE status = 'removed'"
    ).fetchall()
    assert [row["natural_key"] for row in removidos] == ["ED-2026-0003"]
    assert removidos[0]["removed_at"] is not None
    assert removidos[0]["removed_run_id"] == segunda.run_id
    assert removidos[0]["row_version"] == 2

    historico = conn.execute(
        "SELECT edital_id, old_hash, new_hash, changed_fields, snapshot_json "
        "FROM edital_history WHERE change_type = 'remove'"
    ).fetchall()
    assert len(historico) == 1
    assert json.loads(historico[0]["changed_fields"]) == []
    snapshot = json.loads(historico[0]["snapshot_json"])
    assert snapshot["natural_key"] == "ED-2026-0003"
    assert snapshot["status"] == "removed"
    # Nenhum DELETE físico: a linha continua no banco.
    assert conn.execute("SELECT COUNT(*) FROM edital").fetchone()[0] == 13

    run = conn.execute(
        "SELECT removal_gate_ok, removal_gate_reason, removal_scan_executed, items_removed "
        "FROM run WHERE id = ?",
        (segunda.run_id,),
    ).fetchone()
    assert run["removal_gate_ok"] == 1
    assert run["removal_gate_reason"] is None
    assert run["removal_scan_executed"] == 1
    assert run["items_removed"] == 1


def test_gate_fechado_nao_altera_nenhum_status(conn, adapter, server) -> None:
    server.set_dataset("v1")
    run_ingestion(conn, adapter)
    extra_run(conn, "run-b")

    decision = open_gate(pagination_terminated=False, pages_fetched=1)
    result = apply_removals(
        conn,
        run_id="run-b",
        source_id="mock-portal",
        decision=decision,
    )

    assert result.gate_ok is False
    assert result.scan_executed is False
    assert result.removed == 0
    assert result.reasons == ["PAGINATION_NOT_TERMINATED", "PAGE_COUNT_MISMATCH"]

    assert conn.execute(
        "SELECT COUNT(*) FROM edital WHERE status = 'active'"
    ).fetchone()[0] == 12
    assert conn.execute(
        "SELECT COUNT(*) FROM edital_history WHERE change_type = 'remove'"
    ).fetchone()[0] == 0

    run = conn.execute(
        "SELECT removal_gate_ok, removal_gate_reason, removal_scan_executed, items_removed "
        "FROM run WHERE id = 'run-b'"
    ).fetchone()
    assert run["removal_gate_ok"] == 0
    assert run["removal_gate_reason"] == "PAGINATION_NOT_TERMINATED;PAGE_COUNT_MISMATCH"
    assert run["removal_scan_executed"] == 0
    assert run["items_removed"] == 0


def test_rollback_total_em_falha_no_meio_do_lote(conn, adapter, server, monkeypatch) -> None:
    server.set_dataset("v1")
    run_ingestion(conn, adapter)
    extra_run(conn, "run-b")

    real_snapshot = removal.snapshot_json
    calls = {"n": 0}

    def flaky_snapshot(db, edital_id):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("falha simulada no meio do lote")
        return real_snapshot(db, edital_id)

    monkeypatch.setattr(removal, "snapshot_json", flaky_snapshot)

    with pytest.raises(RuntimeError):
        apply_removals(
            conn,
            run_id="run-b",
            source_id="mock-portal",
            decision=open_gate(),
        )

    # Nada foi marcado nem auditado.
    assert conn.execute(
        "SELECT COUNT(*) FROM edital WHERE status = 'active'"
    ).fetchone()[0] == 12
    assert conn.execute(
        "SELECT COUNT(*) FROM edital WHERE status = 'removed'"
    ).fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM edital_history").fetchone()[0] == 12  # só inserts

    run = conn.execute(
        "SELECT removal_gate_ok, removal_scan_executed, items_removed "
        "FROM run WHERE id = 'run-b'"
    ).fetchone()
    assert run["removal_gate_ok"] is None
    assert run["removal_scan_executed"] == 0
    assert run["items_removed"] == 0


def test_nenhum_delete_e_emitido(conn, adapter, server) -> None:
    server.set_dataset("v1")
    run_ingestion(conn, adapter)
    extra_run(conn, "run-b")

    statements: list[str] = []
    conn.set_trace_callback(statements.append)
    try:
        apply_removals(
            conn,
            run_id="run-b",
            source_id="mock-portal",
            decision=open_gate(),
        )
    finally:
        conn.set_trace_callback(None)

    assert not any(
        statement.lstrip().upper().startswith("DELETE FROM EDITAL")
        for statement in statements
    )
    assert any("UPDATE edital" in statement for statement in statements)
    assert conn.execute("SELECT COUNT(*) FROM edital").fetchone()[0] == 12


def test_run_inexistente_levanta_gate_error(conn) -> None:
    from extrator.errors import GateError

    conn.execute("INSERT INTO source (id, adapter) VALUES ('mock-portal', 'mock')")
    with pytest.raises(GateError):
        apply_removals(
            conn,
            run_id="nao-existe",
            source_id="mock-portal",
            decision=open_gate(),
        )


def test_ciclo_completo_remoção_e_reativacao(conn, adapter, server) -> None:
    """v1 → v2 (remove ausente) → v1 novamente (restaura e limpa soft delete)."""

    server.set_dataset("v1")
    run_ingestion(conn, adapter)
    server.set_dataset("v2")
    segunda = run_ingestion(conn, adapter)
    apply_removals(
        conn,
        run_id=segunda.run_id,
        source_id="mock-portal",
        decision=open_gate(),
    )
    removido = conn.execute(
        "SELECT * FROM edital WHERE natural_key = 'ED-2026-0003'"
    ).fetchone()
    assert removido["status"] == "removed"

    server.set_dataset("v1")
    terceira = run_ingestion(conn, adapter)

    assert terceira.items_restored == 1
    restaurado = conn.execute(
        "SELECT * FROM edital WHERE natural_key = 'ED-2026-0003'"
    ).fetchone()
    assert restaurado["id"] == removido["id"]
    assert restaurado["status"] == "active"
    assert restaurado["removed_at"] is None
    assert restaurado["removed_run_id"] is None
    assert restaurado["row_version"] == removido["row_version"] + 1

    restore = conn.execute(
        "SELECT old_hash, new_hash, changed_fields, snapshot_json "
        "FROM edital_history WHERE edital_id = ? AND change_type = 'restore'",
        (removido["id"],),
    ).fetchone()
    assert restore is not None
    assert restore["old_hash"] == removido["content_hash"]
    assert restore["new_hash"] == restaurado["content_hash"]
    snapshot = json.loads(restore["snapshot_json"])
    assert snapshot["status"] == "active"
    assert snapshot["removed_at"] is None
