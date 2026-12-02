@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
set "PYTHONUTF8=1"

cd /d "%~dp0"

echo ============================================================
echo  打包独立配置工具 UVR_Config_Tool.exe
echo ============================================================
echo.

set "BUILD_PYTHON=python"
if exist "%~dp0.venv\Scripts\python.exe" (
    "%~dp0.venv\Scripts\python.exe" -m PyInstaller --version >nul 2>nul
    if not errorlevel 1 (
        set "BUILD_PYTHON=%~dp0.venv\Scripts\python.exe"
    )
)

"%BUILD_PYTHON%" -m PyInstaller --version >nul 2>nul
if errorlevel 1 (
    echo [错误] 当前 Python 环境未安装 PyInstaller。
    echo 请先执行以下命令安装后再重试：
    echo   "%BUILD_PYTHON%" -m pip install pyinstaller
    pause
    exit /b 1
)

echo [打包] 使用解释器: %BUILD_PYTHON%
"%BUILD_PYTHON%" -m PyInstaller ^
    --onefile ^
    --noconsole ^
    --clean ^
    --name UVR_Config_Tool ^
    --exclude-module torch ^
    --exclude-module torchvision ^
    --exclude-module torchaudio ^
    --exclude-module onnxruntime ^
    --exclude-module scipy ^
    --exclude-module numpy ^
    --exclude-module librosa ^
    --exclude-module audio_separator ^
    "%~dp0config_gui.py"

if errorlevel 1 (
    echo.
    echo [错误] PyInstaller 打包失败，请检查上方输出。
    pause
    exit /b 1
)

if exist "%~dp0build" rmdir /s /q "%~dp0build"
if exist "%~dp0UVR_Config_Tool.spec" del /f /q "%~dp0UVR_Config_Tool.spec"

echo.
echo [完成] 已生成独立轻量可执行文件：
echo   %~dp0dist\UVR_Config_Tool.exe
echo 可将 dist\UVR_Config_Tool.exe 复制到工具根目录直接双击使用。
pause
endlocal
exit /b 0
