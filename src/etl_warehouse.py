"""Motor ETL incremental con SCD Tipo 2 e idempotencia para Banco Caribe Digital.

Implementa:
- Inicialización del esquema estrella de Kimball desde `sql/ddl_warehouse.sql`.
- Detección de cambios en `dim_customer_scd2` mediante hash SHA-256 (`row_hash`).
- Expiración de versiones anteriores (`effective_to = batch_date - 1 día`, `is_current = 0`)
  e inserción de nuevas claves subrogadas (`customer_sk`) sin superposición de fechas.
- Carga de `fact_transactions` resolviendo la clave subrogada `customer_sk` vigente en la
  fecha exacta de cada transacción (`effective_from <= tx_date <= effective_to`).
- Control de auditoría, linaje e idempotencia mediante `etl_batch_audit`.
"""

from __future__ import annotations

import csv
from datetime import date, timedelta
import hashlib
from pathlib import Path
import sqlite3
import time
from typing import Dict, List, Sequence, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DDL_PATH = PROJECT_ROOT / "sql" / "ddl_warehouse.sql"
OPEN_END_DATE = "9999-12-31"

MONTH_NAMES_ES: Dict[int, str] = {
    1: "Enero", 2: "Febrero", 3: "Marzo", 4: "Abril",
    5: "Mayo", 6: "Junio", 7: "Julio", 8: "Agosto",
    9: "Septiembre", 10: "Octubre", 11: "Noviembre", 12: "Diciembre",
}

DAY_NAMES_ES: Dict[int, str] = {
    1: "Lunes", 2: "Martes", 3: "Miércoles", 4: "Jueves",
    5: "Viernes", 6: "Sábado", 7: "Domingo",
}

STATIC_CHANNELS: Tuple[Tuple[str, str, str], ...] = (
    ("APP_MOVIL", "App Móvil", "Digital"),
    ("BANCA_WEB", "Banca Web", "Digital"),
    ("PSE", "Pagos PSE", "Digital"),
    ("CAJERO_ATM", "Cajero ATM", "Autoservicio"),
    ("CORRESPONSAL", "Corresponsal Bancario", "Presencial"),
    ("SUCURSAL", "Sucursal Física", "Presencial"),
)

STATIC_PRODUCTS: Tuple[Tuple[str, str, str, int], ...] = (
    ("CTA_AHORROS", "Cuenta de Ahorros", "Captación", 15),
    ("TARJETA_CREDITO", "Tarjeta de Crédito", "Medios de Pago", 140),
    ("TARJETA_DEBITO", "Tarjeta Débito", "Medios de Pago", 45),
    ("CREDITO_LIBRE", "Crédito Libre Inversión", "Crédito", 180),
    ("TRANSF_INTERBANC", "Transferencia Interbancaria", "Servicios", 35),
    ("PAGO_SERVICIOS", "Pago de Servicios Públicos", "Servicios", 25),
)

SQL_INSERT_CHANNEL = """
INSERT OR IGNORE INTO dim_channel (channel_code, channel_name, channel_group)
VALUES (?, ?, ?);
"""

SQL_INSERT_PRODUCT = """
INSERT OR IGNORE INTO dim_product (product_code, product_name, product_category, fee_rate_bps)
VALUES (?, ?, ?, ?);
"""

SQL_INSERT_DATE = """
INSERT OR IGNORE INTO dim_date (
    date_sk, full_date, year_num, quarter_num, month_num,
    month_name, day_of_month, day_of_week, day_name, is_weekend
)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
"""

SQL_SELECT_BATCH_STATUS = """
SELECT etl_batch_id, status, rows_inserted, scd2_new_customers,
       scd2_new_versions, scd2_expired_versions, scd2_unchanged, duration_ms
FROM etl_batch_audit
WHERE batch_date = ?;
"""

SQL_SELECT_MAX_SUCCESS_DATE = """
SELECT MAX(batch_date)
FROM etl_batch_audit
WHERE status = 'SUCCESS';
"""

