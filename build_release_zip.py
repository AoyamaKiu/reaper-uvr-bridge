"""Build clean release archive dist/reaper-uvr-bridge-release.zip."""

from __future__ import annotations

import os
from pathlib import Path
import zipfile

BASE_DIR = Path(__file__).resolve().parent
DIST_DIR = BASE_DIR / "dist"
ZIP_PATH = DIST_DIR / "reaper-uvr-bridge-release.zip"

EXCLUDED_DIRS = {
    ".venv",
    "venv",
    "models",
    "dist",
    "build",
    "__pycache__",
    ".git",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
}

EXCLUDED_FILES = {
    "config.json",
    "presets.json",
    ".ds_store",
    "thumbs.db",
}

EXCLUDED_EXTENSIONS = {
    ".pyc",
    ".pyo",
    ".pyd",
    ".onnx",
    ".pth",
    ".ckpt",
    ".th",
    ".wav",
    ".reapeaks",
    ".log",
    ".tmp",
    ".zip",
    ".spec",
    ".exe",
}


def should_exclude_file(path: Path) -> bool:
    """Return True when file must not be included in release zip."""
    name_lower = path.name.lower()
    if name_lower in EXCLUDED_FILES:
        return True
    if path.suffix.lower() in EXCLUDED_EXTENSIONS:
        return True
    return False


def build_zip() -> Path:
    """Create dist/reaper-uvr-bridge-release.zip containing only clean release files."""
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    archived_files: list[str] = []

    with zipfile.ZipFile(ZIP_PATH, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for dirpath, dirnames, filenames in os.walk(BASE_DIR):
            dirnames[:] = sorted(
                d for d in dirnames if d.lower() not in EXCLUDED_DIRS
            )
            for fname in sorted(filenames):
                full_path = Path(dirpath) / fname
                if should_exclude_file(full_path):
                    continue
                rel_path = full_path.relative_to(BASE_DIR)
                arcname = Path("reaper-uvr-bridge") / rel_path
                zf.write(full_path, arcname.as_posix())
                archived_files.append(arcname.as_posix())

    size_kb = ZIP_PATH.stat().st_size / 1024.0
    print(f"已生成分发压缩包: {ZIP_PATH} ({size_kb:.1f} KB, 共 {len(archived_files)} 个文件)")
    for item in archived_files:
        print(f"  + {item}")
    return ZIP_PATH


if __name__ == "__main__":
    build_zip()
