import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from src.services.drone_processing_service import (
    DroneProcessingService,
    _assert_channel_grids_compatible,
    _calculate_spectral_index,
)
from src.services.provider_dji import DJIProvider


def _write_band(path, values, *, nodata=None, transform=None, crs="EPSG:32633"):
    values = np.asarray(values, dtype=np.float32)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=values.shape[1],
        height=values.shape[0],
        count=1,
        dtype="float32",
        nodata=nodata,
        crs=crs,
        transform=transform or from_origin(500000, 5500000, 2, 2),
    ) as dst:
        dst.write(values, 1)


def _meta(*, present, black_level=0, exposure=1, gain=1, calibrated=True):
    return {
        "BlackLevel": black_level,
        "ExposureTime": exposure,
        "SensorGain": gain,
        "SensorSunlight": 0.0,
        "DroneSensorRadiationCalibrated": calibrated,
        "_metadata_present": present,
    }


def test_missing_calibration_metadata_is_visible_and_not_marked_calibrated(
    tmp_path, monkeypatch
):
    path = tmp_path / "missing_tags.tif"
    _write_band(path, np.full((8, 8), 3201, dtype=np.float32))
    provider = DJIProvider()
    monkeypatch.setattr(provider, "extract_dji_meta", lambda _: _meta(present=[]))

    values, valid, grid, status = provider.get_normalized_band(
        str(path), factor=1, band_name="NIR", return_details=True
    )

    assert valid.all()
    assert values.shape == (8, 8)
    assert grid["width"] == grid["height"] == 8
    assert status["metadata_missing"] == [
        "BlackLevel", "ExposureTime", "SensorGain", "SensorSunlight",
        "DroneSensorRadiationCalibrated",
    ]
    assert all(status["fallback_used"].values())
    assert status["calibrated_metadata"] is True
    assert status["calibrated"] is False


def test_present_calibration_metadata_uses_values_and_reports_calibrated(
    tmp_path, monkeypatch
):
    path = tmp_path / "present_tags.tif"
    _write_band(path, np.tile(np.array([10, 18], dtype=np.float32), (8, 4)))
    provider = DJIProvider()
    metadata = _meta(
        present=[
            "BlackLevel", "ExposureTime", "SensorGain", "SensorSunlight",
            "DroneSensorRadiationCalibrated",
        ],
        black_level=10,
        exposure=2,
        gain=2,
    )
    monkeypatch.setattr(provider, "extract_dji_meta", lambda _: metadata)

    values, valid, _, status = provider.get_normalized_band(
        str(path), factor=1, band_name="NIR", return_details=True
    )

    assert valid.all()
    np.testing.assert_array_equal(values[0], [1, 2, 1, 2, 1, 2, 1, 2])
    assert not any(status["fallback_used"].values())
    assert status["calibrated"] is True


def test_nodata_remains_invalid_through_normalization_and_clipping(tmp_path, monkeypatch):
    path = tmp_path / "nodata.tif"
    values = np.full((8, 8), 12, dtype=np.float32)
    values[2, 3] = -9999
    _write_band(path, values, nodata=-9999)
    provider = DJIProvider()
    monkeypatch.setattr(
        provider,
        "extract_dji_meta",
        lambda _: _meta(present=["BlackLevel", "ExposureTime", "SensorGain"]),
    )

    normalized, valid, _, _ = provider.get_normalized_band(
        str(path), factor=1, return_details=True
    )

    assert not valid[2, 3]
    assert np.isnan(normalized[2, 3])
    np.testing.assert_array_equal(normalized[valid], 12)


def test_nan_and_infinite_dn_remain_invalid(tmp_path, monkeypatch):
    path = tmp_path / "nonfinite.tif"
    values = np.full((8, 8), 12, dtype=np.float32)
    values[0, 0] = np.nan
    values[0, 1] = np.inf
    _write_band(path, values)
    provider = DJIProvider()
    monkeypatch.setattr(
        provider,
        "extract_dji_meta",
        lambda _: _meta(present=["BlackLevel", "ExposureTime", "SensorGain"]),
    )

    normalized, valid, _, _ = provider.get_normalized_band(
        str(path), factor=1, return_details=True
    )

    assert not valid[0, 0] and not valid[0, 1]
    assert np.isnan(normalized[0, 0]) and np.isnan(normalized[0, 1])


