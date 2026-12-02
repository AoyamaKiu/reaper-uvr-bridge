"""Interactive configuration wizard for REAPER-UVR5 Bridge.

Detects existing Ultimate Vocal Remover model directories across drives C:-G:,
allows drag-and-drop custom directory or ./models auto-download mode,
writes config.json atomically, and checks %LOCALAPPDATA% write permissions.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
CONFIG_EXAMPLE_PATH = BASE_DIR / "config.example.json"

MODEL_EXTENSIONS = {".onnx", ".pth", ".ckpt", ".yaml"}
SKIP_SCAN_DIRS = {"model_data", "mdx_c_configs", "__pycache__", ".git"}


def load_template_config() -> dict[str, Any]:
    """Load config.example.json or return clean default values."""
    defaults: dict[str, Any] = {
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
    if CONFIG_EXAMPLE_PATH.is_file():
        try:
            loaded = json.loads(CONFIG_EXAMPLE_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                defaults.update(loaded)
        except Exception:
            pass
    if CONFIG_PATH.is_file():
        try:
            existing = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(existing, dict):
                defaults.update(existing)
        except Exception:
            pass
    return defaults


def write_json_atomic(target_path: Path, payload: Any) -> None:
    """Atomically write JSON using a same-directory temp file and os.replace."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(target_path.parent),
            prefix="config_",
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


def count_models_in_dir(model_dir: Path) -> int:
    """Count runnable model files inside model_dir recursively."""
    if not model_dir.is_dir():
        return 0
    count = 0
    for _, dirnames, filenames in os.walk(model_dir):
        dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_SCAN_DIRS]
        for fname in filenames:
            if os.path.splitext(fname)[1].lower() in MODEL_EXTENSIONS:
                count += 1
    return count


def detect_uvr_model_dirs() -> list[tuple[Path, int]]:
    """Scan common drive letters C:-G: for existing UVR5 model folders."""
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
            found.append((path, count_models_in_dir(path)))
    return found


def strip_dragged_quotes(raw_input: str) -> str:
    """Remove surrounding single/double quotes from drag-and-drop paths."""
    text = raw_input.strip()
    while len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'"):
        text = text[1:-1].strip()
    return text


def probe_localappdata_permission() -> None:
    """Verify write access to %LOCALAPPDATA%\\reaper_uvr_bridge and print icacls fix if blocked."""
    local_app = os.environ.get("LOCALAPPDATA") or os.path.join(
        os.path.expanduser("~"), "AppData", "Local"
    )
    target_dir = Path(local_app) / "reaper_uvr_bridge"
    probe_file = target_dir / ".write_probe.tmp"

    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        probe_file.write_text("ok", encoding="utf-8")
        probe_file.unlink()
        print(f"[自检] 状态目录写入权限正常: {target_dir}")
    except PermissionError as exc:
        print()
        print(f"[警告] 无法写入状态目录 {target_dir}: {exc}")
        print("       这通常由 Windows 虚拟环境目录处于低完整性级别（Low Mandatory Level）引起。")
        print("       请在普通 PowerShell / CMD 中执行以下命令修复后重试：")
        print(f'         icacls "{BASE_DIR / ".venv"}" /setintegritylevel "(OI)(CI)Medium" /T')
        print(f'         icacls "{target_dir}" /setintegritylevel "(OI)(CI)Medium" /T')
    except OSError as exc:
        print(f"[警告] 探测状态目录 {target_dir} 时出现异常: {exc}")


def run_wizard(non_interactive: bool = False) -> None:
    """Run interactive configuration setup for config.json."""
    print()
    print("============================================================")
    print(" REAPER UVR5 Bridge 首次配置向导")
    print("============================================================")

    config = load_template_config()
    detected = detect_uvr_model_dirs()

    if detected:
        print("已自动检测到以下本机 UVR5 模型目录：")
        for idx, (path, cnt) in enumerate(detected, start=1):
            print(f"  [{idx}] {path}  （当前模型数: {cnt}）")
        print("  [0] 使用本目录 ./models（适合未安装 UVR5，首次推理自动下载模型）")
    else:
        print("未在常见盘符检测到已安装的 UVR5 模型目录。")
        print("可直接回车使用 ./models（首次推理时由 audio-separator 自动下载模型）。")

    if non_interactive:
        chosen_dir = str(detected[0][0]) if detected else "./models"
    else:
        print()
        print("请输入编号，或直接拖入任意模型文件夹路径后回车")
        default_hint = "1" if detected else "./models"
        raw = input(f"选择或路径 [直接回车默认 {default_hint}]: ")
        cleaned = strip_dragged_quotes(raw)

        if not cleaned:
            chosen_dir = str(detected[0][0]) if detected else "./models"
        elif cleaned == "0":
            chosen_dir = "./models"
        elif cleaned.isdigit() and 1 <= int(cleaned) <= len(detected):
            chosen_dir = str(detected[int(cleaned) - 1][0])
        else:
            chosen_dir = cleaned

    if chosen_dir == "./models":
        local_models = BASE_DIR / "models"
        local_models.mkdir(parents=True, exist_ok=True)
        print(f"[配置] 模型目录设为相对路径: ./models ({local_models})")
    else:
        chosen_path = Path(chosen_dir)
        if not chosen_path.is_dir():
            try:
                chosen_path.mkdir(parents=True, exist_ok=True)
                print(f"[配置] 已创建模型目录: {chosen_path}")
            except OSError as exc:
                print(f"[警告] 无法创建 {chosen_path} ({exc})，将回退使用 ./models。")
                chosen_dir = "./models"
                (BASE_DIR / "models").mkdir(parents=True, exist_ok=True)
        else:
            print(f"[配置] 模型目录设为: {chosen_path}（当前模型数: {count_models_in_dir(chosen_path)}）")

    config["model_file_dir"] = chosen_dir
    write_json_atomic(CONFIG_PATH, config)
    print(f"[配置] 已保存配置文件: {CONFIG_PATH}")

    probe_localappdata_permission()

    print()
    print("后续提示：")
    print("  1. 如需下载模型权重或修改默认配置，可运行 python config_gui.py（或 UVR_Config_Tool.exe）；")
    print("  2. 双击 start_server.bat 启动本地推理服务；")
    print("  3. 在 REAPER 中导入 REAPER_UVR_GFX.lua（零插件浅色面板）或 REAPER_UVR_Separate.lua。")
    print("============================================================")


if __name__ == "__main__":
    is_non_interactive = "--non-interactive" in sys.argv
    run_wizard(non_interactive=is_non_interactive)
