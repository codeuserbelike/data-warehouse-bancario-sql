# Guía de Aprendizaje — Data Warehouse Bancario (Kimball, SCD Tipo 2 & ETL Idempotente)

Guía pensada para repasar los fundamentos de modelado dimensional e ingeniería de datos implementados en este proyecto y explicar cada decisión de diseño con claridad en entrevistas técnicas (por ejemplo, para prácticas de Analítica o Ingeniería de Datos en banca).

---

## 1. Modelo Dimensional de Kimball (Esquema Estrella)

El enfoque de **Ralph Kimball** organiza el Data Warehouse alrededor de procesos de negocio medibles para responder preguntas analíticas rápido y con SQL simple:

- **Tabla de hechos (`fact_transactions`):** almacena eventos numéricos aditivos (`amount_cop`, `fee_cop`) a un **grano bien definido**: *1 fila = 1 transacción bancaria individual*.
- **Tablas de dimensiones (`dim_customer_scd2`, `dim_date`, `dim_channel`, `dim_product`):** aportan el contexto descriptivo (*quién, cuándo, por qué canal, con qué producto*) para filtrar y agrupar en reportes BI.
- **¿Por qué esquema estrella y no 3FN (tercera forma normal)?** En sistemas transaccionales (OLTP) la normalización evita duplicidad en escrituras; en un Data Warehouse (OLAP) priorizamos lecturas analíticas simples, menos `JOIN`s y trazabilidad histórica limpia.

---

## 2. Claves Subrogadas (*Surrogate Keys*) vs. Claves Naturales (*Natural Keys*)

| Concepto | En este proyecto | Rol en el Data Warehouse |
|---|---|---|
| **Natural / Business Key** | `customer_id` (`CLI-00001`) | Identificador proveniente del core bancario. Identifica a la *persona* a lo largo de toda su vida en el banco. |
| **Surrogate Key** | `customer_sk` (`1, 2, 3, ...`) | Entero secuencial generado por el DWH. Identifica una **versión específica del cliente en un rango de fechas**. |

### ¿Por qué `fact_transactions` apunta a `customer_sk` y NO a `customer_id`?
Porque un mismo cliente `CLI-00001` puede tener **múltiples filas** en `dim_customer_scd2` (por ejemplo: versión 1 como `Estándar` el 1 de marzo y versión 2 como `Preferencial` desde el 2 de marzo). Si la tabla de hechos usara `customer_id`, un `JOIN` simple multiplicaría las transacciones (producto cartesiano) o perdería la historia. Al apuntar a `customer_sk`, cada transacción queda anclada de forma inequívoca al estado real del cliente en el momento del evento.

---

## 3. Slowly Changing Dimensions (SCD Tipo 1 vs. Tipo 2 vs. Tipo 3)

| Tipo SCD | Qué hace ante un cambio | ¿Preserva historia? | Uso típico en banca |
|---|---|---|---|
| **SCD Tipo 1** | Sobrescribe el valor anterior (`UPDATE` directo). | No | Corrección de errores tipográficos (ej. corregir tilde en nombre o correo). |
| **SCD Tipo 2** | **Expira la fila anterior** (`is_current = 0`, `effective_to = batch_date - 1 día`) e **inserta una nueva fila** con nuevo `customer_sk` (`is_current = 1`, `effective_to = '9999-12-31'`). | Sí, completa | Segmento comercial (`Estándar/Preferencial/VIP`), ciudad de residencia, perfil de riesgo, oficina asignada. |
| **SCD Tipo 3** | Agrega una columna `segmento_anterior` en la misma fila. | Parcial (solo 1 cambio previo) | Reclasificaciones puntuales donde solo interesa comparar estado anterior vs. actual. |

### Reglas críticas de integridad en SCD Tipo 2 (implementadas en `sql/ddl_warehouse.sql`)
1. **Rangos no solapados:** si el cambio llega el `2026-03-02`, la versión anterior cierra el `2026-03-01` (`batch_date - 1 día`) y la nueva abre el `2026-03-02`. Así cualquier `tx_date` cae en exactamente **una** versión.
2. **A lo sumo una fila vigente por cliente:** garantizado por el índice parcial único:
   ```sql
   CREATE UNIQUE INDEX IF NOT EXISTS uq_dim_customer_one_current
       ON dim_customer_scd2 (customer_id)
       WHERE is_current = 1;
   ```
3. **Orden de escritura:** primero se hace `UPDATE` para expirar la fila previa (`is_current = 0`) y **luego** se hace `INSERT` de la nueva fila (`is_current = 1`), respetando la restricción en cada instante.

---

## 4. Detección de Cambios con `row_hash` (SHA-256)

