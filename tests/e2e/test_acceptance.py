"""Testes de aceite CA-01..CA-07 e diretrizes (T-13).

Cada teste usa seu proprio diretorio temporario (``tmp_path``) e seu proprio
mock HTTP em porta efemera. Nenhum teste toca ``data/`` nem ``logs/`` reais.

O comando ``run`` da CLI ainda e um stub (T-15); por isso o ciclo aceito aqui
compoe as camadas reais do motor (``run_ingestion`` -> ``evaluate_gate`` ->
``apply_removals``) e aplica a politica de exit codes de ``cli.exit_code_for``,
que e a mesma usada pelo comando quando ele for ligado.
"""

from __future__ import annotations

import io
import json
import logging
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from extrator import cli
from extrator.adapters import ADAPTERS
from extrator.adapters.base import PageResult
from extrator.adapters.mock_portal import MockPortalAdapter
from extrator.config import LoggingConfig
from extrator.db import acquire_lock, connect
from extrator.engine.gate import evaluate_gate
from extrator.engine.pipeline import RunSummary, run_ingestion
from extrator.engine.removal import apply_removals
from extrator.errors import GateError, LockHeldError, SourceUnavailableError
from extrator.logging_setup import LOGGER_NAME, setup_logging
from extrator.mock_server.app import create_server

SOURCE_ID = "mock-portal"
PROJECT_ROOT = Path(__file__).resolve().parents[2]

# ---------------------------------------------------------------------------
# Fixtures: banco via init-db real + servidor mock proprio por teste
# ---------------------------------------------------------------------------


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
def adapter(base_url: str):
    with MockPortalAdapter(
        base_url=base_url, retry_backoff_s=0.0, timeout_s=5.0
    ) as instance:
        yield instance


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "data" / "extrator.db"
    assert (
        cli.main(["init-db", "--db", str(path)], stdout=io.StringIO()) == 0
    ), "init-db deveria criar o banco de aceite"
    return path


@pytest.fixture()
def conn(db_path: Path):
    connection = connect(db_path)
    try:
        yield connection
    finally:
        connection.close()


# ---------------------------------------------------------------------------
# Helpers de composicao (o que o CLI fara em T-15)
# ---------------------------------------------------------------------------


def gate_from_summary(summary: RunSummary, **overrides: object):
    params: dict[str, object] = {
        "pagination_terminated": summary.pagination_terminated,
        "pages_fetched": summary.pages_fetched,
        "pages_expected": summary.pages_expected,
        "page_statuses": summary.page_statuses,
        "items_rejected": summary.items_rejected,
        "duplicate_keys": summary.duplicate_keys,
        "items_valid": summary.items_valid,
        "run_completed": summary.status == "completed",
    }
    params.update(overrides)
    return evaluate_gate(**params)  # type: ignore[arg-type]


def policy_exit_code(summary: RunSummary, decision) -> int:
    """Politica da §10.2 usando o mapeamento real da CLI."""

    if summary.status != "completed":
        return cli.exit_code_for(SourceUnavailableError("falha de fonte"))
    if not decision.ok:
        return cli.exit_code_for(GateError("gate fechado: " + ";".join(decision.reasons)))
    return 0


def cycle(conn, adapter, *, remove: bool = True, **gate_overrides: object):
    summary = run_ingestion(conn, adapter)
    decision = gate_from_summary(summary, **gate_overrides)
    result = None
    if remove:
        result = apply_removals(
            conn,
            run_id=summary.run_id,
            source_id=summary.source_id,
            decision=decision,
            items_rejected=summary.items_rejected,
            failed_pages=summary.failed_pages,
        )
    return summary, decision, result


def history_count(conn, change_type: str) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM edital_history WHERE change_type = ?", (change_type,)
    ).fetchone()[0]


def active_count(conn) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM edital WHERE status = 'active'"
    ).fetchone()[0]


def item(**overrides: object) -> dict:
    base = {
        "natural_key": "ED-2026-0001",
        "titulo": "Aquisicao de equipamentos",
        "orgao": "Secretaria de Educacao",
        "modalidade": "PREGAO_ELETRONICO",
        "data_publicacao": "2026-01-02",
        "data_encerramento": "2026-01-20",
        "valor_estimado_cents": 150000,
        "situacao": "aberto",
        "url_detalhe": "https://example.gov.br/editais/ED-2026-0001",
    }
    return {**base, **overrides}


