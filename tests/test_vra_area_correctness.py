import math

import numpy as np
import pyproj
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely import wkt
from shapely.geometry import Polygon, box
from shapely.ops import transform as shapely_transform

from src.services.core_math import MAX_SAFE_RATE, calculate_vra_redistribution
from src.services.drone_processing_service import DroneProcessingService
from src.services.raster_service import process_ndvi_zones


TO_3035 = "EPSG:3035"
TO_4326 = "EPSG:4326"


def _transform_geom(geom, source_crs, target_crs):
    transformer = pyproj.Transformer.from_crs(source_crs, target_crs, always_xy=True)
    return shapely_transform(transformer.transform, geom)


def _metric_zone(name, area_ha, x=5_000_000.0, y=3_000_000.0):
    width_m = area_ha * 10_000.0
    geom_3035 = box(x, y, x + width_m, y + 1.0)
    geom_4326 = _transform_geom(geom_3035, TO_3035, TO_4326)
    return {"name": name, "geometry_wkt": geom_4326.wkt, "geometry_crs": TO_4326}


def test_100_by_100_meter_polygon_is_one_hectare():
    square_3035 = box(5_000_000, 3_000_000, 5_000_100, 3_000_100)
    square_4326 = _transform_geom(square_3035, TO_3035, TO_4326)
    zone = {"name": "Средняя", "geometry_wkt": square_4326.wkt, "geometry_crs": TO_4326}

    result = DroneProcessingService().calculate_vra_rates([zone], total_fertilizer_kg=200.0)[0]

    assert result["area_m2"] == pytest.approx(10_000.0, rel=1e-6)
    assert result["area_ha"] == pytest.approx(1.0, rel=1e-6)
    assert result["rate_kg_ha"] == pytest.approx(200.0)


def test_wgs84_polygon_is_projected_before_area_calculation():
    square_3035 = box(5_000_000, 3_000_000, 5_000_100, 3_000_100)
    square_4326 = _transform_geom(square_3035, TO_3035, TO_4326)
    zone = {"name": "Средняя", "geometry_wkt": square_4326.wkt, "geometry_crs": TO_4326}

    result = DroneProcessingService().calculate_vra_rates([zone], total_fertilizer_kg=100.0)[0]

    assert not math.isclose(wkt.loads(square_4326.wkt).area, result["area_m2"])
    assert result["area_m2"] == pytest.approx(10_000.0, rel=1e-6)
    assert result["area_ha"] == pytest.approx(result["area_m2"] / 10_000.0)


def test_three_different_areas_use_configured_multipliers_and_conserve_mass():
    zones = [
        _metric_zone("Очень низкая", 1.0, x=5_000_000),
        _metric_zone("Средняя", 2.0, x=5_020_000),
        _metric_zone("Высокая", 3.0, x=5_050_000),
    ]
    target_kg = 1_200.0

    results = DroneProcessingService().calculate_vra_rates(zones, target_kg)

    expected_rates = {
        "Очень низкая": target_kg * 1.25 / (1.0 * 1.25 + 2.0 * 0.95 + 3.0 * 0.80),
        "Средняя": target_kg * 0.95 / (1.0 * 1.25 + 2.0 * 0.95 + 3.0 * 0.80),
        "Высокая": target_kg * 0.80 / (1.0 * 1.25 + 2.0 * 0.95 + 3.0 * 0.80),
    }
    by_name = {zone["name"]: zone for zone in results}
    for name, rate in expected_rates.items():
        assert by_name[name]["area_ha"] == pytest.approx({"Очень низкая": 1, "Средняя": 2, "Высокая": 3}[name], rel=1e-6)
        assert by_name[name]["rate_kg_ha"] == pytest.approx(rate)

    applied_mass_kg = sum(z["area_ha"] * z["rate_kg_ha"] for z in results)
    assert applied_mass_kg == pytest.approx(target_kg, abs=1e-6)


