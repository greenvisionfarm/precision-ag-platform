import zipfile
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from src.services.drone_pipeline import DronePipeline
from src.utils.archive_utils import safe_extract_zip


def test_safe_extract_rejects_parent_traversal(tmp_path):
    archive_path = tmp_path / "unsafe.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("../../outside.txt", "no")

    with zipfile.ZipFile(archive_path) as archive:
        with pytest.raises(ValueError, match="Unsafe ZIP path"):
            safe_extract_zip(archive, str(tmp_path / "extract"))


def test_safe_extract_rejects_windows_traversal(tmp_path):
    archive_path = tmp_path / "unsafe_windows.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr(r"..\outside.txt", "no")

    with zipfile.ZipFile(archive_path) as archive:
        with pytest.raises(ValueError, match="Unsafe ZIP path"):
            safe_extract_zip(archive, str(tmp_path / "extract"))


def test_failed_drone_pipeline_preserves_uploaded_archive(tmp_path, monkeypatch):
    import db
    import src.services.drone_pipeline as pipeline_module

    archive_path = tmp_path / "input.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("image.tif", "synthetic")

    monkeypatch.setattr(pipeline_module, "db_connection", nullcontext)
    monkeypatch.setattr(
        db.Field,
        "get_by_id",
        lambda _: SimpleNamespace(geometry_wkt="POLYGON EMPTY"),
    )

    class FailingPipeline(DronePipeline):
        def process(self, tmpdir, field_wkt, total_fertilizer_kg):
            raise RuntimeError("synthetic processing failure")

    result = FailingPipeline().run(str(archive_path), field_id=1)

    assert result["success"] is False
    assert archive_path.exists()