@dataclass
class StaticAdapter:
    """Adaptador em memoria: controla o conteudo exato de cada rodada."""

    pages: list[list[dict]] = field(default_factory=list)
    source_id: str = SOURCE_ID
    base_url: str = "http://static.local"

    def first_page(self) -> PageResult:
        return self._page(1)

    def fetch_page(self, page_number: int) -> PageResult:
        return self._page(page_number)

    def _page(self, page_number: int) -> PageResult:
        items = (
            list(self.pages[page_number - 1])
            if page_number <= len(self.pages)
            else []
        )
        return PageResult(
            page_number=page_number,
            url=f"{self.base_url}/{page_number}",
            http_status=200,
            items=items,
            has_next=page_number < len(self.pages),
            total_pages=len(self.pages),
        )


class FailInjectedAdapter:
    """Injeta ``?fail=`` na primeira pagina para exercitar os modos de falha."""

    def __init__(self, wrapped: MockPortalAdapter, fail: str) -> None:
        self._wrapped = wrapped
        self._fail = fail
        self.source_id = wrapped.source_id
        self.base_url = wrapped.base_url

    def first_page(self) -> PageResult:
        return self._wrapped.fetch_page(1, extra_params={"fail": self._fail})

    def fetch_page(self, page_number: int) -> PageResult:
        return self._wrapped.fetch_page(page_number)


# ---------------------------------------------------------------------------
# CA-01 — v1, primeira run, 12 linhas ativas e contadores
# ---------------------------------------------------------------------------


def test_ca01_v1_primeira_run_persiste_doze_ativos(conn, adapter, server) -> None:
    server.set_dataset("v1")
    summary = run_ingestion(conn, adapter)

    assert summary.status == "completed"
    assert summary.pages_fetched == 2
    assert summary.pages_expected == 2
    assert summary.pagination_terminated is True
    assert summary.items_fetched == 12
    assert summary.items_valid == 12
    assert summary.items_inserted == 12
    assert summary.items_updated == 0
    assert summary.items_restored == 0
    assert summary.items_unchanged == 0
    assert summary.items_rejected == 0
    assert active_count(conn) == 12
    assert conn.execute("SELECT COUNT(*) FROM edital").fetchone()[0] == 12

    run = conn.execute(
        "SELECT * FROM run WHERE id = ?", (summary.run_id,)
    ).fetchone()
    assert run["status"] == "completed"
    assert run["pages_fetched"] == 2
    assert run["pages_expected"] == 2
    assert run["pagination_terminated"] == 1
    assert run["items_fetched"] == 12
    assert run["items_valid"] == 12
    assert run["items_inserted"] == 12
    assert run["items_rejected"] == 0

    paginas = conn.execute(
        "SELECT page_number, status, items_count FROM run_page "
        "WHERE run_id = ? ORDER BY page_number",
        (summary.run_id,),
    ).fetchall()
    assert [(row["page_number"], row["status"], row["items_count"]) for row in paginas] == [
        (1, "ok", 6),
        (2, "ok", 6),
    ]
    assert history_count(conn, "insert") == 12


# ---------------------------------------------------------------------------
# CA-02 — v1 -> v2, alteracao gera update na mesma linha
# ---------------------------------------------------------------------------


def test_ca02_v1_para_v2_gera_update_mesmo_id_e_row_version_2(
    conn, adapter, server
) -> None:
    server.set_dataset("v1")
    run_ingestion(conn, adapter)
    antes = conn.execute(
        "SELECT id, content_hash, row_version FROM edital "
        "WHERE natural_key = 'ED-2026-0001'"
    ).fetchone()

    server.set_dataset("v2")
    summary = run_ingestion(conn, adapter)

    assert summary.items_inserted == 1
    assert summary.items_updated == 1
    assert summary.items_unchanged == 10
    assert history_count(conn, "update") == 1
    assert history_count(conn, "remove") == 0

    depois = conn.execute(
        "SELECT id, content_hash, row_version, titulo, status "
        "FROM edital WHERE natural_key = 'ED-2026-0001'"
    ).fetchone()
    assert depois["id"] == antes["id"]
    assert depois["row_version"] == 2
    assert depois["content_hash"] != antes["content_hash"]
    assert depois["status"] == "active"
    assert depois["titulo"] == "Aquisicao de equipamentos de laboratorio"

    historico = conn.execute(
        "SELECT changed_fields FROM edital_history "
        "WHERE edital_id = ? AND change_type = 'update'",
        (antes["id"],),
    ).fetchone()
    changed = json.loads(historico["changed_fields"])
    assert "titulo" in changed
    assert "valor_estimado_cents" in changed
    assert "orgao" not in changed

    # O registro removido da fonte continua ativo na fase A: quem decide e a fase B.
    ausente = conn.execute(
        "SELECT status FROM edital WHERE natural_key = 'ED-2026-0003'"
    ).fetchone()
    assert ausente["status"] == "active"


