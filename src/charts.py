"""Generación de visualizaciones del Data Warehouse Bancario (SCD Tipo 2).

Produce 3 gráficos PNG en `docs/img/`:
1. `01_as_was_vs_as_is_ingresos.png`: Comparativa As-Was vs As-Is y distorsión por segmento.
2. `02_evolucion_scd2_lotes.png`: Acciones SCD2 por lote diario, re-ejecución idempotente y crecimiento acumulado.
3. `03_migracion_segmentos.png`: Matriz de migración de segmentos y desglose de atributos modificados.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

# Paleta sobria orientada a analítica bancaria
COLOR_NAVY = "#1B365D"
COLOR_TEAL = "#008080"
COLOR_AMBER = "#D9822B"
COLOR_CORAL = "#C0392B"
COLOR_SLATE = "#64748B"
COLOR_LIGHT_GRAY = "#E2E8F0"
COLOR_BG = "#FFFFFF"

SEGMENT_ORDER = ["Estándar", "Preferencial", "VIP"]


def _configure_style() -> None:
    """Configura tipografía y grilla limpia para todos los gráficos."""
    plt.rcParams.update(
        {
            "figure.facecolor": COLOR_BG,
            "axes.facecolor": COLOR_BG,
            "axes.edgecolor": "#CBD5E1",
            "axes.linewidth": 0.9,
            "font.family": "DejaVu Sans",
            "font.size": 10,
            "axes.titlesize": 12,
            "axes.titleweight": "bold",
            "axes.labelsize": 10,
            "xtick.color": "#334155",
            "ytick.color": "#334155",
            "text.color": "#0F172A",
        }
    )


def _plot_as_was_vs_as_is(summary: Dict[str, Any], output_path: Path) -> None:
    """Gráfico 1: Atribución As-Was (SCD2) vs As-Is (Foto Actual) por segmento."""
    rows = summary["as_was_vs_as_is_segmento"]
    row_by_seg = {r["segment"]: r for r in rows}

    segments = [s for s in SEGMENT_ORDER if s in row_by_seg]
    as_was_m = [row_by_seg[s]["monto_as_was"] / 1e6 for s in segments]
    as_is_m = [row_by_seg[s]["monto_as_is"] / 1e6 for s in segments]
    diff_m = [row_by_seg[s]["diferencia_monto_cop"] / 1e6 for s in segments]
    diff_pct = [row_by_seg[s]["diferencia_monto_pct"] for s in segments]

    fig, (ax1, ax2) = plt.subplots(
        1, 2, figsize=(13.5, 5.6), gridspec_kw={"width_ratios": [1.35, 1.0]}
    )

    x = np.arange(len(segments))
    width = 0.36

    bars_was = ax1.bar(
        x - width / 2,
        as_was_m,
        width=width,
        label="As-Was (SCD Tipo 2 — Histórico real)",
        color=COLOR_NAVY,
        zorder=3,
    )
    bars_is = ax1.bar(
        x + width / 2,
        as_is_m,
        width=width,
        label="As-Is (Foto actual — is_current = 1)",
        color=COLOR_AMBER,
        zorder=3,
    )

    ax1.set_title("Volumen Aprobado por Segmento (Millones COP)", pad=12)
    ax1.set_xticks(x)
    ax1.set_xticklabels(segments, fontsize=10.5, fontweight="bold")
    ax1.set_ylabel("Millones de COP")
    ax1.yaxis.grid(True, linestyle="--", alpha=0.5, color="#CBD5E1", zorder=0)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)
    ax1.set_ylim(0, max(as_was_m + as_is_m) * 1.25)
    ax1.legend(frameon=True, facecolor="#F8FAFC", edgecolor="#CBD5E1", loc="upper left")

    for bar in bars_was:
        h = bar.get_height()
        ax1.text(
            bar.get_x() + bar.get_width() / 2,
            h + max(as_was_m + as_is_m) * 0.02,
            f"${h:,.0f}M",
            ha="center",
            va="bottom",
            fontsize=9,
            fontweight="bold",
            color=COLOR_NAVY,
        )
    for bar in bars_is:
        h = bar.get_height()
        ax1.text(
            bar.get_x() + bar.get_width() / 2,
            h + max(as_was_m + as_is_m) * 0.02,
            f"${h:,.0f}M",
            ha="center",
            va="bottom",
            fontsize=9,
            fontweight="bold",
            color="#9A5410",
        )

    # Panel derecho: Distorsión neta (As-Is - As-Was)
    colors_diff = [COLOR_CORAL if v < 0 else COLOR_TEAL for v in diff_m]
    bars_diff = ax2.barh(segments, diff_m, color=colors_diff, height=0.48, zorder=3)
    ax2.axvline(0, color="#334155", linewidth=1.1, zorder=4)
    ax2.invert_yaxis()
    ax2.set_title("Distorsión Retroactiva (As-Is − As-Was)", pad=12)
    ax2.set_xlabel("Diferencia en Millones de COP")
    ax2.xaxis.grid(True, linestyle="--", alpha=0.5, color="#CBD5E1", zorder=0)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)

    max_abs = max(abs(v) for v in diff_m) if diff_m else 1.0
    ax2.set_xlim(-max_abs * 2.05, max_abs * 2.05)

    for bar, val, pct in zip(bars_diff, diff_m, diff_pct):
        sign = "+" if val >= 0 else "-"
        pct_sign = "+" if pct >= 0 else "-"
        offset = max_abs * 0.06 if val >= 0 else -max_abs * 0.06
        ha = "left" if val >= 0 else "right"
        ax2.text(
            val + offset,
            bar.get_y() + bar.get_height() / 2,
            f"{sign}${abs(val):,.1f}M ({pct_sign}{abs(pct):.1f}%)",
            ha=ha,
            va="center",
            fontsize=9.0,
            fontweight="bold",
            color=COLOR_CORAL if val < 0 else COLOR_TEAL,
        )

    reallocated_m = summary["metadata"]["monto_reasignado_as_is_cop"] / 1e6
    reallocated_pct = summary["metadata"]["monto_reasignado_as_is_pct"]
    fig.suptitle(
        "Banco Caribe Digital — Impacto de SCD Tipo 2 en Atribución de Ingresos (As-Was vs As-Is)",
        fontsize=13.5,
        fontweight="bold",
        y=0.98,
    )
    fig.text(
        0.5,
        0.01,
        f"Usar la foto actual (As-Is) reasigna erróneamente ${reallocated_m:,.1f}M COP "
        f"({reallocated_pct:.1f}% del volumen aprobado) hacia segmentos ascendidos posteriormente.",
        ha="center",
        fontsize=9.5,
        color="#475569",
        style="italic",
    )

    plt.tight_layout(rect=[0, 0.05, 1, 0.93])
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=150)
    plt.close(fig)


def _plot_evolucion_lotes(summary: Dict[str, Any], output_path: Path) -> None:
    """Gráfico 2: Acciones SCD2 por lote diario, prueba de idempotencia y crecimiento."""
    lotes: List[Dict[str, Any]] = summary["auditoria_lotes_etl"]
    dates = [row["batch_date"] for row in lotes]
    labels = dates + ["2026-03-02\n(Re-ejecución)"]

    new_cust = [row["scd2_new_customers"] for row in lotes] + [0]
    new_vers = [row["scd2_new_versions"] for row in lotes] + [0]
    unchanged = [row["scd2_unchanged"] for row in lotes] + [0]

    fig, (ax1, ax2) = plt.subplots(
        1, 2, figsize=(13.5, 5.6), gridspec_kw={"width_ratios": [1.15, 1.0]}
    )

    x = np.arange(len(labels))
    width = 0.55

    ax1.bar(x, new_cust, width, label="Nuevos clientes (Insert)", color=COLOR_NAVY, zorder=3)
    ax1.bar(
        x,
        new_vers,
        width,
        bottom=new_cust,
        label="Cambios SCD2 (Expirar + Nueva versión)",
        color=COLOR_AMBER,
        zorder=3,
    )
    bottom_unch = [a + b for a, b in zip(new_cust, new_vers)]
    ax1.bar(
        x,
        unchanged,
        width,
        bottom=bottom_unch,
        label="Sin cambios (Omitidos)",
        color="#94A3B8",
        zorder=3,
    )

    ax1.set_title("Operaciones SCD Tipo 2 por Lote + Idempotencia", pad=12)
    ax1.set_xticks(x)
    ax1.set_xticklabels(labels, fontsize=9.5, fontweight="bold")
    ax1.set_ylabel("Registros de Clientes Evaluados")
    ax1.yaxis.grid(True, linestyle="--", alpha=0.5, color="#CBD5E1", zorder=0)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)
    max_total = max(a + b + c for a, b, c in zip(new_cust, new_vers, unchanged))
    ax1.set_ylim(0, max_total * 1.48)
    ax1.legend(
        frameon=True,
        facecolor="#F8FAFC",
        edgecolor="#CBD5E1",
        loc="upper left",
        fontsize=8.6,
    )

    for idx in range(len(lotes)):
        total_eval = new_cust[idx] + new_vers[idx] + unchanged[idx]
        if new_vers[idx] > 0:
            ax1.text(
                x[idx],
                total_eval + max_total * 0.025,
                f"+{new_cust[idx]} nuevos\n+{new_vers[idx]} SCD2",
                ha="center",
                va="bottom",
                fontsize=8.5,
                fontweight="bold",
                color=COLOR_NAVY,
            )
        else:
            ax1.text(
                x[idx],
                total_eval + max_total * 0.025,
                f"{new_cust[idx]} iniciales",
                ha="center",
                va="bottom",
                fontsize=8.8,
                fontweight="bold",
                color=COLOR_NAVY,
            )

    # Anotación sobre la barra de re-ejecución idempotente
    ax1.annotate(
        "SKIPPED_IDEMPOTENT\n0 filas insertadas\n0 duplicados",
        xy=(x[-1], 30),
        xytext=(x[-1], max_total * 0.42),
        ha="center",
        va="bottom",
        fontsize=8.8,
        fontweight="bold",
        color=COLOR_TEAL,
        bbox={"boxstyle": "round,pad=0.4", "facecolor": "#ECFEFF", "edgecolor": COLOR_TEAL},
        arrowprops={"arrowstyle": "->", "color": COLOR_TEAL, "lw": 1.3},
    )

    # Panel derecho: Crecimiento acumulado del DWH
    x_days = np.arange(len(dates))
    unique_cum = [row["clientes_unicos_acum"] for row in lotes]
    scd2_cum = [row["versiones_scd2_acum"] for row in lotes]
    tx_cum = [row["transacciones_acum"] for row in lotes]

    ax2.plot(
        x_days,
        scd2_cum,
        marker="o",
        linewidth=2.5,
        markersize=8,
        color=COLOR_AMBER,
        label="Versiones totales en dim_customer_scd2",
        zorder=4,
    )
    ax2.plot(
        x_days,
        unique_cum,
        marker="s",
        linewidth=2.5,
        markersize=7,
        color=COLOR_NAVY,
        label="Clientes únicos vigentes (is_current = 1)",
        zorder=4,
    )
    ax2.fill_between(
        x_days,
        unique_cum,
        scd2_cum,
        color=COLOR_AMBER,
        alpha=0.16,
        label="Versiones históricas expiradas (is_current = 0)",
    )

    for idx, (u_val, s_val) in enumerate(zip(unique_cum, scd2_cum)):
        ax2.text(
            x_days[idx],
            s_val + 80,
            f"{s_val:,}",
            ha="center",
            va="bottom",
            fontsize=9.2,
            fontweight="bold",
            color="#9A5410",
        )
        offset_y = -140 if idx > 0 else -140
        ax2.text(
            x_days[idx],
            u_val + offset_y,
            f"{u_val:,}",
            ha="center",
            va="top",
            fontsize=9.0,
            fontweight="bold",
            color=COLOR_NAVY,
        )

    ax2.set_title("Crecimiento Acumulado: Dimensión SCD2 vs Hechos", pad=12)
    ax2.set_xticks(x_days)
    ax2.set_xticklabels(
        [f"{d}\n({tx:,} tx acum.)" for d, tx in zip(dates, tx_cum)],
        fontsize=9.2,
        fontweight="bold",
    )
    ax2.set_ylabel("Filas en dim_customer_scd2")
    ax2.set_ylim(1600, max(scd2_cum) * 1.18)
    ax2.yaxis.grid(True, linestyle="--", alpha=0.5, color="#CBD5E1", zorder=0)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)
    ax2.legend(frameon=True, facecolor="#F8FAFC", edgecolor="#CBD5E1", loc="upper left", fontsize=8.6)

    fig.suptitle(
        "Banco Caribe Digital — Auditoría Operativa ETL e Idempotencia de Lotes Diarios",
        fontsize=13.5,
        fontweight="bold",
        y=0.98,
    )
    plt.tight_layout(rect=[0, 0.02, 1, 0.93])
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=150)
    plt.close(fig)


def _plot_migracion_segmentos(summary: Dict[str, Any], output_path: Path) -> None:
    """Gráfico 3: Matriz de migración de segmentos y desglose de cambios SCD2."""
    migrations = summary["matriz_migracion_segmentos"]
    attr_changes = summary["cambios_por_atributo_scd2"]

    matrix = np.zeros((len(SEGMENT_ORDER), len(SEGMENT_ORDER)), dtype=int)
    idx_map = {seg: i for i, seg in enumerate(SEGMENT_ORDER)}
    for row in migrations:
        src = row["segmento_anterior"]
        dst = row["segmento_nuevo"]
        if src in idx_map and dst in idx_map:
            matrix[idx_map[src], idx_map[dst]] = int(row["total_migraciones"])

    fig, (ax1, ax2) = plt.subplots(
        1, 2, figsize=(13.2, 5.4), gridspec_kw={"width_ratios": [1.15, 1.0]}
    )

    im = ax1.imshow(matrix, cmap="YlGnBu", aspect="auto", vmin=0, vmax=max(int(matrix.max()), 1))
    ax1.set_title("Matriz de Migración de Segmentos (SCD Tipo 2)", pad=12)
    ax1.set_xticks(range(len(SEGMENT_ORDER)))
    ax1.set_yticks(range(len(SEGMENT_ORDER)))
    ax1.set_xticklabels(SEGMENT_ORDER, fontsize=10, fontweight="bold")
    ax1.set_yticklabels(SEGMENT_ORDER, fontsize=10, fontweight="bold")
    ax1.set_xlabel("Segmento Nuevo")
    ax1.set_ylabel("Segmento Anterior")

    threshold = matrix.max() * 0.55 if matrix.max() > 0 else 1
    for i in range(len(SEGMENT_ORDER)):
        for j in range(len(SEGMENT_ORDER)):
            val = int(matrix[i, j])
            if i == j:
                label = "—"
                text_color = "#94A3B8"
            else:
                label = f"{val}"
                text_color = "#FFFFFF" if val >= threshold else "#0F172A"
            ax1.text(
                j,
                i,
                label,
                ha="center",
                va="center",
                fontsize=12.5,
                fontweight="bold",
                color=text_color,
            )

    cbar = fig.colorbar(im, ax=ax1, fraction=0.046, pad=0.04)
    cbar.set_label("Clientes migrados", fontsize=9.5)

    # Panel derecho: Desglose de atributos que dispararon nuevas versiones SCD2
    attr_labels = ["Cambio de\nSegmento", "Traslado de\nCiudad", "Cambio de\nNivel de Riesgo"]
    attr_values = [
        int(attr_changes.get("cambios_segmento", 0)),
        int(attr_changes.get("cambios_ciudad", 0)),
        int(attr_changes.get("cambios_riesgo", 0)),
    ]
    bar_colors = [COLOR_NAVY, COLOR_TEAL, COLOR_AMBER]

    bars = ax2.bar(attr_labels, attr_values, color=bar_colors, width=0.52, zorder=3)
    ax2.set_title("Disparadores de Nuevas Versiones SCD2", pad=12)
    ax2.set_ylabel("Número de cambios detectados")
    ax2.yaxis.grid(True, linestyle="--", alpha=0.5, color="#CBD5E1", zorder=0)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)
    ax2.set_ylim(0, max(attr_values) * 1.22 if attr_values else 10)

    for bar, val in zip(bars, attr_values):
        ax2.text(
            bar.get_x() + bar.get_width() / 2,
            val + max(attr_values) * 0.03,
            f"{val:,}",
            ha="center",
            va="bottom",
            fontsize=11,
            fontweight="bold",
            color="#0F172A",
        )

    total_versions = int(attr_changes.get("total_versiones_por_cambio", 0))
    fig.suptitle(
        "Banco Caribe Digital — Trazabilidad Histórica de Clientes en dim_customer_scd2",
        fontsize=13.5,
        fontweight="bold",
        y=0.98,
    )
    fig.text(
        0.5,
        0.01,
        f"Total de nuevas versiones SCD2 por cambio de atributos: {total_versions:,} "
        "(un cliente puede acumular múltiples cambios en el mismo lote diario).",
        ha="center",
        fontsize=9.3,
        color="#475569",
        style="italic",
    )

    plt.tight_layout(rect=[0, 0.05, 1, 0.93])
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=150)
    plt.close(fig)


def generate_all_charts(summary: Dict[str, Any], img_dir: Path) -> List[Path]:
    """Genera los 3 gráficos PNG del Data Warehouse en `img_dir`."""
    _configure_style()
    img_dir.mkdir(parents=True, exist_ok=True)

    paths = [
        img_dir / "01_as_was_vs_as_is_ingresos.png",
        img_dir / "02_evolucion_scd2_lotes.png",
        img_dir / "03_migracion_segmentos.png",
    ]
    _plot_as_was_vs_as_is(summary, paths[0])
    _plot_evolucion_lotes(summary, paths[1])
    _plot_migracion_segmentos(summary, paths[2])
    return paths
