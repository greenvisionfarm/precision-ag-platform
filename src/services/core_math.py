import logging
import math
import numpy as np
import pandas as pd
from typing import List, Dict, Optional, Any
from shapely import wkt

logger = logging.getLogger(__name__)

MAX_SAFE_RATE = 500.0

def calculate_index_from_arrays(nir: np.ndarray, red_or_re: np.ndarray) -> float:
    """Чистый расчет индекса из массивов с фильтрацией."""
    # Для DJI Mavic 3M после нормализации значения обычно 0-1
    mask = (nir > 0.01) & (red_or_re > 0.01)
    if not np.any(mask):
        return 0.0
    
    nir_f = nir[mask].astype(np.float32)
    red_f = red_or_re[mask].astype(np.float32)
    
    val = (nir_f - red_f) / (nir_f + red_f + 1e-10)
    return float(np.clip(np.median(val), -1.0, 1.0))

def calculate_vra_redistribution(zones: List[Dict], total_fertilizer_kg: float) -> List[Dict]:
    """
    Математика перераспределения удобрений для 4-х зон.
    Зоны: Очень низкая, Низкая, Средняя, Высокая.
    """
    if not zones:
        raise ValueError("At least one VRA zone is required")

    if not math.isfinite(total_fertilizer_kg) or total_fertilizer_kg < 0:
        raise ValueError("total_fertilizer_kg must be a finite, non-negative value")

    areas_ha = []
    for zone in zones:
        area_ha = zone.get("area_ha")
        if area_ha is None or not math.isfinite(area_ha) or area_ha <= 0:
            raise ValueError("Every VRA zone must have a finite, positive area_ha")
        areas_ha.append(float(area_ha))

    # Коэффициенты стратегии (Компенсаторная модель)
    multiplier_map = {
        "Очень низкая": 1.25, # +25% к средней норме
        "Низкая": 1.10,       # +10%
        "Средняя": 0.95,      # -5%
        "Высокая": 0.80       # -20% (экономия в зоне насыщения)
    }
    
    multipliers = [float(multiplier_map.get(z['name'], 1.0)) for z in zones]
    if any(not math.isfinite(mult) or mult <= 0 for mult in multipliers):
        raise ValueError("VRA zone multipliers must be finite and positive")

    max_feasible_mass_kg = MAX_SAFE_RATE * sum(areas_ha)
    if total_fertilizer_kg > max_feasible_mass_kg:
        raise ValueError(
            f"Requested fertilizer mass {total_fertilizer_kg:.6f} kg exceeds the "
            f"maximum feasible mass {max_feasible_mass_kg:.6f} kg under the "
            f"{MAX_SAFE_RATE:.1f} kg/ha rate cap"
        )

    # Preserve the configured multiplier proportions while redistributing the
    # remaining mass whenever a high-rate zone reaches the cap.
    rates = [0.0] * len(zones)
    active = set(range(len(zones)))
    remaining_mass_kg = total_fertilizer_kg
    while active and remaining_mass_kg > 0.0:
        weighted_area_ha = sum(areas_ha[i] * multipliers[i] for i in active)
        if weighted_area_ha <= 0 or not math.isfinite(weighted_area_ha):
            raise ValueError("Weighted VRA zone area must be finite and positive")

        base_rate = remaining_mass_kg / weighted_area_ha
        capped = [i for i in active if base_rate * multipliers[i] >= MAX_SAFE_RATE]
        if not capped:
            for i in active:
                rates[i] = base_rate * multipliers[i]
            remaining_mass_kg = 0.0
            break

        for i in capped:
            rates[i] = MAX_SAFE_RATE
            remaining_mass_kg -= areas_ha[i] * MAX_SAFE_RATE
            active.remove(i)

    if math.isclose(total_fertilizer_kg, max_feasible_mass_kg, rel_tol=1e-12, abs_tol=1e-9):
        rates = [MAX_SAFE_RATE] * len(zones)

    actual_mass_kg = sum(area * rate for area, rate in zip(areas_ha, rates))
    if not math.isclose(actual_mass_kg, total_fertilizer_kg, rel_tol=1e-9, abs_tol=1e-6):
        raise RuntimeError(
            f"VRA mass-balance verification failed: requested {total_fertilizer_kg:.6f} kg, "
            f"calculated {actual_mass_kg:.6f} kg"
        )

    for zone, area_ha, rate in zip(zones, areas_ha, rates):
        zone["area_ha"] = area_ha
        zone["rate_kg_ha"] = float(rate)
        
    logger.info(
        "[MATH] VRA redistribution completed for %d zones: target_mass_kg=%.4f "
        "verified_mass_kg=%.4f max_feasible_mass_kg=%.4f",
        len(zones), total_fertilizer_kg, actual_mass_kg, max_feasible_mass_kg,
    )
    return zones