# ---------------------------------------------------------------------------
# CA-03 — v1 -> v2 sem o registro, gate aberto => soft delete + historico
# ---------------------------------------------------------------------------


def test_ca03_gate_aberto_marca_ausente_como_removed(conn, adapter, server) -> None:
    server.set_dataset("v1")
    run_ingestion(conn, adapter)
    server.set_dataset("v2")
    summary, decision, removal = cycle(conn, adapter)

    assert decision.ok is True
    assert decision.reasons == []
    assert removal is not None and removal.removed == 1
    assert active_count(conn) == 12
    assert conn.execute("SELECT COUNT(*) FROM edital").fetchone()[0] == 13

    removido = conn.execute(
        "SELECT * FROM edital WHERE natural_key = 'ED-2026-0003'"
    ).fetchone()
    assert removido["status"] == "removed"
    assert removido["removed_at"] is not None
    assert removido["removed_run_id"] == summary.run_id
    assert removido["row_version"] == 2

    historico = conn.execute(
        "SELECT * FROM edital_history WHERE change_type = 'remove'"
    ).fetchall()
    assert len(historico) == 1
    assert historico[0]["edital_id"] == removido["id"]
    assert json.loads(historico[0]["changed_fields"]) == []
    snapshot = json.loads(historico[0]["snapshot_json"])
    assert snapshot["natural_key"] == "ED-2026-0003"
    assert snapshot["status"] == "removed"

    run = conn.execute(
        "SELECT removal_gate_ok, removal_gate_reason, removal_scan_executed, "
        "items_removed FROM run WHERE id = ?",
        (summary.run_id,),
    ).fetchone()
    assert run["removal_gate_ok"] == 1
    assert run["removal_gate_reason"] is None
    assert run["removal_scan_executed"] == 1
    assert run["items_removed"] == 1


# ---------------------------------------------------------------------------
# CA-04 — v3 com invalido: validos persistidos, exit 3, gate fechado
# ---------------------------------------------------------------------------


def test_ca04_v3_invalido_persiste_validos_e_fecha_gate(conn, adapter, server) -> None:
    server.set_dataset("v3")
    summary = run_ingestion(conn, adapter)
    decision = gate_from_summary(summary)
    removal = apply_removals(
        conn,
        run_id=summary.run_id,
        source_id=summary.source_id,
        decision=decision,
        items_rejected=summary.items_rejected,
        failed_pages=summary.failed_pages,
    )

    assert summary.status == "completed"
    assert summary.items_fetched == 13
    assert summary.items_valid == 12
    assert summary.items_rejected == 1
    assert summary.items_inserted == 12
    assert active_count(conn) == 12

    erro = conn.execute("SELECT * FROM extraction_error").fetchone()
    assert erro["error_code"] == "SCHEMA_INVALID"
    assert erro["natural_key"] == "ED-2026-0099"

    assert decision.ok is False
    assert "VALIDATION_REJECTIONS" in decision.reasons
    assert policy_exit_code(summary, decision) == 3

    assert removal is not None
    assert removal.scan_executed is False
    assert removal.removed == 0
    assert history_count(conn, "remove") == 0
    assert active_count(conn) == 12

    run = conn.execute(
        "SELECT removal_gate_ok, removal_scan_executed, items_removed "
        "FROM run WHERE id = ?",
        (summary.run_id,),
    ).fetchone()
    assert run["removal_gate_ok"] == 0
    assert run["removal_scan_executed"] == 0
    assert run["items_removed"] == 0


# ---------------------------------------------------------------------------
# CA-05 — WAL persistente
# ---------------------------------------------------------------------------


def test_ca05_journal_mode_wal_persistente(db_path: Path) -> None:
    connection = connect(db_path)
    try:
        assert connection.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    finally:
        connection.close()

    raw = sqlite3.connect(db_path)
    try:
        assert raw.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    finally:
        raw.close()


# ---------------------------------------------------------------------------
# CA-06 — cada linha do log e JSON com ts e event
# ---------------------------------------------------------------------------


