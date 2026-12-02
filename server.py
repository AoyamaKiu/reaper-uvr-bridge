"""REAPER-UVR5 Bridge local inference server (v2.3).

Provides HTTP endpoints (/health, /config, /models, /presets, /unload, /separate,
/separate/async, /jobs/{job_id}) for REAPER Lua scripts and UVR_Config_Tool,
featuring duplicate-instance detection, exclusive-bind port fallback on Windows,
atomic status/config/preset persistence, local-only separation guardrail,
UVR5 subdirectory model reuse, 8GB VRAM protection, and an in-project
SourceCacheStore for source-file dedup caching (no glue files, zero C: usage).
"""

from __future__ import annotations

import asyncio
import atexit
from collections import deque
from contextlib import asynccontextmanager
import gc
import hashlib
from importlib import resources as importlib_resources
import io
import json
import logging
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Optional
import urllib.error
import urllib.request
import uuid

from pydantic import BaseModel, Field, ValidationError
import uvicorn

try:
    from fastapi import FastAPI, HTTPException

    USING_FASTAPI = True
except ImportError:
    USING_FASTAPI = False
    from starlette.applications import Starlette
    from starlette.exceptions import HTTPException as StarletteHTTPException
    from starlette.requests import Request
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    class HTTPException(StarletteHTTPException):
        """Compatible HTTPException wrapper when FastAPI is not installed."""


SERVICE_NAME = "reaper-uvr-bridge"
API_VERSION = "2.3"
BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
CONFIG_EXAMPLE_PATH = BASE_DIR / "config.example.json"
PRESETS_PATH = BASE_DIR / "presets.json"

DEFAULT_CONFIG: dict[str, Any] = {
    "model_file_dir": "./models",
    "default_model": "",
    "default_single_stem": "",
    "default_mute_original": False,
    "host": "127.0.0.1",
    "start_port": 18700,
    "max_port": 18800,
    "output_format": "WAV",
    "preload_on_startup": False,
}

# Built-in UVR5 model knowledge base for stem inference & dynamic preset generation.
KNOWN_MODEL_SPECS: dict[str, dict[str, Any]] = {
    "UVR-MDX-NET-Inst_HQ_3.onnx": {
        "arch": "MDX-Net",
        "recommended_stems": ["", "Vocals", "Instrumental"],
        "presets": [
            {"name": "人声提取 (MDX HQ3)", "single_stem": "Vocals", "mute_original": True},
            {"name": "纯伴奏提取 (MDX HQ3)", "single_stem": "Instrumental", "mute_original": True},
        ],
    },
    "UVR-MDX-NET-Voc_FT.onnx": {
        "arch": "MDX-Net",
        "recommended_stems": ["", "Vocals", "Instrumental"],
        "presets": [
            {"name": "人声精细提取 (Voc_FT)", "single_stem": "Vocals", "mute_original": True},
        ],
    },
    "Kim_Vocal_2.onnx": {
        "arch": "MDX-Net",
        "recommended_stems": ["", "Vocals", "Instrumental"],
        "presets": [
            {"name": "流行人声分离 (Kim_Vocal_2)", "single_stem": "Vocals", "mute_original": True},
        ],
    },
    "model_bs_roformer_ep_317_sdr_12.9755.ckpt": {
        "arch": "Other",
        "recommended_stems": ["", "Vocals", "Instrumental"],
        "presets": [
            {"name": "高精度人声分离 (BS-Roformer)", "single_stem": "Vocals", "mute_original": True},
        ],
    },
    "1_HP-UVR.pth": {
        "arch": "VR Arch",
        "recommended_stems": ["", "Vocals", "Instrumental"],
        "presets": [
            {"name": "人声高通分离 (1_HP-UVR)", "single_stem": "Vocals", "mute_original": True},
        ],
    },
    "UVR-DeEcho-DeReverb.pth": {
        "arch": "VR Arch",
        "recommended_stems": ["", "No Reverb", "Reverb"],
        "presets": [
            {"name": "去回声/去混响 (DeEcho-DeReverb)", "single_stem": "No Reverb", "mute_original": True},
        ],
    },
    "UVR-DeNoise-Lite.pth": {
        "arch": "VR Arch",
        "recommended_stems": ["", "No Noise", "Noise"],
        "presets": [
            {"name": "轻量降噪 (DeNoise-Lite)", "single_stem": "No Noise", "mute_original": True},
        ],
    },
    "htdemucs.yaml": {
        "arch": "Demucs",
        "recommended_stems": ["", "Vocals", "Drums", "Bass", "Other"],
        "presets": [
            {"name": "四轨全部分离 (htdemucs)", "single_stem": "", "mute_original": False},
        ],
    },
    "htdemucs_ft.yaml": {
        "arch": "Demucs",
        "recommended_stems": ["", "Vocals", "Drums", "Bass", "Other"],
        "presets": [
            {"name": "四轨精细分离 (htdemucs_ft)", "single_stem": "", "mute_original": False},
        ],
    },
}

KNOWN_MODEL_SPECS_LOWER = {k.lower(): (k, v) for k, v in KNOWN_MODEL_SPECS.items()}

RECOMMENDED_DOWNLOADS: list[dict[str, Any]] = [
    {
        "filename": "UVR-MDX-NET-Inst_HQ_3.onnx",
        "arch": "MDX-Net",
        "description": "高质量人声与伴奏分离（推荐首选，MDX-Net 经典主力）",
        "recommended_stems": ["", "Vocals", "Instrumental"],
        "default_stem": "Vocals",
    },
    {
        "filename": "UVR-MDX-NET-Voc_FT.onnx",
        "arch": "MDX-Net",
        "description": "人声精细提取模型（对人声细节保留更好）",
        "recommended_stems": ["", "Vocals", "Instrumental"],
        "default_stem": "Vocals",
    },
    {
        "filename": "1_HP-UVR.pth",
        "arch": "VR Arch",
        "description": "VR 高通人声分离（适合干声提取与对照）",
        "recommended_stems": ["", "Vocals", "Instrumental"],
        "default_stem": "Vocals",
    },
    {
        "filename": "UVR-DeEcho-DeReverb.pth",
        "arch": "VR Arch",
        "description": "去除人声回声与房间混响（推荐选 No Reverb 输出干声）",
        "recommended_stems": ["", "No Reverb", "Reverb"],
        "default_stem": "No Reverb",
    },
    {
        "filename": "htdemucs.yaml",
        "arch": "Demucs",
        "description": "四轨分离（Vocals / Drums / Bass / Other）",
        "recommended_stems": ["", "Vocals", "Drums", "Bass", "Other"],
        "default_stem": "",
    },
]

MODEL_EXTENSIONS = {".onnx", ".pth", ".ckpt", ".yaml"}
SKIP_SCAN_DIRS = {"model_data", "mdx_c_configs", "__pycache__", ".git"}
STEM_PAIR_MAPPER = {
    "Vocals": "Instrumental",
    "Instrumental": "Vocals",
    "lead_only": "backing_only",
    "backing_only": "lead_only",
    "Primary Stem": "Secondary Stem",
}
BYTES_TO_HASH = 10000 * 1024  # 10,240,000 bytes (matches UVR / audio-separator)
MAX_COMPLETED_JOBS = 100

logger = logging.getLogger(SERVICE_NAME)


def setup_logging() -> None:
    """Configure console logging for the bridge server."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )


def write_json_atomic(target_path: Path, payload: Any, prefix: str = "tmp_") -> None:
    """Atomically write JSON data using a same-directory temporary file and os.replace."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(target_path.parent),
            prefix=prefix,
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = tmp_file.name
            json.dump(payload, tmp_file, ensure_ascii=False, indent=2)
            tmp_file.write("\n")
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        os.replace(tmp_path, target_path)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def write_status_file_atomic(status_path: Path, payload: dict[str, Any]) -> None:
    """Atomically write server.json using a same-directory temporary file and os.replace."""
    write_json_atomic(status_path, payload, prefix="server_")


def resolve_model_file_dir(raw_dir: str, ensure_exists: bool = True) -> str:
    """Resolve model_file_dir (supporting relative paths like ./models) to an absolute path."""
    cleaned = (raw_dir or "").strip() or "./models"
    expanded = os.path.expandvars(os.path.expanduser(cleaned))
    if os.path.isabs(expanded):
        resolved = os.path.normpath(os.path.abspath(expanded))
    else:
        resolved = os.path.normpath(os.path.abspath(BASE_DIR / expanded))
    if ensure_exists:
        os.makedirs(resolved, exist_ok=True)
    return resolved


