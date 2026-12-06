
import rasterio
import numpy as np
import pandas as pd
import logging
import os
import pyproj
from rasterio.warp import Resampling, reproject

logging.basicConfig(level=logging.INFO, format='%(levelname)s: %(message)s')
logger = logging.getLogger(__name__)


def _validate_and_read_raster(dataset, label, data=None):
    if dataset.crs is None:
        raise ValueError(f"{label} raster must declare a CRS")
    try:
        crs = pyproj.CRS.from_user_input(dataset.crs)
    except Exception as exc:
        raise ValueError(f"{label} raster has an invalid CRS: {dataset.crs!r}") from exc

    if dataset.width <= 0 or dataset.height <= 0:
        raise ValueError(f"{label} raster must have positive dimensions")
    transform = dataset.transform
    transform_values = tuple(transform)[:6]
    determinant = transform.a * transform.e - transform.b * transform.d
    if not np.all(np.isfinite(transform_values)) or determinant == 0:
        raise ValueError(f"{label} raster has an invalid affine transform")

    resolution = dataset.res
    bounds = tuple(dataset.bounds)
    if (
        not np.all(np.isfinite(resolution))
        or min(resolution) <= 0
        or not np.all(np.isfinite(bounds))
    ):
        raise ValueError(f"{label} raster has invalid resolution or bounds")

    if data is None:
        data = dataset.read(1)
    data = data.astype(np.float32, copy=False)
    valid = (dataset.read_masks(1) > 0) & np.isfinite(data)
    nodata = dataset.nodata
    if nodata is not None and not np.isnan(nodata):
        valid &= data != nodata

    logger.info(
        "[DIAG][ALIGNMENT] stage=before raster=%s crs=%s dimensions=%dx%d "
        "resolution=%s transform=%s bounds=%s nodata=%s valid_px=%d",
        label, crs.to_string(), dataset.width, dataset.height, resolution,
        transform_values, bounds, nodata, int(np.count_nonzero(valid)),
    )
    return crs, data, valid


def _same_grid(reference, source, reference_crs, source_crs):
    return (
        reference_crs.equals(source_crs)
        and reference.width == source.width
        and reference.height == source.height
        and reference.transform == source.transform
        and np.allclose(reference.res, source.res, rtol=0, atol=1e-9)
        and np.allclose(reference.bounds, source.bounds, rtol=0, atol=1e-6)
    )


def _align_ndre_to_ndvi(ndvi_dataset, ndre_dataset, ndvi_source=None, ndre_source=None):
    """Read both rasters and align NDRE onto the NDVI grid when needed."""
    ndvi_crs, ndvi, ndvi_valid = _validate_and_read_raster(ndvi_dataset, "NDVI", ndvi_source)
    ndre_crs, ndre, ndre_valid = _validate_and_read_raster(ndre_dataset, "NDRE", ndre_source)

    alignment_needed = not _same_grid(ndvi_dataset, ndre_dataset, ndvi_crs, ndre_crs)
    if alignment_needed:
        source_with_nodata = np.where(ndre_valid, ndre, np.nan).astype(np.float32)
        ndre_aligned = np.full(ndvi.shape, np.nan, dtype=np.float32)
        reproject(
            source=source_with_nodata,
            destination=ndre_aligned,
            src_transform=ndre_dataset.transform,
            src_crs=ndre_crs,
            src_nodata=np.nan,
            dst_transform=ndvi_dataset.transform,
            dst_crs=ndvi_crs,
            dst_nodata=np.nan,
            resampling=Resampling.bilinear,
            init_dest_nodata=True,
        )

        source_valid = ndre_valid.astype(np.uint8)
        ndre_valid_aligned = np.zeros(ndvi.shape, dtype=np.uint8)
        reproject(
            source=source_valid,
            destination=ndre_valid_aligned,
            src_transform=ndre_dataset.transform,
            src_crs=ndre_crs,
            dst_transform=ndvi_dataset.transform,
            dst_crs=ndvi_crs,
            resampling=Resampling.nearest,
            init_dest_nodata=True,
        )
        ndre_valid_aligned = (ndre_valid_aligned > 0) & np.isfinite(ndre_aligned)
        ndre_aligned[~ndre_valid_aligned] = np.nan
        method = "bilinear_values+nearest_valid_mask"
    else:
        ndre_aligned = ndre.copy()
        ndre_valid_aligned = ndre_valid.copy()
        ndre_aligned[~ndre_valid_aligned] = np.nan
        method = "none"

    if ndvi.shape != ndre_aligned.shape or ndvi_valid.shape != ndre_valid_aligned.shape:
        raise RuntimeError("Aligned NDVI and NDRE arrays do not have identical shapes")

    # These are the exact grid parameters passed as the reproject destination.
    # NDRE is an in-memory array after warping; its spatial metadata is the
    # destination grid supplied to reproject, which must be the NDVI grid.
    if ndre_aligned.shape != (ndvi_dataset.height, ndvi_dataset.width):
        raise RuntimeError("Aligned NDRE dimensions do not match the NDVI reference grid")
    # CRS, transform, dimensions and extent are passed directly from the
    # validated NDVI dataset to both reproject calls above.

    logger.info(
        "[DIAG][ALIGNMENT] stage=after alignment_necessary=%s method=%s reference=NDVI",
        alignment_needed, method,
    )
    for label, valid, nodata in (
        ("NDVI_reference", ndvi_valid, ndvi_dataset.nodata),
        ("NDRE_aligned", ndre_valid_aligned, np.nan),
    ):
        logger.info(
            "[DIAG][ALIGNMENT] stage=after raster=%s crs=%s dimensions=%dx%d "
            "resolution=%s transform=%s bounds=%s nodata=%s valid_px=%d",
            label, ndvi_crs.to_string(), ndvi_dataset.width, ndvi_dataset.height,
            ndvi_dataset.res, tuple(ndvi_dataset.transform)[:6],
            tuple(ndvi_dataset.bounds), nodata, int(np.count_nonzero(valid)),
        )

    return ndvi, ndre_aligned, ndvi_valid, ndre_valid_aligned, alignment_needed