def test_negative_and_zero_valid_dn_are_clipped_but_counted(tmp_path, monkeypatch, caplog):
    path = tmp_path / "negative_zero.tif"
    values = np.tile(np.array([-2, 0, 3, 4, 5, 6, 7, 8], dtype=np.float32), (8, 1))
    _write_band(path, values)
    provider = DJIProvider()
    monkeypatch.setattr(
        provider,
        "extract_dji_meta",
        lambda _: _meta(present=["BlackLevel", "ExposureTime", "SensorGain"]),
    )

    with caplog.at_level("INFO"):
        normalized, valid, _, _ = provider.get_normalized_band(
            str(path), factor=1, return_details=True
        )

    assert valid.all()
    np.testing.assert_array_equal(normalized[0, :3], [1, 1, 3])
    assert "clipped_px=16" in " ".join(record.message for record in caplog.records)


def test_zero_calibration_denominator_invalidates_band_output(tmp_path, monkeypatch):
    path = tmp_path / "zero_exposure.tif"
    _write_band(path, np.full((8, 8), 20, dtype=np.float32))
    provider = DJIProvider()
    metadata = _meta(
        present=[
            "BlackLevel", "ExposureTime", "SensorGain", "SensorSunlight",
            "DroneSensorRadiationCalibrated",
        ],
        exposure=0,
    )
    monkeypatch.setattr(provider, "extract_dji_meta", lambda _: metadata)

    values, valid, _, status = provider.get_normalized_band(
        str(path), factor=1, return_details=True
    )

    assert not valid.any()
    assert np.isnan(values).all()
    assert status["calibration_values_valid"] is False
    assert status["calibrated"] is False


def test_invalid_pixels_are_excluded_from_spectral_index():
    nir = np.array([[0.5, np.nan], [0.4, 0.2]])
    red = np.array([[0.3, 0.2], [np.nan, 0.2]])
    nir_valid = np.array([[True, False], [True, True]])
    red_valid = np.array([[True, True], [False, True]])

    ndvi = _calculate_spectral_index(nir, red, nir_valid, red_valid)

    expected_ndvi = (0.5 - 0.3) / (0.5 + 0.3 + 1e-10)
    assert ndvi[0, 0] == pytest.approx(expected_ndvi)
    assert np.isnan(ndvi[0, 1])
    assert np.isnan(ndvi[1, 0])
    assert np.isfinite(ndvi[1, 1])


@pytest.mark.parametrize("change", ["transform", "dimensions", "crs"])
def test_channel_geometry_mismatch_is_rejected(change):
    base = {
        "crs": "EPSG:32633",
        "width": 8,
        "height": 8,
        "transform": tuple(from_origin(0, 16, 2, 2))[:6],
        "resolution": (2, 2),
        "bounds": (0, 0, 16, 16),
    }
    shifted = dict(base)
    if change == "transform":
        shifted.update(
            transform=tuple(from_origin(2, 16, 2, 2))[:6],
            bounds=(2, 0, 18, 16),
        )
    elif change == "dimensions":
        shifted.update(width=7, bounds=(0, 0, 14, 16))
    else:
        shifted["crs"] = "EPSG:4326"

    with pytest.raises(ValueError, match="grid does not match"):
        _assert_channel_grids_compatible({"NIR": base, "RED": shifted})


