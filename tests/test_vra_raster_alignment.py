import numpy as np
import pytest
import rasterio
from rasterio.io import MemoryFile
from rasterio.transform import from_origin

from tools.generate_vra_map import _align_ndre_to_ndvi


def _dataset(data, *, crs="EPSG:3035", transform=None, nodata=None):
    data = np.asarray(data, dtype=np.float32)
    memory_file = MemoryFile()
    dataset = memory_file.open(
        driver="GTiff", height=data.shape[0], width=data.shape[1], count=1,
        dtype="float32", crs=crs,
        transform=transform or from_origin(0, data.shape[0], 1, 1), nodata=nodata,
    )
    dataset.write(data, 1)
    return memory_file, dataset


def _close(datasets):
    for memory_file, dataset in datasets:
        dataset.close()
        memory_file.close()


def _align(ndvi_values, ndre_values, *, ndvi_crs="EPSG:3035", ndre_crs="EPSG:3035",
           ndvi_transform=None, ndre_transform=None, ndre_nodata=None):
    refs = []
    try:
        mf, ndvi = _dataset(ndvi_values, crs=ndvi_crs, transform=ndvi_transform)
        refs.append((mf, ndvi))
        mf, ndre = _dataset(ndre_values, crs=ndre_crs, transform=ndre_transform, nodata=ndre_nodata)
        refs.append((mf, ndre))
        return _align_ndre_to_ndvi(ndvi, ndre)
    finally:
        _close(refs)


def test_identical_grids_do_not_resample_and_keep_metadata():
    transform = from_origin(500, 1000, 10, 10)
    values = np.full((4, 5), 0.4, dtype=np.float32)
    ndvi, ndre, ndvi_valid, ndre_valid, needed = _align(
        values, values + 0.1, ndvi_transform=transform, ndre_transform=transform,
    )
    assert not needed
    np.testing.assert_array_equal(ndvi, values)
    np.testing.assert_allclose(ndre, values + 0.1)
    assert ndvi.shape == ndre.shape == (4, 5)
    assert ndvi_valid.all() and ndre_valid.all()


def test_same_shape_shifted_transform_aligns_geographic_locations():
    ndvi_transform = from_origin(0, 4, 1, 1)
    ndre_transform = from_origin(2, 4, 1, 1)
    ndvi_values = np.full((4, 6), 0.6, dtype=np.float32)
    # Values encode geographic X at pixel centers (2.5 through 7.5).
    ndre_values = np.tile(np.arange(2.5, 8.5, 1, dtype=np.float32), (4, 1))
    _, ndre, _, valid, needed = _align(
        ndvi_values, ndre_values, ndvi_transform=ndvi_transform, ndre_transform=ndre_transform,
    )
    assert needed
    assert not valid[:, :2].any()
    np.testing.assert_allclose(ndre[:, 2:], np.tile(np.arange(2.5, 6.5), (4, 1)), atol=1e-5)
    assert ndre.shape == ndvi_values.shape


def test_different_crs_reprojects_constant_values_to_ndvi_grid():
    ndvi_transform = from_origin(0, 4000, 1000, 1000)
    ndre_transform = from_origin(0, 0.036, 0.009, 0.009)
    _, ndre, _, valid, needed = _align(
        np.full((4, 4), 0.6), np.full((4, 4), 0.35),
        ndvi_crs="EPSG:3857", ndre_crs="EPSG:4326",
        ndvi_transform=ndvi_transform, ndre_transform=ndre_transform,
    )
    assert needed and ndre.shape == (4, 4)
    assert valid.any()
    np.testing.assert_allclose(ndre[valid], 0.35, atol=1e-5)


def test_different_resolution_resamples_continuous_values():
    ndvi_transform = from_origin(500_000, 4_000_000, 2, 1)
    ndre_transform = from_origin(500_000, 4_000_000, 1, 1)
    ndre_values = np.tile(np.arange(0.5, 4.5, 1, dtype=np.float32), (4, 1))
    _, ndre, _, valid, needed = _align(
        np.full((4, 2), 0.6), ndre_values,
        ndvi_crs="EPSG:3857", ndre_crs="EPSG:3857",
        ndvi_transform=ndvi_transform, ndre_transform=ndre_transform,
    )
    assert needed and ndre.shape == (4, 2)
    assert valid.all()
    # Pin GDAL's bilinear samples for these source/destination grids; the
    # separate shifted-transform case verifies geographic pixel correspondence.
    np.testing.assert_allclose(ndre[0], [1.2142857, 2.7857143], atol=1e-5)


def test_different_nodata_masks_remain_invalid_after_alignment():
    ndvi_transform = from_origin(0, 4, 1, 1)
    ndre_values = np.full((4, 4), 0.4, dtype=np.float32)
    ndre_values[1, 1] = -9999
    _, ndre, _, valid, _ = _align(
        np.full((4, 4), 0.6), ndre_values,
        ndvi_transform=ndvi_transform, ndre_transform=ndvi_transform,
        ndre_nodata=-9999,
    )
    assert not valid[1, 1]
    assert np.isnan(ndre[1, 1])
    np.testing.assert_allclose(ndre[valid], 0.4, atol=1e-6)


@pytest.mark.parametrize("missing_label", ["ndvi", "ndre"])
def test_missing_crs_fails_explicitly(missing_label):
    refs = []
    try:
        for label in ("ndvi", "ndre"):
            mf, dataset = _dataset(np.ones((2, 2)), crs=None if label == missing_label else "EPSG:3035")
            refs.append((mf, dataset))
        with pytest.raises(ValueError, match="must declare a CRS"):
            _align_ndre_to_ndvi(refs[0][1], refs[1][1])
    finally:
        _close(refs)


def test_invalid_crs_fails_explicitly():
    refs = []
    try:
        mf, ndvi = _dataset(np.ones((2, 2)))
        refs.append((mf, ndvi))
        mf, ndre = _dataset(np.ones((2, 2)))
        refs.append((mf, ndre))

        class InvalidCRSProxy:
            crs = "not-a-real-crs"

            def __getattr__(self, name):
                return getattr(ndre, name)

        with pytest.raises(ValueError, match="invalid CRS"):
            _align_ndre_to_ndvi(ndvi, InvalidCRSProxy())
    finally:
        _close(refs)


def test_zero_area_georeferencing_fails():
    # Raster datasets with degenerate transforms are rejected before pixel combination.
    refs = []
    try:
        for transform in (from_origin(0, 2, 0, 1), from_origin(0, 2, 1, 0)):
            mf, dataset = _dataset(np.ones((2, 2)), transform=transform)
            refs.append((mf, dataset))
        with pytest.raises(ValueError, match="invalid affine transform"):
            _align_ndre_to_ndvi(refs[0][1], refs[1][1])
    finally:
        _close(refs)
