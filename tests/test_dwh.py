"""Pruebas unitarias para el Data Warehouse Bancario (Kimball SCD Tipo 2 + ETL Incremental)."""

from __future__ import annotations

import csv
from pathlib import Path
import sqlite3
from typing import Dict, Sequence

from src.analytics import execute_named_query
from src.etl_warehouse import get_warehouse_table_counts, run_incremental_batch


def _write_csv(path: Path, fieldnames: Sequence[str], rows: Sequence[Dict[str, object]]) -> Path:
    """Auxiliar para escribir archivos CSV sintéticos aislados en tmp_path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    return path


CUSTOMER_COLS = ("customer_id", "full_name", "city", "segment", "risk_tier", "snapshot_date")
TX_COLS = (
    "transaction_id", "tx_date", "customer_id", "product_code",
    "channel_code", "amount_cop", "status",
)


def test_scd2_initial_load_sets_is_current_and_open_end_date(tmp_path: Path) -> None:
    """La carga inicial debe crear versiones vigentes (is_current=1, effective_to=9999-12-31)."""
    db_path = tmp_path / "dwh.db"
    cust_csv = _write_csv(
        tmp_path / "customers_d1.csv",
        CUSTOMER_COLS,
        [
            {
                "customer_id": "CLI-00001",
                "full_name": "Camila Gómez Ríos",
                "city": "Cartagena",
                "segment": "Estándar",
                "risk_tier": "Bajo",
                "snapshot_date": "2026-03-01",
            },
            {
                "customer_id": "CLI-00002",
                "full_name": "Mateo Vargas López",
                "city": "Bogotá",
                "segment": "Preferencial",
                "risk_tier": "Medio",
                "snapshot_date": "2026-03-01",
            },
        ],
    )
    tx_csv = _write_csv(
        tmp_path / "tx_d1.csv",
        TX_COLS,
        [
            {
                "transaction_id": "TX-001",
                "tx_date": "2026-03-01",
                "customer_id": "CLI-00001",
                "product_code": "CTA_AHORROS",
                "channel_code": "APP_MOVIL",
                "amount_cop": 250000.0,
                "status": "APROBADA",
            }
        ],
    )

    result = run_incremental_batch(db_path, "2026-03-01", cust_csv, tx_csv)

    assert result["status"] == "SUCCESS"
    assert result["skipped"] is False
    assert result["scd2_new_customers"] == 2
    assert result["scd2_new_versions"] == 0
    assert result["rows_inserted"] == 1

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT customer_id, effective_from, effective_to, is_current, row_hash "
        "FROM dim_customer_scd2 ORDER BY customer_id;"
    ).fetchall()
    conn.close()

    assert len(rows) == 2
    for row in rows:
        assert row["is_current"] == 1
        assert row["effective_from"] == "2026-03-01"
        assert row["effective_to"] == "9999-12-31"
        assert len(row["row_hash"]) == 64  # SHA-256 hex digest


def test_scd2_attribute_change_expires_old_and_creates_new_sk(tmp_path: Path) -> None:
    """Al cambiar un atributo, se expira la versión previa y se crea un nuevo customer_sk sin solape."""
    db_path = tmp_path / "dwh.db"
    c_d1 = _write_csv(
        tmp_path / "c1.csv",
        CUSTOMER_COLS,
        [
            {
                "customer_id": "CLI-00010",
                "full_name": "Sofía Mendoza Cruz",
                "city": "Cartagena",
                "segment": "Estándar",
                "risk_tier": "Bajo",
                "snapshot_date": "2026-03-01",
            }
        ],
    )
    t_d1 = _write_csv(tmp_path / "t1.csv", TX_COLS, [])
    run_incremental_batch(db_path, "2026-03-01", c_d1, t_d1)

    c_d2 = _write_csv(
        tmp_path / "c2.csv",
        CUSTOMER_COLS,
        [
            {
                "customer_id": "CLI-00010",
                "full_name": "Sofía Mendoza Cruz",
                "city": "Medellín",
                "segment": "Preferencial",
                "risk_tier": "Bajo",
                "snapshot_date": "2026-03-02",
            }
        ],
    )
    t_d2 = _write_csv(tmp_path / "t2.csv", TX_COLS, [])
    res_d2 = run_incremental_batch(db_path, "2026-03-02", c_d2, t_d2)

    assert res_d2["scd2_expired_versions"] == 1
    assert res_d2["scd2_new_versions"] == 1

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    versions = conn.execute(
        "SELECT customer_sk, city, segment, effective_from, effective_to, is_current "
        "FROM dim_customer_scd2 WHERE customer_id = 'CLI-00010' ORDER BY effective_from;"
    ).fetchall()
    conn.close()

    assert len(versions) == 2
    old_v, new_v = versions[0], versions[1]
    assert old_v["customer_sk"] != new_v["customer_sk"]
    assert old_v["is_current"] == 0
    assert old_v["effective_from"] == "2026-03-01"
    assert old_v["effective_to"] == "2026-03-01"
    assert old_v["city"] == "Cartagena"
    assert old_v["segment"] == "Estándar"

    assert new_v["is_current"] == 1
    assert new_v["effective_from"] == "2026-03-02"
    assert new_v["effective_to"] == "9999-12-31"
    assert new_v["city"] == "Medellín"
    assert new_v["segment"] == "Preferencial"
    assert old_v["effective_to"] < new_v["effective_from"]


def test_scd2_unchanged_customer_does_not_create_duplicate_version(tmp_path: Path) -> None:
    """Los clientes sin cambios de atributos no deben generar filas duplicadas en SCD2."""
    db_path = tmp_path / "dwh.db"
    row_base = {
        "customer_id": "CLI-00020",
        "full_name": "Andrés Torres Silva",
        "city": "Cali",
        "segment": "VIP",
        "risk_tier": "Bajo",
        "snapshot_date": "2026-03-01",
    }
    c_d1 = _write_csv(tmp_path / "c1.csv", CUSTOMER_COLS, [row_base])
    t_empty = _write_csv(tmp_path / "t1.csv", TX_COLS, [])
    run_incremental_batch(db_path, "2026-03-01", c_d1, t_empty)

    row_d2 = {**row_base, "snapshot_date": "2026-03-02"}
    c_d2 = _write_csv(tmp_path / "c2.csv", CUSTOMER_COLS, [row_d2])
    res_d2 = run_incremental_batch(db_path, "2026-03-02", c_d2, t_empty)

    assert res_d2["scd2_unchanged"] == 1
    assert res_d2["scd2_new_versions"] == 0
    assert res_d2["scd2_expired_versions"] == 0

    counts = get_warehouse_table_counts(db_path)
    assert counts["dim_customer_scd2_total"] == 1
    assert counts["dim_customer_scd2_current"] == 1


def test_point_in_time_fact_join_maps_each_day_to_active_sk(tmp_path: Path) -> None:
    """Cada transacción debe enlazarse al customer_sk vigente en su tx_date (point-in-time)."""
    db_path = tmp_path / "dwh.db"
    c_d1 = _write_csv(
        tmp_path / "c1.csv",
        CUSTOMER_COLS,
        [
            {
                "customer_id": "CLI-00030",
                "full_name": "Daniela Castro Mejía",
                "city": "Cartagena",
                "segment": "Estándar",
                "risk_tier": "Medio",
                "snapshot_date": "2026-03-01",
            }
        ],
    )
    t_d1 = _write_csv(
        tmp_path / "t1.csv",
        TX_COLS,
        [
            {
                "transaction_id": "TX-D1-001",
                "tx_date": "2026-03-01",
                "customer_id": "CLI-00030",
                "product_code": "TARJETA_CREDITO",
                "channel_code": "APP_MOVIL",
                "amount_cop": 500000.0,
                "status": "APROBADA",
            }
        ],
    )
    run_incremental_batch(db_path, "2026-03-01", c_d1, t_d1)

    c_d2 = _write_csv(
        tmp_path / "c2.csv",
        CUSTOMER_COLS,
        [
            {
                "customer_id": "CLI-00030",
                "full_name": "Daniela Castro Mejía",
                "city": "Cartagena",
                "segment": "VIP",
                "risk_tier": "Bajo",
                "snapshot_date": "2026-03-02",
            }
        ],
    )
    t_d2 = _write_csv(
        tmp_path / "t2.csv",
        TX_COLS,
        [
            {
                "transaction_id": "TX-D2-001",
                "tx_date": "2026-03-02",
                "customer_id": "CLI-00030",
                "product_code": "TARJETA_CREDITO",
                "channel_code": "BANCA_WEB",
                "amount_cop": 1200000.0,
                "status": "APROBADA",
            }
        ],
    )
    run_incremental_batch(db_path, "2026-03-02", c_d2, t_d2)

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    joined = conn.execute(
        """
        SELECT f.transaction_id, f.customer_sk, c.segment, c.is_current
        FROM fact_transactions AS f
        INNER JOIN dim_customer_scd2 AS c ON c.customer_sk = f.customer_sk
        ORDER BY f.tx_date;
        """
    ).fetchall()
    conn.close()

    assert len(joined) == 2
    tx1, tx2 = joined[0], joined[1]
    assert tx1["transaction_id"] == "TX-D1-001"
    assert tx1["segment"] == "Estándar"
    assert tx1["is_current"] == 0

    assert tx2["transaction_id"] == "TX-D2-001"
    assert tx2["segment"] == "VIP"
    assert tx2["is_current"] == 1
    assert tx1["customer_sk"] != tx2["customer_sk"]


def test_idempotent_batch_rerun_preserves_exact_counts(tmp_path: Path) -> None:
    """Re-ejecutar un lote ya procesado debe omitirse sin duplicar hechos ni corromper SCD2."""
    db_path = tmp_path / "dwh.db"
    c_d1 = _write_csv(
        tmp_path / "c1.csv",
        CUSTOMER_COLS,
        [
            {
                "customer_id": "CLI-00040",
                "full_name": "Carlos Herrera Pardo",
                "city": "Barranquilla",
                "segment": "Estándar",
                "risk_tier": "Bajo",
                "snapshot_date": "2026-03-01",
            }
        ],
    )
    t_d1 = _write_csv(
        tmp_path / "t1.csv",
        TX_COLS,
        [
            {
                "transaction_id": "TX-IDEM-1",
                "tx_date": "2026-03-01",
                "customer_id": "CLI-00040",
                "product_code": "PAGO_SERVICIOS",
                "channel_code": "PSE",
                "amount_cop": 100000.0,
                "status": "APROBADA",
            }
        ],
    )
    run_incremental_batch(db_path, "2026-03-01", c_d1, t_d1)

    c_d2 = _write_csv(
        tmp_path / "c2.csv",
        CUSTOMER_COLS,
        [
            {
                "customer_id": "CLI-00040",
                "full_name": "Carlos Herrera Pardo",
                "city": "Bogotá",
                "segment": "Preferencial",
                "risk_tier": "Bajo",
                "snapshot_date": "2026-03-02",
            }
        ],
    )
    t_d2 = _write_csv(
        tmp_path / "t2.csv",
        TX_COLS,
        [
            {
                "transaction_id": "TX-IDEM-2",
                "tx_date": "2026-03-02",
                "customer_id": "CLI-00040",
                "product_code": "TARJETA_DEBITO",
                "channel_code": "APP_MOVIL",
                "amount_cop": 300000.0,
                "status": "APROBADA",
            }
        ],
    )
    first_d2 = run_incremental_batch(db_path, "2026-03-02", c_d2, t_d2)
    counts_after_first = get_warehouse_table_counts(db_path)

    second_d2 = run_incremental_batch(db_path, "2026-03-02", c_d2, t_d2)
    counts_after_second = get_warehouse_table_counts(db_path)

    assert first_d2["status"] == "SUCCESS"
    assert second_d2["status"] == "SKIPPED_IDEMPOTENT"
    assert second_d2["skipped"] is True
    assert second_d2["rows_inserted"] == 0
    assert counts_after_first == counts_after_second
    assert counts_after_second["dim_customer_scd2_total"] == 2
    assert counts_after_second["fact_transactions"] == 2
    assert counts_after_second["etl_batch_audit"] == 2


def test_as_was_vs_as_is_query_reflects_upgrade_difference(tmp_path: Path) -> None:
    """La consulta SQL As-Was vs As-Is debe reflejar exactamente el cambio tras un ascenso."""
    db_path = tmp_path / "dwh.db"

    # Día 1: cliente Estándar realiza compra de 1,000,000 COP
    c_d1 = _write_csv(
        tmp_path / "c1.csv",
        CUSTOMER_COLS,
        [
            {
                "customer_id": "CLI-00050",
                "full_name": "Lucía Ramírez Quintero",
                "city": "Cartagena",
                "segment": "Estándar",
                "risk_tier": "Bajo",
                "snapshot_date": "2026-03-01",
            }
        ],
    )
    t_d1 = _write_csv(
        tmp_path / "t1.csv",
        TX_COLS,
        [
            {
                "transaction_id": "TX-ASWAS-1",
                "tx_date": "2026-03-01",
                "customer_id": "CLI-00050",
                "product_code": "TARJETA_CREDITO",
                "channel_code": "APP_MOVIL",
                "amount_cop": 1000000.0,
                "status": "APROBADA",
            }
        ],
    )
    run_incremental_batch(db_path, "2026-03-01", c_d1, t_d1)

    # Día 2: cliente asciende a VIP y realiza compra de 2,000,000 COP
    c_d2 = _write_csv(
        tmp_path / "c2.csv",
        CUSTOMER_COLS,
        [
            {
                "customer_id": "CLI-00050",
                "full_name": "Lucía Ramírez Quintero",
                "city": "Cartagena",
                "segment": "VIP",
                "risk_tier": "Bajo",
                "snapshot_date": "2026-03-02",
            }
        ],
    )
    t_d2 = _write_csv(
        tmp_path / "t2.csv",
        TX_COLS,
        [
            {
                "transaction_id": "TX-ASWAS-2",
                "tx_date": "2026-03-02",
                "customer_id": "CLI-00050",
                "product_code": "TARJETA_CREDITO",
                "channel_code": "APP_MOVIL",
                "amount_cop": 2000000.0,
                "status": "APROBADA",
            }
        ],
    )
    run_incremental_batch(db_path, "2026-03-02", c_d2, t_d2)

    rows = execute_named_query(db_path, "as_was_vs_as_is_segmento")
    by_seg = {row["segment"]: row for row in rows}

    # As-Was conserva 1M en Estándar y 2M en VIP
    assert by_seg["Estándar"]["monto_as_was"] == 1000000.0
    assert by_seg["VIP"]["monto_as_was"] == 2000000.0

    # As-Is reasigna retroactivamente todo (3M) a VIP y deja 0 en Estándar
    assert by_seg["Estándar"]["monto_as_is"] == 0.0
    assert by_seg["VIP"]["monto_as_is"] == 3000000.0
    assert by_seg["Estándar"]["diferencia_monto_cop"] == -1000000.0
    assert by_seg["VIP"]["diferencia_monto_cop"] == 1000000.0