En `src/etl_warehouse.py`, la función `compute_row_hash()` concatena los atributos rastreados normalizados (`full_name|city|segment|risk_tier`) y calcula su huella **SHA-256**:

- **Ventaja de mantenibilidad:** en lugar de escribir condiciones largas (`old.city != new.city OR old.segment != new.segment OR ...`), se compara una sola cadena (`old_hash == new_hash`). Si mañana el banco rastrea 30 atributos, la lógica del merge no se vuelve frágil.
- **Cero filas innecesarias:** en el Día 2 (`2026-03-02`), de 2,000 clientes existentes, `1,747` mantuvieron exactamente el mismo `row_hash` y fueron omitidos sin tocar la base de datos.
- **¿Por qué SHA-256 y no MD5?** Aunque aquí se usa para detección de cambios y no para contraseñas, evitar `MD5`/`SHA-1` evita colisiones innecesarias y cumple políticas de seguridad SAST (por ejemplo **Bandit** en CI).

---

## 5. Reportes **As-Was** vs. **As-Is**

La gran ventaja de SCD Tipo 2 es que **permite ambos enfoques en el mismo modelo** cambiando únicamente el `JOIN`:

- **Consulta As-Was (Histórico exacto — estado al momento de la transacción):**
  ```sql
  SELECT c_was.segment, SUM(f.amount_cop)
  FROM fact_transactions f
  INNER JOIN dim_customer_scd2 c_was
      ON c_was.customer_sk = f.customer_sk
  WHERE f.status = 'APROBADA'
  GROUP BY c_was.segment;
  ```
- **Consulta As-Is (Foto actual — cómo se ve la historia bajo la segmentación vigente):**
  ```sql
  SELECT c_is.segment, SUM(f.amount_cop)
  FROM fact_transactions f
  INNER JOIN dim_customer_scd2 c_was
      ON c_was.customer_sk = f.customer_sk
  INNER JOIN dim_customer_scd2 c_is
      ON c_is.customer_id = c_was.customer_id
     AND c_is.is_current = 1
  WHERE f.status = 'APROBADA'
  GROUP BY c_is.segment;
  ```

En nuestro experimento (`SEED = 42`), reportar **As-Is** reasigna `$594.8M COP` hacia el segmento **VIP** (`+13.23%`) y reduce artificialmente **Estándar** en `-24.84%`. En cambio, **As-Was** muestra cuánto produjo realmente cada segmento en cada día.

---

## 6. ETL Incremental Idempotente y Linaje (`etl_batch_audit`)

Un pipeline es **idempotente** si ejecutarlo una vez o varias veces con los mismos datos produce exactamente el mismo estado final en la base de datos.

En producción los orquestadores (Airflow, Azure Data Factory, AWS Step Functions) reintentan tareas tras fallos de red o reinicios. Sin idempotencia, re-ejecutar el lote del `2026-03-02` duplicaría 5,000 transacciones o corrompería las vigencias de clientes.

Cómo lo garantizamos en `src/etl_warehouse.py`:
1. **Tabla de control `etl_batch_audit`:** registra `batch_date` (con restricción `UNIQUE`), `status`, conteos SCD2, filas insertadas en hechos y duración (`duration_ms`).
2. **Chequeo previo:** si `batch_date` ya tiene `status = 'SUCCESS'`, el motor retorna `SKIPPED_IDEMPOTENT` sin modificar ninguna tabla.
3. **Transacción atómica (`with conn:`):** auditoría + merge SCD2 + carga de hechos ocurren en la misma transacción; si ocurre un error de integridad referencial (ej. transacción huérfana), SQLite hace `ROLLBACK` total.
4. **Linaje por fila (`etl_batch_id`):** tanto `dim_customer_scd2` como `fact_transactions` guardan `etl_batch_id`, permitiendo rastrear exactamente qué ejecución diaria insertó cada fila.

---

## 7. Funciones de Ventana SQL Utilizadas (`sql/consultas_dwh.sql`)

- **`LAG(segment) OVER (PARTITION BY customer_id ORDER BY effective_from)`**: permite comparar cada versión de un cliente contra su versión inmediatamente anterior para construir la **matriz de migración de segmentos** (`Estándar → Preferencial`: 250, `Preferencial → VIP`: 108) sin subconsultas correlacionadas costosas.
- **`SUM(...) OVER (ORDER BY batch_date)`**: calcula acumulados de clientes únicos, versiones SCD2 y transacciones directamente en la consulta de auditoría.

---

## 8. Preguntas y Respuestas Frecuentes en Entrevistas (9 Q&A)

