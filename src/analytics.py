"""Ejecutor de consultas analíticas del Data Warehouse y exportador JSON.

Lee directamente las consultas SQL nombradas en `sql/consultas_dwh.sql`
(manteniendo el SQL como única fuente de verdad), las ejecuta sobre SQLite
y genera `reports/resumen_dwh.json`.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_QUERIES_PATH = PROJECT_ROOT / "sql" / "consultas_dwh.sql"


def load_named_queries(sql_path: Path = DEFAULT_QUERIES_PATH) -> Dict[str, str]:
    """Extrae consultas nombradas etiquetadas con `-- [QUERY: nombre]`."""
    raw_text = sql_path.read_text(encoding="utf-8")
    queries: Dict[str, str] = {}
    current_name: Optional[str] = None
    buffer: List[str] = []

    for line in raw_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("-- [QUERY:") and stripped.endswith("]"):
            if current_name is not None:
                queries[current_name] = "\n".join(buffer).strip()
            current_name = stripped[len("-- [QUERY:") : -1].strip()
            buffer = []
        elif current_name is not None:
            buffer.append(line)

    if current_name is not None:
        queries[current_name] = "\n".join(buffer).strip()

    return queries


def execute_named_query(
    db_path: Path,
    query_name: str,
    sql_path: Path = DEFAULT_QUERIES_PATH,
) -> List[Dict[str, Any]]:
    """Ejecuta una consulta SQL nombrada y retorna sus filas como diccionarios."""
    queries = load_named_queries(sql_path)
    if query_name not in queries:
        raise KeyError(f"Consulta '{query_name}' no encontrada en {sql_path}.")

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(queries[query_name]).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def run_analytics_and_export(
    db_path: Path,
    report_path: Path,
    idempotency_check: Optional[Dict[str, Any]] = None,
    sql_path: Path = DEFAULT_QUERIES_PATH,
) -> Dict[str, Any]:
    """Ejecuta todas las consultas analíticas del DWH y exporta el resumen JSON."""
    queries = load_named_queries(sql_path)

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        results: Dict[str, List[Dict[str, Any]]] = {}
        for name, sql_text in queries.items():
            rows = conn.execute(sql_text).fetchall()
            results[name] = [dict(row) for row in rows]

        total_unique_customers = int(
            conn.execute(
                "SELECT COUNT(DISTINCT customer_id) FROM dim_customer_scd2;"
            ).fetchone()[0]
        )
        total_scd2_rows = int(
            conn.execute("SELECT COUNT(*) FROM dim_customer_scd2;").fetchone()[0]
        )
        total_facts = int(
            conn.execute("SELECT COUNT(*) FROM fact_transactions;").fetchone()[0]
        )
        approved_facts = int(
            conn.execute(
                "SELECT COUNT(*) FROM fact_transactions WHERE status = 'APROBADA';"
            ).fetchone()[0]
        )
        total_approved_amount = float(
            conn.execute(
                "SELECT ROUND(COALESCE(SUM(amount_cop), 0), 2) "
                "FROM fact_transactions WHERE status = 'APROBADA';"
            ).fetchone()[0]
        )
        total_fees = float(
            conn.execute(
                "SELECT ROUND(COALESCE(SUM(fee_cop), 0), 2) "
                "FROM fact_transactions WHERE status = 'APROBADA';"
            ).fetchone()[0]
        )
    finally:
        conn.close()

    # Distorsión absoluta total por usar As-Is en lugar de As-Was (suma de desplazamientos positivos)
    total_reallocated_cop = round(
        sum(
            max(0.0, float(row["diferencia_monto_cop"]))
            for row in results["as_was_vs_as_is_segmento"]
        ),
        2,
    )
    reallocated_pct_of_volume = (
        round((total_reallocated_cop / total_approved_amount) * 100.0, 2)
        if total_approved_amount > 0
        else 0.0
    )

    summary: Dict[str, Any] = {
        "metadata": {
            "banco": "Banco Caribe Digital (datos 100 % sintéticos)",
            "modelo": "Kimball Star Schema + SCD Tipo 2",
            "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "clientes_unicos": total_unique_customers,
            "versiones_dim_customer_scd2": total_scd2_rows,
            "versiones_historicas_expiradas": total_scd2_rows - total_unique_customers,
            "transacciones_totales": total_facts,
            "transacciones_aprobadas": approved_facts,
            "monto_aprobado_total_cop": total_approved_amount,
            "comisiones_totales_cop": total_fees,
            "monto_reasignado_as_is_cop": total_reallocated_cop,
            "monto_reasignado_as_is_pct": reallocated_pct_of_volume,
        },
        "idempotency_check": idempotency_check or {},
        "auditoria_lotes_etl": results["auditoria_lotes_etl"],
        "as_was_vs_as_is_segmento": results["as_was_vs_as_is_segmento"],
        "as_was_vs_as_is_por_dia": results["as_was_vs_as_is_por_dia"],
        "matriz_migracion_segmentos": results["matriz_migracion_segmentos"],
        "cambios_por_atributo_scd2": (
            results["cambios_por_atributo_scd2"][0]
            if results["cambios_por_atributo_scd2"]
            else {}
        ),
        "distribucion_versiones_clientes": results["distribucion_versiones_clientes"],
        "resumen_productos_canales": results["resumen_productos_canales"],
    }

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        json.dumps(summary, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return summary
