@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
set "PYTHONUTF8=1"

cd /d "%~dp0"

echo ============================================================
echo  REAPER UVR5 Bridge 一键安装与配置脚本
echo ============================================================
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo [错误] 未检测到 Python，请先安装 Python 3.10 或更高版本并勾选 Add Python to PATH。
    echo 下载地址: https://www.python.org/downloads/
    pause
    exit /b 1
)

python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 (
    echo [错误] 当前 Python 版本低于 3.10，请升级至 Python 3.10+ 后重试。
    python --version
    pause
    exit /b 1
)

echo [检测] 当前系统 Python:
python --version

where ffmpeg >nul 2>nul
if errorlevel 1 (
    echo.
    echo [提示] 未检测到 ffmpeg。音频分离（尤其是 MP3/FLAC/M4A 解码）需要 ffmpeg。
    echo        可在新终端执行以下命令安装：
    echo          winget install Gyan.FFmpeg
    echo        安装完成后请重启终端再启动服务。
) else (
    echo [检测] 已检测到 ffmpeg。
)

echo.
echo 请选择 Python 安装位置：
echo   [1] 本目录创建 .venv（推荐，不占 C 盘、不污染全局）
echo   [2] 安装到系统全局 Python
set "ENV_CHOICE="
set /p "ENV_CHOICE=请输入选项 [默认 1]: "
if "%ENV_CHOICE%"=="" set "ENV_CHOICE=1"

set "TARGET_PYTHON=python"
if "%ENV_CHOICE%"=="1" (
    if not exist "%~dp0.venv\Scripts\python.exe" (
        echo.
        echo [安装] 正在创建虚拟环境 .venv ...
        python -m venv "%~dp0.venv"
        if errorlevel 1 (
            echo [错误] 创建 .venv 失败。
            pause
            exit /b 1
        )
    ) else (
        echo [安装] 检测到已有 .venv，将直接复用。
    )
    set "TARGET_PYTHON=%~dp0.venv\Scripts\python.exe"
) else if "%ENV_CHOICE%"=="2" (
    echo [安装] 将安装到系统全局 Python。
) else (
    echo [错误] 无效选项: %ENV_CHOICE%
    pause
    exit /b 1
)

echo.
echo 请选择推理计算后端：
echo   [1] NVIDIA GPU (CUDA 12.4)
echo   [2] 仅 CPU
set "ACCEL_CHOICE="
set /p "ACCEL_CHOICE=请输入选项 [默认 1]: "
if "%ACCEL_CHOICE%"=="" set "ACCEL_CHOICE=1"

if not "%ACCEL_CHOICE%"=="1" if not "%ACCEL_CHOICE%"=="2" (
    echo [错误] 无效选项: %ACCEL_CHOICE%
    pause
    exit /b 1
)

echo.
echo [安装] 正在升级 pip ...
"%TARGET_PYTHON%" -m pip install --upgrade pip
if errorlevel 1 (
    echo [警告] pip 升级失败，将继续尝试安装依赖。
)

if "%ACCEL_CHOICE%"=="1" (
    echo.
    echo [安装] 正在安装 PyTorch ^(CUDA 12.4^) ...
    "%TARGET_PYTHON%" -m pip install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu124
    if errorlevel 1 (
        echo [错误] PyTorch CUDA 安装失败，请检查网络或代理设置后重试。
        pause
        exit /b 1
    )

    echo.
    echo [安装] 正在安装 requirements.txt ^(GPU 模式^) ...
    "%TARGET_PYTHON%" -m pip install -r "%~dp0requirements.txt"
    if errorlevel 1 (
        echo [错误] 依赖安装失败。
        pause
        exit /b 1
    )
) else (
    echo.
    echo [安装] 正在安装依赖 ^(CPU 模式^) ...
    "%TARGET_PYTHON%" -m pip install "fastapi>=0.110.0" "uvicorn>=0.27.0" "pydantic>=2.0.0" "audioread>=3.0.0" "audio-separator[cpu]>=0.16.0"
    if errorlevel 1 (
        echo [错误] CPU 模式依赖安装失败。
        pause
        exit /b 1
    )
)

echo.
echo [自检] 正在验证核心依赖导入 ...
"%TARGET_PYTHON%" -c "from audio_separator.separator import Separator; import fastapi, uvicorn, pydantic, audioread, torch; print('[自检] 导入成功! PyTorch:', torch.__version__, '| CUDA 可用:', torch.cuda.is_available())"
if errorlevel 1 (
    echo [错误] 核心依赖导入自检失败，请查看上方报错信息。
    pause
    exit /b 1
)

"%TARGET_PYTHON%" "%~dp0config_wizard.py"
if errorlevel 1 (
    echo [警告] 配置向导未正常完成，可稍后手动运行 python config_wizard.py。
)

echo.
echo [完成] 安装流程已结束，可双击 start_server.bat 启动服务。
pause
endlocal
exit /b 0
