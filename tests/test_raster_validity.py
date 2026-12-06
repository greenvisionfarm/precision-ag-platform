import numpy as np
import pyproj
import rasterio
from rasterio.transform import from_origin
from shapely import wkt
from shapely.geometry import Point, box
from shapely.ops import transform as transform_geometry

from src.services.raster_service import process_ndvi_zones


def test_invalid_pixels_are_not_filled_by_zone_morphology(tmp_path):
    raster_path = tmp_path / "masked_ndvi.tif"
    transform = from_origin(5_000_000, 3_000_100, 1, 1)
    values = np.full((100, 100), 0.3, dtype=np.float32)
    values[:, 50:] = 0.8
    valid = np.ones(values.shape, dtype=np.uint8) * 255
    valid[:, 48:52] = 0
    with rasterio.open(
        raster_path,
        "w",
        driver="GTiff",
        width=100,
        height=100,
        count=1,
        dtype="float32",
        crs="EPSG:3035",
        transform=transform,
    ) as dataset:
        dataset.write(values, 1)
        dataset.write_mask(valid)

    to_4326 = pyproj.Transformer.from_crs(
        "EPSG:3035", "EPSG:4326", always_xy=True
    ).transform
    field_wgs84 = transform_geometry(
        to_4326, box(5_000_000, 3_000_000, 5_000_100, 3_000_100)
    )
    zones = process_ndvi_zones(str(raster_path), field_wgs84.wkt, num_zones=3)
    to_3035 = pyproj.Transformer.from_crs(
        "EPSG:4326", "EPSG:3035", always_xy=True
    ).transform
    invalid_centers = [
        (5_000_048.5 + column, 3_000_099.5 - row)
        for column in range(4)
        for row in range(100)
    ]

    assert zones
    for zone in zones:
        geometry = transform_geometry(to_3035, wkt.loads(zone["geometry_wkt"]))
        assert not any(
            geometry.covers(Point(*point)) for point in invalid_centers
        )
