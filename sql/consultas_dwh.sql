-- =============================================================================
-- Banco Caribe Digital — Consultas Analíticas del Data Warehouse (SCD Tipo 2)
-- =============================================================================
-- Compatibilidad: ANSI SQL (SQLite 3.25+ y PostgreSQL 14+).
-- Cada consulta inicia con la etiqueta `-- [QUERY: nombre]` para ejecución
-- automatizada desde `src/analytics.py` sin duplicar SQL en Python.
-- =============================================================================

-- [QUERY: as_was_vs_as_is_segmento]
-- Compara la atribución de volumen y comisiones aprobadas usando:
--   * As-Was (SCD Tipo 2): segmento real del cliente en la fecha de la transacción
--     (JOIN directo por surrogate key f.customer_sk = c_was.customer_sk).
--   * As-Is (SCD Tipo 1 equivalente): segmento actual vigente (is_current = 1),
--     que reescribe retroactivamente la historia tras un ascenso o descenso.
WITH segmentos AS (
    SELECT DISTINCT segment
    FROM dim_customer_scd2
),
as_was AS (
    SELECT
        c_was.segment,
        COUNT(*) AS tx_as_was,
        ROUND(SUM(f.amount_cop), 2) AS monto_as_was,
        ROUND(SUM(f.fee_cop), 2) AS comisiones_as_was
    FROM fact_transactions AS f
    INNER JOIN dim_customer_scd2 AS c_was
        ON c_was.customer_sk = f.customer_sk
    WHERE f.status = 'APROBADA'
    GROUP BY c_was.segment
),
as_is AS (
    SELECT
        c_is.segment,
        COUNT(*) AS tx_as_is,
        ROUND(SUM(f.amount_cop), 2) AS monto_as_is,
        ROUND(SUM(f.fee_cop), 2) AS comisiones_as_is
    FROM fact_transactions AS f
    INNER JOIN dim_customer_scd2 AS c_was
        ON c_was.customer_sk = f.customer_sk
    INNER JOIN dim_customer_scd2 AS c_is
        ON c_is.customer_id = c_was.customer_id
       AND c_is.is_current = 1
    WHERE f.status = 'APROBADA'
    GROUP BY c_is.segment
)
SELECT
    s.segment,
    COALESCE(w.tx_as_was, 0) AS tx_as_was,
    COALESCE(i.tx_as_is, 0) AS tx_as_is,
    COALESCE(i.tx_as_is, 0) - COALESCE(w.tx_as_was, 0) AS diferencia_tx,
    COALESCE(w.monto_as_was, 0.0) AS monto_as_was,
    COALESCE(i.monto_as_is, 0.0) AS monto_as_is,
    ROUND(COALESCE(i.monto_as_is, 0.0) - COALESCE(w.monto_as_was, 0.0), 2) AS diferencia_monto_cop,
    CASE
        WHEN COALESCE(w.monto_as_was, 0.0) > 0
        THEN ROUND(
            (COALESCE(i.monto_as_is, 0.0) - COALESCE(w.monto_as_was, 0.0)) * 100.0
            / w.monto_as_was,
            2
        )
        ELSE 0.0
    END AS diferencia_monto_pct,
    COALESCE(w.comisiones_as_was, 0.0) AS comisiones_as_was,
    COALESCE(i.comisiones_as_is, 0.0) AS comisiones_as_is,
    ROUND(COALESCE(i.comisiones_as_is, 0.0) - COALESCE(w.comisiones_as_was, 0.0), 2) AS diferencia_comisiones_cop
FROM segmentos AS s
LEFT JOIN as_was AS w
    ON w.segment = s.segment
LEFT JOIN as_is AS i
    ON i.segment = s.segment
ORDER BY
    CASE s.segment
        WHEN 'Estándar' THEN 1
        WHEN 'Preferencial' THEN 2
        WHEN 'VIP' THEN 3
        ELSE 4
    END;

-- [QUERY: as_was_vs_as_is_por_dia]
-- Desglose diario de la brecha entre As-Was y As-Is: el Día 1 refleja la mayor
-- distorsión retroactiva y el Día 3 converge a cero al ser la foto vigente.
WITH fechas_segmentos AS (
    SELECT DISTINCT d.full_date AS tx_date, c.segment
    FROM dim_date AS d
    CROSS JOIN (SELECT DISTINCT segment FROM dim_customer_scd2) AS c
    WHERE EXISTS (
        SELECT 1 FROM fact_transactions AS f WHERE f.date_sk = d.date_sk
    )
),
as_was AS (
    SELECT
        f.tx_date,
        c_was.segment,
        ROUND(SUM(f.amount_cop), 2) AS monto_as_was,
        ROUND(SUM(f.fee_cop), 2) AS comisiones_as_was
    FROM fact_transactions AS f
    INNER JOIN dim_customer_scd2 AS c_was
        ON c_was.customer_sk = f.customer_sk
    WHERE f.status = 'APROBADA'
    GROUP BY f.tx_date, c_was.segment
),
as_is AS (
    SELECT
        f.tx_date,
        c_is.segment,
        ROUND(SUM(f.amount_cop), 2) AS monto_as_is,
        ROUND(SUM(f.fee_cop), 2) AS comisiones_as_is
    FROM fact_transactions AS f
    INNER JOIN dim_customer_scd2 AS c_was
        ON c_was.customer_sk = f.customer_sk
    INNER JOIN dim_customer_scd2 AS c_is
        ON c_is.customer_id = c_was.customer_id
       AND c_is.is_current = 1
    WHERE f.status = 'APROBADA'
    GROUP BY f.tx_date, c_is.segment
)
SELECT
    fs.tx_date,
    fs.segment,
    COALESCE(w.monto_as_was, 0.0) AS monto_as_was,
    COALESCE(i.monto_as_is, 0.0) AS monto_as_is,
    ROUND(COALESCE(i.monto_as_is, 0.0) - COALESCE(w.monto_as_was, 0.0), 2) AS diferencia_monto_cop,
    COALESCE(w.comisiones_as_was, 0.0) AS comisiones_as_was,
    COALESCE(i.comisiones_as_is, 0.0) AS comisiones_as_is