def test_process_directory_exposes_status_and_excludes_cross_channel_invalid_pixels():
    grid = {
        "crs": "EPSG:32633",
        "width": 2,
        "height": 2,
        "transform": tuple(from_origin(500000, 5500000, 2, 2))[:6],
        "resolution": (2, 2),
        "bounds": (500000, 5499996, 500004, 5500000),
    }
    status = {
        "metadata_present": [],
        "metadata_missing": ["BlackLevel"],
        "fallback_used": {"BlackLevel": True},
        "calibrated_metadata": False,
        "calibrated": False,
    }

    class FakeProvider:
        @staticmethod
        def group_files_by_prefix(_):
            return {"frame": {"NIR": "nir.tif", "RED": "red.tif"}}

        @staticmethod
        def extract_dji_meta(_):
            return {"lat": 48.0, "lon": 18.0, "alt": 100.0}

        @staticmethod
        def get_normalized_band(path, **_):
            nir = path == "nir.tif"
            array = np.full((2, 2), 0.6 if nir else 0.3)
            valid = np.ones((2, 2), dtype=bool)
            if not nir:
                array[0, 0] = 0.0
                valid[0, 0] = False
            return array, valid, grid, status

    service = DroneProcessingService()
    service.provider = FakeProvider()

    points = service.process_directory("unused")

    assert len(points) == 1
    assert points[0].ndvi == pytest.approx((0.6 - 0.3) / (0.6 + 0.3 + 1e-10))
    assert points[0].radiometry_status["NIR"]["calibrated"] is False
    assert points[0].radiometry_status["NIR"]["metadata_missing"] == ["BlackLevel"]


def test_process_directory_drops_frame_with_channel_grid_mismatch(caplog):
    base_grid = {
        "crs": "EPSG:32633",
        "width": 2,
        "height": 2,
        "transform": tuple(from_origin(500000, 5500000, 2, 2))[:6],
        "resolution": (2, 2),
        "bounds": (500000, 5499996, 500004, 5500000),
    }
    shifted_grid = {
        **base_grid,
        "transform": tuple(from_origin(500002, 5500000, 2, 2))[:6],
        "bounds": (500002, 5499996, 500006, 5500000),
    }

    class FakeProvider:
        @staticmethod
        def group_files_by_prefix(_):
            return {"frame": {"NIR": "nir.tif", "RED": "red.tif"}}

        @staticmethod
        def extract_dji_meta(_):
            return {"lat": 48.0, "lon": 18.0, "alt": 100.0}

        @staticmethod
        def get_normalized_band(path, **_):
            grid = base_grid if path == "nir.tif" else shifted_grid
            return np.full((2, 2), 0.6), np.ones((2, 2), dtype=bool), grid, {}

    service = DroneProcessingService()
    service.provider = FakeProvider()

    with caplog.at_level("ERROR"):
        points = service.process_directory("unused")

    assert points == []
    assert any("grid does not match" in record.message for record in caplog.records)


def test_decimation_preserves_effective_dimensions_and_transform(tmp_path):
    path = tmp_path / "odd_dimensions.tif"
    _write_band(
        path,
        np.ones((17, 19), dtype=np.float32),
        transform=from_origin(100, 200, 1, 1),
    )

    values, details = DJIProvider().read_bands_decimated(
        str(path), factor=8, return_details=True
    )

    assert values.shape == (2, 2)
    assert details["grid"]["width"] == 2
    assert details["grid"]["height"] == 2
    assert details["grid"]["transform"] == pytest.approx((9.5, 0, 100, 0, -8.5, 200))
    assert details["grid"]["bounds"] == pytest.approx((100, 183, 119, 200))


def test_metadata_tag_presence_is_separate_from_extractor_defaults(tmp_path):
    path = tmp_path / "metadata.bin"
    path.write_bytes(
        b'GpsLatitude="48" GpsLongitude="18" BlackLevel="3200" '
        b'ExposureTime="0.005" SensorGain="invalid"'
    )

    metadata = DJIProvider.extract_dji_meta(str(path))

    assert metadata["BlackLevel"] == 3200
    assert metadata["SensorGain"] == 1.0
    assert metadata["_metadata_present"] == ["BlackLevel", "ExposureTime"]
