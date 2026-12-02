@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
set "PYTHONUTF8=1"

cd /d "%~dp0"

rem ============================================================================
rem 可选：如需指定自定义虚拟环境或 Conda 环境，请取消注释并填写路径
rem 示例（venv）：  set "CUSTOM_VENV_ACTIVATE=D:\envs\uvr\Scripts\activate.bat"
rem 示例（Conda）： set "CONDA_ENV_NAME=uvr"
rem ============================================================================
set "CUSTOM_VENV_ACTIVATE="
set "CONDA_ENV_NAME="

set "PYTHON_CMD=python"

if exist "%~dp0.venv\Scripts\activate.bat" (
    echo [reaper-uvr-bridge] 检测到本地虚拟环境: .venv
    call "%~dp0.venv\Scripts\activate.bat"
) else if exist "%~dp0venv\Scripts\activate.bat" (
    echo [reaper-uvr-bridge] 检测到本地虚拟环境: venv
    call "%~dp0venv\Scripts\activate.bat"
) else if defined CUSTOM_VENV_ACTIVATE (
    if exist "%CUSTOM_VENV_ACTIVATE%" (
        echo [reaper-uvr-bridge] 使用自定义虚拟环境: %CUSTOM_VENV_ACTIVATE%
        call "%CUSTOM_VENV_ACTIVATE%"
    ) else (
        echo [警告] 指定的自定义虚拟环境不存在: %CUSTOM_VENV_ACTIVATE%
    )
) else if defined CONDA_ENV_NAME (
    where conda >nul 2>nul
    if not errorlevel 1 (
        echo [reaper-uvr-bridge] 激活 Conda 环境: %CONDA_ENV_NAME%
        call conda activate "%CONDA_ENV_NAME%"
    ) else (
        echo [警告] 未找到 conda 命令，将回退使用系统 Python。
    )
) else (
    echo [reaper-uvr-bridge] 未检测到本地 .venv/venv，使用系统 Python。
)

where "%PYTHON_CMD%" >nul 2>nul
if errorlevel 1 (
    echo.
    echo [错误] 未找到可用的 Python 解释器，请先安装 Python 3.10+ 或运行 install.bat。
    pause
    exit /b 1
)

echo [reaper-uvr-bridge] Python 路径:
where "%PYTHON_CMD%"
"%PYTHON_CMD%" --version

"%PYTHON_CMD%" -c "import uvicorn, pydantic" >nul 2>nul
if errorlevel 1 (
    echo.
    echo [错误] 当前 Python 环境缺少核心 Web 依赖（uvicorn / pydantic）。
    echo 请先双击运行 install.bat 或执行: pip install -r "%~dp0requirements.txt"
    pause
    exit /b 1
)

"%PYTHON_CMD%" -c "from audio_separator.separator import Separator" >nul 2>nul
if errorlevel 1 (
    echo [提示] 未检测到 audio-separator，/health 可正常启动，但推理需要运行 install.bat 安装完整依赖。
)

where ffmpeg >nul 2>nul
if errorlevel 1 (
    echo [提示] 未检测到 ffmpeg，音频格式解码可能失败（可执行 winget install Gyan.FFmpeg 安装）。
)

echo [提示] 如需修改模型目录或下载权重，请运行配置工具 config_gui.py / UVR_Config_Tool.exe。
echo.
echo [reaper-uvr-bridge] 正在启动服务...
"%PYTHON_CMD%" "%~dp0server.py"
set "EXIT_CODE=%errorlevel%"

if not "%EXIT_CODE%"=="0" (
    echo.
    echo [错误] 服务异常退出，退出码: %EXIT_CODE%
    pause
    exit /b %EXIT_CODE%
)

endlocal
exit /b 0
