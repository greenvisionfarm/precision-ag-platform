from types import SimpleNamespace

from src.services.fast_drone_pipeline import FastDronePipeline
from src.services.orthomosaic_pipeline import OrthomosaicPipeline


class _FakeDroneService:
    def __init__(self):
        self.rate_calls = []

    def process_directory(self, _):
        return [SimpleNamespace(ndvi=0.5)]

    def create_grid_and_zone(self, *_):
        return [{"name": "zone"}]

    def calculate_vra_rates(self, zones, target_mass):
        self.rate_calls.append(target_mass)
        return zones


def test_fast_pipeline_honors_explicit_zero_mass_target(tmp_path, monkeypatch):
    fake = _FakeDroneService()
    monkeypatch.setattr(
        "src.services.fast_drone_pipeline.DroneProcessingService", lambda: fake
    )

    result = FastDronePipeline().process(str(tmp_path), "field", 0.0)

    assert result["zones"] == [{"name": "zone"}]
    assert fake.rate_calls == [0.0]


def test_orthomosaic_pipeline_honors_explicit_zero_mass_target(tmp_path, monkeypatch):
    fake = _FakeDroneService()
    monkeypatch.setattr(
        "src.services.orthomosaic_pipeline.DroneProcessingService", lambda: fake
    )
    monkeypatch.setattr(
        "src.services.orthomosaic_pipeline.OrthomosaicService",
        lambda: SimpleNamespace(
            process_directory=lambda *_: SimpleNamespace(success=True, error=None)
        ),
    )

    result = OrthomosaicPipeline().process(str(tmp_path), "field", 0.0)

    assert result["zones"] == [{"name": "zone"}]
    assert fake.rate_calls == [0.0]