def load_config(config_path: Path = CONFIG_PATH) -> dict[str, Any]:
    """Load config.json; initialize from config.example.json or defaults if absent."""
    config = dict(DEFAULT_CONFIG)

    if not config_path.is_file():
        if CONFIG_EXAMPLE_PATH.is_file():
            try:
                example_data = json.loads(CONFIG_EXAMPLE_PATH.read_text(encoding="utf-8"))
                if isinstance(example_data, dict):
                    config.update(example_data)
            except Exception as exc:
                logger.warning("读取 config.example.json 失败 (%s)，使用默认配置。", exc)
        try:
            write_json_atomic(config_path, config, prefix="config_")
            logger.info("首次运行，已自动生成配置文件: %s", config_path)
        except Exception as exc:
            logger.warning("写入初始 config.json 失败 (%s)。", exc)
        return config

    try:
        loaded = json.loads(config_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            config.update(loaded)
        else:
            logger.warning("config.json 内容不是 JSON 对象，使用默认配置。")
    except Exception as exc:
        logger.warning("读取 config.json 失败 (%s)，使用默认配置。", exc)

    return config


def get_status_file_path() -> Path:
    """Return %LOCALAPPDATA%\\reaper_uvr_bridge\\server.json path."""
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        local_app_data = os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return Path(local_app_data) / "reaper_uvr_bridge" / "server.json"


def cleanup_status_file(status_path: Path, expected_pid: int) -> None:
    """Remove server.json only if its recorded pid matches expected_pid."""
    if not status_path.exists():
        return
    try:
        with status_path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return

    if not isinstance(data, dict) or data.get("pid") != expected_pid:
        return

    try:
        status_path.unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.warning("清理状态文件 %s 失败: %s", status_path, exc)


def check_existing_instance(status_path: Path) -> None:
    """Exit cleanly if another reaper-uvr-bridge instance is alive."""
    if not status_path.is_file():
        return

    try:
        with status_path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            return
        port = int(data["port"])
        if port <= 0 or port > 65535:
            return
    except Exception:
        return

    health_url = f"http://127.0.0.1:{port}/health"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(health_url, method="GET")
    try:
        with opener.open(request, timeout=1.0) as response:
            if response.status != 200:
                return
            body = json.loads(response.read().decode("utf-8"))
        if isinstance(body, dict) and body.get("service") == SERVICE_NAME:
            existing_pid = body.get("pid", data.get("pid", "unknown"))
            print(
                f"[{SERVICE_NAME}] 检测到服务已在运行 "
                f"(http://127.0.0.1:{port}, pid={existing_pid})，本次启动退出。",
                flush=True,
            )
            sys.exit(0)
    except (OSError, urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError):
        return


def _create_exclusive_socket() -> socket.socket:
    """Create a TCP socket configured against port hijacking on Windows."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
    return sock


def bind_available_socket(host: str, start_port: int, max_port: int) -> tuple[socket.socket, int]:
    """Scan [start_port, max_port] on host and bind an exclusive socket; fallback to port 0."""
    for port in range(start_port, max_port + 1):
        sock = _create_exclusive_socket()
        try:
            sock.bind((host, port))
            sock.listen(100)
            sock.set_inheritable(True)
            return sock, int(sock.getsockname()[1])
        except OSError:
            sock.close()

    sock = _create_exclusive_socket()
    try:
        sock.bind((host, 0))
        sock.listen(100)
        sock.set_inheritable(True)
        assigned_port = int(sock.getsockname()[1])
        logger.warning(
            "端口范围 %d-%d 均已被占用，已回退到系统分配端口 %d。",
            start_port,
            max_port,
            assigned_port,
        )
        return sock, assigned_port
    except Exception:
        sock.close()
        raise


def find_local_model_file(base_model_dir: str, model_name: str) -> Optional[Path]:
    """Return the local Path if model_name exists on disk under base_model_dir; else None."""
    cleaned = model_name.strip()
    if not cleaned:
        return None
    if os.path.isfile(cleaned):
        return Path(os.path.abspath(cleaned))

    base_abs = resolve_model_file_dir(base_model_dir, ensure_exists=False)
    direct_candidate = os.path.join(base_abs, cleaned)
    if os.path.isfile(direct_candidate):
        return Path(os.path.abspath(direct_candidate))

    if os.path.isdir(base_abs):
        casefold_match: Optional[Path] = None
        target_lower = cleaned.lower()
        for dirpath, dirnames, filenames in os.walk(base_abs):
            dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_SCAN_DIRS]
            if cleaned in filenames:
                return Path(os.path.abspath(os.path.join(dirpath, cleaned)))
            if casefold_match is None:
                for fname in filenames:
                    if fname.lower() == target_lower:
                        casefold_match = Path(os.path.abspath(os.path.join(dirpath, fname)))
                        break
        if casefold_match is not None:
            return casefold_match

    return None


def resolve_model_dir(base_model_dir: str, model_name: str) -> tuple[str, str]:
    """Find model_name inside base_model_dir or its UVR5 subdirectories.

    Returns (model_file_dir, resolved_model_filename). If not found locally,
    returns (resolved_base_dir, model_name).
    """
    cleaned = model_name.strip()
    local_path = find_local_model_file(base_model_dir, cleaned)
    if local_path is not None:
        return str(local_path.parent), local_path.name
    base_abs = resolve_model_file_dir(base_model_dir, ensure_exists=False)
    return base_abs, cleaned


def _compute_uvr_model_hash(model_path: Path) -> Optional[str]:
    """Compute UVR / audio-separator tail MD5 hash for a model file."""
    try:
        file_size = model_path.stat().st_size
        with model_path.open("rb") as fh:
            if file_size >= BYTES_TO_HASH:
                fh.seek(file_size - BYTES_TO_HASH, io.SEEK_SET)
            return hashlib.md5(fh.read()).hexdigest()
    except OSError:
        return None


def _secondary_stem_name(primary_stem: str) -> str:
    """Derive secondary stem name matching audio-separator CommonSeparator.secondary_stem."""
    primary = primary_stem or "No "
    if primary in STEM_PAIR_MAPPER:
        return STEM_PAIR_MAPPER[primary]
    if "No " in primary:
        return primary.replace("No ", "", 1)
    return f"No {primary}"


def _order_two_stems(primary_stem: str, secondary_stem: str) -> list[str]:
    """Order stems with empty string first and the most commonly desired stem next."""
    if {primary_stem, secondary_stem} == {"Vocals", "Instrumental"}:
        return ["", "Vocals", "Instrumental"]
    if secondary_stem.startswith("No ") and not primary_stem.startswith("No "):
        return ["", secondary_stem, primary_stem]
    return ["", primary_stem, secondary_stem]


def _load_local_hash_metadata(base_abs: Path) -> dict[str, dict[str, Any]]:
    """Load UVR hash->model_data mappings from local JSON files and audio-separator."""
    merged: dict[str, dict[str, Any]] = {}

    if base_abs.is_dir():
        for json_name in ("vr_model_data.json", "mdx_model_data.json", "model_data.json"):
            for json_path in base_abs.rglob(json_name):
                try:
                    data = json.loads(json_path.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if isinstance(data, dict):
                    for key, val in data.items():
                        if isinstance(val, dict):
                            merged[key] = val

    try:
        with importlib_resources.open_text("audio_separator", "model-data.json") as fh:
            pkg_data = json.load(fh)
        if isinstance(pkg_data, dict):
            for section in ("vr_model_data", "mdx_model_data"):
                sub = pkg_data.get(section)
                if isinstance(sub, dict):
                    for key, val in sub.items():
                        if isinstance(val, dict):
                            merged[key] = val
    except Exception:
        pass

    return merged


def _classify_model_arch(filename: str, rel_path: str, ext: str) -> str:
    """Classify a model file into MDX-Net / VR Arch / Demucs / Other."""
    known = KNOWN_MODEL_SPECS_LOWER.get(filename.lower())
    if known is not None:
        return str(known[1]["arch"])

    rel_lower = rel_path.lower()
    if "demucs" in rel_lower:
        return "Demucs"
    if "mdx" in rel_lower or ext == ".onnx":
        return "MDX-Net"
    if "vr" in rel_lower or ext == ".pth":
        return "VR Arch"
    return "Other"


def _infer_recommended_stems(
    model_path: Path,
    arch: str,
    hash_metadata: dict[str, dict[str, Any]],
) -> list[str]:
    """Determine accurate recommended_stems for a model without network calls."""
    known = KNOWN_MODEL_SPECS_LOWER.get(model_path.name.lower())
    if known is not None:
        return list(known[1]["recommended_stems"])

    fname_lower = model_path.name.lower()

    if arch == "Demucs":
        if "6s" in fname_lower:
            return ["", "Vocals", "Drums", "Bass", "Other", "Guitar", "Piano"]
        return ["", "Vocals", "Drums", "Bass", "Other"]

    if hash_metadata and model_path.suffix.lower() in {".onnx", ".pth", ".ckpt"}:
        model_hash = _compute_uvr_model_hash(model_path)
        if model_hash and model_hash in hash_metadata:
            entry = hash_metadata[model_hash]
            training = entry.get("training")
            if isinstance(training, dict) and isinstance(training.get("instruments"), list):
                instruments = [str(x) for x in training["instruments"] if x]
                if len(instruments) >= 2:
                    return ["", *instruments]
                if len(instruments) == 1:
                    primary = instruments[0]
                    return _order_two_stems(primary, _secondary_stem_name(primary))
            primary_stem = entry.get("primary_stem")
            if isinstance(primary_stem, str) and primary_stem.strip():
                primary = primary_stem.strip()
                return _order_two_stems(primary, _secondary_stem_name(primary))

    if "deecho" in fname_lower and "dereverb" in fname_lower:
        return ["", "No Reverb", "Reverb"]
    if "deecho" in fname_lower or "echo" in fname_lower:
        return ["", "No Echo", "Echo"]
    if "dereverb" in fname_lower or "reverb" in fname_lower:
        return ["", "No Reverb", "Reverb"]
    if "denoise" in fname_lower or "noise" in fname_lower:
        return ["", "No Noise", "Noise"]
    if "karaoke" in fname_lower or "bv" in fname_lower:
        return ["", "Vocals", "Instrumental", "lead_only", "backing_only"]

    return ["", "Vocals", "Instrumental"]


class ModelCatalog:
    """Scans local UVR model directory and caches stem inference per (resolved_dir, rel_path, size, mtime)."""

    def __init__(self, raw_model_dir: str) -> None:
        self._lock = threading.Lock()
        self._raw_model_dir = raw_model_dir
        self._resolved_dir = resolve_model_file_dir(raw_model_dir, ensure_exists=True)
        self._stem_cache: dict[tuple[str, str, int, int], list[str]] = {}
        self._hash_metadata: Optional[dict[str, dict[str, Any]]] = None
        self._hash_metadata_dir: str = ""

    @property
    def raw_model_dir(self) -> str:
        """Return configured model_file_dir string."""
        with self._lock:
            return self._raw_model_dir

    @property
    def resolved_dir(self) -> str:
        """Return resolved absolute model_file_dir path."""
        with self._lock:
            return self._resolved_dir

    def update_model_dir(self, raw_model_dir: str) -> str:
        """Update model_file_dir at runtime and clear stale metadata cache."""
        resolved = resolve_model_file_dir(raw_model_dir, ensure_exists=True)
        with self._lock:
            self._raw_model_dir = raw_model_dir
            self._resolved_dir = resolved
            self._hash_metadata = None
            self._hash_metadata_dir = ""
        return resolved

    def scan(self) -> dict[str, Any]:
        """Recursively scan resolved model directory for runnable model files."""
        with self._lock:
            raw_dir = self._raw_model_dir
            resolved_dir = self._resolved_dir
            base_abs = Path(resolved_dir)
            if self._hash_metadata is None or self._hash_metadata_dir != resolved_dir:
                self._hash_metadata = _load_local_hash_metadata(base_abs)
                self._hash_metadata_dir = resolved_dir
            hash_metadata = self._hash_metadata

        models: list[dict[str, Any]] = []
        if base_abs.is_dir():
            for dirpath, dirnames, filenames in os.walk(base_abs):
                dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_SCAN_DIRS]
                for fname in filenames:
                    ext = os.path.splitext(fname)[1].lower()
                    if ext not in MODEL_EXTENSIONS:
                        continue
                    full_path = Path(dirpath) / fname
                    try:
                        stat = full_path.stat()
                    except OSError:
                        continue

                    rel_path = os.path.relpath(full_path, base_abs)
                    arch = _classify_model_arch(fname, rel_path, ext)
                    cache_key = (resolved_dir, rel_path, stat.st_size, stat.st_mtime_ns)

                    with self._lock:
                        stems = self._stem_cache.get(cache_key)
                    if stems is None:
                        stems = _infer_recommended_stems(full_path, arch, hash_metadata)
                        with self._lock:
                            self._stem_cache[cache_key] = stems

                    models.append(
                        {
                            "filename": fname,
                            "arch": arch,
                            "rel_path": rel_path,
                            "size_mb": round(stat.st_size / (1024 * 1024), 1),
                            "recommended_stems": list(stems),
                        }
                    )

        models.sort(key=lambda item: (item["arch"], item["filename"].lower(), item["rel_path"].lower()))
        return {
            "status": "ok",
            "model_file_dir": raw_dir,
            "resolved_model_file_dir": resolved_dir,
            "models": models,
            "recommended_downloads": [dict(item) for item in RECOMMENDED_DOWNLOADS],
        }


def build_presets_for_scanned_models(scanned_models: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build initial presets strictly for models actually found on disk."""
    if not scanned_models:
        return []

    generated: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    for model_info in scanned_models:
        fname = str(model_info.get("filename", "")).strip()
        if not fname:
            continue
        known = KNOWN_MODEL_SPECS_LOWER.get(fname.lower())
        if known is not None:
            _, spec = known
            for preset_tpl in spec.get("presets", []):
                pname = str(preset_tpl["name"])
                if pname in seen_names:
                    continue
                seen_names.add(pname)
                generated.append(
                    {
                        "name": pname,
                        "model_name": fname,
                        "single_stem": str(preset_tpl.get("single_stem", "")),
                        "mute_original": bool(preset_tpl.get("mute_original", True)),
                    }
                )
        else:
            stems = model_info.get("recommended_stems") or [""]
            default_stem = str(stems[1]) if len(stems) > 1 else ""
            base_label = os.path.splitext(fname)[0]
            pname = f"默认分离 ({base_label})"
            if pname in seen_names:
                continue
            seen_names.add(pname)
            generated.append(
                {
                    "name": pname,
                    "model_name": fname,
                    "single_stem": default_stem,
                    "mute_original": True,
                }
            )

    return generated


class PresetStore:
    """Thread-safe JSON persistence for REAPER UVR presets with live availability checks."""

    def __init__(self, presets_path: Path = PRESETS_PATH) -> None:
        self.presets_path = presets_path
        self._lock = threading.Lock()

    def _normalize_preset(self, item: dict[str, Any]) -> dict[str, Any]:
        return {
            "name": str(item.get("name", "")).strip(),
            "model_name": str(item.get("model_name", "")).strip(),
            "single_stem": str(item.get("single_stem") or "").strip(),
            "mute_original": bool(item.get("mute_original", True)),
        }

    def _attach_availability(
        self,
        presets: list[dict[str, Any]],
        scanned_models: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        available_names = {
            str(m.get("filename", "")).strip().lower()
            for m in scanned_models
            if str(m.get("filename", "")).strip()
        }
        enriched: list[dict[str, Any]] = []
        for item in presets:
            entry = dict(item)
            model_name = entry["model_name"].strip()
            is_avail = model_name.lower() in available_names or (
                bool(model_name) and os.path.isfile(model_name)
            )
            entry["available"] = is_avail
            enriched.append(entry)
        return enriched

    def _read_locked(self, scanned_models: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not self.presets_path.is_file():
            initial = build_presets_for_scanned_models(scanned_models)
            write_json_atomic(self.presets_path, initial, prefix="presets_")
            return initial

        try:
            raw = json.loads(self.presets_path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("读取 %s 失败 (%s)，重新生成初始预设。", self.presets_path, exc)
            initial = build_presets_for_scanned_models(scanned_models)
            write_json_atomic(self.presets_path, initial, prefix="presets_")
            return initial

        if not isinstance(raw, list):
            return []

        presets: list[dict[str, Any]] = []
        for entry in raw:
            if isinstance(entry, dict) and str(entry.get("name", "")).strip():
                presets.append(self._normalize_preset(entry))
        return presets

    def list_presets(self, scanned_models: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Return all persisted presets annotated with live model availability."""
        with self._lock:
            presets = self._read_locked(scanned_models)
            return self._attach_availability(presets, scanned_models)

    def refresh_for_new_model_dir(self, scanned_models: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Update availability on model_file_dir change; populate initial presets if file is empty."""
        with self._lock:
            presets = self._read_locked(scanned_models)
            if not presets and scanned_models:
                presets = build_presets_for_scanned_models(scanned_models)
                write_json_atomic(self.presets_path, presets, prefix="presets_")
            return self._attach_availability(presets, scanned_models)

    def save_preset(
        self,
        name: str,
        model_name: str,
        single_stem: str,
        mute_original: bool,
        scanned_models: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Create or overwrite a preset by name and persist atomically."""
        cleaned_name = name.strip()
        cleaned_model = model_name.strip()
        cleaned_stem = single_stem.strip()
        new_entry = {
            "name": cleaned_name,
            "model_name": cleaned_model,
            "single_stem": cleaned_stem,
            "mute_original": bool(mute_original),
        }

        with self._lock:
            presets = self._read_locked(scanned_models)
            replaced = False
            for idx, existing in enumerate(presets):
                if existing["name"] == cleaned_name:
                    presets[idx] = new_entry
                    replaced = True
                    break
            if not replaced:
                presets.append(new_entry)
            write_json_atomic(self.presets_path, presets, prefix="presets_")
            return self._attach_availability(presets, scanned_models)

    def delete_preset(
        self,
        name: str,
        scanned_models: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Delete a preset by name; raise KeyError if not found."""
        cleaned_name = name.strip()
        with self._lock:
            presets = self._read_locked(scanned_models)
            remaining = [p for p in presets if p["name"] != cleaned_name]
            if len(remaining) == len(presets):
                raise KeyError(cleaned_name)
            write_json_atomic(self.presets_path, remaining, prefix="presets_")
            return self._attach_availability(remaining, scanned_models)


class DependencyMissingError(RuntimeError):
    """Raised when optional inference dependencies such as audio-separator are missing."""


class ModelManager:
    """Thread-safe single-model resident manager with 8GB VRAM cleanup on switch."""

    def __init__(self, base_model_dir: str, output_format: str = "WAV") -> None:
        self.base_model_dir = base_model_dir
        self.output_format = output_format
        self._lock = threading.Lock()
        self._separator: Any = None
        self._loaded_model: str = ""
        self._loaded_model_dir: str = ""

    @property
    def loaded_model(self) -> str:
        """Return currently loaded model filename, or empty string if none."""
        return self._loaded_model

    def update_settings(self, base_model_dir: str, output_format: str) -> None:
        """Hot-update base_model_dir and output_format for subsequent inference calls."""
        with self._lock:
            self.base_model_dir = base_model_dir
            self.output_format = output_format

    def _import_separator_cls(self) -> Any:
        try:
            from audio_separator.separator import Separator
        except ImportError as exc:
            raise DependencyMissingError(
                f"导入 audio_separator.separator.Separator 失败 ({exc})。"
                f"当前解释器: {sys.executable}。请运行 install.bat 或执行 pip install -r requirements.txt。"
            ) from exc
        return Separator

    def _release_current_model_locked(self) -> None:
        """Release cached Separator instance and reclaim CUDA memory."""
        if self._separator is not None:
            model_instance = getattr(self._separator, "model_instance", None)
            if model_instance is not None:
                try:
                    self._separator.model_instance = None
                except Exception:
                    pass
                del model_instance
            del self._separator
            self._separator = None

        self._loaded_model = ""
        self._loaded_model_dir = ""
        gc.collect()

        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
                if hasattr(torch.cuda, "ipc_collect"):
                    torch.cuda.ipc_collect()
        except Exception:
            pass

    def release(self) -> None:
        """Acquire lock and release any resident model."""
        with self._lock:
            self._release_current_model_locked()

    def _apply_output_settings_locked(
        self,
        output_dir: str,
        single_stem: Optional[str],
    ) -> None:
        """Update output parameters on cached Separator and its inner model_instance."""
        if self._separator is None:
            return

        self._separator.output_dir = output_dir
        self._separator.output_format = self.output_format
        self._separator.output_single_stem = single_stem

        model_instance = getattr(self._separator, "model_instance", None)
        if model_instance is not None:
            for attr, val in (
                ("output_dir", output_dir),
                ("output_format", self.output_format),
                ("output_single_stem", single_stem),
            ):
                if hasattr(model_instance, attr):
                    setattr(model_instance, attr, val)

    def _ensure_loaded_locked(
        self,
        model_name: str,
        output_dir: str,
        single_stem: Optional[str],
        allow_download: bool = False,
    ) -> str:
        """Load model into memory if not already resident; enforce local-only guardrail by default."""
        if not allow_download and find_local_model_file(self.base_model_dir, model_name) is None:
            resolved_root = resolve_model_file_dir(self.base_model_dir, ensure_exists=False)
            raise FileNotFoundError(
                f"模型 {model_name} 尚未下载到本地目录（{resolved_root}）。"
                "请先运行配置工具（UVR_Config_Tool / config_gui.py）下载模型权重或检查模型目录，"
                "避免在 REAPER 分离中途阻塞。"
            )

        Separator = self._import_separator_cls()
        resolved_dir, resolved_name = resolve_model_dir(self.base_model_dir, model_name)
        os.makedirs(resolved_dir, exist_ok=True)

        if (
            self._separator is not None
            and self._loaded_model == resolved_name
            and self._loaded_model_dir == resolved_dir
        ):
            self._apply_output_settings_locked(output_dir, single_stem)
            return resolved_name

        if self._separator is not None:
            logger.info("切换模型：%s -> %s，释放旧显存...", self._loaded_model, resolved_name)
            self._release_current_model_locked()

        logger.info("正在加载模型 %s (目录: %s)...", resolved_name, resolved_dir)
        separator = Separator(
            log_level=logging.WARNING,
            model_file_dir=resolved_dir,
            output_dir=output_dir,
            output_format=self.output_format,
            output_single_stem=single_stem,
        )
        try:
            separator.load_model(model_filename=resolved_name)
        except Exception:
            del separator
            self._release_current_model_locked()
            raise

        self._separator = separator
        self._loaded_model = resolved_name
        self._loaded_model_dir = resolved_dir
        return resolved_name

    def preload(self, model_name: str, default_output_dir: Optional[str] = None) -> None:
        """Preload local model weights during startup when preload_on_startup is true."""
        if not (model_name or "").strip():
            return
        target_dir = default_output_dir or tempfile.gettempdir()
        with self._lock:
            self._ensure_loaded_locked(model_name, target_dir, None, allow_download=False)

    def separate(
        self,
        input_path: str,
        output_dir: str,
        model_name: str,
        single_stem: Optional[str],
        allow_download: bool = False,
    ) -> tuple[str, list[str]]:
        """Serialize model loading and audio separation across requests.

        For video or container formats not supported directly by libsndfile (e.g. .mp4/.mkv/.m4a),
        extracts the first audio stream to a temporary WAV inside ``output_dir`` via ffmpeg so
        C: drive %TEMP% is never consumed, while keeping the original filename stem.
        """
        stem_arg = single_stem.strip() if single_stem and single_stem.strip() else None
        needs_ffmpeg = Path(input_path).suffix.lower() not in DIRECT_SOUNDFILE_EXTS

        tmp_ctx: Optional[tempfile.TemporaryDirectory[str]] = None
        effective_input = input_path
        try:
            if needs_ffmpeg:
                os.makedirs(output_dir, exist_ok=True)
                tmp_ctx = tempfile.TemporaryDirectory(prefix="_uvr_ffmpeg_", dir=output_dir)
                logger.info("检测到非 soundfile 原生格式，正在通过 ffmpeg 提取音轨: %s", input_path)
                effective_input = _extract_audio_to_wav_via_ffmpeg(input_path, tmp_ctx.name)

            with self._lock:
                resolved_name = self._ensure_loaded_locked(
                    model_name,
                    output_dir,
                    stem_arg,
                    allow_download=allow_download,
                )
                raw_outputs = self._separator.separate(effective_input)
        finally:
            if tmp_ctx is not None:
                try:
                    tmp_ctx.cleanup()
                except OSError as exc:
                    logger.warning("清理临时 ffmpeg 提取目录失败: %s", exc)

        if isinstance(raw_outputs, (str, os.PathLike)):
            raw_list = [os.fspath(raw_outputs)]
        elif raw_outputs is None:
            raw_list = []
        else:
            raw_list = [os.fspath(item) for item in raw_outputs]

        abs_outputs: list[str] = []
        for item in raw_list:
            if os.path.isabs(item):
                abs_path = os.path.normpath(os.path.abspath(item))
            else:
                abs_path = os.path.normpath(os.path.abspath(os.path.join(output_dir, item)))
            abs_outputs.append(abs_path)

        return resolved_name, abs_outputs


DIRECT_SOUNDFILE_EXTS = {".wav", ".flac", ".ogg", ".aiff", ".aif"}


def _extract_audio_to_wav_via_ffmpeg(input_path: str, work_dir: str) -> str:
    """Extract first audio stream from video/container formats (e.g. .mp4/.mkv/.m4a) to a temp WAV.

    Uses ``work_dir`` (the project's output directory) instead of system %TEMP% so large videos
    never fill up C: drive, and preserves the original filename stem for readable UVR outputs.
    """
    ffmpeg_bin = shutil.which("ffmpeg")
    ext = Path(input_path).suffix.lower() or "(无后缀)"
    if not ffmpeg_bin:
        raise RuntimeError(
            f"当前源文件格式 {ext} 无法由 soundfile 直接解码，且系统未检测到 ffmpeg。"
            "请先安装 ffmpeg 并加入系统 PATH，或切换回粘合（Glue）模式处理。"
        )

    out_wav = os.path.join(work_dir, f"{Path(input_path).stem}.wav")
    cmd = [
        ffmpeg_bin,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        input_path,
        "-vn",
        "-map",
        "0:a:0",
        "-c:a",
        "pcm_s24le",
        out_wav,
    ]
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW") else 0
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=creationflags,
        check=False,
    )
    if proc.returncode != 0 or not os.path.isfile(out_wav) or os.path.getsize(out_wav) == 0:
        err_detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(
            f"使用 ffmpeg 提取媒体音轨失败 ({ext}): {err_detail or f'退出码 {proc.returncode}'}"
        )
    return out_wav


# Per-output_dir shared locks so concurrent SourceCacheStore instances targeting
# the same directory (sync endpoint, async job worker) actually exclude each other.
_SOURCE_CACHE_LOCKS_GUARD = threading.Lock()
_SOURCE_CACHE_LOCKS: dict[str, threading.Lock] = {}


class SourceCacheStore:
    """In-project source-file dedup cache (index + per-bucket output directories).

    All cached artifacts live under <output_dir>/source_cache/<bucket_id>/ so the
    project directory stays self-contained: zero C: usage, zero double copies.
    The JSON index stores forward-slash relative paths for project portability.
    """

    INDEX_VERSION = 1

    def __init__(self, output_dir: str) -> None:
        self.output_dir = os.path.normpath(os.path.abspath(output_dir))
        self.index_path = Path(self.output_dir) / ".uvr_cache.json"
        self.cache_root = os.path.join(self.output_dir, "source_cache")
        dir_key = os.path.normcase(self.output_dir)
        with _SOURCE_CACHE_LOCKS_GUARD:
            shared_lock = _SOURCE_CACHE_LOCKS.get(dir_key)
            if shared_lock is None:
                shared_lock = threading.Lock()
                _SOURCE_CACHE_LOCKS[dir_key] = shared_lock
        self._lock = shared_lock

    @staticmethod
    def compute_cache_key(
        input_path: str,
        resolved_model: str,
        single_stem: Optional[str],
        output_format: str,
    ) -> str:
        """Derive a stable 16-hex cache key from source identity + inference params."""
        norm_src = os.path.normcase(os.path.normpath(os.path.abspath(input_path)))
        model_key = resolved_model.strip().lower()
        stem_key = (single_stem or "").strip().lower()
        fmt_key = (output_format or "WAV").strip().upper()
        return hashlib.sha256(
            f"{norm_src}|{model_key}|{stem_key}|{fmt_key}".encode("utf-8")
        ).hexdigest()[:16]

    def _load_entries_locked(self) -> dict[str, Any]:
        """Read and validate index entries; return {} on missing/corrupt index."""
        if not self.index_path.is_file():
            return {}
        try:
            raw = json.loads(self.index_path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("读取缓存索引 %s 失败 (%s)，按无缓存处理。", self.index_path, exc)
            return {}
        if not isinstance(raw, dict) or raw.get("version") != self.INDEX_VERSION:
            return {}
        entries = raw.get("entries")
        if not isinstance(entries, dict):
            return {}
        return entries

    def _resolve_rel_path(self, rel_path: Any) -> Optional[str]:
        """Resolve an indexed relative path to a normalized abs path inside output_dir."""
        if not isinstance(rel_path, str):
            return None
        rel_norm = rel_path.replace("\\", "/").strip()
        if not rel_norm or rel_norm.startswith("/"):
            return None
        parts = rel_norm.split("/")
        if any(part in ("", ".", "..") for part in parts):
            return None
        abs_path = os.path.normpath(os.path.abspath(os.path.join(self.output_dir, rel_norm)))
        root_norm = os.path.normcase(self.output_dir)
        abs_norm = os.path.normcase(abs_path)
        if abs_norm != root_norm and not abs_norm.startswith(root_norm + os.sep):
            return None
        return abs_path

    def lookup(
        self,
        input_path: str,
        resolved_model: str,
        single_stem: Optional[str],
        output_format: str,
    ) -> Optional[list[str]]:
        """Return cached absolute output paths on a valid hit; None on any miss."""
        try:
            abs_input = os.path.normpath(os.path.abspath(input_path))
            st = os.stat(abs_input)
        except OSError:
            return None

        cache_key = self.compute_cache_key(input_path, resolved_model, single_stem, output_format)
        with self._lock:
            entry = self._load_entries_locked().get(cache_key)
        if not isinstance(entry, dict):
            return None
        if entry.get("source_size") != st.st_size or entry.get("source_mtime_ns") != st.st_mtime_ns:
            return None

        rel_files = entry.get("output_files")
        if not isinstance(rel_files, list) or not rel_files:
            return None

        results: list[str] = []
        for rel in rel_files:
            abs_path = self._resolve_rel_path(rel)
            if abs_path is None:
                return None
            try:
                ost = os.stat(abs_path)
            except OSError:
                return None
            if ost.st_size <= 0:
                return None
            results.append(abs_path)
        return results

    def _is_entry_orphan(self, entry: Any) -> bool:
        """An entry is orphan when any (or no) referenced file survives on disk."""
        if not isinstance(entry, dict):
            return True
        rel_files = entry.get("output_files")
        if not isinstance(rel_files, list) or not rel_files:
            return True
        for rel in rel_files:
            abs_path = self._resolve_rel_path(rel)
            if abs_path is None or not os.path.isfile(abs_path):
                return True
        return False

    def store(
        self,
        input_path: str,
        resolved_model: str,
        single_stem: Optional[str],
        output_format: str,
        output_files: list[str],
    ) -> str:
        """Persist a new cache entry, prune orphan entries, and atomically rewrite the index."""
        try:
            abs_input = os.path.normpath(os.path.abspath(input_path))
            st = os.stat(abs_input)
        except OSError as exc:
            logger.warning("缓存写入失败（源文件不可读）: %s", exc)
            return ""

        cache_key = self.compute_cache_key(input_path, resolved_model, single_stem, output_format)
        rel_outputs: list[str] = []
        for abs_file in output_files:
            try:
                rel = os.path.relpath(os.path.normpath(os.path.abspath(abs_file)), self.output_dir)
            except ValueError as exc:
                logger.warning("缓存条目路径无法相对化 (%s): %s", abs_file, exc)
                rel_outputs = []
                break
            rel_outputs.append(Path(rel).as_posix())
        if not rel_outputs:
            return cache_key

        with self._lock:
            entries = self._load_entries_locked()
            kept: dict[str, Any] = {}
            for key, value in entries.items():
                if key == cache_key or not self._is_entry_orphan(value):
                    kept[key] = value
            kept[cache_key] = {
                "source_path": abs_input,
                "source_size": st.st_size,
                "source_mtime_ns": st.st_mtime_ns,
                "model_name": resolved_model,
                "single_stem": (single_stem or ""),
                "output_format": (output_format or "WAV").strip().upper(),
                "output_files": rel_outputs,
                "updated_at": time.time(),
            }
            write_json_atomic(
                self.index_path,
                {"version": self.INDEX_VERSION, "entries": kept},
                prefix="uvr_cache_",
            )
        return cache_key

    def prepare_bucket_dir(
        self,
        input_path: str,
        resolved_model: str,
        single_stem: Optional[str],
        output_format: str,
        force_rerun: bool,
    ) -> str:
        """Create (and on force_rerun, clean) the per-key bucket directory for inference."""
        cache_key = self.compute_cache_key(input_path, resolved_model, single_stem, output_format)
        bucket_id = cache_key[:12]
        bucket_dir = os.path.join(self.cache_root, bucket_id)
        os.makedirs(bucket_dir, exist_ok=True)

        if force_rerun:
            with self._lock:
                entry = self._load_entries_locked().get(cache_key)
            if isinstance(entry, dict):
                root_norm = os.path.normcase(os.path.normpath(os.path.abspath(bucket_dir)))
                for rel in entry.get("output_files") or []:
                    if not isinstance(rel, str):
                        continue
                    abs_file = os.path.normpath(os.path.abspath(os.path.join(self.output_dir, rel)))
                    if os.path.normcase(abs_file).startswith(root_norm + os.sep) and os.path.isfile(abs_file):
                        try:
                            os.remove(abs_file)
                        except OSError as exc:
                            logger.warning("强制重跑清理旧缓存文件失败 (%s): %s", abs_file, exc)
        return bucket_dir


def run_separation_with_cache(
    model_manager: ModelManager,
    cache_store: Optional[SourceCacheStore],
    input_path: str,
    output_dir: str,
    target_model: str,
    single_stem: Optional[str],
    allow_download: bool = False,
    use_cache: bool = False,
    force_rerun: bool = False,
) -> tuple[str, list[str], bool]:
    """Unified cache-aware separation used by both sync and async endpoints.

    Returns (resolved_model, output_files, cache_hit). On a cache hit the
    model_manager.separate() call is skipped entirely.
    """
    _, resolved_model = resolve_model_dir(model_manager.base_model_dir, target_model)

    if not use_cache:
        resolved_name, output_files = model_manager.separate(
            input_path,
            output_dir,
            target_model,
            single_stem,
            allow_download=allow_download,
        )
        return resolved_name, output_files, False

    store = cache_store or SourceCacheStore(output_dir)
    fmt_key = (model_manager.output_format or "WAV").strip().upper()

    if not force_rerun:
        cached_files = store.lookup(input_path, resolved_model, single_stem, fmt_key)
        if cached_files:
            logger.info("缓存命中，跳过推理: %s", input_path)
            return resolved_model, cached_files, True

    bucket_dir = store.prepare_bucket_dir(
        input_path,
        resolved_model,
        single_stem,
        fmt_key,
        force_rerun,
    )
    resolved_name, output_files = model_manager.separate(
        input_path,
        bucket_dir,
        target_model,
        single_stem,
        allow_download=allow_download,
    )
    store.store(input_path, resolved_name, single_stem, fmt_key, output_files)
    return resolved_name, output_files, False


class JobManager:
    """In-memory async job queue for non-blocking GUI separation."""

    def __init__(self, model_manager: ModelManager, max_completed: int = MAX_COMPLETED_JOBS) -> None:
        self._model_manager = model_manager
        self._max_completed = max_completed
        self._lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._completed_order: deque[str] = deque()

    def enqueue(
        self,
        input_path: str,
        output_dir: str,
        model_name: str,
        single_stem: Optional[str],
        allow_download: bool = False,
        use_cache: bool = False,
        force_rerun: bool = False,
    ) -> str:
        """Create a 12-char job_id and run separation in a background thread."""
        job_id = uuid.uuid4().hex[:12]
        with self._lock:
            self._jobs[job_id] = {
                "job_id": job_id,
                "status": "queued",
                "model_name": model_name,
                "started_at": None,
                "elapsed_sec": 0.0,
                "output_files": [],
                "cache_hit": False,
                "error": "",
            }

        worker = threading.Thread(
            target=self._run_job,
            args=(
                job_id,
                input_path,
                output_dir,
                model_name,
                single_stem,
                allow_download,
                use_cache,
                force_rerun,
            ),
            daemon=True,
        )
        worker.start()
        return job_id

    def _run_job(
        self,
        job_id: str,
        input_path: str,
        output_dir: str,
        model_name: str,
        single_stem: Optional[str],
        allow_download: bool,
        use_cache: bool = False,
        force_rerun: bool = False,
    ) -> None:
        started_at = time.monotonic()
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job["status"] = "running"
            job["started_at"] = started_at

        try:
            cache_store = SourceCacheStore(output_dir) if use_cache else None
            resolved_model, output_files, cache_hit = run_separation_with_cache(
                self._model_manager,
                cache_store,
                input_path,
                output_dir,
                model_name,
                single_stem,
                allow_download=allow_download,
                use_cache=use_cache,
                force_rerun=force_rerun,
            )
            elapsed = round(time.monotonic() - started_at, 2)
            with self._lock:
                job = self._jobs.get(job_id)
                if job is not None:
                    job["status"] = "done"
                    job["model_name"] = resolved_model
                    job["elapsed_sec"] = elapsed
                    job["output_files"] = output_files
                    job["cache_hit"] = cache_hit
                    job["error"] = ""
                    self._record_completed_locked(job_id)
        except Exception as exc:
            logger.exception("异步分离任务 %s 失败", job_id)
            elapsed = round(time.monotonic() - started_at, 2)
            with self._lock:
                job = self._jobs.get(job_id)
                if job is not None:
                    job["status"] = "error"
                    job["elapsed_sec"] = elapsed
                    job["output_files"] = []
                    job["error"] = str(exc)
                    self._record_completed_locked(job_id)

    def _record_completed_locked(self, job_id: str) -> None:
        self._completed_order.append(job_id)
        while len(self._completed_order) > self._max_completed:
            oldest_id = self._completed_order.popleft()
            self._jobs.pop(oldest_id, None)

    def get_job(self, job_id: str) -> Optional[dict[str, Any]]:
        """Return current snapshot for job_id or None if unknown."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            elapsed = job["elapsed_sec"]
            if job["status"] == "running" and job["started_at"] is not None:
                elapsed = round(time.monotonic() - job["started_at"], 2)
            return {
                "job_id": job["job_id"],
                "status": job["status"],
                "model_name": job["model_name"],
                "elapsed_sec": elapsed,
                "output_files": list(job["output_files"]),
                "cache_hit": bool(job.get("cache_hit", False)),
                "error": job["error"],
            }


class SeparateRequest(BaseModel):
    """Request schema for POST /separate and POST /separate/async."""

    input_path: str = Field(..., min_length=1, description="输入音频文件绝对路径")
    output_dir: str = Field(..., min_length=1, description="输出目录绝对路径")
    model_name: Optional[str] = Field(default=None, description="可选模型文件名")
    single_stem: Optional[str] = Field(default=None, description="可选单音轨过滤名")
    allow_download: bool = Field(
        default=False,
        description="是否允许分离中途自动下载缺失模型（默认 False，防止阻塞）",
    )
    use_cache: bool = Field(default=False, description="是否启用工程内源文件去重缓存")
    force_rerun: bool = Field(default=False, description="启用缓存时是否忽略已有缓存强制重新推理")


class PresetSaveRequest(BaseModel):
    """Request schema for POST /presets."""

    name: str = Field(..., min_length=1, description="预设名称")
    model_name: str = Field(..., min_length=1, description="模型文件名")
    single_stem: Optional[str] = Field(default="", description="目标音轨名")
    mute_original: bool = Field(default=True, description="处理后是否静音原 Item")


class PresetDeleteRequest(BaseModel):
    """Request schema for POST /presets/delete."""

    name: str = Field(..., min_length=1, description="待删除预设名称")


class ConfigUpdateRequest(BaseModel):
    """Request schema for POST /config."""

    model_file_dir: Optional[str] = Field(default=None, description="模型根目录")
    default_model: Optional[str] = Field(default=None, description="默认模型文件名")
    default_single_stem: Optional[str] = Field(default=None, description="默认目标音轨")
    default_mute_original: Optional[bool] = Field(default=None, description="默认是否静音原 Item")
    output_format: Optional[str] = Field(default=None, description="输出音频格式")
    preload_on_startup: Optional[bool] = Field(default=None, description="启动时是否预热默认模型")


def create_app(
    config: dict[str, Any],
    bound_port: int,
    status_path: Path,
    model_manager: ModelManager,
    model_catalog: Optional[ModelCatalog] = None,
    preset_store: Optional[PresetStore] = None,
    job_manager: Optional[JobManager] = None,
    config_path: Path = CONFIG_PATH,
) -> Any:
    """Create FastAPI (or Starlette fallback) ASGI application."""
    config_lock = threading.Lock()
    runtime_config = dict(config)
    pid = os.getpid()

    raw_initial_dir = str(runtime_config.get("model_file_dir") or "./models")
    catalog = model_catalog or ModelCatalog(raw_initial_dir)
    presets = preset_store or PresetStore(PRESETS_PATH)
    jobs = job_manager or JobManager(model_manager)

    def _snapshot_public_config() -> dict[str, Any]:
        with config_lock:
            raw_dir = str(runtime_config.get("model_file_dir") or "./models")
            return {
                "model_file_dir": raw_dir,
                "resolved_model_file_dir": catalog.resolved_dir,
                "default_model": str(runtime_config.get("default_model") or ""),
                "default_single_stem": str(runtime_config.get("default_single_stem") or ""),
                "default_mute_original": bool(runtime_config.get("default_mute_original", False)),
                "output_format": str(runtime_config.get("output_format") or "WAV"),
                "start_port": int(runtime_config.get("start_port", 18700)),
                "max_port": int(runtime_config.get("max_port", 18800)),
                "preload_on_startup": bool(runtime_config.get("preload_on_startup", False)),
            }

    @asynccontextmanager
    async def lifespan(_app: Any):
        with config_lock:
            host = str(runtime_config.get("host") or "127.0.0.1")
            default_model = str(runtime_config.get("default_model") or "")
            preload = bool(runtime_config.get("preload_on_startup", False))

        status_payload = {
            "host": host,
            "port": bound_port,
            "pid": pid,
            "service": SERVICE_NAME,
            "api_version": API_VERSION,
            "default_model": default_model,
        }
        write_status_file_atomic(status_path, status_payload)
        logger.info("已写入状态文件: %s (port=%d, pid=%d)", status_path, bound_port, pid)

        try:
            initial_scan = await asyncio.to_thread(catalog.scan)
            await asyncio.to_thread(presets.list_presets, initial_scan["models"])
        except Exception as exc:
            logger.warning("初始化扫描模型与预设失败: %s", exc)

        if preload and default_model.strip():
            try:
                await asyncio.to_thread(model_manager.preload, default_model)
                logger.info("启动预加载模型完成: %s", model_manager.loaded_model)
            except Exception as exc:
                logger.warning("启动预加载模型失败（服务仍将继续运行）: %s", exc)

        try:
            yield
        finally:
            model_manager.release()
            cleanup_status_file(status_path, pid)

    def build_health_payload() -> dict[str, Any]:
        with config_lock:
            default_model = str(runtime_config.get("default_model") or "")
        return {
            "status": "ok",
            "service": SERVICE_NAME,
            "api_version": API_VERSION,
            "loaded_model": model_manager.loaded_model,
            "default_model": default_model,
            "port": bound_port,
            "pid": pid,
        }

    def validate_separation_request(req: SeparateRequest) -> tuple[str, str, str]:
        raw_input = req.input_path.strip()
        raw_output_dir = req.output_dir.strip()
        if not raw_input:
            raise HTTPException(status_code=400, detail="input_path 不能为空。")
        if not raw_output_dir:
            raise HTTPException(status_code=400, detail="output_dir 不能为空。")

        abs_input = os.path.normpath(os.path.abspath(raw_input))
        if not os.path.isfile(abs_input):
            raise HTTPException(status_code=404, detail=f"输入音频文件不存在: {abs_input}")

        abs_output_dir = os.path.normpath(os.path.abspath(raw_output_dir))
        try:
            os.makedirs(abs_output_dir, exist_ok=True)
        except OSError as exc:
            raise HTTPException(
                status_code=500,
                detail=f"无法创建输出目录 {abs_output_dir}: {exc}",
            ) from exc

        with config_lock:
            default_model = str(runtime_config.get("default_model") or "").strip()
            raw_model_dir = str(runtime_config.get("model_file_dir") or "./models")

        target_model = (
            req.model_name.strip()
            if req.model_name and req.model_name.strip()
            else default_model
        )
        if not target_model:
            raise HTTPException(
                status_code=400,
                detail="未指定模型且当前未配置默认模型。请先运行配置工具（UVR_Config_Tool / config_gui.py）设置模型或在 REAPER 面板中选择本地模型。",
            )

        if not req.allow_download:
            local_model = find_local_model_file(raw_model_dir, target_model)
            if local_model is None:
                resolved_dir = resolve_model_file_dir(raw_model_dir, ensure_exists=False)
                raise HTTPException(
                    status_code=404,
                    detail=(
                        f"模型 {target_model} 尚未下载到本地目录（{resolved_dir}）。"
                        "请先运行配置工具（UVR_Config_Tool / config_gui.py）下载模型权重或检查模型目录，"
                        "避免在 REAPER 分离中途阻塞。"
                    ),
                )

        return abs_input, abs_output_dir, target_model

    async def execute_separation(req: SeparateRequest) -> dict[str, Any]:
        abs_input, abs_output_dir, target_model = validate_separation_request(req)

        try:
            resolved_model, output_files, cache_hit = await asyncio.to_thread(
                run_separation_with_cache,
                model_manager,
                None,
                abs_input,
                abs_output_dir,
                target_model,
                req.single_stem,
                req.allow_download,
                req.use_cache,
                req.force_rerun,
            )
        except DependencyMissingError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=f"找不到文件或模型: {exc}") from exc
        except Exception as exc:
            logger.exception("音频分离推理失败")
            raise HTTPException(status_code=500, detail=f"音频分离失败: {exc}") from exc

        return {
            "status": "ok",
            "model_name": resolved_model,
            "output_files": output_files,
            "cache_hit": cache_hit,
        }

    async def handle_get_config() -> dict[str, Any]:
        scan_result = await asyncio.to_thread(catalog.scan)
        return {
            "status": "ok",
            "api_version": API_VERSION,
            "config": _snapshot_public_config(),
            "model_count": len(scan_result["models"]),
        }

    async def handle_post_config(req: ConfigUpdateRequest) -> dict[str, Any]:
        dir_changed = False
        new_raw_dir: Optional[str] = None
        if req.model_file_dir is not None:
            candidate_raw = req.model_file_dir.strip() or "./models"
            try:
                catalog.update_model_dir(candidate_raw)
                new_raw_dir = candidate_raw
                dir_changed = True
            except OSError as exc:
                raise HTTPException(
                    status_code=400,
                    detail=f"模型目录无效或无法访问 ({candidate_raw}): {exc}",
                ) from exc

        with config_lock:
            if new_raw_dir is not None:
                runtime_config["model_file_dir"] = new_raw_dir
            if req.default_model is not None:
                runtime_config["default_model"] = req.default_model.strip()
            if req.default_single_stem is not None:
                runtime_config["default_single_stem"] = req.default_single_stem.strip()
            if req.default_mute_original is not None:
                runtime_config["default_mute_original"] = bool(req.default_mute_original)
            if req.output_format is not None:
                fmt = req.output_format.strip().upper()
                if fmt:
                    runtime_config["output_format"] = fmt
            if req.preload_on_startup is not None:
                runtime_config["preload_on_startup"] = bool(req.preload_on_startup)

            config_to_save = dict(runtime_config)
            active_raw_dir = str(runtime_config.get("model_file_dir") or "./models")
            active_fmt = str(runtime_config.get("output_format") or "WAV")
            active_host = str(runtime_config.get("host") or "127.0.0.1")
            active_default_model = str(runtime_config.get("default_model") or "")

        write_json_atomic(config_path, config_to_save, prefix="config_")
        model_manager.update_settings(active_raw_dir, active_fmt)

        write_status_file_atomic(
            status_path,
            {
                "host": active_host,
                "port": bound_port,
                "pid": pid,
                "service": SERVICE_NAME,
                "api_version": API_VERSION,
                "default_model": active_default_model,
            },
        )

        scan_result = await asyncio.to_thread(catalog.scan)
        if dir_changed:
            preset_items = await asyncio.to_thread(
                presets.refresh_for_new_model_dir,
                scan_result["models"],
            )
        else:
            preset_items = await asyncio.to_thread(
                presets.list_presets,
                scan_result["models"],
            )

        return {
            "status": "ok",
            "api_version": API_VERSION,
            "config": _snapshot_public_config(),
            "model_count": len(scan_result["models"]),
            "models": scan_result["models"],
            "recommended_downloads": scan_result["recommended_downloads"],
            "presets": preset_items,
        }

    async def handle_list_models() -> dict[str, Any]:
        return await asyncio.to_thread(catalog.scan)

    async def handle_list_presets() -> dict[str, Any]:
        scan_result = await asyncio.to_thread(catalog.scan)
        items = await asyncio.to_thread(presets.list_presets, scan_result["models"])
        return {"status": "ok", "presets": items}

    async def handle_save_preset(req: PresetSaveRequest) -> dict[str, Any]:
        if not req.name.strip():
            raise HTTPException(status_code=400, detail="预设名称不能为空。")
        if not req.model_name.strip():
            raise HTTPException(status_code=400, detail="模型文件名不能为空。")
        scan_result = await asyncio.to_thread(catalog.scan)
        items = await asyncio.to_thread(
            presets.save_preset,
            req.name,
            req.model_name,
            req.single_stem or "",
            req.mute_original,
            scan_result["models"],
        )
        return {"status": "ok", "presets": items}

    async def handle_delete_preset(req: PresetDeleteRequest) -> dict[str, Any]:
        if not req.name.strip():
            raise HTTPException(status_code=400, detail="预设名称不能为空。")
        scan_result = await asyncio.to_thread(catalog.scan)
        try:
            items = await asyncio.to_thread(
                presets.delete_preset,
                req.name,
                scan_result["models"],
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"预设不存在: {req.name.strip()}") from exc
        return {"status": "ok", "presets": items}

    async def handle_unload() -> dict[str, Any]:
        await asyncio.to_thread(model_manager.release)
        return {"status": "ok", "loaded_model": model_manager.loaded_model}

    async def handle_separate_async(req: SeparateRequest) -> dict[str, Any]:
        abs_input, abs_output_dir, target_model = validate_separation_request(req)
        job_id = jobs.enqueue(
            abs_input,
            abs_output_dir,
            target_model,
            req.single_stem,
            allow_download=req.allow_download,
            use_cache=req.use_cache,
            force_rerun=req.force_rerun,
        )
        return {"status": "queued", "job_id": job_id}

    async def handle_get_job(job_id: str) -> dict[str, Any]:
        snapshot = jobs.get_job(job_id)
        if snapshot is None:
            raise HTTPException(status_code=404, detail=f"任务不存在: {job_id}")
        return snapshot

    if USING_FASTAPI:
        app = FastAPI(title="REAPER UVR5 Bridge", version=API_VERSION, lifespan=lifespan)

        @app.get("/health")
        async def health_endpoint() -> dict[str, Any]:
            return build_health_payload()

        @app.get("/config")
        async def config_get_endpoint() -> dict[str, Any]:
            return await handle_get_config()

        @app.post("/config")
        async def config_post_endpoint(req: ConfigUpdateRequest) -> dict[str, Any]:
            return await handle_post_config(req)

        @app.get("/models")
        async def models_endpoint() -> dict[str, Any]:
            return await handle_list_models()

        @app.get("/presets")
        async def presets_list_endpoint() -> dict[str, Any]:
            return await handle_list_presets()

        @app.post("/presets")
        async def presets_save_endpoint(req: PresetSaveRequest) -> dict[str, Any]:
            return await handle_save_preset(req)

        @app.post("/presets/delete")
        async def presets_delete_endpoint(req: PresetDeleteRequest) -> dict[str, Any]:
            return await handle_delete_preset(req)

        @app.post("/unload")
        async def unload_endpoint() -> dict[str, Any]:
            return await handle_unload()

        @app.post("/separate")
        async def separate_endpoint(req: SeparateRequest) -> dict[str, Any]:
            return await execute_separation(req)

        @app.post("/separate/async")
        async def separate_async_endpoint(req: SeparateRequest) -> dict[str, Any]:
            return await handle_separate_async(req)

        @app.get("/jobs/{job_id}")
        async def job_status_endpoint(job_id: str) -> dict[str, Any]:
            return await handle_get_job(job_id)

        return app

    logger.warning(
        "未检测到 fastapi，已自动回退到 Starlette 兼容模式。"
        "建议安装完整依赖: pip install -r requirements.txt"
    )

    async def _parse_body(request: Request, model_cls: type[BaseModel]) -> Any:
        try:
            raw_body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"请求体不是合法 JSON: {exc}") from exc

        try:
            return model_cls.model_validate(raw_body)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=exc.errors()) from exc

    async def starlette_health(_request: Request) -> JSONResponse:
        return JSONResponse(build_health_payload())

    async def starlette_config_get(_request: Request) -> JSONResponse:
        return JSONResponse(await handle_get_config())

    async def starlette_config_post(request: Request) -> JSONResponse:
        parsed = await _parse_body(request, ConfigUpdateRequest)
        return JSONResponse(await handle_post_config(parsed))

    async def starlette_models(_request: Request) -> JSONResponse:
        return JSONResponse(await handle_list_models())

    async def starlette_presets_get(_request: Request) -> JSONResponse:
        return JSONResponse(await handle_list_presets())

    async def starlette_presets_save(request: Request) -> JSONResponse:
        parsed = await _parse_body(request, PresetSaveRequest)
        return JSONResponse(await handle_save_preset(parsed))

    async def starlette_presets_delete(request: Request) -> JSONResponse:
        parsed = await _parse_body(request, PresetDeleteRequest)
        return JSONResponse(await handle_delete_preset(parsed))

    async def starlette_unload(_request: Request) -> JSONResponse:
        return JSONResponse(await handle_unload())

    async def starlette_separate(request: Request) -> JSONResponse:
        parsed = await _parse_body(request, SeparateRequest)
        return JSONResponse(await execute_separation(parsed))

    async def starlette_separate_async(request: Request) -> JSONResponse:
        parsed = await _parse_body(request, SeparateRequest)
        return JSONResponse(await handle_separate_async(parsed))

    async def starlette_job_status(request: Request) -> JSONResponse:
        job_id = str(request.path_params.get("job_id", ""))
        return JSONResponse(await handle_get_job(job_id))

    async def http_exception_handler(_request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)

    return Starlette(
        routes=[
            Route("/health", starlette_health, methods=["GET"]),
            Route("/config", starlette_config_get, methods=["GET"]),
            Route("/config", starlette_config_post, methods=["POST"]),
            Route("/models", starlette_models, methods=["GET"]),
            Route("/presets", starlette_presets_get, methods=["GET"]),
            Route("/presets", starlette_presets_save, methods=["POST"]),
            Route("/presets/delete", starlette_presets_delete, methods=["POST"]),
            Route("/unload", starlette_unload, methods=["POST"]),
            Route("/separate", starlette_separate, methods=["POST"]),
            Route("/separate/async", starlette_separate_async, methods=["POST"]),
            Route("/jobs/{job_id}", starlette_job_status, methods=["GET"]),
        ],
        lifespan=lifespan,
        exception_handlers={HTTPException: http_exception_handler},
    )


def main() -> None:
    """Entrypoint for the REAPER-UVR5 Bridge server."""
    setup_logging()
    config = load_config()
    status_path = get_status_file_path()

    check_existing_instance(status_path)

    host = str(config.get("host") or "127.0.0.1")
    start_port = int(config.get("start_port", 18700))
    max_port = int(config.get("max_port", 18800))

    bound_sock, bound_port = bind_available_socket(host, start_port, max_port)
    pid = os.getpid()
    atexit.register(cleanup_status_file, status_path, pid)

    model_file_dir = str(config.get("model_file_dir") or DEFAULT_CONFIG["model_file_dir"])
    model_manager = ModelManager(
        base_model_dir=model_file_dir,
        output_format=str(config.get("output_format") or "WAV"),
    )
    model_catalog = ModelCatalog(raw_model_dir=model_file_dir)
    preset_store = PresetStore(presets_path=PRESETS_PATH)
    job_manager = JobManager(model_manager=model_manager)

    app = create_app(
        config=config,
        bound_port=bound_port,
        status_path=status_path,
        model_manager=model_manager,
        model_catalog=model_catalog,
        preset_store=preset_store,
        job_manager=job_manager,
    )

    uvicorn_config = uvicorn.Config(
        app=app,
        host=host,
        port=bound_port,
        log_level="info",
    )
    server = uvicorn.Server(uvicorn_config)

    print(
        f"[{SERVICE_NAME}] 启动中: http://{host}:{bound_port} (pid={pid})",
        flush=True,
    )
    print(
        f"[{SERVICE_NAME}] 如需修改模型目录或下载权重，请运行配置工具 config_gui.py / UVR_Config_Tool.exe",
        flush=True,
    )

    try:
        server.run(sockets=[bound_sock])
    finally:
        cleanup_status_file(status_path, pid)
        try:
            bound_sock.close()
        except OSError:
            pass


if __name__ == "__main__":
    main()