@pytest.fixture()
def json_logger(tmp_path: Path):
    log_path = tmp_path / "logs" / "extrator.jsonl"
    cfg = LoggingConfig(
        level="INFO",
        file=str(log_path),
        max_bytes=10 * 1024 * 1024,
        backup_count=5,
    )
    logger = setup_logging(cfg, stream=io.StringIO())
    try:
        yield logger, log_path
    finally:
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()
        logger.setLevel(logging.NOTSET)
        logger.propagate = True


def test_ca06_logs_sao_json_com_ts_e_event(conn, adapter, server, json_logger) -> None:
    logger, log_path = json_logger
    server.set_dataset("v1")
    summary = run_ingestion(conn, adapter, logger=logger)

    linhas = [linha for linha in log_path.read_text(encoding="utf-8").splitlines() if linha.strip()]
    assert linhas, "o pipeline deveria gravar eventos no arquivo de log"

    eventos: list[str] = []
    for linha in linhas:
        payload = json.loads(linha)  # toda linha precisa ser JSON valido
        assert isinstance(payload.get("ts"), str) and payload["ts"].endswith("Z")
        assert isinstance(payload.get("event"), str) and payload["event"]
        assert payload.get("run_id") == summary.run_id
        assert payload.get("source_id") == SOURCE_ID
        eventos.append(payload["event"])

    assert eventos[0] == "run_started"
    assert eventos[-1] == "run_finished"
    assert eventos.count("page_fetched") == 2
    assert eventos.count("item_inserted") == 12


# ---------------------------------------------------------------------------
# CA-07 — registry unico e motor desacoplado do adaptador
# ---------------------------------------------------------------------------


def test_ca07_registry_apenas_mock_e_motor_nao_importa_adaptador() -> None:
    assert set(ADAPTERS) == {"mock-portal", "pncp"}

    engine_dir = PROJECT_ROOT / "src" / "extrator" / "engine"
    for path in sorted(engine_dir.glob("*.py")):
        texto = path.read_text(encoding="utf-8")
        assert "mock_portal" not in texto, f"{path.name} importa/referencia mock_portal"
        assert "mock_server" not in texto, f"{path.name} importa/referencia mock_server"
        assert "pncp" not in texto, f"{path.name} importa/referencia pncp"


# ---------------------------------------------------------------------------
# Diretriz 1 — identidade x conteudo; DELETE fisico proibido
# ---------------------------------------------------------------------------


def test_diretriz1_alterar_so_titulo_mantem_uma_linha_e_muda_hash(conn) -> None:
    primeiro = StaticAdapter(pages=[[item()]])
    run_ingestion(conn, primeiro)
    antes = conn.execute(
        "SELECT id, content_hash, row_version, titulo FROM edital"
    ).fetchone()

    segundo = StaticAdapter(pages=[[item(titulo="Aquisicao de equipamentos novos")]])
    summary = run_ingestion(conn, segundo)

    assert summary.items_updated == 1
    assert conn.execute("SELECT COUNT(*) FROM edital").fetchone()[0] == 1
    depois = conn.execute(
        "SELECT id, content_hash, row_version, titulo, status FROM edital"
    ).fetchone()
    assert depois["id"] == antes["id"]
    assert depois["row_version"] == 2
    assert depois["content_hash"] != antes["content_hash"]
    assert depois["status"] == "active"
    assert depois["titulo"] == "Aquisicao de equipamentos novos"

    historico = conn.execute(
        "SELECT changed_fields FROM edital_history WHERE change_type = 'update'"
    ).fetchone()
    assert json.loads(historico["changed_fields"]) == ["titulo"]
    assert history_count(conn, "remove") == 0


def test_diretriz1_delete_direto_em_edital_levanta_integrity_error(conn) -> None:
    run_ingestion(conn, StaticAdapter(pages=[[item()]]))

    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM edital WHERE natural_key = 'ED-2026-0001'")

    assert conn.execute("SELECT COUNT(*) FROM edital").fetchone()[0] == 1


# ---------------------------------------------------------------------------
# Diretriz 2 — falhas e lote vazio fecham o gate e nao removem nada
# ---------------------------------------------------------------------------


def _seed_v1(conn, adapter, server) -> None:
    server.set_dataset("v1")
    run_ingestion(conn, adapter)
    assert active_count(conn) == 12


