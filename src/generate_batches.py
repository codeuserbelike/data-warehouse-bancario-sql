"""Generador de lotes diarios sintéticos para Banco Caribe Digital.

Simula extractos operativos diarios (clientes y transacciones) durante 3 días
consecutivos (2026-03-01, 2026-03-02 y 2026-03-03), incluyendo cambios
intencionales en atributos de clientes (ascensos/descensos de segmento,
traslados de ciudad y cambios en nivel de riesgo) para demostrar el
comportamiento de una dimensión Slowly Changing Dimension Tipo 2 (SCD2).

Todos los datos son 100 % sintéticos y reproducibles (SEED = 42).
"""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

import numpy as np

SEED = 42
BATCH_DATES: Tuple[str, ...] = ("2026-03-01", "2026-03-02", "2026-03-03")
INITIAL_CUSTOMERS = 2000
NEW_CUSTOMERS_BY_DAY: Dict[str, int] = {
    "2026-03-01": 0,
    "2026-03-02": 45,
    "2026-03-03": 55,
}
TRANSACTIONS_PER_DAY = 5000

FIRST_NAMES: Tuple[str, ...] = (
    "Camila", "Mateo", "Valentina", "Santiago", "Mariana", "Sebastián",
    "Sofía", "Alejandro", "Isabella", "Andrés", "Gabriela", "Juan",
    "Lucía", "Nicolás", "Daniela", "Felipe", "Paula", "David",
    "Laura", "Carlos", "Natalia", "Diego", "Carolina", "Esteban",
    "Juliana", "Cristian", "María", "José", "Manuela", "Samuel",
)

LAST_NAMES: Tuple[str, ...] = (
    "Gómez", "Rodríguez", "Martínez", "López", "García", "Hernández",
    "Pérez", "Sánchez", "Ramírez", "Torres", "Díaz", "Vargas",
    "Castro", "Rojas", "Moreno", "Mendoza", "Ortiz", "Silva",
    "Herrera", "Medina", "Aguilar", "Jiménez", "Suárez", "Ríos",
    "Cárdenas", "Navarro", "Pardo", "Salazar", "Quintero", "Mejía",
)

CITIES: Tuple[str, ...] = (
    "Bogotá", "Medellín", "Cartagena", "Barranquilla",
    "Cali", "Bucaramanga", "Santa Marta",
)
CITY_WEIGHTS: Tuple[float, ...] = (0.30, 0.22, 0.16, 0.12, 0.10, 0.06, 0.04)

SEGMENTS: Tuple[str, ...] = ("Estándar", "Preferencial", "VIP")
SEGMENT_WEIGHTS: Tuple[float, ...] = (0.68, 0.24, 0.08)

RISK_TIERS: Tuple[str, ...] = ("Bajo", "Medio", "Alto")
RISK_WEIGHTS: Tuple[float, ...] = (0.58, 0.32, 0.10)

CHANNELS: Tuple[str, ...] = (
    "APP_MOVIL", "BANCA_WEB", "PSE", "CAJERO_ATM", "CORRESPONSAL", "SUCURSAL",
)
CHANNEL_WEIGHTS: Tuple[float, ...] = (0.42, 0.18, 0.16, 0.11, 0.08, 0.05)

PRODUCTS: Tuple[str, ...] = (
    "CTA_AHORROS", "TARJETA_CREDITO", "TARJETA_DEBITO",
    "CREDITO_LIBRE", "TRANSF_INTERBANC", "PAGO_SERVICIOS",
)
PRODUCT_WEIGHTS: Tuple[float, ...] = (0.20, 0.24, 0.22, 0.08, 0.15, 0.11)

STATUSES: Tuple[str, ...] = ("APROBADA", "RECHAZADA", "REVERSADA")
STATUS_WEIGHTS: Tuple[float, ...] = (0.94, 0.045, 0.015)

# Rangos realistas de ticket por segmento en COP (media log-normal y desviación)
AMOUNT_LOGNORMAL_PARAMS: Dict[str, Tuple[float, float]] = {
    "Estándar": (12.15, 0.55),      # ~190k COP mediana
    "Preferencial": (13.35, 0.55),  # ~630k COP mediana
    "VIP": (14.45, 0.50),           # ~1.88M COP mediana
}

