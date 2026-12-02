# -*- coding: utf-8 -*-
"""
REAPER UVR5 Bridge 阶段四开源分发仓库综合自动化验收测试套件。

覆盖范围：
1. 仓库分发卫生检查：.bat (install/start_server/build_config_exe) 严格 CRLF/无 BOM、
   零个人路径残留、已清除 web_ui.html / /ui 引用、MIT LICENSE / .gitignore / .gitattributes 校验。
2. 独立配置工具 config_gui.py 验证：纯标准库导入（不引入 torch/fastapi/audio_separator）、
   https:// 官方直链格式校验、无头配置读写/模型扫描/预设同步/环境体检实测。
3. Lua 脚本静态检查：lib/uvr_bridge_core.lua (ValidatePtr 防崩溃兜底)、REAPER_UVR_GFX.lua
   (gfx.showmenu / GetUserInputs / allow_download=false)、REAPER_UVR_Separate.lua 与
   REAPER_UVR_Panel.lua 模块化加载与单遍词法括号匹配。
4. 服务端双模式隔离全接口测试（FastAPI + Starlette 回退，ProxyHandler({}) 直连）：
   - web_ui.html 已删除，GET / 与 GET /ui 返回 404
   - 本地强制护栏：POST /separate 与 POST /separate/async 请求本地缺失模型立即返回 404
   - 干净初始化、端口回退、防重复启动、优雅退出清理
   - GET /health (api_version == "2.3")、GET/POST /config 热切换与动态预设 available 校验、POST /unload
5. 分发压缩包打包实测：运行 build_release_zip.py 并校验 dist/reaper-uvr-bridge-release.zip。
6. 源文件去重缓存验收（v2.3，进程内 uvicorn + urllib ProxyHandler({}) 直连）：
   首次推理落桶 / 二次命中 / 改源失效 / 删产物自愈 / force_rerun / 同名异目录隔离 / 异步命中。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import wave
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any


SERVICE_NAME = "reaper-uvr-bridge"
HOST = "127.0.0.1"
EXPECTED_API_VERSION = "2.3"
STARTUP_TIMEOUT_SEC = 15.0
DUPLICATE_EXIT_TIMEOUT_SEC = 10.0
SHUTDOWN_TIMEOUT_SEC = 10.0

REQUIRED_ARCHIVE_FILES = {
    "reaper-uvr-bridge/.gitattributes",
    "reaper-uvr-bridge/.gitignore",
    "reaper-uvr-bridge/LICENSE",
    "reaper-uvr-bridge/README.md",
    "reaper-uvr-bridge/REAPER_UVR_GFX.lua",
    "reaper-uvr-bridge/REAPER_UVR_Panel.lua",
    "reaper-uvr-bridge/REAPER_UVR_Separate.lua",
    "reaper-uvr-bridge/build_config_exe.bat",
    "reaper-uvr-bridge/build_release_zip.py",
    "reaper-uvr-bridge/config.example.json",
    "reaper-uvr-bridge/config_gui.py",
    "reaper-uvr-bridge/config_wizard.py",
    "reaper-uvr-bridge/install.bat",
    "reaper-uvr-bridge/lib/uvr_bridge_core.lua",
    "reaper-uvr-bridge/requirements.txt",
    "reaper-uvr-bridge/server.py",
    "reaper-uvr-bridge/start_server.bat",
}


@dataclass
class CheckResult:
    name: str
    passed: bool
    detail: str


def http_request(
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 5.0,
) -> tuple[int, dict[str, str], bytes]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    headers: dict[str, str] = {}
    data: bytes | None = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.getcode(), dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers.items()), exc.read()


def http_json(
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 5.0,
) -> tuple[int, dict[str, Any]]:
    code, _, raw = http_request(method, url, payload=payload, timeout=timeout)
    text = raw.decode("utf-8", errors="replace")
    try:
        return code, json.loads(text)
    except Exception:
        return code, {"raw": text}


def create_silent_wav(path: Path, duration_sec: float = 0.25, sample_rate: int = 44100) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frame_count = int(duration_sec * sample_rate)
    silence = b"\x00\x00\x00\x00" * frame_count
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(silence)


def bind_exclusive_port(host: str, port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind((host, port))
        sock.listen(5)
        return sock
    except Exception:
        sock.close()
        raise


def find_free_port_pair(host: str, base_start: int = 18750, base_end: int = 18790) -> tuple[socket.socket, int, int]:
    for p in range(base_start, base_end):
        try:
            probe_next = bind_exclusive_port(host, p + 1)
            probe_next.close()
        except OSError:
            continue
        try:
            blocker = bind_exclusive_port(host, p)
            return blocker, p, p + 1
        except OSError:
            continue
    raise RuntimeError(f"在 {base_start}-{base_end} 区间未找到连续两个可用端口。")


def stop_process_gracefully(proc: subprocess.Popen[bytes], timeout: float) -> tuple[bool, int | None]:
    if proc.poll() is not None:
        return True, proc.returncode
    graceful = False
    try:
        if os.name == "nt" and hasattr(signal, "CTRL_BREAK_EVENT"):
            proc.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            proc.terminate()
        proc.wait(timeout=timeout)
        graceful = True
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            proc.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3.0)
    except OSError:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3.0)
    return graceful, proc.returncode


def read_log(fh: Any) -> str:
    try:
        fh.flush()
        fh.seek(0)
        return fh.read().decode("utf-8", errors="replace")
    except Exception:
        return ""


def find_interpreters(repo_dir: Path) -> tuple[Path | None, Path | None]:
    candidates: list[Path] = []
    for cand in (
        repo_dir / ".venv" / "Scripts" / "python.exe",
        repo_dir / "venv" / "Scripts" / "python.exe",
        repo_dir.parent / "tools" / "reaper-uvr-bridge" / ".venv" / "Scripts" / "python.exe",
        Path(sys.executable),
    ):
        if cand.exists() and cand not in candidates:
            candidates.append(cand)

    try:
        where_out = subprocess.run(
            ["where.exe", "python"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if where_out.returncode == 0:
            for line in where_out.stdout.splitlines():
                p = Path(line.strip())
                if p.exists() and "WindowsApps" not in str(p) and p not in candidates:
                    candidates.append(p)
    except OSError:
        pass

    fastapi_py: Path | None = None
    starlette_py: Path | None = None
    for cand in candidates:
        probe = subprocess.run(
            [
                str(cand),
                "-c",
                "import uvicorn, pydantic\n"
                "try:\n import fastapi\n print('FASTAPI')\n"
                "except ImportError:\n import starlette\n print('STARLETTE')",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if probe.returncode == 0:
            mode = probe.stdout.strip().splitlines()[-1]
            if mode == "FASTAPI" and fastapi_py is None:
                fastapi_py = cand
            elif mode == "STARLETTE" and starlette_py is None:
                starlette_py = cand

    return fastapi_py, starlette_py


def copy_clean_repo(src_repo: Path, dst_repo: Path) -> None:
    ignore = shutil.ignore_patterns(
        ".venv",
        "venv",
        "models",
        "dist",
        "build",
        "scratch",
        "__pycache__",
        ".git",
        "config.json",
        "presets.json",
        "*.pyc",
        "*.spec",
        "*.exe",
    )
    shutil.copytree(src_repo, dst_repo, ignore=ignore)


def check_repo_hygiene(repo_dir: Path, results: list[CheckResult]) -> None:
    assert not (repo_dir / "web_ui.html").exists(), "web_ui.html 应当已被删除"

    # 1. Check all .bat files (install.bat, start_server.bat, build_config_exe.bat)
    bat_files = sorted(repo_dir.glob("*.bat"))
    bat_names = {b.name for b in bat_files}
    for req_bat in ("install.bat", "start_server.bat", "build_config_exe.bat"):
        assert req_bat in bat_names, f"缺少批处理文件: {req_bat}"
    bat_details: list[str] = []
    for bf in bat_files:
        raw = bf.read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf"), f"{bf.name} 不应包含 UTF-8 BOM"
        bare_lf = len(raw.replace(b"\r\n", b"")) - len(raw.replace(b"\r\n", b"").replace(b"\n", b""))
        assert bare_lf == 0, f"{bf.name} 存在 {bare_lf} 个裸 LF 换行符"
        bat_details.append(f"{bf.name}(CRLF/无BOM)")
    results.append(CheckResult("批处理编码与换行检查", True, ", ".join(bat_details)))

    # 2. Check no hardcoded personal paths and no stale /ui or web_ui.html references
    forbidden_patterns = [
        "E:" + "\\工程",
        "E:" + "/工程",
        "D:" + "\\Program Files (x86)\\Ultimate Vocal Remover",
        "C:" + "\\Program Files\\REAPER (x64)",
        "Admin" + "istrator",
    ]
    stale_ui_files = (
        "server.py",
        "start_server.bat",
        "config_wizard.py",
        "REAPER_UVR_Separate.lua",
        "REAPER_UVR_Panel.lua",
        "REAPER_UVR_GFX.lua",
        "README.md",
    )
    text_exts = {".py", ".lua", ".bat", ".json", ".md", ".txt", ".gitignore", ".gitattributes"}
    hits: list[str] = []
    stale_hits: list[str] = []

    for path in sorted(repo_dir.rglob("*")):
        if not path.is_file():
            continue
        if any(part in {".venv", "venv", "dist", "build", "scratch", "__pycache__", ".git", "models"} for part in path.parts):
            continue
        if path.suffix.lower() not in text_exts and path.name not in {"LICENSE", ".gitignore", ".gitattributes"}:
            continue
        content = path.read_text(encoding="utf-8", errors="replace")
        for pat in forbidden_patterns:
            if pat.lower() in content.lower():
                hits.append(f"{path.relative_to(repo_dir)} 命中 {pat!r}")

    for rel_name in stale_ui_files:
        p = repo_dir / rel_name
        if p.is_file():
            txt = p.read_text(encoding="utf-8", errors="replace")
            if ("web_" + "ui.html") in txt or re.search(r'(?<![A-Za-z0-9_])/ui\b', txt):
                stale_hits.append(rel_name)

    assert not hits, f"检测到个人硬编码路径残留: {hits}"
    assert not stale_hits, f"检测到过时 Web UI 引用残留: {stale_hits}"
    results.append(
        CheckResult(
            "零个人路径与 Web UI 清理检查",
            True,
            "已删除 web_ui.html，全仓库 0 个人路径残留且业务代码/文档已清除过时 /ui 引用。",
        )
    )

    # 3. Check LICENSE, .gitignore, .gitattributes
    lic_text = (repo_dir / "LICENSE").read_text(encoding="utf-8")
    assert "MIT License" in lic_text and "青山奇宇 (AoyamaKiu)" in lic_text
    gi_text = (repo_dir / ".gitignore").read_text(encoding="utf-8")
    for item in (".venv/", "models/", "dist/", "config.json", "presets.json"):
        assert item in gi_text, f".gitignore 缺少 {item}"
    ga_text = (repo_dir / ".gitattributes").read_text(encoding="utf-8")
    assert "*.bat text eol=crlf" in ga_text
    results.append(CheckResult("开源合规与 Git 配置检查", True, "LICENSE (MIT/青山奇宇)、.gitignore、.gitattributes 完整。"))


def check_config_gui_headless(repo_dir: Path, results: list[CheckResult]) -> None:
    # 1. Pure stdlib import isolation check in subprocess
    probe = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; sys.path.insert(0, r'" + str(repo_dir) + "'); "
            "import config_gui; "
            "forbidden = {'torch', 'fastapi', 'uvicorn', 'onnxruntime', 'audio_separator'}; "
            "loaded = forbidden.intersection(sys.modules.keys()); "
            "assert not loaded, f'Unexpected heavy imports: {loaded}'; "
            "print(len(config_gui.MODEL_DOWNLOAD_CATALOG))",
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert probe.returncode == 0, f"config_gui.py 纯标准库导入检查失败:\n{probe.stderr}\n{probe.stdout}"

    sys.path.insert(0, str(repo_dir))
    import config_gui  # noqa: E402

    # 2. Validate download catalog URLs
    assert len(config_gui.MODEL_DOWNLOAD_CATALOG) >= 5
    for item in config_gui.MODEL_DOWNLOAD_CATALOG:
        fname = item["filename"]
        urls = [item["url"], *item.get("fallback_urls", [])]
        for u in urls:
            assert isinstance(u, str) and u.startswith("https://"), f"非法下载 URL: {u}"
            assert u.endswith("/" + fname), f"URL 文件名不匹配 {fname}: {u}"

    # 3. Headless tests of config read/write, scan, preset sync, env check
    with tempfile.TemporaryDirectory(prefix="uvr_cfg_gui_test_") as tmp_str:
        tmp_dir = Path(tmp_str)
        (tmp_dir / "config.example.json").write_text(
            (repo_dir / "config.example.json").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        resolved = config_gui.resolve_model_dir("./models", base_dir=tmp_dir, ensure_exists=True)
        assert resolved.resolve() == (tmp_dir / "models").resolve() and resolved.is_dir(), (
            f"resolve_model_dir mismatch: {resolved} vs {tmp_dir / 'models'}"
        )

        cfg = config_gui.load_config(base_dir=tmp_dir)
        cfg["default_model"] = "UVR-DeNoise-Lite.pth"
        saved_path = config_gui.save_config(cfg, base_dir=tmp_dir)
        assert saved_path.is_file() and config_gui.load_config(base_dir=tmp_dir)["default_model"] == "UVR-DeNoise-Lite.pth"

        # Empty dir -> empty presets
        empty_presets = config_gui.sync_presets_for_local_models(resolved, base_dir=tmp_dir)
        assert empty_presets == [], f"空模型目录应同步出 [] 预设，实际 {empty_presets}"

        # Populated model dir -> scan + preset sync
        (resolved / "VR_Models").mkdir(parents=True, exist_ok=True)
        (resolved / "VR_Models" / "UVR-DeNoise-Lite.pth").write_bytes(b"dummy")
        scanned = config_gui.scan_local_models(resolved)
        assert len(scanned) == 1 and scanned[0]["filename"] == "UVR-DeNoise-Lite.pth"
        synced = config_gui.sync_presets_for_local_models(resolved, base_dir=tmp_dir)
        assert len(synced) == 1 and synced[0]["model_name"] == "UVR-DeNoise-Lite.pth"

        env_info = config_gui.run_environment_check(base_dir=tmp_dir)
        for key in ("base_dir", "venv_exists", "ffmpeg_ok", "localappdata_ok", "summary_text"):
            assert key in env_info

        _ = config_gui.detect_uvr_model_dirs()

    results.append(
        CheckResult(
            "独立配置工具 config_gui.py 无头验收",
            True,
            f"纯标准库导入通过；{len(config_gui.MODEL_DOWNLOAD_CATALOG)} 条 https:// 官方直链合法；配置/扫描/预设同步/体检均通过。",
        )
    )


def check_lua_static(repo_dir: Path, results: list[CheckResult]) -> None:
    core_lua = repo_dir / "lib" / "uvr_bridge_core.lua"
    gfx_lua = repo_dir / "REAPER_UVR_GFX.lua"
    sep_lua = repo_dir / "REAPER_UVR_Separate.lua"
    panel_lua = repo_dir / "REAPER_UVR_Panel.lua"

    for f in (core_lua, gfx_lua, sep_lua, panel_lua):
        assert f.is_file(), f"缺少 Lua 文件: {f}"
        raw = f.read_bytes()
        assert not raw.startswith(b"\xef\xbb\xbf"), f"{f.name} 不应带 BOM"

    core_src = core_lua.read_text(encoding="utf-8")
    gfx_src = gfx_lua.read_text(encoding="utf-8")
    sep_src = sep_lua.read_text(encoding="utf-8")
    panel_src = panel_lua.read_text(encoding="utf-8")

    # Core safeguards & v2.3 no-glue helpers
    assert 'curl.exe -s --noproxy "*"' in core_src
    assert "is_api_version_compatible" in core_src
    assert 'ValidatePtr(orig_track, "MediaTrack*")' in core_src and "[UVR - 恢复]" in core_src, (
        "uvr_bridge_core.lua 缺少异步原轨被删时的 [UVR - 恢复] 兜底"
    )
    assert "safe_mute_item" in core_src and 'ValidatePtr(item, "MediaItem*")' in core_src
    for sym in (
        "resolve_take_source_file",
        "get_selection_audio_stats",
        "group_targets_by_source",
        "clone_item_with_new_source",
        "40131",
    ):
        assert sym in core_src, f"uvr_bridge_core.lua 缺少二期符号: {sym}"

    # GFX panel checks
    assert 'debug.getinfo(1, "S")' in gfx_src and "uvr_bridge_core.lua" in gfx_src
    assert "ImGui_CreateContext" not in gfx_src and "imgui.lua" not in gfx_src, (
        "REAPER_UVR_GFX.lua 不应依赖 ReaImGui"
    )
    assert "gfx.showmenu" in gfx_src and "GetUserInputs" in gfx_src
    assert "allow_download = false" in gfx_src
    assert "#F7F8FA" in gfx_src or "0xF7" in gfx_src, "REAPER_UVR_GFX.lua 缺少浅色扁平配色"

    # Separate & Panel checks
    assert 'debug.getinfo(1, "S")' in sep_src and "uvr_bridge_core.lua" in sep_src
    assert "allow_download = false" in sep_src
    assert 'debug.getinfo(1, "S")' in panel_src and "uvr_bridge_core.lua" in panel_src
    assert "allow_download = false" in panel_src and "ig_const(" in panel_src
    assert "recommended_downloads" not in panel_src, "REAPER_UVR_Panel.lua 应已移除中途下载推荐模型项"
    end_pattern = re.compile(
        r"if\s+visible\s+then.*?IG\.End\(ctx\).*?end\s*\n\s*if\s+open\s+then",
        re.DOTALL,
    )
    assert end_pattern.search(panel_src), "REAPER_UVR_Panel.lua 中 IG.End(ctx) 未严格位于 if visible then 内"

    for client_name, client_src in (
        ("REAPER_UVR_GFX.lua", gfx_src),
        ("REAPER_UVR_Separate.lua", sep_src),
        ("REAPER_UVR_Panel.lua", panel_src),
    ):
        for sym in (
            "no_glue_source_mode",
            "force_rerun",
            "use_cache",
            "group_targets_by_source",
            "clone_item_with_new_source",
        ):
            assert sym in client_src, f"{client_name} 缺少二期不粘合/缓存符号: {sym}"

    lua_token_re = re.compile(
        r'--\[(=*)\[.*?\]\1\]|--[^\n]*|\[(=*)\[.*?\]\2\]|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'',
        re.DOTALL,
    )
    for lua_file, src in (
        (core_lua, core_src),
        (gfx_lua, gfx_src),
        (sep_lua, sep_src),
        (panel_lua, panel_src),
    ):
        cleaned = lua_token_re.sub(" ", src)
        for open_ch, close_ch in (("(", ")"), ("{", "}"), ("[", "]")):
            assert cleaned.count(open_ch) == cleaned.count(close_ch), (
                f"{lua_file.name} 括号 {open_ch}{close_ch} 数量不匹配: "
                f"{cleaned.count(open_ch)} vs {cleaned.count(close_ch)}"
            )

    results.append(
        CheckResult(
            "Lua 脚本审校与静态语法检查",
            True,
            "uvr_bridge_core.lua 异步防崩溃兜底、REAPER_UVR_GFX.lua 浅色原生交互、三客户端 allow_download=false 与括号匹配全通过。",
        )
    )


def run_server_mode_suite(
    mode_label: str,
    python_exe: Path,
    source_repo: Path,
    results: list[CheckResult],
) -> None:
    with tempfile.TemporaryDirectory(prefix=f"uvr_p4_{mode_label.lower()}_") as tmp_root_str:
        tmp_root = Path(tmp_root_str)
        work_repo = tmp_root / "repo"
        copy_clean_repo(source_repo, work_repo)

        fake_localappdata = tmp_root / "localappdata"
        fake_localappdata.mkdir(parents=True, exist_ok=True)
        status_file = fake_localappdata / "reaper_uvr_bridge" / "server.json"

        env = os.environ.copy()
        env["LOCALAPPDATA"] = str(fake_localappdata)
        env["PYTHONIOENCODING"] = "utf-8"
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0

        blocker_sock, blocked_port, expected_port = find_free_port_pair(HOST)
        ex_cfg_path = work_repo / "config.example.json"
        ex_cfg = json.loads(ex_cfg_path.read_text(encoding="utf-8"))
        ex_cfg["start_port"] = blocked_port
        ex_cfg["max_port"] = blocked_port + 10
        ex_cfg_path.write_text(json.dumps(ex_cfg, indent=2), encoding="utf-8")

        log1 = tempfile.TemporaryFile()
        log2 = tempfile.TemporaryFile()
        proc1: subprocess.Popen[bytes] | None = None
        proc2: subprocess.Popen[bytes] | None = None

        try:
            proc1 = subprocess.Popen(
                [str(python_exe), str(work_repo / "server.py")],
                cwd=str(work_repo),
                stdout=log1,
                stderr=subprocess.STDOUT,
                creationflags=creationflags,
                env=env,
            )

            deadline = time.monotonic() + STARTUP_TIMEOUT_SEC
            state: dict[str, Any] | None = None
            while time.monotonic() < deadline:
                if proc1.poll() is not None:
                    raise RuntimeError(f"[{mode_label}] server.py 提前退出 ({proc1.returncode}):\n{read_log(log1)}")
                if status_file.exists():
                    try:
                        parsed = json.loads(status_file.read_text(encoding="utf-8"))
                        if isinstance(parsed, dict) and "port" in parsed:
                            state = parsed
                            break
                    except Exception:
                        pass
                time.sleep(0.15)

            assert state is not None, f"[{mode_label}] 等待 server.json 超时。"
            assert state["port"] == expected_port
            assert state.get("api_version") == EXPECTED_API_VERSION
            base_url = f"http://{HOST}:{expected_port}"
            # Wait for ASGI lifespan startup (initial scan + presets.json write) to finish serving /health
            ready_deadline = time.monotonic() + 5.0
            while time.monotonic() < ready_deadline:
                try:
                    hcode, _ = http_json("GET", f"{base_url}/health", timeout=1.0)
                    if hcode == 200:
                        break
                except Exception:
                    pass
                time.sleep(0.05)

            assert (work_repo / "config.json").is_file()
            assert (work_repo / "models").is_dir()
            assert json.loads((work_repo / "presets.json").read_text(encoding="utf-8")) == []

            # Duplicate startup guard
            proc2 = subprocess.Popen(
                [str(python_exe), str(work_repo / "server.py")],
                cwd=str(work_repo),
                stdout=log2,
                stderr=subprocess.STDOUT,
                creationflags=creationflags,
                env=env,
            )
            rc2 = proc2.wait(timeout=DUPLICATE_EXIT_TIMEOUT_SEC)
            assert rc2 == 0 and status_file.is_file()

            # 1. Verify / and /ui removed (404) & /health has api_version == 2.3
            for removed_path in ("/", "/ui"):
                rcode, _, _ = http_request("GET", f"{base_url}{removed_path}")
                assert rcode == 404, f"[{mode_label}] {removed_path} 应已移除返回 404，实际 {rcode}"

            code, health = http_json("GET", f"{base_url}/health")
            assert code == 200 and health.get("api_version") == EXPECTED_API_VERSION
            assert health.get("service") == SERVICE_NAME and health.get("loaded_model") == ""

            results.append(
                CheckResult(
                    f"[{mode_label}] 去 Web UI (404) + /health v2.3 + 端口回退与防重",
                    True,
                    f"GET / 与 /ui 返回 404；/health api_version=2.3；回退端口 {expected_port} 与防重复启动正常。",
                )
            )

            # 2. Local-only guardrail: missing model must return HTTP 404 immediately on /separate and /separate/async
            sample_wav = tmp_root / "护栏测试.wav"
            create_silent_wav(sample_wav)
            out_dir = tmp_root / "out"

            for ep_path in ("/separate", "/separate/async"):
                code_miss, body_miss = http_json(
                    "POST",
                    f"{base_url}{ep_path}",
                    {
                        "input_path": str(sample_wav),
                        "output_dir": str(out_dir),
                        "model_name": "Missing_Model_Guardrail.onnx",
                    },
                )
                assert code_miss == 404, f"[{mode_label}] {ep_path} 缺模应立即返回 404，实际 {code_miss} {body_miss}"
                detail_txt = str(body_miss.get("detail", ""))
                assert "UVR_Config_Tool" in detail_txt or "config_gui.py" in detail_txt, (
                    f"{ep_path} 404 提示未引导配置工具: {detail_txt}"
                )

            results.append(
                CheckResult(
                    f"[{mode_label}] 本地强制护栏 (缺模立即 404 禁止隐式下载)",
                    True,
                    "POST /separate 与 POST /separate/async 在默认 allow_download=False 下均立即拦截返回 404。",
                )
            )

            # 3. /config hot reload, dynamic presets & available, /unload, /jobs 404
            sim_models_dir = tmp_root / "sim_models"
            (sim_models_dir / "MDX_Net_Models").mkdir(parents=True, exist_ok=True)
            (sim_models_dir / "MDX_Net_Models" / "UVR-MDX-NET-Inst_HQ_3.onnx").write_bytes(b"dummy")

            code, cfg_upd = http_json(
                "POST",
                f"{base_url}/config",
                {
                    "model_file_dir": str(sim_models_dir),
                    "default_model": "UVR-MDX-NET-Inst_HQ_3.onnx",
                    "default_single_stem": "Vocals",
                    "default_mute_original": True,
                },
            )
            assert code == 200 and cfg_upd["model_count"] == 1
            assert len(cfg_upd["presets"]) == 2 and all(p["available"] is True for p in cfg_upd["presets"])

            code, save_miss = http_json(
                "POST",
                f"{base_url}/presets",
                {
                    "name": "中文缺失模型测试",
                    "model_name": "Not_Downloaded.onnx",
                    "single_stem": "Vocals",
                    "mute_original": True,
                },
            )
            assert code == 200
            assert any(p["name"] == "中文缺失模型测试" and p["available"] is False for p in save_miss["presets"])
            code, _ = http_json("POST", f"{base_url}/presets/delete", {"name": "中文缺失模型测试"})
            assert code == 200
            code, del_404 = http_json("POST", f"{base_url}/presets/delete", {"name": "中文缺失模型测试"})
            assert code == 404

            code, unl = http_json("POST", f"{base_url}/unload")
            assert code == 200 and unl == {"status": "ok", "loaded_model": ""}
            code, j404 = http_json("GET", f"{base_url}/jobs/unknown00001")
            assert code == 404

            graceful, _ = stop_process_gracefully(proc1, SHUTDOWN_TIMEOUT_SEC)
            assert graceful
            cleanup_deadline = time.monotonic() + 3.0
            while status_file.exists() and time.monotonic() < cleanup_deadline:
                time.sleep(0.1)
            assert not status_file.exists()
            if mode_label == "Starlette":
                assert "Starlette" in read_log(log1)

            results.append(
                CheckResult(
                    f"[{mode_label}] /config 热切换、动态预设、/unload 与退出清理",
                    True,
                    "配置热更新、available 校验、中文预设 CRUD/404、/unload、/jobs 404 与优雅退出清理全通过。",
                )
            )

        finally:
            if proc2 is not None and proc2.poll() is None:
                stop_process_gracefully(proc2, 2.0)
            if proc1 is not None and proc1.poll() is None:
                stop_process_gracefully(proc1, 3.0)
            try:
                blocker_sock.close()
            except OSError:
                pass
            log1.close()
            log2.close()


class StubSeparationModelManager:
    """Counts separate() calls and writes non-empty fake outputs; no torch/audio_separator needed."""

    def __init__(self, base_model_dir: Path, output_format: str = "WAV") -> None:
        self.base_model_dir = str(base_model_dir)
        self.output_format = output_format
        self.loaded_model: str | None = None
        self.calls = 0
        self._lock = threading.Lock()

    def release(self) -> None:
        with self._lock:
            self.loaded_model = None

    def separate(
        self,
        input_path: str,
        output_dir: str,
        model_name: str,
        single_stem: str | None,
        allow_download: bool = False,
    ) -> tuple[str, list[str]]:
        with self._lock:
            self.calls += 1
        out_dir = Path(output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        stem = (single_stem or "").strip() or "Vocals"
        base = Path(input_path).stem
        files: list[str] = []
        for tag in (stem, f"No {stem}"):
            out_file = out_dir / f"{base}_({tag}).wav"
            out_file.write_bytes(b"\x00" * 512)
            files.append(str(out_file))
        return model_name, files


class CacheTestServer:
    """In-process uvicorn host around create_app with a stub ModelManager.

    Port binding reuses server.bind_available_socket (the same code path as the
    production entrypoint) and the socket is handed to uvicorn via sockets=[...].
    """

    def __init__(self, repo_dir: Path, tmp_dir: Path, stub_manager: StubSeparationModelManager) -> None:
        if str(repo_dir) not in sys.path:
            sys.path.insert(0, str(repo_dir))
        try:
            import server as uvr_server  # noqa: E402
        except ImportError as exc:
            raise AssertionError(f"导入 server.py 失败（缺少 fastapi/pydantic/uvicorn?）: {exc}")
        self.uvr_server = uvr_server

        models_dir = tmp_dir / "models"
        bound_sock, self.port = uvr_server.bind_available_socket(HOST, 0, 0)
        self.bound_sock = bound_sock
        status_path = tmp_dir / "localappdata" / "server.json"
        app = uvr_server.create_app(
            config={"model_file_dir": str(models_dir), "host": HOST},
            bound_port=self.port,
            status_path=status_path,
            model_manager=stub_manager,
            model_catalog=uvr_server.ModelCatalog(str(models_dir)),
            preset_store=uvr_server.PresetStore(tmp_dir / "presets.json"),
            job_manager=uvr_server.JobManager(stub_manager),
            config_path=tmp_dir / "config.json",
        )
        uvicorn_cfg = uvr_server.uvicorn.Config(
            app, host=HOST, port=self.port, log_level="error"
        )
        self.server = uvr_server.uvicorn.Server(uvicorn_cfg)
        self.thread = threading.Thread(
            target=self.server.run, kwargs={"sockets": [bound_sock]}, daemon=True
        )

    def start(self) -> str:
        self.thread.start()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if getattr(self.server, "started", False):
                break
            if not self.thread.is_alive():
                raise AssertionError("uvicorn 测试线程提前退出。")
            time.sleep(0.05)
        else:
            raise AssertionError("等待 uvicorn 测试服务器启动超时。")
        return f"http://{HOST}:{self.port}"

    def shutdown(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5.0)
        try:
            self.bound_sock.close()
        except OSError:
            pass


def check_source_cache_suite(repo_dir: Path, results: list[CheckResult]) -> None:
    """v2.3 源文件去重缓存：同步/异步双接口全场景（Stub ModelManager 计数 separate 调用）。"""
    with tempfile.TemporaryDirectory(prefix="uvr_cache_suite_") as tmp_str:
        tmp = Path(tmp_str)
        models_dir = tmp / "models"
        models_dir.mkdir(parents=True, exist_ok=True)
        (models_dir / "Fake_Model.onnx").write_bytes(b"dummy-model-weights")

        dir_a = tmp / "dir_a"
        dir_b = tmp / "dir_b"
        create_silent_wav(dir_a / "main.wav")
        create_silent_wav(dir_a / "same.wav")
        create_silent_wav(dir_b / "same.wav")
        out_dir = tmp / "out"

        stub = StubSeparationModelManager(models_dir)
        harness = CacheTestServer(repo_dir, tmp, stub)
        base_url = harness.start()
        try:
            model_name = "Fake_Model.onnx"
            index_path = out_dir / ".uvr_cache.json"

            def sep_payload(src: Path, **extra: Any) -> dict[str, Any]:
                body = {
                    "input_path": str(src),
                    "output_dir": str(out_dir),
                    "model_name": model_name,
                    "single_stem": "Vocals",
                    "use_cache": True,
                }
                body.update(extra)
                return body

            # 1. 首次 use_cache=True：推理 1 次，产物落 source_cache/<12位桶>，索引存相对路径
            code, body = http_json("POST", f"{base_url}/separate", sep_payload(dir_a / "main.wav"))
            assert code == 200 and body["cache_hit"] is False, f"首跑应 cache_hit=False: {body}"
            assert stub.calls == 1
            bucket_a_main = Path(body["output_files"][0]).parent
            assert bucket_a_main.parent.name == "source_cache" and len(bucket_a_main.name) == 12
            assert index_path.is_file()
            idx = json.loads(index_path.read_text(encoding="utf-8"))
            entry = next(iter(idx["entries"].values()))
            assert all(
                f.startswith("source_cache/") and "\\" not in f and ":" not in f and not os.path.isabs(f)
                for f in entry["output_files"]
            ), f"索引应存正斜杠相对路径: {entry['output_files']}"

            # 2. 二次同参请求命中缓存，不再推理
            code, body = http_json("POST", f"{base_url}/separate", sep_payload(dir_a / "main.wav"))
            assert code == 200 and body["cache_hit"] is True
            assert stub.calls == 1

            # 3. 修改源文件内容/大小/mtime 后缓存自动失效并重推
            time.sleep(0.02)
            (dir_a / "main.wav").write_bytes(b"\x01\x02\x03\x04" * 4096)
            code, body = http_json("POST", f"{base_url}/separate", sep_payload(dir_a / "main.wav"))
            assert code == 200 and body["cache_hit"] is False
            assert stub.calls == 2

            # 4. 手动删除缓存产物后自动失效并自愈重跑
            for stale in bucket_a_main.glob("*.wav"):
                stale.unlink()
            code, body = http_json("POST", f"{base_url}/separate", sep_payload(dir_a / "main.wav"))
            assert code == 200 and body["cache_hit"] is False
            assert stub.calls == 3
            assert all(Path(f).is_file() and Path(f).stat().st_size > 0 for f in body["output_files"])

            # 5. force_rerun=True 强制忽略缓存重跑
            code, body = http_json(
                "POST", f"{base_url}/separate", sep_payload(dir_a / "main.wav", force_rerun=True)
            )
            assert code == 200 and body["cache_hit"] is False
            assert stub.calls == 4

            # 6. 两个不同目录的同名源文件：不同哈希桶、各自独立、互不覆盖
            code, body_a = http_json("POST", f"{base_url}/separate", sep_payload(dir_a / "same.wav"))
            assert code == 200 and body_a["cache_hit"] is False
            assert stub.calls == 5
            code, body_b = http_json("POST", f"{base_url}/separate", sep_payload(dir_b / "same.wav"))
            assert code == 200 and body_b["cache_hit"] is False
            assert stub.calls == 6
            bucket_a_same = Path(body_a["output_files"][0]).parent
            bucket_b_same = Path(body_b["output_files"][0]).parent
            assert bucket_a_same != bucket_b_same and bucket_a_same.parent.name == "source_cache"
            code, body_b2 = http_json("POST", f"{base_url}/separate", sep_payload(dir_b / "same.wav"))
            assert body_b2["cache_hit"] is True and stub.calls == 6
            code, body_a2 = http_json("POST", f"{base_url}/separate", sep_payload(dir_a / "same.wav"))
            assert body_a2["cache_hit"] is True and stub.calls == 6

            # 7. 异步接口命中缓存：done + cache_hit=True，且 separate() 计数不增加
            code, queued = http_json("POST", f"{base_url}/separate/async", sep_payload(dir_a / "main.wav"))
            assert code == 200 and queued.get("status") == "queued"
            job_id = queued["job_id"]
            job: dict[str, Any] = {}
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                code, job = http_json("GET", f"{base_url}/jobs/{job_id}")
                if code == 200 and job.get("status") in ("done", "error"):
                    break
                time.sleep(0.1)
            assert job.get("status") == "done", f"异步任务未完成: {job}"
            assert job.get("cache_hit") is True
            assert stub.calls == 6
        finally:
            harness.shutdown()

    results.append(
        CheckResult(
            "源文件去重缓存全场景验收 (v2.3)",
            True,
            "首跑落桶(source_cache/<12位哈希>/)+索引相对路径、二次命中零推理、改源失效重推、"
            "删产物自愈、force_rerun 强制重跑、同名异目录独立缓存、异步命中 done+cache_hit=True 全通过。",
        )
    )


def check_release_zip(repo_dir: Path, results: list[CheckResult]) -> None:
    proc = subprocess.run(
        [sys.executable, str(repo_dir / "build_release_zip.py")],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"build_release_zip.py 执行失败:\n{proc.stdout}\n{proc.stderr}"

    zip_path = repo_dir / "dist" / "reaper-uvr-bridge-release.zip"
    assert zip_path.is_file()
    size_bytes = zip_path.stat().st_size
    assert size_bytes < 512 * 1024, f"分发压缩包过大 ({size_bytes} bytes >= 512 KB)"

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())

    missing = REQUIRED_ARCHIVE_FILES - names
    assert not missing, f"压缩包缺少必需交付文件: {sorted(missing)}"

    forbidden_hit: list[str] = []
    for name in names:
        low = name.lower()
        if any(
            seg in low
            for seg in (
                "/.venv/",
                "/venv/",
                "/models/",
                "/dist/",
                "/build/",
                "__pycache__",
                "config.json",
                "presets.json",
                "web_ui.html",
            )
        ):
            forbidden_hit.append(name)
        if low.endswith((".onnx", ".pth", ".ckpt", ".th", ".wav", ".reapeaks", ".pyc", ".spec", ".exe")):
            forbidden_hit.append(name)
    assert not forbidden_hit, f"压缩包包含不应打包的文件: {forbidden_hit}"

    results.append(
        CheckResult(
            "分发包打包实测 (build_release_zip.py)",
            True,
            f"生成 {zip_path.name} ({size_bytes / 1024.0:.1f} KB, 共 {len(names)} 个文件)，含全部新交付物且无 web_ui.html/缓存/模型。",
        )
    )


def print_report(results: list[CheckResult]) -> None:
    print("\n" + "=" * 74)
    print("REAPER UVR5 Bridge 阶段四开源分发仓库自动化验收报告")
    print("=" * 74)
    passed = 0
    for idx, item in enumerate(results, start=1):
        tag = "[PASS]" if item.passed else "[FAIL]"
        if item.passed:
            passed += 1
        print(f"{idx:2d}. {tag} {item.name}")
        print(f"    详情：{item.detail}")
    print("-" * 74)
    print(f"总计：{passed}/{len(results)} 项通过")
    print("=" * 74)


def main() -> int:
    repo_dir = Path(__file__).resolve().parent.parent
    fastapi_py, starlette_py = find_interpreters(repo_dir)
    print(f"[信息] 目标仓库：{repo_dir}")
    print(f"[信息] FastAPI 解释器：{fastapi_py}")
    print(f"[信息] Starlette 回退解释器：{starlette_py}")

    results: list[CheckResult] = []
    try:
        check_repo_hygiene(repo_dir, results)
        check_config_gui_headless(repo_dir, results)
        check_lua_static(repo_dir, results)

        if fastapi_py is None:
            results.append(CheckResult("定位 FastAPI 环境", False, "未找到含 fastapi 的 Python 解释器。"))
        else:
            run_server_mode_suite("FastAPI", fastapi_py, repo_dir, results)

        if starlette_py is None:
            results.append(CheckResult("定位 Starlette 回退环境", False, "未找到仅含 starlette 的 Python 解释器。"))
        else:
            run_server_mode_suite("Starlette", starlette_py, repo_dir, results)

        check_source_cache_suite(repo_dir, results)
        check_release_zip(repo_dir, results)
        print_report(results)
        return 0 if all(r.passed for r in results) else 1
    except Exception as exc:
        results.append(CheckResult("执行过程断言", False, str(exc)))
        print_report(results)
        return 1


if __name__ == "__main__":
    sys.exit(main())
