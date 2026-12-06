import numpy as np
import pytest
import rasterio
from affine import Affine
from rasterio.transform import from_origin

from tools.generate_vra_map import VRAMapper


def _write_index(path, values, *, transform):
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=values.shape[1],
        height=values.shape[0],
        count=1,
        dtype="float32",
        crs="EPSG:3035",
        transform=transform,
        nodata=-9999,
    ) as dataset:
        dataset.write(values.astype(np.float32), 1)


def _make_mapper(tmp_path, transform=None):
    transform = transform or from_origin(5_000_000, 3_000_000, 10, 10)
    ndvi = tmp_path / "ndvi.tif"
    ndre = tmp_path / "ndre.tif"
    values = np.linspace(0.21, 0.95, 400, dtype=np.float32).reshape(20, 20)
    _write_index(ndvi, values, transform=transform)
    _write_index(ndre, np.full((20, 20), 0.5), transform=transform)
    return VRAMapper(str(ndvi), str(ndre))


def test_vra_map_conserves_target_mass_at_rate_cap(tmp_path):
    output = tmp_path / "vra.tif"
    mapper = _make_mapper(tmp_path)

    mapper.generate_vra(target_avg_rate_kg_ha=500, output_path=str(output))

    with rasterio.open(output) as dataset:
        result = dataset.read(1)
        pixel_area_ha = abs(
            dataset.transform.a * dataset.transform.e
            - dataset.transform.b * dataset.transform.d
        ) / 10_000
        valid = result > 0
        assert np.all(result[valid] <= 500)
        assert np.sum(result[valid]) * pixel_area_ha == pytest.approx(2_000.0)


def test_vra_map_rejects_average_rate_above_cap(tmp_path):
    mapper = _make_mapper(tmp_path)

    with pytest.raises(ValueError, match="maximum feasible mass"):
        mapper.generate_vra(target_avg_rate_kg_ha=500.1, output_path=str(tmp_path / "out.tif"))


def test_vra_map_uses_affine_determinant_for_pixel_area(tmp_path):
    transform = from_origin(5_000_000, 3_000_000, 10, 10)
    transform = transform * Affine.shear(15, 0)
    mapper = _make_mapper(tmp_path, transform=transform)
    output = tmp_path / "vra_sheared.tif"

    mapper.generate_vra(target_avg_rate_kg_ha=200, output_path=str(output))

    with rasterio.open(output) as dataset:
        result = dataset.read(1)
        pixel_area_ha = abs(
            dataset.transform.a * dataset.transform.e
            - dataset.transform.b * dataset.transform.d
        ) / 10_000
        assert np.sum(result[result > 0]) * pixel_area_ha == pytest.approx(800.0)
