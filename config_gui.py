"""Standalone light-theme desktop configuration & model download tool (UVR_Config_Tool).

Implemented strictly with Python standard library (tkinter / ttk / urllib / threading / json)
without importing torch, onnxruntime, or audio_separator, so PyInstaller can package it into
a lightweight ~10-15 MB executable.
"""

from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Optional
import urllib.error
import urllib.parse
import urllib.request

BASE_DIR = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent
)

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

MODEL_EXTENSIONS = {".onnx", ".pth", ".ckpt", ".yaml"}
SKIP_SCAN_DIRS = {"model_data", "mdx_c_configs", "__pycache__", ".git"}

# Official single-file release URLs sourced from python-audio-separator / TRvlvr model_repo.
MODEL_DOWNLOAD_CATALOG: list[dict[str, Any]] = [
    {
        "filename": "UVR-MDX-NET-Inst_HQ_3.onnx",
        "arch": "MDX-Net",
        "description": "高质量人声与伴奏分离（推荐首选，MDX-Net 主力模型）",
        "recommended_stems": ["", "Vocals", "Instrumental"],
        "default_stem": "Vocals",
        "url": "https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/UVR-MDX-NET-Inst_HQ_3.onnx",
        "fallback_urls": [
            "https://github.com/nomadkaraoke/python-audio-separator/releases/download/model-configs/UVR-MDX-NET-Inst_HQ_3.onnx"
        ],
    },
    {
        "filename": "UVR-MDX-NET-Voc_FT.onnx",
        "arch": "MDX-Net",
        "description": "人声精细提取模型（主唱与细节保留更好）",
        "recommended_stems": ["", "Vocals", "Instrumental"],
        "default_stem": "Vocals",
        "url": "https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/UVR-MDX-NET-Voc_FT.onnx",
        "fallback_urls": [
            "https://github.com/nomadkaraoke/python-audio-separator/releases/download/model-configs/UVR-MDX-NET-Voc_FT.onnx"
        ],
    },
    {
        "filename": "Kim_Vocal_2.onnx",
        "arch": "MDX-Net",
        "description": "流行人声分离（常用于人声提取与干声对照）",
        "recommended_stems": ["", "Vocals", "Instrumental"],
        "default_stem": "Vocals",
        "url": "https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/Kim_Vocal_2.onnx",
        "fallback_urls": [
            "https://github.com/nomadkaraoke/python-audio-separator/releases/download/model-configs/Kim_Vocal_2.onnx"
        ],
    },
    {
        "filename": "1_HP-UVR.pth",
        "arch": "VR Arch",
        "description": "VR 高通人声/伴奏分离（轻量高效）",
        "recommended_stems": ["", "Vocals", "Instrumental"],
        "default_stem": "Vocals",
        "url": "https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/1_HP-UVR.pth",
        "fallback_urls": [
            "https://github.com/nomadkaraoke/python-audio-separator/releases/download/model-configs/1_HP-UVR.pth"
        ],
    },
    {
        "filename": "UVR-DeEcho-DeReverb.pth",
        "arch": "VR Arch",
        "description": "去除人声回声与房间混响（推荐音轨 No Reverb）",
        "recommended_stems": ["", "No Reverb", "Reverb"],
        "default_stem": "No Reverb",
        "url": "https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/UVR-DeEcho-DeReverb.pth",
        "fallback_urls": [
            "https://github.com/nomadkaraoke/python-audio-separator/releases/download/model-configs/UVR-DeEcho-DeReverb.pth"
        ],
    },
    {
        "filename": "UVR-DeNoise-Lite.pth",
        "arch": "VR Arch",
        "description": "轻量底噪去除（推荐音轨 No Noise）",
        "recommended_stems": ["", "No Noise", "Noise"],
        "default_stem": "No Noise",
        "url": "https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/UVR-DeNoise-Lite.pth",
        "fallback_urls": [
            "https://github.com/nomadkaraoke/python-audio-separator/releases/download/model-configs/UVR-DeNoise-Lite.pth"
        ],
    },
]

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


def write_json_atomic(target_path: Path, payload: Any, prefix: str = "tmp_") -> None:
    """Atomically write JSON data via a same-directory temp file and os.replace."""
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
        ) as fh:
            tmp_path = fh.name
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target_path)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def resolve_model_dir(
    raw_dir: str,
    base_dir: Path = BASE_DIR,
    ensure_exists: bool = False,
) -> Path:
    """Resolve relative or absolute model_file_dir against base_dir."""
    cleaned = (raw_dir or "").strip() or "./models"
    expanded = os.path.expandvars(os.path.expanduser(cleaned))
    if os.path.isabs(expanded):
        resolved = Path(os.path.normpath(os.path.abspath(expanded)))
    else:
        resolved = Path(os.path.normpath(os.path.abspath(base_dir / expanded)))
    if ensure_exists:
        resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def load_config(base_dir: Path = BASE_DIR) -> dict[str, Any]:
    """Load config.json merged over config.example.json and defaults."""
    config = dict(DEFAULT_CONFIG)
    example_path = base_dir / "config.example.json"
    config_path = base_dir / "config.json"

    for candidate in (example_path, config_path):
        if candidate.is_file():
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    config.update(data)
            except Exception:
                pass
    return config


