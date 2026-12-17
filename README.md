# Data Warehouse Bancario SQL — Kimball Star Schema, SCD Tipo 2 & ETL Incremental

[![CI](https://github.com/codeuserbelike/data-warehouse-bancario-sql/actions/workflows/ci.yml/badge.svg)](https://github.com/codeuserbelike/data-warehouse-bancario-sql/actions/workflows/ci.yml)

Proyecto de Ingeniería de Datos que implementa un **Data Warehouse bancario bajo metodología Kimball (Esquema Estrella)** para la entidad ficticia **Banco Caribe Digital**, demostrando cómo **Slowly Changing Dimensions Tipo 2 (SCD2)** y un **motor ETL incremental idempotente** preservan la atribución histórica real de ingresos (**As-Was**) frente a la distorsión causada por sobrescribir el maestro de clientes (**As-Is**).

---

## Problema de Negocio que Resuelve

En un banco, los clientes evolucionan: ascienden de segmento (`Estándar` → `Preferencial` → `VIP`), cambian de ciudad (`Cartagena` → `Medellín`/`Bogotá`) o modifican su perfil de riesgo.

Si el Data Warehouse sobrescribe la dimensión de clientes (SCD Tipo 1), todas las transacciones pasadas de un cliente recién ascendido a **VIP** pasan a atribuirse retroactivamente al segmento **VIP**, distorsionando el desempeño histórico, las comisiones y el análisis de campañas comerciales.

Este proyecto resuelve el problema mediante:

1. **Dimensión versionada `dim_customer_scd2`** con claves subrogadas (`customer_sk`), detección de cambios por hash **SHA-256 (`row_hash`)** y vigencias no solapadas (`effective_from`, `effective_to`, `is_current`).
2. **Carga de hechos *point-in-time*** (`fact_transactions`) que enlaza cada transacción con el `customer_sk` vigente en su fecha exacta (`effective_from <= tx_date <= effective_to`).
3. **Auditoría, linaje e idempotencia (`etl_batch_audit`)**: cada lote diario se procesa dentro de una transacción atómica y re-ejecutar un lote ya cargado se omite limpiamente (`SKIPPED_IDEMPOTENT`) sin duplicar hechos ni corromper versiones SCD2.
4. **SQL portable (SQLite 3 y PostgreSQL 14+)** con consultas analíticas ejecutadas directamente desde `sql/consultas_dwh.sql`.

---

## Modelo Dimensional (Kimball Star Schema + Auditoría)

```mermaid
erDiagram
    etl_batch_audit ||--o{ dim_customer_scd2 : "registra linaje"
    etl_batch_audit ||--o{ fact_transactions : "audita lote"
    dim_customer_scd2 ||--o{ fact_transactions : "customer_sk (point-in-time)"
    dim_date ||--o{ fact_transactions : "date_sk"
    dim_channel ||--o{ fact_transactions : "channel_sk"
    dim_product ||--o{ fact_transactions : "product_sk"

    dim_customer_scd2 {
        int customer_sk PK
        varchar customer_id
        varchar full_name
        varchar city
        varchar segment
        varchar risk_tier
        varchar row_hash
        date effective_from
        date effective_to
        smallint is_current
        int etl_batch_id FK
    }

    fact_transactions {
        int transaction_sk PK
        varchar transaction_id UK
        int date_sk FK
        date tx_date
        int customer_sk FK
        int channel_sk FK
        int product_sk FK
        numeric amount_cop
        numeric fee_cop
        varchar status
        int etl_batch_id FK
    }

    dim_date {
        int date_sk PK
        date full_date UK
        int year_num
        int quarter_num
        int month_num
        varchar month_name
        int day_of_week
        smallint is_weekend
    }

    dim_channel {
        int channel_sk PK
        varchar channel_code UK
        varchar channel_name
        varchar channel_group
    }

    dim_product {
        int product_sk PK
        varchar product_code UK
        varchar product_name
        varchar product_category
        int fee_rate_bps
    }

    etl_batch_audit {
        int etl_batch_id PK
        date batch_date UK
        varchar status
        int customers_processed
        int scd2_new_customers
        int scd2_new_versions
        int scd2_expired_versions
        int scd2_unchanged
        int rows_inserted
        int duration_ms
    }
```

---

## Resultados Reales del Pipeline (`SEED = 42`)

### 1. Auditoría de Lotes Incrementales e Idempotencia (`etl_batch_audit`)

| Lote (`batch_date`) | Estado | Clientes Evaluados | Nuevos Clientes | Nuevas Versiones SCD2 | Versiones Expiradas | Sin Cambios | Hechos Insertados | Versiones SCD2 Acum. |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `2026-03-01` | `SUCCESS` | 2,000 | 2,000 | 0 | 0 | 0 | 5,000 | 2,000 |
| `2026-03-02` | `SUCCESS` | 2,045 | 45 | 253 | 253 | 1,747 | 5,000 | 2,298 |
| `2026-03-03` | `SUCCESS` | 2,100 | 55 | 242 | 242 | 1,803 | 5,000 | 2,595 |
| `2026-03-02` *(re-ejecución)* | `SKIPPED_IDEMPOTENT` | 0 | 0 | 0 | 0 | 0 | **0** | **2,595 (idéntico)** |

- **Clientes únicos vigentes (`is_current = 1`):** `2,100`
- **Total de filas en `dim_customer_scd2`:** `2,595` (`495` versiones históricas expiradas)
- **Distribución de versiones por cliente:** `1,638` con 1 versión · `429` con 2 versiones · `33` con 3 versiones (ascensos encadenados Día 1 → Día 2 → Día 3)
- **Total de transacciones cargadas en `fact_transactions`:** `15,000` (`14,080` aprobadas por `$10,221.9M COP` y `$71.3M COP` en comisiones)

### 2. Impacto Financiero: Atribución **As-Was** (SCD Tipo 2) vs. **As-Is** (Foto Actual)

| Segmento | Tx As-Was | Tx As-Is | Monto Aprobado As-Was (COP) | Monto Aprobado As-Is (COP) | Distorsión Monto (COP) | Distorsión (%) | Comisiones As-Was (COP) | Comisiones As-Is (COP) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **Estándar** | 7,591 | 6,085 | `$1,801,464,832` | `$1,353,895,834` | `-$447,568,998` | **-24.84%** | `$12,359,920` | `$9,341,338` |
| **Preferencial** | 4,559 | 5,394 | `$3,926,189,669` | `$3,778,956,983` | `-$147,232,686` | **-3.75%** | `$27,753,030` | `$26,723,881` |
| **VIP** | 1,930 | 2,601 | `$4,494,280,822` | `$5,089,082,506` | `+$594,801,684` | **+13.23%** | `$31,201,451` | `$35,249,182` |

> **Hallazgo clave:** Ignorar la historia SCD Tipo 2 (reportar *As-Is*) reasigna erróneamente **`$594.8M COP`** (**5.82%** del volumen total aprobado) hacia el segmento **VIP**, inflándolo en **+13.23%** y subestimando el volumen histórico real de **Estándar** en **-24.84%**.

---

## Visualizaciones Ejecutivas

### 1. Atribución As-Was vs. As-Is por Segmento
![Comparativa As-Was vs As-Is](docs/img/01_as_was_vs_as_is_ingresos.png)

### 2. Evolución SCD Tipo 2 por Lote Diario y Prueba de Idempotencia
![Evolución de lotes SCD2 e idempotencia](docs/img/02_evolucion_scd2_lotes.png)

### 3. Matriz de Migración de Segmentos y Disparadores de Versiones SCD2
![Matriz de migración de segmentos](docs/img/03_migracion_segmentos.png)

---

## Estructura del Proyecto

```text
data-warehouse-bancario-sql/
├── .github/
│   ├── dependabot.yml               # Actualizaciones automáticas de dependencias y Actions
│   └── workflows/
│       └── ci.yml                   # CI en Python 3.14: pytest + pipeline E2E + SAST Bandit
├── data/
│   └── raw/                         # Lotes diarios CSV generados (excluidos en .gitignore)
├── docs/
│   └── img/                         # 3 gráficos PNG generados automáticamente
├── output/                          # Base SQLite local banking_dwh.db (excluida en .gitignore)
├── reports/
│   └── resumen_dwh.json             # Resumen estructurado de auditoría y métricas analíticas
├── sql/
│   ├── ddl_warehouse.sql            # Esquema Kimball (ANSI SQL / SQLite / PostgreSQL)
│   └── consultas_dwh.sql            # Consultas As-Was vs As-Is, migración (LAG) y auditoría
├── src/
│   ├── generate_batches.py          # Generador sintético multi-día (Banco Caribe Digital)
│   ├── etl_warehouse.py             # Motor ETL incremental con SCD2 (SHA-256) e idempotencia
│   ├── analytics.py                 # Ejecutor de SQL analítico y exportador JSON
│   └── charts.py                    # Generador de visualizaciones en matplotlib
├── tests/
│   └── test_dwh.py                  # 6 pruebas unitarias (SCD2, point-in-time, idempotencia, SQL)
├── GUIA_APRENDIZAJE.md              # Guía conceptual y preguntas de entrevista técnica
├── LICENSE                          # Licencia MIT
├── main.py                          # Punto de entrada único del pipeline completo
└── requirements.txt                 # Dependencias fijadas multiplataforma
```

---

## Cómo Ejecutarlo Localmente

```bash
# 1. Crear entorno virtual e instalar dependencias
python -m venv .venv
# Windows (PowerShell):
.venv\Scripts\Activate.ps1
# Linux / macOS:
# source .venv/bin/activate
pip install -r requirements.txt

# 2. Ejecutar el pipeline completo (generación -> ETL SCD2 -> prueba idempotencia -> SQL -> gráficos)
python main.py

# 3. Ejecutar la suite de pruebas unitarias
python -m pytest -v
```

### Compatibilidad con PostgreSQL
El DDL (`sql/ddl_warehouse.sql`) y las consultas analíticas (`sql/consultas_dwh.sql`) utilizan SQL estándar compatible con **SQLite 3** y **PostgreSQL 14+** (incluyendo índices parciales únicos `WHERE is_current = 1`, CTEs y funciones de ventana `LAG()` / `SUM() OVER`). Para desplegar el DDL en PostgreSQL basta sustituir `INTEGER PRIMARY KEY AUTOINCREMENT` por `INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY` tal como está documentado en el propio archivo SQL.

---

## Nota sobre Datos Sintéticos

Todos los clientes, transacciones, montos y migraciones de **Banco Caribe Digital** son **100 % sintéticos**, generados determinísticamente (`SEED = 42`) con fines educativos y de portafolio técnico. No se utiliza ningún dato real ni información confidencial de clientes o entidades financieras.

---

**Autor:** Orlando Mo Chen — Estudiante de Ingeniería de Sistemas (Universidad de Cartagena)
**Guía de estudio y preparación de entrevistas:** ver [`GUIA_APRENDIZAJE.md`](GUIA_APRENDIZAJE.md)