def test_exact_rate_cap_is_allowed_and_preserves_mass():
    zones = [{"name": "Средняя", "area_ha": 1.0}]

    result = calculate_vra_redistribution(zones, total_fertilizer_kg=500.0)

    assert MAX_SAFE_RATE == 500.0
    assert result[0]["rate_kg_ha"] == 500.0
    assert result[0]["area_ha"] * result[0]["rate_kg_ha"] == pytest.approx(500.0)


def test_feasible_target_is_rebalanced_when_a_zone_reaches_the_cap():
    zones = [
        {"name": "Очень низкая", "area_ha": 1.0},
        {"name": "Средняя", "area_ha": 2.0},
        {"name": "Высокая", "area_ha": 3.0},
    ]

    results = calculate_vra_redistribution(zones, total_fertilizer_kg=2_500.0)

    rates = {zone["name"]: zone["rate_kg_ha"] for zone in results}
    assert rates["Очень низкая"] == MAX_SAFE_RATE
    assert all(0 <= rate <= MAX_SAFE_RATE for rate in rates.values())
    assert sum(zone["area_ha"] * zone["rate_kg_ha"] for zone in results) == pytest.approx(2_500.0)


def test_target_above_rate_cap_reports_maximum_feasible_mass():
    with pytest.raises(ValueError, match=r"maximum feasible mass 500\.000000 kg"):
        calculate_vra_redistribution([{"name": "Средняя", "area_ha": 1.0}], 500.001)


@pytest.mark.parametrize("geometry_crs", [None, "not-a-crs"])
def test_missing_or_invalid_geometry_crs_is_rejected(geometry_crs):
    zone = {"name": "Средняя", "geometry_wkt": box(0, 0, 1, 1).wkt}
    if geometry_crs is not None:
        zone["geometry_crs"] = geometry_crs

    with pytest.raises(ValueError, match="geometry_crs|CRS"):
        DroneProcessingService().calculate_vra_rates([zone], 100.0)


@pytest.mark.parametrize(
    "geometry",
    [
        Polygon([(0, 0), (1, 1), (1, 0), (0, 1), (0, 0)]),
        Polygon([(0, 0), (1, 0), (2, 0), (0, 0)]),
    ],
    ids=["self-intersecting", "zero-area"],
)
def test_invalid_or_zero_area_geometry_is_rejected(geometry):
    zone = {"name": "Средняя", "geometry_wkt": geometry.wkt, "geometry_crs": TO_4326}

    with pytest.raises(ValueError, match="valid|positive area"):
        DroneProcessingService().calculate_vra_rates([zone], 100.0)


def test_process_ndvi_zones_declares_wgs84_output_crs(tmp_path):
    raster_path = tmp_path / "metric_ndvi.tif"
    array = np.tile(np.linspace(0.1, 0.9, 100, dtype=np.float32), (100, 1))
    with rasterio.open(
        raster_path,
        "w",
        driver="GTiff",
        height=100,
        width=100,
        count=1,
        dtype="float32",
        crs=TO_3035,
        transform=from_origin(5_000_000, 3_000_100, 1.0, 1.0),
        nodata=0,
    ) as dst:
        dst.write(array, 1)

    field_m = box(5_000_000, 3_000_000, 5_000_100, 3_000_100)
    field_4326 = _transform_geom(field_m, TO_3035, TO_4326)
    zones = process_ndvi_zones(str(raster_path), field_4326.wkt, num_zones=3)

    assert zones
    assert all(zone["geometry_crs"] == TO_4326 for zone in zones)


def test_process_ndvi_zones_rejects_raster_without_crs(tmp_path):
    raster_path = tmp_path / "missing_crs.tif"
    with rasterio.open(
        raster_path,
        "w",
        driver="GTiff",
        height=10,
        width=10,
        count=1,
        dtype="float32",
        transform=from_origin(0, 10, 1, 1),
    ) as dst:
        dst.write(np.ones((10, 10), dtype=np.float32), 1)

    with pytest.raises(ValueError, match="must declare a CRS"):
        process_ndvi_zones(str(raster_path), box(0, 0, 10, 10).wkt)