def save_config(config: dict[str, Any], base_dir: Path = BASE_DIR) -> Path:
    """Persist config dictionary atomically to base_dir/config.json."""
    merged = dict(DEFAULT_CONFIG)
    merged.update(config)
    config_path = base_dir / "config.json"
    write_json_atomic(config_path, merged, prefix="config_")
    return config_path


def _classify_model_arch(filename: str, rel_path: str, ext: str) -> str:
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


def _infer_stems_for_filename(filename: str, arch: str) -> list[str]:
    known = KNOWN_MODEL_SPECS_LOWER.get(filename.lower())
    if known is not None:
        return list(known[1]["recommended_stems"])
    fname_lower = filename.lower()
    if arch == "Demucs":
        if "6s" in fname_lower:
            return ["", "Vocals", "Drums", "Bass", "Other", "Guitar", "Piano"]
        return ["", "Vocals", "Drums", "Bass", "Other"]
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


def scan_local_models(model_dir: Path) -> list[dict[str, Any]]:
    """Recursively scan model_dir for runnable local UVR5 models."""
    models: list[dict[str, Any]] = []
    if not model_dir.is_dir():
        return models

    for dirpath, dirnames, filenames in os.walk(model_dir):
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
            rel_path = os.path.relpath(full_path, model_dir)
            arch = _classify_model_arch(fname, rel_path, ext)
            models.append(
                {
                    "filename": fname,
                    "arch": arch,
                    "rel_path": rel_path,
                    "size_mb": round(stat.st_size / (1024 * 1024), 1),
                    "recommended_stems": _infer_stems_for_filename(fname, arch),
                }
            )

    models.sort(key=lambda m: (m["arch"], m["filename"].lower(), m["rel_path"].lower()))
    return models


def detect_uvr_model_dirs() -> list[tuple[Path, int]]:
    """Scan drives C:-G: for existing UVR5 model folders and count models."""
    candidates: list[Path] = []
    subpaths = (
        Path("Program Files (x86)") / "Ultimate Vocal Remover" / "models",
        Path("Program Files") / "Ultimate Vocal Remover" / "models",
        Path("Ultimate Vocal Remover") / "models",
        Path("UVR5") / "models",
        Path("UVR") / "models",
    )
    for drive in "CDEFG":
        root = Path(f"{drive}:\\")
        if not root.exists():
            continue
        for sub in subpaths:
            candidates.append(root / sub)

    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        candidates.append(Path(local_app) / "Programs" / "Ultimate Vocal Remover" / "models")

    found: list[tuple[Path, int]] = []
    seen: set[str] = set()
    for path in candidates:
        norm = os.path.normcase(os.path.abspath(path))
        if norm in seen:
            continue
        seen.add(norm)
        if path.is_dir():
            found.append((path, len(scan_local_models(path))))
    return found


