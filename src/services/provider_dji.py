import os
import logging
import rasterio
import numpy as np
from rasterio.enums import Resampling
from rasterio.transform import Affine
from typing import Dict, Any, List, Optional

from dji_drone_meta import DJIMetadataExtractor

logger = logging.getLogger(__name__)

class DJIProvider:
    """Провайдер для работы со снимками DJI (Mavic 3M и другие мультиспектральные модели)."""
    
    @staticmethod
    def extract_dji_meta(image_path: str) -> Dict[str, Any]:
        """
        Использует внешнюю библиотеку dji-drone-meta для извлечения метаданных DJI.
        """
        # Преобразуем ключи из библиотеки в формат, ожидаемый приложением, если нужно.
        # В данном случае библиотека возвращает: black_level, sensor_gain, exposure_time.
        # Приложение ожидало: BlackLevel, SensorGain, ExposureTime.
        raw_meta = DJIMetadataExtractor.extract(image_path)

        return {
            "lat": raw_meta["lat"],
            "lon": raw_meta["lon"],
            "alt": raw_meta["alt"],
            "BlackLevel": raw_meta["black_level"],
            "ExposureTime": raw_meta["exposure_time"],
            "SensorGain": raw_meta["sensor_gain"],
            "SensorSunlight": raw_meta["sensor_sunlight"],
            "DroneSensorRadiationCalibrated": raw_meta["calibrated"],
            "_metadata_present": raw_meta.get("_metadata_present", []),
        }

    def group_files_by_prefix(self, dir_path: str) -> Dict[str, Dict[str, str]]:
        """
        Группирует файлы DJI по префиксу и каналу.
        Поддерживает форматы: DJI_0001_MS_NIR.TIF, DJI_..._RED.TIF и др.
        Пропускает превью _D.JPG — они не содержат мультиспектральных данных.
        """
        file_groups = {}
        channel_map = {
            'NIR': 'NIR',
            'R': 'RED', 'RED': 'RED',
            'RE': 'RE', 'REG': 'RE',
            'G': 'GRN', 'GRN': 'GRN'
        }

        for root, _, files in os.walk(dir_path):
            for file in files:
                if not file.lower().endswith(('.tif', '.tiff', '.jpg')):
                    continue

                base_name = file.rsplit('.', 1)[0]

                if base_name.upper().endswith('_D'):
                    continue

                found_channel = None
                for suffix, internal_key in channel_map.items():
                    if base_name.upper().endswith(f'_{suffix}'):
                        prefix = base_name[:-(len(suffix) + 1)]
                        found_channel = internal_key
                        break

                if found_channel:
                    if prefix not in file_groups:
                        file_groups[prefix] = {}
                    file_groups[prefix][found_channel] = os.path.join(root, file)
                else:
                    if base_name not in file_groups:
                        file_groups[base_name] = {}
                    file_groups[base_name]['MAIN'] = os.path.join(root, file)

        return file_groups

    def read_bands_decimated(
        self,
        path: str,
        factor: int = 8,
        band_name: str = "UNKNOWN",
        flight_id: str = "-",
        return_details: bool = False,
    ):
        """Читает канал в низком разрешении для экономии памяти."""
        if factor <= 0:
            raise ValueError("Decimation factor must be positive")
        with rasterio.open(path) as src:
            out_height, out_width = src.height // factor, src.width // factor
            if out_height <= 0 or out_width <= 0:
                raise ValueError(
                    f"Raster {path!r} is too small for decimation factor {factor}: "
                    f"{src.width}x{src.height}"
                )
            arr = src.read(1, out_shape=(out_height, out_width)).astype(float)
            valid = src.read_masks(
                1,
                out_shape=(out_height, out_width),
                resampling=Resampling.nearest,
            ) > 0
            valid &= np.isfinite(arr)
            nodata = src.nodata
            if nodata is not None:
                valid &= ~np.isnan(arr) if np.isnan(nodata) else (arr != nodata)
            scale_x = src.width / out_width if out_width else float("nan")
            scale_y = src.height / out_height if out_height else float("nan")
            decimated_transform = src.transform * Affine.scale(scale_x, scale_y)
            decimated_resolution = (
                float(np.hypot(decimated_transform.a, decimated_transform.d)),
                float(np.hypot(decimated_transform.b, decimated_transform.e)),
            )
            decimated_bounds = tuple(rasterio.transform.array_bounds(
                out_height, out_width, decimated_transform
            ))
            arr_min = float(np.nanmin(arr)) if arr.size > 0 else 0.0
            arr_max = float(np.nanmax(arr)) if arr.size > 0 else 0.0
            logger.info(
                "[DIAG][BANDS] flight_id=%s stage=decimation file=%s band=%s factor=%d "
                "source_dimensions=%dx%d source_transform=%s source_res=%s "
                "decimated_dimensions=%dx%d decimated_transform=%s decimated_res=%s "
                "dtype=%s crs=%s nodata=%s valid_px=%d invalid_px=%d raw_min=%.4f raw_max=%.4f",
                flight_id,
                os.path.basename(path),
                band_name,
                factor,
                src.width,
                src.height,
                tuple(src.transform)[:6],
                src.res,
                out_width,
                out_height,
                tuple(decimated_transform)[:6],
                decimated_resolution,
                src.dtypes[0] if src.dtypes else "unknown",
                src.crs.to_string() if src.crs else None,
                src.nodata,
                int(np.count_nonzero(valid)),
                int(valid.size - np.count_nonzero(valid)),
                arr_min,
                arr_max,
            )
            details = {
                "valid_mask": valid,
                "grid": {
                    "crs": src.crs.to_string() if src.crs else None,
                    "width": out_width,
                    "height": out_height,
                    "transform": tuple(decimated_transform)[:6],
                    "resolution": decimated_resolution,
                    "bounds": decimated_bounds,
                },
            }
            return (arr, details) if return_details else arr

    def get_normalized_band(
        self,
        path: str,
        factor: int = 8,
        band_name: str = "UNKNOWN",
        flight_id: str = "-",
        return_details: bool = False,
    ):
        """
        Читает канал и нормализует его по метаданным DJI (Reflectance).
        Формула: (DN - BlackLevel) / (Exposure * Gain)
        """
        meta = self.extract_dji_meta(path)
        metadata_tags = (
            "BlackLevel", "ExposureTime", "SensorGain", "SensorSunlight",
            "DroneSensorRadiationCalibrated",
        )
        present_keys = set(meta.get("_metadata_present", ()))
        missing_keys = [key for key in metadata_tags if key not in present_keys]
        if missing_keys:
            logger.warning(
                "[DIAG][RADIOMETRY] flight_id=%s stage=metadata_presence file=%s band=%s present=%s missing=%s",
                flight_id,
                os.path.basename(path),
                band_name,
                sorted(present_keys),
                missing_keys,
            )

        black_level = meta.get('BlackLevel', 3200)
        exposure = meta.get('ExposureTime', 1.0)
        gain = meta.get('SensorGain', 1.0)
        sunlight = meta.get('SensorSunlight')
        calibrated = meta.get('DroneSensorRadiationCalibrated')
        calibration_inputs = ("BlackLevel", "ExposureTime", "SensorGain")
        fallback_used = {key: key not in present_keys for key in calibration_inputs}
        try:
            black_level = float(black_level)
            exposure = float(exposure)
            gain = float(gain)
            calibration_values_valid = (
                np.isfinite(black_level)
                and np.isfinite(exposure)
                and np.isfinite(gain)
                and exposure * gain > 0
            )
        except (TypeError, ValueError, OverflowError):
            calibration_values_valid = False

        raw_data, read_details = self.read_bands_decimated(
            path, factor, band_name=band_name, flight_id=flight_id, return_details=True
        )
        valid_mask = read_details["valid_mask"]
        if not calibration_values_valid:
            logger.error(
                "[DIAG][RADIOMETRY] flight_id=%s file=%s band=%s invalid_calibration_values",
                flight_id,
                os.path.basename(path),
                band_name,
            )
            valid_mask = np.zeros(raw_data.shape, dtype=bool)
        valid_raw = raw_data[valid_mask]
        raw_p = (
            np.percentile(valid_raw, [1, 50, 99])
            if valid_raw.size > 0
            else [0.0, 0.0, 0.0]
        )

        # Нормализация
        normalized = np.full(raw_data.shape, np.nan, dtype=float)
        with np.errstate(divide="ignore", invalid="ignore"):
            normalized[valid_mask] = (
                raw_data[valid_mask] - black_level
            ) / (exposure * gain)
        finite_normalized = np.isfinite(normalized)
        norm_valid = valid_mask & finite_normalized
        # Preserve the existing lower bound for valid values only.
        result = np.full(raw_data.shape, np.nan, dtype=float)
        result[norm_valid] = np.maximum(normalized[norm_valid], 1.0)
        norm_p = (
            np.percentile(result[norm_valid], [1, 50, 99])
            if np.any(norm_valid)
            else [0.0, 0.0, 0.0]
        )
        clipped_px = int(np.count_nonzero(norm_valid & (normalized < 1.0)))
        invalid_px = int(valid_mask.size - np.count_nonzero(norm_valid))
        calibrated_metadata = meta.get("DroneSensorRadiationCalibrated")
        calibrated = (
            calibrated_metadata is True
            and not missing_keys
            and not any(fallback_used.values())
            and calibration_values_valid
        )
        radiometry_status = {
            "metadata_present": sorted(present_keys),
            "metadata_missing": missing_keys,
            "fallback_used": fallback_used,
            "calibrated_metadata": calibrated_metadata,
            "calibration_values_valid": calibration_values_valid,
            "calibrated": calibrated,
        }

        logger.info(
            "[DIAG][RADIOMETRY] flight_id=%s stage=radiometry file=%s band=%s "
            "metadata_present=%s black_level_used=%s exposure_time_used=%s gain_used=%s "
            "fallback_used=%s sunlight=%s calibration_values_valid=%s "
            "calibrated_metadata=%s calibrated_result=%s "
            "clipped_px=%d invalid_px=%d "
            "valid_DN_min_max=(%.2f, %.2f) raw_DN_p01_p50_p99=[%.2f, %.2f, %.2f] "
            "normalized_p01_p50_p99=[%.4f, %.4f, %.4f]",
            flight_id,
            os.path.basename(path),
            band_name,
            sorted(present_keys),
            black_level,
            exposure,
            gain,
            fallback_used,
            sunlight,
            calibration_values_valid,
            calibrated_metadata,
            calibrated,
            clipped_px,
            invalid_px,
            float(np.min(valid_raw)) if valid_raw.size > 0 else float("nan"),
            float(np.max(valid_raw)) if valid_raw.size > 0 else float("nan"),
            raw_p[0], raw_p[1], raw_p[2],
            norm_p[0], norm_p[1], norm_p[2],
        )
        if return_details:
            return result, norm_valid, read_details["grid"], radiometry_status
        return result

    @staticmethod
    def parse_ppk_timestamps(mrk_path: str) -> List[Dict[str, Any]]:
        """
        Парсит файл .MRK (DJI Timestamp) с PPK-скорректированными координатами.

        Формат строк (табуляция-разделённые):
        1. shot_number
        2. gps_time (секунды недели)
        3. receiver_info [week]
        4. satellites_north
        5. satellites_east
        6. vdop
        7. lat,Lat
        8. lon,Lon
        9. ellh,Ellh
        10. sigma_north, sigma_east, sigma_up
        11. quality (Q=Fixed, F=Float)

        Возвращает список словарей с ключами: shot, lat, lon, alt, sigma_n, sigma_e, sigma_u, quality
        """
        results = []
        try:
            with open(mrk_path, 'r') as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    parts = line.split('\t')
                    if len(parts) < 11:
                        continue

                    shot = int(parts[0])

                    lat = lon = alt = None
                    sigma_n = sigma_e = sigma_u = 0.0
                    quality = ''

                    for p in parts[1:]:
                        p = p.strip()
                        if p.endswith(',Lat'):
                            lat = float(p[:-4])
                        elif p.endswith(',Lon'):
                            lon = float(p[:-4])
                        elif p.endswith(',Ellh'):
                            alt = float(p[:-5])
                        elif ',' in p and p[0].isdigit():
                            sigmas = p.split(',')
                            if len(sigmas) == 3:
                                try:
                                    sigma_n = float(sigmas[0])
                                    sigma_e = float(sigmas[1])
                                    sigma_u = float(sigmas[2])
                                except ValueError:
                                    pass
                        elif p.endswith(',Q') or p.endswith(',F'):
                            quality = p[-1]

                    if lat is not None and lon is not None:
                        results.append({
                            'shot': shot,
                            'lat': lat,
                            'lon': lon,
                            'alt': alt or 0.0,
                            'sigma_n': sigma_n,
                            'sigma_e': sigma_e,
                            'sigma_u': sigma_u,
                            'quality': quality
                        })
        except Exception as e:
            logger.warning(f"Ошибка парсинга .MRK файла: {e}")

        return results

    @staticmethod
    def find_mrk_file(dir_path: str) -> Optional[str]:
        """Ищет файл .MRK (DJI Timestamp) в директории."""
        for root, _, files in os.walk(dir_path):
            for f in files:
                if f.lower().endswith('.mrk'):
                    return os.path.join(root, f)
        return None
