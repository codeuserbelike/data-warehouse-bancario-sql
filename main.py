"""Punto de entrada único del pipeline Data Warehouse Bancario (Kimball + SCD2).

Ejecuta el flujo completo de extremo a extremo:
1. Genera 3 lotes diarios sintéticos de Banco Caribe Digital (`src/generate_batches.py`).
2. Construye el Data Warehouse y carga los 3 lotes de forma incremental con SCD Tipo 2,
   ejecutando además una re-ejecución del Día 2 para comprobar idempotencia (`src/etl_warehouse.py`).
3. Ejecuta las consultas analíticas As-Was vs As-Is y exporta `reports/resumen_dwh.json` (`src/analytics.py`).
4. Genera las 3 visualizaciones ejecutivas en `docs/img/` (`src/charts.py`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, Any

from src.analytics import run_analytics_and_export
from src.charts import generate_all_charts
from src.etl_warehouse import get_warehouse_table_counts, run_incremental_batch
from src.generate_batches import BATCH_DATES, generate_all_batches

PROJECT_ROOT = Path(__file__).resolve().parent
RAW_DIR = PROJECT_ROOT / "data" / "raw"
DB_PATH = PROJECT_ROOT / "output" / "banking_dwh.db"
REPORT_PATH = PROJECT_ROOT / "reports" / "resumen_dwh.json"
IMG_DIR = PROJECT_ROOT / "docs" / "img"


def run_pipeline() -> Dict[str, Any]:
    """Orquesta la ejecución completa del proyecto y retorna el resumen analítico."""
    print("=" * 72)
    print("BANCO CARIBE DIGITAL — DATA WAREHOUSE BANCARIO (KIMBALL + SCD TIPO 2)")
    print("=" * 72)

    # Reinicio limpio de la base local para reproducibilidad completa de extremo a extremo
    if DB_PATH.exists():
        DB_PATH.unlink()

    # Paso 1: Generar extractos operativos sintéticos (3 días)
    print("\n[1/4] Generando lotes diarios sintéticos (SEED = 42)...")
    manifest = generate_all_batches(RAW_DIR)
    for batch_date in BATCH_DATES:
        info = manifest[batch_date]
        print(
            f"  - {batch_date}: {info['customer_count']:,} clientes | "
            f"{info['transaction_count']:,} transacciones"
        )

    # Paso 2: Carga incremental (Día 1, Día 2, Día 3) + prueba de idempotencia (re-ejecución Día 2)
    print("\n[2/4] Ejecutando ETL incremental con SCD Tipo 2...")
    for batch_date in BATCH_DATES:
        res = run_incremental_batch(
            db_path=DB_PATH,
            batch_date=batch_date,
            customers_csv=RAW_DIR / f"customers_{batch_date}.csv",
            transactions_csv=RAW_DIR / f"transactions_{batch_date}.csv",
        )
        print(
            f"  - Lote {res['batch_date']} [batch_id={res['etl_batch_id']} | {res['status']}]: "
            f"nuevos={res['scd2_new_customers']}, nuevas_ver_scd2={res['scd2_new_versions']}, "
            f"expiradas={res['scd2_expired_versions']}, sin_cambio={res['scd2_unchanged']}, "
            f"hechos={res['rows_inserted']:,} ({res['duration_ms']} ms)"
        )

    counts_before = get_warehouse_table_counts(DB_PATH)
    rerun_date = BATCH_DATES[1]
    rerun_res = run_incremental_batch(
        db_path=DB_PATH,
        batch_date=rerun_date,
        customers_csv=RAW_DIR / f"customers_{rerun_date}.csv",
        transactions_csv=RAW_DIR / f"transactions_{rerun_date}.csv",
    )
    counts_after = get_warehouse_table_counts(DB_PATH)
    idempotent_ok = (counts_before == counts_after) and bool(rerun_res["skipped"])
    if not idempotent_ok:
        raise RuntimeError(
            f"Fallo de idempotencia detectado al re-ejecutar {rerun_date}: "
            f"antes={counts_before}, despues={counts_after}"
        )

    idempotency_check = {
        "tested_batch_date": rerun_date,
        "status": rerun_res["status"],
        "skipped": rerun_res["skipped"],
        "counts_before": counts_before,
        "counts_after": counts_after,
        "passed": idempotent_ok,
    }
    print(
        f"  - Prueba de idempotencia ({rerun_date} re-ejecutado): "
        f"status={rerun_res['status']} | conteos idénticos={idempotent_ok}"
    )

    # Paso 3: Consultas analíticas SQL (As-Was vs As-Is, migración, auditoría)
    print("\n[3/4] Ejecutando consultas SQL analíticas y exportando JSON...")
    summary = run_analytics_and_export(
        db_path=DB_PATH,
        report_path=REPORT_PATH,
        idempotency_check=idempotency_check,
    )
    print(f"  - Reporte exportado en: {REPORT_PATH}")
    print("\n  Comparativa As-Was (SCD2) vs As-Is (Foto Actual) — Monto Aprobado (COP):")
    for row in summary["as_was_vs_as_is_segmento"]:
        print(
            f"    * {row['segment']:<13} | As-Was: ${row['monto_as_was']:>15,.2f} | "
            f"As-Is: ${row['monto_as_is']:>15,.2f} | "
            f"Dif: {row['diferencia_monto_pct']:>+6.2f}%"
        )

    # Paso 4: Generar visualizaciones ejecutivas
    print("\n[4/4] Generando gráficos en docs/img/...")
    chart_paths = generate_all_charts(summary, IMG_DIR)
    for chart in chart_paths:
        print(f"  - {chart}")

    print("\nPipeline completado exitosamente.")
    return summary


if __name__ == "__main__":
    run_pipeline()
