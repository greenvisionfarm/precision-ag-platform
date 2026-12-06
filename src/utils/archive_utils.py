"""Safe extraction helpers for user-provided ZIP archives."""

import os
import stat
import zipfile
from pathlib import Path, PurePosixPath


def safe_extract_zip(archive: zipfile.ZipFile, destination: str) -> None:
    """Extract ZIP members beneath destination, rejecting traversal and links."""
    root = Path(destination).resolve()
    for member in archive.infolist():
        # ZIP paths use POSIX separators, but reject Windows-style traversal too.
        normalized = member.filename.replace("\\", "/")
        relative = PurePosixPath(normalized)
        if (
            not normalized
            or relative.is_absolute()
            or any(part in {"..", ""} for part in relative.parts)
            or (relative.parts and ":" in relative.parts[0])
        ):
            raise ValueError(f"Unsafe ZIP path: {member.filename!r}")

        mode = member.external_attr >> 16
        if stat.S_ISLNK(mode):
            raise ValueError(f"Unsafe ZIP symlink: {member.filename!r}")

        target = (root / Path(*relative.parts)).resolve()
        if os.path.commonpath((str(root), str(target))) != str(root):
            raise ValueError(f"Unsafe ZIP path: {member.filename!r}")

    archive.extractall(root)