FROM fechas_segmentos AS fs
LEFT JOIN as_was AS w
    ON w.tx_date = fs.tx_date AND w.segment = fs.segment
LEFT JOIN as_is AS i
    ON i.tx_date = fs.tx_date AND i.segment = fs.segment
ORDER BY
    fs.tx_date,
    CASE fs.segment
        WHEN 'Estándar' THEN 1
        WHEN 'Preferencial' THEN 2
        WHEN 'VIP' THEN 3
        ELSE 4
    END;

-- [QUERY: matriz_migracion_segmentos]
-- Matriz de transiciones de segmento detectadas en la historia SCD Tipo 2
-- mediante la función de ventana LAG() ordenada por vigencia.
WITH transiciones AS (
    SELECT
        customer_id,
        LAG(segment) OVER (
            PARTITION BY customer_id
            ORDER BY effective_from
        ) AS segmento_anterior,
        segment AS segmento_nuevo,
        effective_from AS fecha_cambio
    FROM dim_customer_scd2
)
SELECT
    segmento_anterior,
    segmento_nuevo,
    COUNT(*) AS total_migraciones
FROM transiciones
WHERE segmento_anterior IS NOT NULL
  AND segmento_anterior <> segmento_nuevo
GROUP BY segmento_anterior, segmento_nuevo
ORDER BY total_migraciones DESC, segmento_anterior, segmento_nuevo;

-- [QUERY: cambios_por_atributo_scd2]
-- Desglose de qué atributos dispararon nuevas versiones en `dim_customer_scd2`.
WITH historial AS (
    SELECT
        customer_id,
        effective_from,
        LAG(segment) OVER (PARTITION BY customer_id ORDER BY effective_from) AS prev_segment,
        segment,
        LAG(city) OVER (PARTITION BY customer_id ORDER BY effective_from) AS prev_city,
        city,
        LAG(risk_tier) OVER (PARTITION BY customer_id ORDER BY effective_from) AS prev_risk,
        risk_tier
    FROM dim_customer_scd2
)
SELECT
    COUNT(*) AS total_versiones_por_cambio,
    SUM(CASE WHEN prev_segment <> segment THEN 1 ELSE 0 END) AS cambios_segmento,
    SUM(CASE WHEN prev_city <> city THEN 1 ELSE 0 END) AS cambios_ciudad,
    SUM(CASE WHEN prev_risk <> risk_tier THEN 1 ELSE 0 END) AS cambios_riesgo
FROM historial
WHERE prev_segment IS NOT NULL;

-- [QUERY: auditoria_lotes_etl]
-- Linaje operativo y crecimiento acumulado del Data Warehouse por lote diario.
SELECT
    etl_batch_id,
    batch_date,
    status,
    customers_processed,
    scd2_new_customers,
    scd2_new_versions,
    scd2_expired_versions,
    scd2_unchanged,
    rows_inserted,
    duration_ms,
    SUM(scd2_new_customers) OVER (ORDER BY batch_date) AS clientes_unicos_acum,
    SUM(scd2_new_customers + scd2_new_versions) OVER (ORDER BY batch_date) AS versiones_scd2_acum,
    SUM(rows_inserted) OVER (ORDER BY batch_date) AS transacciones_acum
FROM etl_batch_audit
ORDER BY batch_date;

-- [QUERY: distribucion_versiones_clientes]
-- Distribución de clientes según cantidad de versiones históricas en SCD2.
WITH conteo AS (
    SELECT
        customer_id,
        COUNT(*) AS num_versiones
    FROM dim_customer_scd2
    GROUP BY customer_id
)
SELECT
    num_versiones,
    COUNT(*) AS total_clientes
FROM conteo
GROUP BY num_versiones
ORDER BY num_versiones;

-- [QUERY: resumen_productos_canales]
-- Desempeño de transacciones aprobadas por producto y grupo de canal.
SELECT
    p.product_name,
    p.product_category,
    ch.channel_group,
    COUNT(*) AS transacciones_aprobadas,
    ROUND(SUM(f.amount_cop), 2) AS monto_aprobado_cop,
    ROUND(SUM(f.fee_cop), 2) AS ingresos_comisiones_cop
FROM fact_transactions AS f
INNER JOIN dim_product AS p
    ON p.product_sk = f.product_sk
INNER JOIN dim_channel AS ch
    ON ch.channel_sk = f.channel_sk
WHERE f.status = 'APROBADA'
GROUP BY p.product_name, p.product_category, ch.channel_group
ORDER BY monto_aprobado_cop DESC;