CUSTOMER_FIELDS: Tuple[str, ...] = (
    "customer_id", "full_name", "city", "segment", "risk_tier", "snapshot_date",
)
TRANSACTION_FIELDS: Tuple[str, ...] = (
    "transaction_id", "tx_date", "customer_id", "product_code",
    "channel_code", "amount_cop", "status",
)


def _make_customer_record(
    rng: np.random.Generator,
    seq_num: int,
) -> Dict[str, str]:
    """Crea un cliente sintético con atributos realistas de banca colombiana."""
    first = str(rng.choice(FIRST_NAMES))
    last_1 = str(rng.choice(LAST_NAMES))
    last_2 = str(rng.choice(LAST_NAMES))
    return {
        "customer_id": f"CLI-{seq_num:05d}",
        "full_name": f"{first} {last_1} {last_2}",
        "city": str(rng.choice(CITIES, p=CITY_WEIGHTS)),
        "segment": str(rng.choice(SEGMENTS, p=SEGMENT_WEIGHTS)),
        "risk_tier": str(rng.choice(RISK_TIERS, p=RISK_WEIGHTS)),
    }


def _apply_daily_mutations(
    rng: np.random.Generator,
    customers: List[Dict[str, str]],
    day_index: int,
    upgraded_on_day2: set[str],
) -> Tuple[Dict[str, int], set[str]]:
    """Aplica cambios realistas de segmento, ciudad y riesgo para activar SCD2.

    Retorna un resumen de mutaciones aplicadas y el conjunto de clientes
    ascendidos de segmento en el día.
    """
    counts = {
        "segment_upgrades": 0,
        "segment_downgrades": 0,
        "city_relocations": 0,
        "risk_changes": 0,
    }
    newly_upgraded: set[str] = set()

    estandar_idx = [i for i, c in enumerate(customers) if c["segment"] == "Estándar"]
    preferencial_idx = [i for i, c in enumerate(customers) if c["segment"] == "Preferencial"]
    vip_idx = [i for i, c in enumerate(customers) if c["segment"] == "VIP"]

    if day_index == 1:
        # Día 2: ascensos Estándar -> Preferencial y Preferencial -> VIP, más algunos descensos
        n_est_to_pref = min(130, len(estandar_idx))
        n_pref_to_vip = min(50, len(preferencial_idx))
        n_pref_to_est = min(14, len(preferencial_idx) - n_pref_to_vip)

        chosen_est = rng.choice(estandar_idx, size=n_est_to_pref, replace=False)
        for idx in chosen_est:
            customers[int(idx)]["segment"] = "Preferencial"
            newly_upgraded.add(customers[int(idx)]["customer_id"])
            counts["segment_upgrades"] += 1

        chosen_pref = rng.choice(
            preferencial_idx, size=n_pref_to_vip + n_pref_to_est, replace=False
        )
        for idx in chosen_pref[:n_pref_to_vip]:
            customers[int(idx)]["segment"] = "VIP"
            newly_upgraded.add(customers[int(idx)]["customer_id"])
            counts["segment_upgrades"] += 1
        for idx in chosen_pref[n_pref_to_vip:]:
            customers[int(idx)]["segment"] = "Estándar"
            counts["segment_downgrades"] += 1

        n_relocations = 36
        n_risk = 28
    else:
        # Día 3: incluye ascensos escalonados (clientes que ya subieron en Día 2 y llegan a VIP)
        day2_pref_idx = [
            i for i, c in enumerate(customers)
            if c["customer_id"] in upgraded_on_day2 and c["segment"] == "Preferencial"
        ]
        other_pref_idx = [
            i for i in preferencial_idx if i not in set(day2_pref_idx)
        ]

        n_chain_vip = min(18, len(day2_pref_idx))
        n_other_vip = min(40, len(other_pref_idx))
        n_est_to_pref = min(120, len(estandar_idx))
        n_vip_to_pref = min(10, len(vip_idx))

        for idx in rng.choice(day2_pref_idx, size=n_chain_vip, replace=False):
            customers[int(idx)]["segment"] = "VIP"
            newly_upgraded.add(customers[int(idx)]["customer_id"])
            counts["segment_upgrades"] += 1

        for idx in rng.choice(other_pref_idx, size=n_other_vip, replace=False):
            customers[int(idx)]["segment"] = "VIP"
            newly_upgraded.add(customers[int(idx)]["customer_id"])
            counts["segment_upgrades"] += 1

        for idx in rng.choice(estandar_idx, size=n_est_to_pref, replace=False):
            customers[int(idx)]["segment"] = "Preferencial"
            newly_upgraded.add(customers[int(idx)]["customer_id"])
            counts["segment_upgrades"] += 1

        for idx in rng.choice(vip_idx, size=n_vip_to_pref, replace=False):
            customers[int(idx)]["segment"] = "Preferencial"
            counts["segment_downgrades"] += 1

        n_relocations = 32
        n_risk = 26

    # Traslados de ciudad (ej. Cartagena -> Medellín / Bogotá)
    reloc_indices = rng.choice(len(customers), size=n_relocations, replace=False)
    for idx in reloc_indices:
        current_city = customers[int(idx)]["city"]
        alternatives = [city for city in CITIES if city != current_city]
        if current_city == "Cartagena":
            customers[int(idx)]["city"] = str(
                rng.choice(["Bogotá", "Medellín", "Barranquilla"], p=[0.45, 0.40, 0.15])
            )
        else:
            customers[int(idx)]["city"] = str(rng.choice(alternatives))
        counts["city_relocations"] += 1

    # Cambios en perfil de riesgo
    risk_indices = rng.choice(len(customers), size=n_risk, replace=False)
    for idx in risk_indices:
        current_risk = customers[int(idx)]["risk_tier"]
        alternatives = [tier for tier in RISK_TIERS if tier != current_risk]
        customers[int(idx)]["risk_tier"] = str(rng.choice(alternatives))
        counts["risk_changes"] += 1

    return counts, newly_upgraded