class VRAMapper:
    def __init__(self, ndvi_path, ndre_path):
        self.ndvi_path = ndvi_path
        self.ndre_path = ndre_path

    def generate_vra(self, target_avg_rate_kg_ha=200, output_path="vra_map.tif"):
        logger.info(f"Loading indices...")
        with rasterio.open(self.ndvi_path) as s_ndvi, rasterio.open(self.ndre_path) as s_ndre:
            ndvi_source = s_ndvi.read(1)
            ndre_source = s_ndre.read(1)
            profile = s_ndvi.profile
            res_x, res_y = s_ndvi.res

            ndvi, ndre, ndvi_valid, ndre_valid, _ = _align_ndre_to_ndvi(
                s_ndvi, s_ndre, ndvi_source, ndre_source
            )

        # 1. Composite Health Index (70/30)
        # Filter out invalid values and non-field areas (NDVI < 0.2)
        mask = ndvi_valid & ndre_valid & (ndvi > 0.2) & (ndvi <= 1.0)
        chi = 0.7 * ndvi + 0.3 * ndre
        
        valid_chi = chi[mask]
        if len(valid_chi) == 0:
            logger.error("No valid vegetation detected!")
            return

        # 2. Define Zones based on percentiles
        p20 = np.percentile(valid_chi, 20)
        p50 = np.percentile(valid_chi, 50)
        p80 = np.percentile(valid_chi, 80)
        
        logger.info(f"Zones thresholds (CHI): P20={p20:.2f}, P50={p50:.2f}, P80={p80:.2f}")

        # Zone logic: 1-Low, 2-MidLow, 3-MidHigh, 4-High
        zones = np.zeros_like(chi, dtype=np.uint8)
        zones[mask & (chi <= p20)] = 1
        zones[mask & (chi > p20) & (chi <= p50)] = 2
        zones[mask & (chi > p50) & (chi <= p80)] = 3
        zones[mask & (chi > p80)] = 4

        # 3. Initial Multipliers (Compensatory Strategy)
        multipliers = {
            1: 1.2, # Poor areas get more
            2: 1.0, # Base
            3: 0.9, # Maintenance
            4: 0.8, # Saving
            0: 0.0  # Non-field
        }

        # 4. Mass Balance Calculation
        pixel_area_m2 = abs(res_x * res_y)
        pixel_area_ha = pixel_area_m2 / 10000.0
        field_area_ha = np.sum(mask) * pixel_area_ha
        
        target_total_mass_kg = target_avg_rate_kg_ha * field_area_ha
        
        # Calculate uncorrected total mass with base multipliers
        raw_total_mass = 0
        zone_areas_ha = {}
        for z in range(1, 5):
            count = np.sum(zones == z)
            area_ha = count * pixel_area_ha
            zone_areas_ha[z] = area_ha
            raw_total_mass += area_ha * multipliers[z] * target_avg_rate_kg_ha

        # Correction factor to match exact target mass
        correction_factor = target_total_mass_kg / raw_total_mass
        final_rates = {z: multipliers[z] * target_avg_rate_kg_ha * correction_factor for z in range(1, 5)}
        final_rates[0] = 0.0

        logger.info(f"Field Area: {field_area_ha:.2f} ha")
        logger.info(f"Target Total Mass: {target_total_mass_kg:.1f} kg")
        
        print("\n=== VRA ZONE SUMMARY ===")
        print(f"{'Zone':<10} | {'Area (ha)':<10} | {'Rate (kg/ha)':<15} | {'Multiplier'}")
        print("-" * 55)
        for z in range(1, 5):
            print(f"Zone {z:<5} | {zone_areas_ha[z]:<10.2f} | {final_rates[z]:<15.1f} | {multipliers[z]:.2f}x")

        # 5. Create VRA Map
        vra_map = np.zeros_like(zones, dtype=np.float32)
        for z, rate in final_rates.items():
            vra_map[zones == z] = rate

        # 6. Safety Check: Total Mass Verification
        actual_total_mass = np.sum(vra_map) * pixel_area_ha
        error_pct = abs(actual_total_mass - target_total_mass_kg) / target_total_mass_kg * 100
        
        print(f"\nMass Balance Check: {actual_total_mass:.1f} kg (Error: {error_pct:.4f}%)")

        # Save to GeoTIFF
        profile.update(dtype=rasterio.float32, count=1, nodata=0)
        with rasterio.open(output_path, 'w', **profile) as dst:
            dst.write(vra_map, 1)
        
        logger.info(f"VRA Map saved to {output_path}")

if __name__ == "__main__":
    mapper = VRAMapper("ndvi_final_corrected.tif", "ndre_final_corrected.tif")
    mapper.generate_vra(target_avg_rate_kg_ha=200, output_path="vra_prescription_200kg.tif")