def test_diretriz2_fail_500_fecha_gate_e_nao_remove(conn, adapter, server) -> None:
    _seed_v1(conn, adapter, server)
    failing = FailInjectedAdapter(adapter, "500")

    summary = run_ingestion(conn, failing)
    decision = gate_from_summary(summary)
    removal = apply_removals(
        conn,
        run_id=summary.run_id,
        source_id=summary.source_id,
        decision=decision,
        items_rejected=summary.items_rejected,
        failed_pages=summary.failed_pages,
    )

    assert summary.status == "aborted"
    assert summary.failed_pages == 1
    assert "http_error" in summary.page_statuses
    assert decision.ok is False
    assert "HTTP_ERROR" in decision.reasons
    assert policy_exit_code(summary, decision) == 4
    assert removal.removed == 0
    assert active_count(conn) == 12
    assert history_count(conn, "remove") == 0


def test_diretriz2_fail_malformed_fecha_gate_e_nao_remove(conn, adapter, server) -> None:
    _seed_v1(conn, adapter, server)
    failing = FailInjectedAdapter(adapter, "malformed")

    summary = run_ingestion(conn, failing)
    decision = gate_from_summary(summary)
    removal = apply_removals(
        conn,
        run_id=summary.run_id,
        source_id=summary.source_id,
        decision=decision,
        items_rejected=summary.items_rejected,
        failed_pages=summary.failed_pages,
    )

    assert summary.status == "aborted"
    assert "parse_error" in summary.page_statuses
    assert decision.ok is False
    assert "PARSE_ERROR" in decision.reasons
    assert policy_exit_code(summary, decision) == 4
    assert removal.removed == 0
    assert active_count(conn) == 12
    assert history_count(conn, "remove") == 0


def test_diretriz2_rejeicao_fecha_gate_e_nao_remove(conn, adapter, server) -> None:
    _seed_v1(conn, adapter, server)
    server.set_dataset("v3")

    summary, decision, removal = cycle(conn, adapter)

    assert summary.items_rejected == 1
    assert decision.ok is False
    assert "VALIDATION_REJECTIONS" in decision.reasons
    assert policy_exit_code(summary, decision) == 3
    assert removal.removed == 0
    assert active_count(conn) == 12
    assert history_count(conn, "remove") == 0


def test_diretriz2_lote_vazio_fecha_gate_e_nao_remove(conn, adapter, server) -> None:
    _seed_v1(conn, adapter, server)
    vazio = StaticAdapter(pages=[[]])

    summary, decision, removal = cycle(conn, vazio)

    assert summary.status == "completed"
    assert summary.items_valid == 0
    assert summary.page_statuses == ["empty"]
    assert decision.ok is False
    assert decision.reasons == ["EMPTY_BATCH"]
    assert policy_exit_code(summary, decision) == 3
    assert removal.removed == 0
    assert active_count(conn) == 12
    assert history_count(conn, "remove") == 0


# ---------------------------------------------------------------------------
# Diretriz 3 — soft delete auditavel, historico imutavel e view de ativos
# ---------------------------------------------------------------------------


def test_diretriz3_soft_delete_e_historico_imutavel(conn, adapter, server) -> None:
    server.set_dataset("v1")
    run_ingestion(conn, adapter)
    server.set_dataset("v2")
    summary, decision, removal = cycle(conn, adapter)

    assert decision.ok is True
    assert removal.removed == 1

    removido = conn.execute(
        "SELECT * FROM edital WHERE natural_key = 'ED-2026-0003'"
    ).fetchone()
    assert removido["status"] == "removed"
    assert removido["removed_at"] is not None
    assert removido["removed_run_id"] == summary.run_id

    ativos = conn.execute("SELECT COUNT(*) FROM v_edital_ativo").fetchone()[0]
    assert ativos == 12
    assert conn.execute(
        "SELECT COUNT(*) FROM v_edital_ativo WHERE natural_key = 'ED-2026-0003'"
    ).fetchone()[0] == 0

    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "UPDATE edital_history SET change_type = 'update' WHERE change_type = 'remove'"
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM edital_history")
    if conn.in_transaction:  # pragma: no cover - triggers abortam a propria sentenca
        conn.rollback()

    assert history_count(conn, "remove") == 1


# ---------------------------------------------------------------------------
# Concorrencia — lock exclusivo e politica de exit 5 (§13)
# ---------------------------------------------------------------------------


def test_concorrencia_segundo_lock_falha_e_exit_5(tmp_path: Path) -> None:
    lock_path = tmp_path / "data" / ".extrator.lock"

    with acquire_lock(lock_path):
        with pytest.raises(LockHeldError):
            with acquire_lock(lock_path):
                pass

    assert cli.exit_code_for(LockHeldError("lock ocupado")) == 5