def _write_csv(path: Path, fieldnames: Sequence[str], rows: Sequence[Dict[str, object]]) -> None:
    """Escribe una lista de diccionarios en CSV UTF-8."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def _generate_day_transactions(
    rng: np.random.Generator,
    tx_date: str,
    customers: Sequence[Dict[str, str]],
    high_activity_ids: set[str],
    num_transactions: int,
) -> List[Dict[str, object]]:
    """Genera transacciones diarias vinculadas a los clientes activos del día.

    Los clientes con alta actividad (candidatos a ascenso de segmento) reciben
    un peso ligeramente superior, reflejando el patrón bancario real donde los
    clientes más activos migran hacia Preferencial o VIP.
    """
    date_compact = tx_date.replace("-", "")
    weights = np.array(
        [
            2.4 if c["customer_id"] in high_activity_ids else (
                1.6 if c["segment"] == "VIP" else (1.2 if c["segment"] == "Preferencial" else 1.0)
            )
            for c in customers
        ],
        dtype=float,
    )
    weights /= weights.sum()

    chosen_idx = rng.choice(len(customers), size=num_transactions, p=weights)
    chosen_products = rng.choice(PRODUCTS, size=num_transactions, p=PRODUCT_WEIGHTS)
    chosen_channels = rng.choice(CHANNELS, size=num_transactions, p=CHANNEL_WEIGHTS)
    chosen_statuses = rng.choice(STATUSES, size=num_transactions, p=STATUS_WEIGHTS)

    transactions: List[Dict[str, object]] = []
    for seq, idx in enumerate(chosen_idx, start=1):
        customer = customers[int(idx)]
        seg = customer["segment"]
        mu, sigma = AMOUNT_LOGNORMAL_PARAMS[seg]
        # Clientes en trayectoria de ascenso suelen mostrar ticket superior al promedio de su segmento actual
        boost = 1.35 if customer["customer_id"] in high_activity_ids else 1.0
        raw_amount = float(rng.lognormal(mean=mu, sigma=sigma)) * boost
        # Redondeo realista a múltiplos de 100 COP con piso mínimo de 10,000 COP
        amount_cop = round(max(10000.0, min(raw_amount, 25000000.0)), 2)

        transactions.append(
            {
                "transaction_id": f"TX-{date_compact}-{seq:05d}",
                "tx_date": tx_date,
                "customer_id": customer["customer_id"],
                "product_code": str(chosen_products[seq - 1]),
                "channel_code": str(chosen_channels[seq - 1]),
                "amount_cop": f"{amount_cop:.2f}",
                "status": str(chosen_statuses[seq - 1]),
            }
        )

    return transactions


def generate_all_batches(
    output_dir: Path,
    seed: int = SEED,
    initial_customers: int = INITIAL_CUSTOMERS,
    transactions_per_day: int = TRANSACTIONS_PER_DAY,
) -> Dict[str, Dict[str, object]]:
    """Genera los 3 lotes diarios de clientes y transacciones en `output_dir`."""
    rng = np.random.default_rng(seed)
    output_dir.mkdir(parents=True, exist_ok=True)

    # 1. Pre-construir evolución de clientes para conocer qué clientes ascenderán
    #    y asignarles actividad realista en días previos.
    base_customers: List[Dict[str, str]] = [
        _make_customer_record(rng, seq) for seq in range(1, initial_customers + 1)
    ]

    snapshots: Dict[str, List[Dict[str, str]]] = {}
    mutation_summary: Dict[str, Dict[str, int]] = {}
    next_seq = initial_customers + 1

    # Día 1 (foto inicial)
    day1 = BATCH_DATES[0]
    snapshots[day1] = [
        {**c, "snapshot_date": day1} for c in base_customers
    ]
    mutation_summary[day1] = {
        "segment_upgrades": 0,
        "segment_downgrades": 0,
        "city_relocations": 0,
        "risk_changes": 0,
    }

    # Días 2 y 3 (cambios incrementales + clientes nuevos)
    current_state = [dict(c) for c in base_customers]
    upgraded_day2: set[str] = set()
    all_upgraded_ids: set[str] = set()

    for day_idx in (1, 2):
        batch_date = BATCH_DATES[day_idx]
        muts, newly_upgraded = _apply_daily_mutations(
            rng, current_state, day_index=day_idx, upgraded_on_day2=upgraded_day2
        )
        if day_idx == 1:
            upgraded_day2 = newly_upgraded
        all_upgraded_ids.update(newly_upgraded)

        new_count = NEW_CUSTOMERS_BY_DAY[batch_date]
        for _ in range(new_count):
            current_state.append(_make_customer_record(rng, next_seq))
            next_seq += 1

        snapshots[batch_date] = [
            {**c, "snapshot_date": batch_date} for c in current_state
        ]
        mutation_summary[batch_date] = muts

    # 2. Escribir CSVs diarios de clientes y transacciones
    manifest: Dict[str, Dict[str, object]] = {}
    for batch_date in BATCH_DATES:
        cust_rows = snapshots[batch_date]
        tx_rows = _generate_day_transactions(
            rng=rng,
            tx_date=batch_date,
            customers=cust_rows,
            high_activity_ids=all_upgraded_ids,
            num_transactions=transactions_per_day,
        )

        cust_path = output_dir / f"customers_{batch_date}.csv"
        tx_path = output_dir / f"transactions_{batch_date}.csv"
        _write_csv(cust_path, CUSTOMER_FIELDS, cust_rows)
        _write_csv(tx_path, TRANSACTION_FIELDS, tx_rows)

        manifest[batch_date] = {
            "customers_csv": str(cust_path),
            "transactions_csv": str(tx_path),
            "customer_count": len(cust_rows),
            "transaction_count": len(tx_rows),
            "mutations": mutation_summary[batch_date],
        }

    return manifest


if __name__ == "__main__":
    project_root = Path(__file__).resolve().parent.parent
    raw_dir = project_root / "data" / "raw"
    result = generate_all_batches(raw_dir)
    for batch_date, info in result.items():
        print(
            f"[GENERADOR] {batch_date}: {info['customer_count']} clientes, "
            f"{info['transaction_count']} transacciones | mutaciones={info['mutations']}"
        )