### 1. ¿Cuál es la diferencia práctica entre SCD Tipo 1 y SCD Tipo 2 en un banco?
> SCD Tipo 1 sobrescribe el atributo y borra el pasado; sirve para corregir errores de digitación. SCD Tipo 2 conserva la historia creando una nueva fila con nueva clave subrogada y fechas de vigencia. En banca es esencial para atributos como segmento comercial, calificación de riesgo o sucursal, porque auditoría, finanzas y mercadeo necesitan saber qué perfil tenía el cliente **cuando ocurrió la transacción** (*As-Was*).

### 2. ¿Por qué usaste `customer_sk` en la tabla de hechos en vez de `customer_id`?
> Porque `customer_id` se repite en `dim_customer_scd2` cada vez que el cliente cambia. Usar `customer_sk` permite un `JOIN` 1:1 directo, rápido y sin ambigüedad hacia la versión histórica exacta del cliente, además de desacoplar el DWH de cambios en los identificadores de los sistemas fuente.

### 3. ¿Cómo evitas que existan dos filas activas (`is_current = 1`) o rangos de fechas solapados para un mismo cliente?
> En dos capas: (1) en el código ETL, dentro de una transacción atómica, primero expiro la versión anterior con `effective_to = batch_date - 1 día` e `is_current = 0` y luego inserto la nueva desde `batch_date`; (2) en el motor de base de datos, impongo el índice parcial único `CREATE UNIQUE INDEX ... ON dim_customer_scd2 (customer_id) WHERE is_current = 1` y `CHECK (effective_from <= effective_to)`.

### 4. ¿Cómo garantizas la idempotencia si un job diario de Airflow se reintenta por accidente?
> Consulto `etl_batch_audit` antes de procesar: si el `batch_date` ya está en estado `SUCCESS`, el job se omite de forma controlada (`SKIPPED_IDEMPOTENT`). Además, toda la carga corre en una transacción atómica, `transaction_id` tiene restricción `UNIQUE` en `fact_transactions`, y `batch_date` es `UNIQUE` en `etl_batch_audit`.

### 5. ¿Por qué detectas cambios con SHA-256 (`row_hash`) en vez de comparar columna por columna?
> Comparar un hash normalizado es $O(1)$ en simplicidad de código, reduce errores humanos al agregar nuevos atributos a la dimensión y evita escribir `UPDATE`/`INSERT` innecesarios para clientes sin cambios. Usé SHA-256 porque es estándar seguro, sin colisiones prácticas y pasa auditorías SAST como Bandit.

### 6. ¿Qué pasaría si llega una transacción tardía (*late-arriving fact*), por ejemplo una compra del Día 1 que se recibe en el archivo del Día 3?
> Gracias a que el `JOIN` de carga de `fact_transactions` usa la condición *point-in-time* (`s.tx_date >= c.effective_from AND s.tx_date <= c.effective_to`) y no `WHERE is_current = 1`, una transacción con `tx_date = '2026-03-01'` que llegue el Día 3 se enlaza automáticamente con la versión histórica que tenía el cliente el Día 1.

### 7. ¿Qué pasaría si un archivo de transacciones trae un `customer_id` que no existe en `dim_customer_scd2` (*late-arriving dimension*)?
> En mi ETL actual valido explícitamente `SQL_COUNT_ORPHAN_TX` antes de insertar en `fact_transactions` y lanzo error con `ROLLBACK` para no perder ni corromper hechos silenciosamente. En un DWH productivo a mayor escala, otra estrategia de Kimball es insertar un registro *placeholder* ("Cliente Desconocido / Pendiente") en `dim_customer_scd2` y actualizarlo cuando llegue el maestro.

### 8. ¿Cómo escalarías este diseño de SQLite local a un entorno corporativo como PostgreSQL, BigQuery, Snowflake o Databricks?
> El diseño dimensional y las consultas SQL ya son ANSI-compatibles. En la nube reemplazaría SQLite por un motor columnar/MPP (BigQuery, Snowflake o Delta Lake/Databricks), cargaría los lotes diarios en una capa *Bronze/Staging*, ejecutaría el SCD Tipo 2 mediante `MERGE INTO` (o `dbt snapshots`) en capa *Silver/Gold*, particionaría `fact_transactions` por `tx_date` y orquestaría los lotes con Airflow o dbt Cloud.

### 9. ¿Cómo pruebas que tu ETL no rompe reglas de negocio cuando alguien modifica el código?
> Con pruebas unitarias automatizadas en `pytest` (`tests/test_dwh.py`) ejecutadas en cada push mediante GitHub Actions (`.github/workflows/ci.yml`), validando: carga inicial, expiración sin solape, omisión de clientes sin cambios, enlace *point-in-time* por fecha, idempotencia ante re-ejecuciones y divergencia exacta de la consulta SQL **As-Was vs. As-Is**, junto con análisis estático de seguridad **Bandit**.