def sync_presets_for_local_models(
    model_dir: Path,
    base_dir: Path = BASE_DIR,
) -> list[dict[str, Any]]:
    """Sync presets.json strictly against locally available models."""
    presets_path = base_dir / "presets.json"
    scanned = scan_local_models(model_dir)
    avail_by_lower = {m["filename"].lower(): m for m in scanned}

    existing: list[dict[str, Any]] = []
    if presets_path.is_file():
        try:
            raw = json.loads(presets_path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                for item in raw:
                    if isinstance(item, dict) and str(item.get("name", "")).strip():
                        mname = str(item.get("model_name", "")).strip()
                        if mname.lower() in avail_by_lower or (mname and os.path.isfile(mname)):
                            existing.append(
                                {
                                    "name": str(item["name"]).strip(),
                                    "model_name": mname,
                                    "single_stem": str(item.get("single_stem") or "").strip(),
                                    "mute_original": bool(item.get("mute_original", True)),
                                }
                            )
        except Exception:
            existing = []

    covered_models = {p["model_name"].lower() for p in existing}
    seen_names = {p["name"] for p in existing}

    for model_info in scanned:
        fname = model_info["filename"]
        if fname.lower() in covered_models:
            continue
        known = KNOWN_MODEL_SPECS_LOWER.get(fname.lower())
        if known is not None:
            for tpl in known[1].get("presets", []):
                pname = str(tpl["name"])
                if pname in seen_names:
                    continue
                seen_names.add(pname)
                existing.append(
                    {
                        "name": pname,
                        "model_name": fname,
                        "single_stem": str(tpl.get("single_stem", "")),
                        "mute_original": bool(tpl.get("mute_original", True)),
                    }
                )
        else:
            stems = model_info.get("recommended_stems") or [""]
            default_stem = str(stems[1]) if len(stems) > 1 else ""
            pname = f"默认分离 ({os.path.splitext(fname)[0]})"
            if pname not in seen_names:
                seen_names.add(pname)
                existing.append(
                    {
                        "name": pname,
                        "model_name": fname,
                        "single_stem": default_stem,
                        "mute_original": True,
                    }
                )

    write_json_atomic(presets_path, existing, prefix="presets_")
    return existing


def get_status_file_path() -> Path:
    """Return %LOCALAPPDATA%\\reaper_uvr_bridge\\server.json path."""
    local_app = os.environ.get("LOCALAPPDATA") or os.path.join(
        os.path.expanduser("~"), "AppData", "Local"
    )
    return Path(local_app) / "reaper_uvr_bridge" / "server.json"


def sync_running_server_config(config: dict[str, Any]) -> tuple[bool, str]:
    """If reaper-uvr-bridge server is running locally, hot-sync via POST /config."""
    status_path = get_status_file_path()
    if not status_path.is_file():
        return False, "本地服务未运行，配置已保存，将在下次启动服务时生效。"

    try:
        st = json.loads(status_path.read_text(encoding="utf-8"))
        port = int(st["port"])
    except Exception:
        return False, "未能解析 server.json，配置已保存到磁盘。"

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    health_req = urllib.request.Request(f"http://127.0.0.1:{port}/health", method="GET")
    try:
        with opener.open(health_req, timeout=1.0) as resp:
            h = json.loads(resp.read().decode("utf-8"))
        if h.get("service") != "reaper-uvr-bridge":
            return False, "端口服务非 reaper-uvr-bridge，配置已保存到磁盘。"
    except Exception:
        return False, "本地服务当前未响应，配置已保存到磁盘。"

    payload = json.dumps(
        {
            "model_file_dir": config.get("model_file_dir", "./models"),
            "default_model": config.get("default_model", ""),
            "default_single_stem": config.get("default_single_stem", ""),
            "default_mute_original": bool(config.get("default_mute_original", False)),
            "output_format": config.get("output_format", "WAV"),
            "preload_on_startup": bool(config.get("preload_on_startup", False)),
        }
    ).encode("utf-8")
    post_req = urllib.request.Request(
        f"http://127.0.0.1:{port}/config",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with opener.open(post_req, timeout=3.0) as resp:
            res = json.loads(resp.read().decode("utf-8"))
        cnt = res.get("model_count", "?")
        return True, f"已同步到运行中的服务 (:{port})，检测到 {cnt} 个模型。"
    except Exception as exc:
        return False, f"配置已落盘，但热同步服务失败: {exc}"


def run_environment_check(base_dir: Path = BASE_DIR) -> dict[str, Any]:
    """Check Python/.venv, ffmpeg, PyInstaller, and %LOCALAPPDATA% write permissions."""
    venv_python = base_dir / ".venv" / "Scripts" / "python.exe"
    alt_venv_python = base_dir / "venv" / "Scripts" / "python.exe"
    if venv_python.is_file():
        python_status = f"已就绪 (.venv): {venv_python}"
    elif alt_venv_python.is_file():
        python_status = f"已就绪 (venv): {alt_venv_python}"
    else:
        sys_py = shutil.which("python")
        python_status = f"未发现本地 .venv，系统 Python: {sys_py or '未找到'}"

    ffmpeg_path = shutil.which("ffmpeg")
    ffmpeg_ok = bool(ffmpeg_path)
    ffmpeg_status = f"已安装: {ffmpeg_path}" if ffmpeg_path else "未检测到 ffmpeg（可执行 winget install Gyan.FFmpeg）"

    status_dir = get_status_file_path().parent
    probe_file = status_dir / ".write_probe.tmp"
    localappdata_ok = False
    icacls_hint = ""
    try:
        status_dir.mkdir(parents=True, exist_ok=True)
        probe_file.write_text("ok", encoding="utf-8")
        probe_file.unlink()
        localappdata_ok = True
        localappdata_status = f"写入正常: {status_dir}"
    except PermissionError as exc:
        localappdata_status = f"写入被拒绝 ({exc})"
        icacls_hint = (
            f'icacls "{base_dir / ".venv"}" /setintegritylevel "(OI)(CI)Medium" /T\n'
            f'icacls "{status_dir}" /setintegritylevel "(OI)(CI)Medium" /T'
        )
    except OSError as exc:
        localappdata_status = f"访问异常 ({exc})"

    lines = [
        f"• 工具目录: {base_dir}",
        f"• Python 环境: {python_status}",
        f"• FFmpeg: {ffmpeg_status}",
        f"• 状态目录权限: {localappdata_status}",
    ]
    if icacls_hint:
        lines.append("• 修复命令（普通 PowerShell / CMD 运行）:\n" + icacls_hint)

    return {
        "base_dir": str(base_dir),
        "venv_exists": venv_python.is_file() or alt_venv_python.is_file(),
        "ffmpeg_ok": ffmpeg_ok,
        "localappdata_ok": localappdata_ok,
        "icacls_hint": icacls_hint,
        "summary_text": "\n".join(lines),
    }


def download_file_atomic(
    url: str,
    dest_path: Path,
    fallback_urls: Optional[list[str]] = None,
    progress_cb: Optional[Callable[[int, int, float], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    timeout_sec: float = 30.0,
) -> Path:
    """Stream-download URL to <dest_path>.part and atomically rename via os.replace."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    part_path = dest_path.with_name(dest_path.name + ".part")
    candidates = [url, *(fallback_urls or [])]
    last_error: Optional[Exception] = None

    for candidate_url in candidates:
        if cancel_event and cancel_event.is_set():
            raise InterruptedError("下载已取消。")

        if part_path.exists():
            try:
                part_path.unlink()
            except OSError:
                pass

        req = urllib.request.Request(
            candidate_url,
            headers={"User-Agent": "REAPER-UVR-Bridge-ConfigTool/2.2"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                total_header = resp.headers.get("Content-Length")
                total_bytes = int(total_header) if total_header and total_header.isdigit() else 0
                downloaded = 0
                start_ts = time.monotonic()

                with part_path.open("wb") as out_fh:
                    while True:
                        if cancel_event and cancel_event.is_set():
                            raise InterruptedError("用户取消了下载。")
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        out_fh.write(chunk)
                        downloaded += len(chunk)
                        elapsed = max(0.001, time.monotonic() - start_ts)
                        speed_bps = downloaded / elapsed
                        if progress_cb is not None:
                            progress_cb(downloaded, total_bytes, speed_bps)

                os.replace(part_path, dest_path)
                return dest_path
        except InterruptedError:
            if part_path.exists():
                try:
                    part_path.unlink()
                except OSError:
                    pass
            raise
        except Exception as exc:
            last_error = exc
            if part_path.exists():
                try:
                    part_path.unlink()
                except OSError:
                    pass

    raise RuntimeError(f"下载失败: {last_error}")


def _enable_windows_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def launch_gui() -> None:
    """Launch the light-theme Tkinter configuration & model download window."""
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    _enable_windows_dpi_awareness()

    root = tk.Tk()
    root.title("REAPER UVR5 Bridge · 配置与模型管理工具")
    root.geometry("820x610")
    root.minsize(740, 540)
    root.configure(bg="#F7F8FA")

    style = ttk.Style(root)
    for theme_name in ("vista", "xpnative", "clam"):
        if theme_name in style.theme_names():
            style.theme_use(theme_name)
            break

    base_font = ("Microsoft YaHei", 9)
    bold_font = ("Microsoft YaHei", 9, "bold")
    style.configure(".", font=base_font, background="#F7F8FA", foreground="#1E293B")
    style.configure("Card.TFrame", background="#FFFFFF")
    style.configure("Card.TLabelframe", background="#FFFFFF")
    style.configure("Card.TLabelframe.Label", background="#FFFFFF", font=bold_font, foreground="#1E293B")
    style.configure("TLabel", background="#F7F8FA", foreground="#1E293B")
    style.configure("Card.TLabel", background="#FFFFFF", foreground="#1E293B")
    style.configure("Muted.TLabel", background="#FFFFFF", foreground="#64748B")
    style.configure("TCheckbutton", background="#FFFFFF", foreground="#1E293B")
    style.configure("Primary.TButton", font=bold_font)
    style.configure("Treeview", rowheight=24, font=base_font)
    style.configure("Treeview.Heading", font=bold_font)

    cfg = load_config(BASE_DIR)
    local_models_cache: list[dict[str, Any]] = []
    download_thread: Optional[threading.Thread] = None
    cancel_event = threading.Event()

    notebook = ttk.Notebook(root)
    notebook.pack(fill=tk.BOTH, expand=True, padx=12, pady=(10, 4))

    tab_cfg = ttk.Frame(notebook, padding=10)
    tab_dl = ttk.Frame(notebook, padding=10)
    notebook.add(tab_cfg, text="  基础配置  ")
    notebook.add(tab_dl, text="  模型权重下载  ")

    status_var = tk.StringVar(value="就绪。修改后点击「保存配置」即可生效。")
    status_bar = ttk.Label(root, textvariable=status_var, foreground="#475569", padding=(14, 4))
    status_bar.pack(fill=tk.X, side=tk.BOTTOM)

    # ---------------- Tab 1: Basic Config ----------------
    dir_frame = ttk.LabelFrame(tab_cfg, text="模型目录设置", style="Card.TLabelframe", padding=10)
    dir_frame.pack(fill=tk.X, pady=(0, 8))

    model_dir_var = tk.StringVar(value=str(cfg.get("model_file_dir") or "./models"))
    resolved_dir_var = tk.StringVar(value="")

    dir_row = ttk.Frame(dir_frame, style="Card.TFrame")
    dir_row.pack(fill=tk.X)
    dir_entry = ttk.Entry(dir_row, textvariable=model_dir_var)
    dir_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))

    def get_active_model_dir(ensure_exists: bool = False) -> Path:
        return resolve_model_dir(model_dir_var.get(), BASE_DIR, ensure_exists=ensure_exists)

    def update_resolved_hint() -> None:
        resolved_dir_var.set(f"解析后绝对路径: {get_active_model_dir(False)}")

    def on_browse_dir() -> None:
        current = get_active_model_dir(False)
        initial = str(current) if current.is_dir() else str(BASE_DIR)
        selected = filedialog.askdirectory(title="选择 UVR5 模型目录", initialdir=initial)
        if selected:
            model_dir_var.set(selected)
            refresh_models_and_views()

    def on_auto_detect_uvr() -> None:
        found = detect_uvr_model_dirs()
        if not found:
            messagebox.showinfo(
                "自动探测",
                "未在常见盘符（C:-G:）检测到 Ultimate Vocal Remover 模型目录。\n"
                "可点击「浏览文件夹...」手动指定，或使用内置 ./models 到第二页签下载。",
            )
            return
        if len(found) == 1:
            model_dir_var.set(str(found[0][0]))
            refresh_models_and_views()
            status_var.set(f"已选择探测到的目录: {found[0][0]}（共 {found[0][1]} 个模型）")
            return
        # Pick the one with most models first
        found.sort(key=lambda item: item[1], reverse=True)
        model_dir_var.set(str(found[0][0]))
        refresh_models_and_views()
        status_var.set(f"已选择探测到的目录: {found[0][0]}（共 {found[0][1]} 个模型）")

    def on_use_builtin_models() -> None:
        model_dir_var.set("./models")
        resolve_model_dir("./models", BASE_DIR, ensure_exists=True)
        refresh_models_and_views()
        status_var.set("已切换为内置相对目录 ./models。")

    ttk.Button(dir_row, text="浏览文件夹...", command=on_browse_dir).pack(side=tk.LEFT, padx=2)
    ttk.Button(dir_row, text="自动探测 UVR5", command=on_auto_detect_uvr).pack(side=tk.LEFT, padx=2)
    ttk.Button(dir_row, text="使用内置 ./models", command=on_use_builtin_models).pack(side=tk.LEFT, padx=(2, 0))
    ttk.Label(dir_frame, textvariable=resolved_dir_var, style="Muted.TLabel").pack(anchor=tk.W, pady=(5, 0))

    # Local Models Treeview
    models_frame = ttk.LabelFrame(tab_cfg, text="本地已就绪模型", style="Card.TLabelframe", padding=10)
    models_frame.pack(fill=tk.BOTH, expand=True, pady=(0, 8))

    tree_wrap = ttk.Frame(models_frame, style="Card.TFrame")
    tree_wrap.pack(fill=tk.BOTH, expand=True)
    local_tree = ttk.Treeview(
        tree_wrap,
        columns=("filename", "arch", "size", "rel_path"),
        show="headings",
        height=7,
    )
    local_tree.heading("filename", text="模型文件名")
    local_tree.heading("arch", text="架构")
    local_tree.heading("size", text="体积 (MB)")
    local_tree.heading("rel_path", text="相对路径")
    local_tree.column("filename", width=240, anchor=tk.W)
    local_tree.column("arch", width=85, anchor=tk.CENTER)
    local_tree.column("size", width=85, anchor=tk.E)
    local_tree.column("rel_path", width=310, anchor=tk.W)
    tree_scroll = ttk.Scrollbar(tree_wrap, orient=tk.VERTICAL, command=local_tree.yview)
    local_tree.configure(yscrollcommand=tree_scroll.set)
    local_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    tree_scroll.pack(side=tk.RIGHT, fill=tk.Y)

    # Default Separation Config
    sep_frame = ttk.LabelFrame(tab_cfg, text="默认分离参数（供快捷键脚本与面板读取）", style="Card.TLabelframe", padding=10)
    sep_frame.pack(fill=tk.X, pady=(0, 8))

    default_model_var = tk.StringVar(value=str(cfg.get("default_model") or ""))
    default_stem_var = tk.StringVar(value=str(cfg.get("default_single_stem") or ""))
    mute_orig_var = tk.BooleanVar(value=bool(cfg.get("default_mute_original", False)))
    start_port_var = tk.StringVar(value=str(cfg.get("start_port", 18700)))
    output_fmt_var = tk.StringVar(value=str(cfg.get("output_format") or "WAV"))

    row1 = ttk.Frame(sep_frame, style="Card.TFrame")
    row1.pack(fill=tk.X, pady=(0, 6))
    ttk.Label(row1, text="默认模型:", style="Card.TLabel", width=10).pack(side=tk.LEFT)
    model_combo = ttk.Combobox(row1, textvariable=default_model_var, state="normal")
    model_combo.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 12))
    ttk.Label(row1, text="目标音轨:", style="Card.TLabel", width=9).pack(side=tk.LEFT)
    stem_combo = ttk.Combobox(row1, textvariable=default_stem_var, width=22, state="normal")
    stem_combo.pack(side=tk.LEFT)

    row2 = ttk.Frame(sep_frame, style="Card.TFrame")
    row2.pack(fill=tk.X)
    ttk.Checkbutton(
        row2,
        text="处理完成后静音原 Item",
        variable=mute_orig_var,
        style="TCheckbutton",
    ).pack(side=tk.LEFT, padx=(0, 20))
    ttk.Label(row2, text="起始端口:", style="Card.TLabel").pack(side=tk.LEFT, padx=(0, 4))
    ttk.Entry(row2, textvariable=start_port_var, width=8).pack(side=tk.LEFT, padx=(0, 16))
    ttk.Label(row2, text="输出格式:", style="Card.TLabel").pack(side=tk.LEFT, padx=(0, 4))
    ttk.Combobox(
        row2,
        textvariable=output_fmt_var,
        values=["WAV", "FLAC", "MP3"],
        width=8,
        state="readonly",
    ).pack(side=tk.LEFT)

    def refresh_stem_choices(*_args: Any) -> None:
        selected_name = default_model_var.get().strip()
        matched = next(
            (m for m in local_models_cache if m["filename"].lower() == selected_name.lower()),
            None,
        )
        if matched:
            stems = matched["recommended_stems"]
        else:
            stems = _infer_stems_for_filename(selected_name, "Other")
        display_values = ["全部音轨" if s == "" else s for s in stems]
        stem_combo["values"] = display_values
        cur = default_stem_var.get().strip()
        if cur == "":
            default_stem_var.set("全部音轨")

    model_combo.bind("<<ComboboxSelected>>", refresh_stem_choices)

    def on_local_tree_select(_event: Any) -> None:
        sel = local_tree.selection()
        if not sel:
            return
        vals = local_tree.item(sel[0], "values")
        if vals:
            default_model_var.set(vals[0])
            refresh_stem_choices()

    local_tree.bind("<<TreeviewSelect>>", on_local_tree_select)

    # Bottom Action Buttons
    btn_row = ttk.Frame(tab_cfg)
    btn_row.pack(fill=tk.X)

    def collect_config_dict() -> dict[str, Any]:
        stem_val = default_stem_var.get().strip()
        if stem_val == "全部音轨":
            stem_val = ""
        try:
            port_num = int(start_port_var.get().strip() or "18700")
        except ValueError:
            port_num = 18700
        return {
            **load_config(BASE_DIR),
            "model_file_dir": model_dir_var.get().strip() or "./models",
            "default_model": default_model_var.get().strip(),
            "default_single_stem": stem_val,
            "default_mute_original": bool(mute_orig_var.get()),
            "start_port": port_num,
            "max_port": max(port_num + 100, 18800),
            "output_format": (output_fmt_var.get().strip() or "WAV").upper(),
        }

    def on_save_config() -> None:
        new_cfg = collect_config_dict()
        resolve_model_dir(new_cfg["model_file_dir"], BASE_DIR, ensure_exists=True)
        save_config(new_cfg, BASE_DIR)
        synced, msg = sync_running_server_config(new_cfg)
        refresh_models_and_views()
        status_var.set(msg)
        messagebox.showinfo("保存成功", f"配置已写入 config.json。\n{msg}")

    def on_sync_presets() -> None:
        mdir = get_active_model_dir(ensure_exists=True)
        synced_presets = sync_presets_for_local_models(mdir, BASE_DIR)
        status_var.set(f"已按本地模型同步预设：共 {len(synced_presets)} 条。")
        messagebox.showinfo(
            "同步预设完成",
            f"已根据当前目录中的本地模型更新 presets.json，共 {len(synced_presets)} 条可用预设。",
        )

    def on_env_check() -> None:
        res = run_environment_check(BASE_DIR)
        messagebox.showinfo("环境体检报告", res["summary_text"])

    ttk.Button(btn_row, text="保存配置", style="Primary.TButton", command=on_save_config).pack(side=tk.LEFT, padx=(0, 6))
    ttk.Button(btn_row, text="按本地模型同步预设", command=on_sync_presets).pack(side=tk.LEFT, padx=4)
    ttk.Button(btn_row, text="环境体检", command=on_env_check).pack(side=tk.LEFT, padx=4)
    ttk.Button(btn_row, text="刷新模型列表", command=lambda: refresh_models_and_views()).pack(side=tk.RIGHT)

    # ---------------- Tab 2: Model Download ----------------
    dl_top = ttk.LabelFrame(tab_dl, text="推荐单文件 UVR5 模型（官方直链下载）", style="Card.TLabelframe", padding=10)
    dl_top.pack(fill=tk.BOTH, expand=True, pady=(0, 8))

    dl_wrap = ttk.Frame(dl_top, style="Card.TFrame")
    dl_wrap.pack(fill=tk.BOTH, expand=True)
    dl_tree = ttk.Treeview(
        dl_wrap,
        columns=("filename", "arch", "stems", "status", "desc"),
        show="headings",
        height=7,
    )
    dl_tree.heading("filename", text="模型文件名")
    dl_tree.heading("arch", text="架构")
    dl_tree.heading("stems", text="推荐音轨")
    dl_tree.heading("status", text="本地状态")
    dl_tree.heading("desc", text="用途说明")
    dl_tree.column("filename", width=205, anchor=tk.W)
    dl_tree.column("arch", width=75, anchor=tk.CENTER)
    dl_tree.column("stems", width=130, anchor=tk.W)
    dl_tree.column("status", width=75, anchor=tk.CENTER)
    dl_tree.column("desc", width=240, anchor=tk.W)
    dl_scroll = ttk.Scrollbar(dl_wrap, orient=tk.VERTICAL, command=dl_tree.yview)
    dl_tree.configure(yscrollcommand=dl_scroll.set)
    dl_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    dl_scroll.pack(side=tk.RIGHT, fill=tk.Y)

    dl_btn_row = ttk.Frame(dl_top, style="Card.TFrame")
    dl_btn_row.pack(fill=tk.X, pady=(8, 0))

    custom_frame = ttk.LabelFrame(tab_dl, text="自定义直链下载（高级）", style="Card.TLabelframe", padding=10)
    custom_frame.pack(fill=tk.X, pady=(0, 8))
    custom_url_var = tk.StringVar(value="")
    custom_name_var = tk.StringVar(value="")

    crow1 = ttk.Frame(custom_frame, style="Card.TFrame")
    crow1.pack(fill=tk.X, pady=(0, 6))
    ttk.Label(crow1, text="直链 URL:", style="Card.TLabel", width=10).pack(side=tk.LEFT)
    ttk.Entry(crow1, textvariable=custom_url_var).pack(side=tk.LEFT, fill=tk.X, expand=True)

    crow2 = ttk.Frame(custom_frame, style="Card.TFrame")
    crow2.pack(fill=tk.X)
    ttk.Label(crow2, text="保存文件名:", style="Card.TLabel", width=10).pack(side=tk.LEFT)
    ttk.Entry(crow2, textvariable=custom_name_var, width=34).pack(side=tk.LEFT, padx=(0, 8))

    prog_frame = ttk.LabelFrame(tab_dl, text="下载进度", style="Card.TLabelframe", padding=10)
    prog_frame.pack(fill=tk.X)
    progress_var = tk.DoubleVar(value=0.0)
    progress_text_var = tk.StringVar(value="等待操作。")
    progress_bar = ttk.Progressbar(prog_frame, variable=progress_var, maximum=100.0, mode="determinate")
    progress_bar.pack(fill=tk.X, pady=(0, 4))
    ttk.Label(prog_frame, textvariable=progress_text_var, style="Muted.TLabel").pack(anchor=tk.W)

    def set_download_controls_busy(busy: bool) -> None:
        state_val = tk.DISABLED if busy else tk.NORMAL
        btn_dl_selected.configure(state=state_val)
        btn_dl_custom.configure(state=state_val)
        btn_cancel_dl.configure(state=tk.NORMAL if busy else tk.DISABLED)

    def start_download_task(
        url: str,
        filename: str,
        fallback_urls: Optional[list[str]] = None,
    ) -> None:
        nonlocal download_thread
        if download_thread is not None and download_thread.is_alive():
            messagebox.showwarning("正在下载", "当前已有下载任务在进行中，请稍候或先取消。")
            return

        target_dir = get_active_model_dir(ensure_exists=True)
        dest_path = target_dir / filename
        cancel_event.clear()
        progress_var.set(0.0)
        progress_text_var.set(f"正在连接下载源: {filename} ...")
        set_download_controls_busy(True)

        def on_progress(done_bytes: int, total_bytes: int, speed_bps: float) -> None:
            done_mb = done_bytes / (1024 * 1024)
            speed_mb = speed_bps / (1024 * 1024)
            if total_bytes > 0:
                total_mb = total_bytes / (1024 * 1024)
                pct = min(100.0, (done_bytes / total_bytes) * 100.0)
                root.after(
                    0,
                    lambda: (
                        progress_var.set(pct),
                        progress_text_var.set(
                            f"正在下载 {filename}: {done_mb:.1f} / {total_mb:.1f} MB ({pct:.1f}%) · {speed_mb:.2f} MB/s"
                        ),
                    ),
                )
            else:
                root.after(
                    0,
                    lambda: progress_text_var.set(
                        f"正在下载 {filename}: {done_mb:.1f} MB · {speed_mb:.2f} MB/s"
                    ),
                )

        def worker() -> None:
            try:
                final_path = download_file_atomic(
                    url=url,
                    dest_path=dest_path,
                    fallback_urls=fallback_urls,
                    progress_cb=on_progress,
                    cancel_event=cancel_event,
                )
                # Also sync config & presets if current directory has no default_model yet
                root.after(0, lambda: on_download_finished(final_path, None))
            except Exception as exc:
                root.after(0, lambda e=exc: on_download_finished(None, e))

        def on_download_finished(final_path: Optional[Path], err: Optional[Exception]) -> None:
            set_download_controls_busy(False)
            if err is not None:
                progress_var.set(0.0)
                progress_text_var.set(f"下载失败: {err}")
                status_var.set(f"下载失败: {err}")
                if not isinstance(err, InterruptedError):
                    messagebox.showerror("下载失败", str(err))
                return

            progress_var.set(100.0)
            progress_text_var.set(f"下载完成: {final_path}")
            status_var.set(f"模型已下载就绪: {final_path.name if final_path else filename}")
            refresh_models_and_views()
            if final_path and not default_model_var.get().strip():
                default_model_var.set(final_path.name)
                refresh_stem_choices()

        download_thread = threading.Thread(target=worker, daemon=True)
        download_thread.start()

    def on_download_selected() -> None:
        sel = dl_tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先在上方列表中选中一个模型。")
            return
        idx = int(sel[0])
        item = MODEL_DOWNLOAD_CATALOG[idx]
        start_download_task(
            url=item["url"],
            filename=item["filename"],
            fallback_urls=item.get("fallback_urls"),
        )

    def on_download_custom() -> None:
        url = custom_url_var.get().strip()
        if not url.startswith("https://"):
            messagebox.showwarning("链接无效", "请输入合法的 https:// 模型文件直链 URL。")
            return
        fname = custom_name_var.get().strip()
        if not fname:
            parsed = urllib.parse.urlparse(url)
            fname = os.path.basename(parsed.path)
        if not fname:
            messagebox.showwarning("缺少文件名", "请填写保存文件名（含扩展名，如 .onnx / .pth）。")
            return
        start_download_task(url=url, filename=fname)

    def on_cancel_download() -> None:
        cancel_event.set()
        progress_text_var.set("正在取消并清理临时文件...")

    def on_open_model_dir() -> None:
        mdir = get_active_model_dir(ensure_exists=True)
        if sys.platform == "win32":
            os.startfile(str(mdir))
        else:
            subprocess.Popen(["xdg-open", str(mdir)])

    btn_dl_selected = ttk.Button(
        dl_btn_row,
        text="下载选中模型到模型目录",
        style="Primary.TButton",
        command=on_download_selected,
    )
    btn_dl_selected.pack(side=tk.LEFT, padx=(0, 6))
    btn_cancel_dl = ttk.Button(dl_btn_row, text="取消下载", state=tk.DISABLED, command=on_cancel_download)
    btn_cancel_dl.pack(side=tk.LEFT, padx=4)
    ttk.Button(dl_btn_row, text="打开模型目录", command=on_open_model_dir).pack(side=tk.RIGHT)

    btn_dl_custom = ttk.Button(crow2, text="下载自定义链接", command=on_download_custom)
    btn_dl_custom.pack(side=tk.LEFT)

    def refresh_models_and_views() -> None:
        nonlocal local_models_cache
        update_resolved_hint()
        mdir = get_active_model_dir(ensure_exists=False)
        local_models_cache = scan_local_models(mdir)

        for iid in local_tree.get_children():
            local_tree.delete(iid)
        for idx, m in enumerate(local_models_cache):
            local_tree.insert(
                "",
                tk.END,
                iid=str(idx),
                values=(m["filename"], m["arch"], f"{m['size_mb']:.1f}", m["rel_path"]),
            )

        local_names = [m["filename"] for m in local_models_cache]
        model_combo["values"] = local_names
        refresh_stem_choices()

        local_lower = {name.lower() for name in local_names}
        for iid in dl_tree.get_children():
            dl_tree.delete(iid)
        for idx, rec in enumerate(MODEL_DOWNLOAD_CATALOG):
            ready = rec["filename"].lower() in local_lower
            stems_str = " / ".join(s for s in rec["recommended_stems"] if s)
            dl_tree.insert(
                "",
                tk.END,
                iid=str(idx),
                values=(
                    rec["filename"],
                    rec["arch"],
                    stems_str,
                    "已就绪" if ready else "未下载",
                    rec["description"],
                ),
            )

    refresh_models_and_views()
    root.mainloop()


if __name__ == "__main__":
    launch_gui()