SQL_INSERT_AUDIT_RUNNING = """
INSERT INTO etl_batch_audit (batch_date, status)
VALUES (?, 'RUNNING');
"""

SQL_DELETE_FAILED_AUDIT = """
DELETE FROM etl_batch_audit
WHERE batch_date = ? AND status = 'FAILED';
"""

SQL_UPDATE_AUDIT_SUCCESS = """
UPDATE etl_batch_audit
SET status = 'SUCCESS',
    customers_processed = ?,
    scd2_new_customers = ?,
    scd2_new_versions = ?,
    scd2_expired_versions = ?,
    scd2_unchanged = ?,
    rows_inserted = ?,
    duration_ms = ?,
    loaded_at = CURRENT_TIMESTAMP
WHERE etl_batch_id = ?;
"""

SQL_SELECT_ACTIVE_CUSTOMERS = """
SELECT customer_sk, customer_id, row_hash, effective_from
FROM dim_customer_scd2
WHERE is_current = 1;
"""

SQL_EXPIRE_CUSTOMER_VERSION = """
UPDATE dim_customer_scd2
SET effective_to = ?,
    is_current = 0
WHERE customer_sk = ?;
"""

SQL_INSERT_CUSTOMER_VERSION = """
INSERT INTO dim_customer_scd2 (
    customer_id, full_name, city, segment, risk_tier,
    row_hash, effective_from, effective_to, is_current, etl_batch_id
)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?);
"""

SQL_CREATE_TEMP_STG_TX = """
CREATE TEMP TABLE IF NOT EXISTS stg_transactions (
    transaction_id  VARCHAR(30) NOT NULL,
    tx_date         DATE NOT NULL,
    customer_id     VARCHAR(20) NOT NULL,
    product_code    VARCHAR(30) NOT NULL,
    channel_code    VARCHAR(30) NOT NULL,
    amount_cop      NUMERIC(14, 2) NOT NULL,
    status          VARCHAR(20) NOT NULL
);
"""

SQL_CLEAR_TEMP_STG_TX = "DELETE FROM stg_transactions;"

SQL_INSERT_TEMP_STG_TX = """
INSERT INTO stg_transactions (
    transaction_id, tx_date, customer_id, product_code,
    channel_code, amount_cop, status
)
VALUES (?, ?, ?, ?, ?, ?, ?);
"""

SQL_LOAD_FACT_POINT_IN_TIME = """
INSERT INTO fact_transactions (
    transaction_id, date_sk, tx_date, customer_sk,
    channel_sk, product_sk, amount_cop, fee_cop, status, etl_batch_id
)
SELECT
    s.transaction_id,
    d.date_sk,
    s.tx_date,
    c.customer_sk,
    ch.channel_sk,
    p.product_sk,
    s.amount_cop,
    CASE
        WHEN s.status = 'APROBADA'
        THEN ROUND(s.amount_cop * p.fee_rate_bps / 10000.0, 2)
        ELSE 0.0
    END AS fee_cop,
    s.status,
    ? AS etl_batch_id
FROM stg_transactions AS s
INNER JOIN dim_date AS d
    ON d.full_date = s.tx_date
INNER JOIN dim_customer_scd2 AS c
    ON c.customer_id = s.customer_id
   AND s.tx_date >= c.effective_from
   AND s.tx_date <= c.effective_to
INNER JOIN dim_channel AS ch
    ON ch.channel_code = s.channel_code
INNER JOIN dim_product AS p
    ON p.product_code = s.product_code;
"""

SQL_COUNT_ORPHAN_TX = """
SELECT COUNT(*)
FROM stg_transactions AS s
LEFT JOIN dim_customer_scd2 AS c
    ON c.customer_id = s.customer_id
   AND s.tx_date >= c.effective_from
   AND s.tx_date <= c.effective_to
LEFT JOIN dim_channel AS ch
    ON ch.channel_code = s.channel_code
LEFT JOIN dim_product AS p
    ON p.product_code = s.product_code
WHERE c.customer_sk IS NULL
   OR ch.channel_sk IS NULL
   OR p.product_sk IS NULL;
"""


def compute_row_hash(full_name: str, city: str, segment: str, risk_tier: str) -> str:
    """Calcula un hash SHA-256 determinista sobre los atributos SCD2 rastreados.

    Comparar un único hash en lugar de múltiples columnas simplifica la detección
    de cambios y escala sin fricción cuando la dimensión crece en atributos.
    """
    canonical = "|".join(
        part.strip() for part in (full_name, city, segment, risk_tier)
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _connect(db_path: Path) -> sqlite3.Connection:
    """Abre conexión SQLite con integridad referencial activa."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def _ensure_date_rows(conn: sqlite3.Connection, iso_dates: Sequence[str]) -> None:
    """Inserta fechas faltantes en `dim_date` de forma idempotente."""
    rows_to_insert: List[Tuple[object, ...]] = []
    for iso_str in sorted(set(iso_dates)):
        dt = date.fromisoformat(iso_str)
        date_sk = int(dt.strftime("%Y%m%d"))
        quarter = (dt.month - 1) // 3 + 1
        iso_dow = dt.isoweekday()
        is_weekend = 1 if iso_dow >= 6 else 0
        rows_to_insert.append(
            (
                date_sk,
                iso_str,
                dt.year,
                quarter,
                dt.month,
                MONTH_NAMES_ES[dt.month],
                dt.day,
                iso_dow,
                DAY_NAMES_ES[iso_dow],
                is_weekend,
            )
        )
    conn.executemany(SQL_INSERT_DATE, rows_to_insert)


def init_warehouse(
    db_path: Path,
    ddl_path: Path = DEFAULT_DDL_PATH,
) -> None:
    """Crea tablas, restricciones e índices del DWH y siembra dimensiones estáticas."""
    ddl_sql = ddl_path.read_text(encoding="utf-8")
    conn = _connect(db_path)
    try:
        conn.executescript(ddl_sql)
        with conn:
            conn.executemany(SQL_INSERT_CHANNEL, STATIC_CHANNELS)
            conn.executemany(SQL_INSERT_PRODUCT, STATIC_PRODUCTS)
    finally:
        conn.close()


def _read_csv_rows(csv_path: Path) -> List[Dict[str, str]]:
    """Lee un archivo CSV UTF-8 en memoria como lista de diccionarios."""
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _merge_customers_scd2(
    conn: sqlite3.Connection,
    batch_date: str,
    etl_batch_id: int,
    customer_rows: Sequence[Dict[str, str]],
) -> Dict[str, int]:
    """Ejecuta el merge SCD Tipo 2 en `dim_customer_scd2`.

    Reglas:
    - Cliente nuevo: inserta versión inicial con `is_current = 1` y `effective_to = '9999-12-31'`.
    - Cliente con cambio (`row_hash` distinto): expira la fila anterior con
      `effective_to = batch_date - 1 día` e `is_current = 0`, luego inserta nueva fila
      con `effective_from = batch_date` e `is_current = 1`.
    - Cliente sin cambios: omite la escritura para evitar crecimiento innecesario.
    """
    active_map: Dict[str, Tuple[int, str, str]] = {}
    for row in conn.execute(SQL_SELECT_ACTIVE_CUSTOMERS):
        active_map[str(row["customer_id"])] = (
            int(row["customer_sk"]),
            str(row["row_hash"]),
            str(row["effective_from"]),
        )

    prev_day = (date.fromisoformat(batch_date) - timedelta(days=1)).isoformat()

    stats = {
        "customers_processed": 0,
        "scd2_new_customers": 0,
        "scd2_new_versions": 0,
        "scd2_expired_versions": 0,
        "scd2_unchanged": 0,
    }

    for rec in customer_rows:
        stats["customers_processed"] += 1
        customer_id = rec["customer_id"].strip()
        full_name = rec["full_name"].strip()
        city = rec["city"].strip()
        segment = rec["segment"].strip()
        risk_tier = rec["risk_tier"].strip()
        new_hash = compute_row_hash(full_name, city, segment, risk_tier)

        existing = active_map.get(customer_id)
        if existing is None:
            # Caso 1: Cliente nuevo en el Data Warehouse
            conn.execute(
                SQL_INSERT_CUSTOMER_VERSION,
                (
                    customer_id,
                    full_name,
                    city,
                    segment,
                    risk_tier,
                    new_hash,
                    batch_date,
                    OPEN_END_DATE,
                    etl_batch_id,
                ),
            )
            stats["scd2_new_customers"] += 1
        else:
            old_sk, old_hash, old_effective_from = existing
            if old_hash == new_hash:
                # Caso 2: Sin cambios en atributos rastreados
                stats["scd2_unchanged"] += 1
            else:
                # Caso 3: Cambio detectado -> expirar versión previa e insertar nueva
                if prev_day < old_effective_from:
                    raise ValueError(
                        f"Conflicto cronológico SCD2 para {customer_id}: "
                        f"prev_day ({prev_day}) < effective_from ({old_effective_from})."
                    )
                conn.execute(SQL_EXPIRE_CUSTOMER_VERSION, (prev_day, old_sk))
                conn.execute(
                    SQL_INSERT_CUSTOMER_VERSION,
                    (
                        customer_id,
                        full_name,
                        city,
                        segment,
                        risk_tier,
                        new_hash,
                        batch_date,
                        OPEN_END_DATE,
                        etl_batch_id,
                    ),
                )
                stats["scd2_expired_versions"] += 1
                stats["scd2_new_versions"] += 1

    return stats


def _load_fact_transactions(
    conn: sqlite3.Connection,
    etl_batch_id: int,
    transaction_rows: Sequence[Dict[str, str]],
) -> int:
    """Carga transacciones resolviendo el `customer_sk` histórico vigente en `tx_date`."""
    if not transaction_rows:
        return 0

    tx_dates = [row["tx_date"].strip() for row in transaction_rows]
    _ensure_date_rows(conn, tx_dates)

    conn.execute(SQL_CREATE_TEMP_STG_TX)
    conn.execute(SQL_CLEAR_TEMP_STG_TX)

    staged_params = [
        (
            row["transaction_id"].strip(),
            row["tx_date"].strip(),
            row["customer_id"].strip(),
            row["product_code"].strip(),
            row["channel_code"].strip(),
            float(row["amount_cop"]),
            row["status"].strip(),
        )
        for row in transaction_rows
    ]
    conn.executemany(SQL_INSERT_TEMP_STG_TX, staged_params)

    orphan_count = int(conn.execute(SQL_COUNT_ORPHAN_TX).fetchone()[0])
    if orphan_count > 0:
        raise ValueError(
            f"Integridad referencial fallida: {orphan_count} transacciones sin "
            "correspondencia en dim_customer_scd2 (point-in-time), dim_channel o dim_product."
        )

    cursor = conn.execute(SQL_LOAD_FACT_POINT_IN_TIME, (etl_batch_id,))
    inserted_rows = int(cursor.rowcount)
    conn.execute(SQL_CLEAR_TEMP_STG_TX)
    return inserted_rows


def run_incremental_batch(
    db_path: Path,
    batch_date: str,
    customers_csv: Path,
    transactions_csv: Path,
    ddl_path: Path = DEFAULT_DDL_PATH,
) -> Dict[str, object]:
    """Ejecuta una carga incremental idempotente para un lote diario específico."""
    init_warehouse(db_path, ddl_path=ddl_path)

    t0 = time.perf_counter()
    conn = _connect(db_path)
    try:
        # 1. Verificación de idempotencia mediante etl_batch_audit
        existing_batch = conn.execute(SQL_SELECT_BATCH_STATUS, (batch_date,)).fetchone()
        if existing_batch is not None and existing_batch["status"] == "SUCCESS":
            return {
                "batch_date": batch_date,
                "etl_batch_id": int(existing_batch["etl_batch_id"]),
                "status": "SKIPPED_IDEMPOTENT",
                "skipped": True,
                "customers_processed": 0,
                "scd2_new_customers": 0,
                "scd2_new_versions": 0,
                "scd2_expired_versions": 0,
                "scd2_unchanged": 0,
                "rows_inserted": 0,
                "duration_ms": max(1, int((time.perf_counter() - t0) * 1000)),
            }

        # 2. Validar orden cronológico para evitar corromper vigencias SCD2
        max_date_row = conn.execute(SQL_SELECT_MAX_SUCCESS_DATE).fetchone()
        max_loaded_date = max_date_row[0] if max_date_row else None
        if max_loaded_date is not None and batch_date < str(max_loaded_date):
            raise ValueError(
                f"No se puede cargar el lote histórico {batch_date} después de "
                f"haber procesado {max_loaded_date} sin proceso de reprocesamiento."
            )

        customer_rows = _read_csv_rows(customers_csv)
        transaction_rows = _read_csv_rows(transactions_csv)

        # 3. Transacción atómica del lote completo (auditoría + SCD2 + hechos)
        with conn:
            conn.execute(SQL_DELETE_FAILED_AUDIT, (batch_date,))
            audit_cur = conn.execute(SQL_INSERT_AUDIT_RUNNING, (batch_date,))
            etl_batch_id = int(audit_cur.lastrowid)

            _ensure_date_rows(conn, [batch_date])

            scd2_stats = _merge_customers_scd2(
                conn=conn,
                batch_date=batch_date,
                etl_batch_id=etl_batch_id,
                customer_rows=customer_rows,
            )

            fact_rows_inserted = _load_fact_transactions(
                conn=conn,
                etl_batch_id=etl_batch_id,
                transaction_rows=transaction_rows,
            )

            duration_ms = max(1, int((time.perf_counter() - t0) * 1000))
            conn.execute(
                SQL_UPDATE_AUDIT_SUCCESS,
                (
                    scd2_stats["customers_processed"],
                    scd2_stats["scd2_new_customers"],
                    scd2_stats["scd2_new_versions"],
                    scd2_stats["scd2_expired_versions"],
                    scd2_stats["scd2_unchanged"],
                    fact_rows_inserted,
                    duration_ms,
                    etl_batch_id,
                ),
            )

        return {
            "batch_date": batch_date,
            "etl_batch_id": etl_batch_id,
            "status": "SUCCESS",
            "skipped": False,
            **scd2_stats,
            "rows_inserted": fact_rows_inserted,
            "duration_ms": duration_ms,
        }
    finally:
        conn.close()


def get_warehouse_table_counts(db_path: Path) -> Dict[str, int]:
    """Devuelve conteos actuales de las tablas principales para verificación e idempotencia."""
    conn = _connect(db_path)
    try:
        return {
            "dim_customer_scd2_total": int(
                conn.execute("SELECT COUNT(*) FROM dim_customer_scd2;").fetchone()[0]
            ),
            "dim_customer_scd2_current": int(
                conn.execute(
                    "SELECT COUNT(*) FROM dim_customer_scd2 WHERE is_current = 1;"
                ).fetchone()[0]
            ),
            "dim_customer_scd2_historical": int(
                conn.execute(
                    "SELECT COUNT(*) FROM dim_customer_scd2 WHERE is_current = 0;"
                ).fetchone()[0]
            ),
            "fact_transactions": int(
                conn.execute("SELECT COUNT(*) FROM fact_transactions;").fetchone()[0]
            ),
            "etl_batch_audit": int(
                conn.execute("SELECT COUNT(*) FROM etl_batch_audit;").fetchone()[0]
            ),
        }
    finally:
        conn.close()
