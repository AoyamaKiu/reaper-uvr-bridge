# REAPER UVR5 音频分离桥接工具

在 REAPER 时间轴内直接调用本地 UVR5 模型完成人声提取、伴奏分离、去混响与降噪。全程本地离线推理，非破坏性工作流，原轨道与原片段保持完全不动。

> [!NOTE]
> 本项目由 **AI 生成 / 辅助开发**，署名作者为 **青山奇宇（AoyamaKiu）**，采用 **MIT** 开源协议发布（详见 [LICENSE](LICENSE)）。

## 界面预览

左侧为可选的 ReaPack / ReaImGui 停靠面板（`REAPER_UVR_Panel.lua`），右侧为零插件开箱即用的 REAPER 原生浅色面板（`REAPER_UVR_GFX.lua`）：

![界面对比：左侧为 ReaPack / ReaImGui 停靠面板，右侧为 REAPER 原生浅色界面](docs/gui_comparison.png)

## 快速开始

面向普通 REAPER 使用者，无需编程基础，按以下五步即可在几分钟内跑通。

### 第一步：下载工具并准备基础环境

1. 从 Release 页面下载 `reaper-uvr-bridge-release.zip` 并解压到任意英文路径（例如 `D:\Tools\reaper-uvr-bridge`）。如同时下载了 `UVR_Config_Tool.exe`，直接放进解压后的根目录。
2. 确认本机已安装 **REAPER**（标准版或便携版均可）。
3. 安装 **Python 3.10+**，安装界面务必勾选 **Add Python to PATH**。
4. 安装 **FFmpeg**（用于解码 MP3、FLAC、M4A、MP4、MKV 等常见音视频素材），在 PowerShell 中运行：

```powershell
winget install Gyan.FFmpeg
```

> [!TIP]
> 如果你以前装过 UVR5 客户端，不用卸载也不用重新下模型，第三步可以直接复用你现有的模型文件夹。

### 第二步：安装运行依赖

1. 双击根目录下的 `install.bat`。
2. 选择 Python 环境：输入 `1`（推荐）在当前文件夹创建独立 `.venv`，不占 C 盘也不污染系统环境；输入 `2` 则安装到系统全局 Python。
3. 选择计算设备：有 NVIDIA 显卡输入 `1`（默认，CUDA 12.4）；无独显输入 `2`（仅 CPU）。
4. 等待安装与自动体检完成。

### 第三步：配置模型目录或下载模型

1. 双击 `UVR_Config_Tool.exe`（如果没有 exe，在当前目录运行 `python config_gui.py` 效果完全一致）。
2. 在**基础配置**页签设置模型文件夹：
   - 已有 UVR5 模型：点击**自动探测 UVR5** 或**浏览文件夹...** 选中现有 `models` 目录。
   - 还没有模型：保持默认的 `./models`，切换到**模型权重下载**页签，勾选常用模型（例如 `UVR-MDX-NET-Inst_HQ_3.onnx`）点击下载。
3. 回到**基础配置**页签选好默认模型与目标音轨，点击**保存配置**。

### 第四步：启动本地推理服务

1. 双击运行 `start_server.bat`。
2. 黑色终端窗口显示类似 `http://127.0.0.1:18700` 时，说明服务已启动就绪。
3. 干活期间把该窗口最小化即可，模型会常驻显存，后续每次分离都无需重复加载；不用时直接关掉窗口即可释放显存。

### 第五步：在 REAPER 中分离音频

1. 打开 REAPER，先按 `Ctrl+S` 保存当前工程（分离结果会存到工程目录的 `UVR_Processed` 文件夹）。
2. 按快捷键 `?` 打开动作列表，点击右下角 **New action...** → **Load ReaScript...**，选中 `REAPER_UVR_GFX.lua` 导入并运行（保持同级的 `lib\uvr_bridge_core.lua` 在原位置）。
3. 在时间轴选中一个或多个音频片段，在浅色面板里选好预设或模型，点击**分离选中采样并新建轨道**。
4. 分离完成后，结果会自动插在原轨道紧下方的新轨道上，原片段不受破坏，按 `Ctrl+Z` 可一键撤销。

> [!TIP]
> 如果你在做音 MAD 或人声切片（几十个片段都切自同一段音频或视频），强烈建议勾选面板里的 **「不使用粘合（直接处理源文件，保留原片段属性）」**——同一个源文件只降噪一次，又快又能完整保住每个切片的音高、变速、偏移和淡入淡出。

## 核心功能

### 三种使用方式

按个人习惯任选一种即可，三套脚本共用同一套核心逻辑：

| 方案 | 适合人群 | 所需组件 | 特点 |
| :--- | :--- | :--- | :--- |
| 零插件浅色面板（默认推荐） | 绝大多数用户 | `REAPER_UVR_GFX.lua` | 零外部扩展依赖，直接选预设、模型与音轨，不卡 REAPER 界面 |
| 纯快捷键模式 | 固定模型高频触发 | `REAPER_UVR_Separate.lua` | 无窗口一键执行，跟随配置工具设定，也可复制多份绑定不同快捷键 |
| ReaImGui 停靠面板（可选） | 已装 ReaPack 的用户 | ReaImGui + `REAPER_UVR_Panel.lua` | 可停靠在 REAPER 侧栏，支持内置新建/更新预设与异步进度条 |

### 独立配置与模型下载工具

为避免在 REAPER 分离中途联网下载几百 MB 模型导致宿主卡死或片段失效，本工具将「模型准备」和「宿主内分离」彻底拆开：

- **事前下载**：通过 `UVR_Config_Tool.exe`（或 `config_gui.py`）单独管理模型目录、扫描本地模型、同步可用预设、做环境体检，并通过官方直链断点式下载权重。
- **缺模即止**：在 REAPER 里触发分离时，如果所选模型不在本地目录，服务端会立刻返回 404 提示，绝不在后台偷偷卡住下载。
- **轻量打包**：`config_gui.py` 仅使用 Python 标准库编写，不依赖 PyTorch，双击 `build_config_exe.bat` 即可打成约 11 MB 的独立 exe。

### 直读源文件模式与工程内缓存

除传统的「先粘合再分离（Glue）」模式外，面板和快捷键脚本均支持 **「不使用粘合（直接处理源文件，保留原片段属性）」**：

- **按源文件去重**：选中的 50 个切片若来自同 2 个素材文件，只送入 UVR5 推理 2 次，避免重复计算，也避免切片调音高、变速后送进模型导致音质劣化。
- **无损克隆全部属性**：在原轨下方新建轨道，通过 `Item State Chunk` 克隆原片段的位置、长度、源内起始偏移（`D_STARTOFFS`）、音高、播放速率、拉伸标记、淡入淡出、反转、裁剪、Take FX 与包络；原片段含多个 Take 时仅保留当前激活 Take（通过 REAPER 动作 `40131` 裁剪），仅替换媒体源。
- **兼容视频素材**：直接切片自 `.mp4`、`.mkv`、`.mov`、`.m4a` 等文件时，服务端自动调用本机 FFmpeg 在工程输出目录下提取临时音轨（不占用 C 盘临时目录），推理完立刻清理。
- **工程内自包含缓存**：直读模式的产物存放在 `<工程媒体目录>\UVR_Processed\source_cache\<12位哈希>\`，并在 `UVR_Processed\.uvr_cache.json` 记录正斜杠相对路径索引：
  - 零 C 盘占用、零双倍拷贝，随工程一起迁移或删除；
  - 不同目录下的同名源文件自动隔离，互不覆盖；
  - 每次复用前自动核对源文件大小与修改时间，改过原素材或删过产物会自动失效重跑；
  - 勾选「忽略已有缓存，强制重新推理」可主动跳过缓存重算。

## 进阶用法

### 安装可选的 ReaImGui 停靠面板

仅在使用 `REAPER_UVR_Panel.lua` 时需要安装扩展（使用 `REAPER_UVR_GFX.lua` 可跳过本节）：

1. 下载 Windows 64 位 ReaPack（`reaper_reapack-x64.dll`）。
2. 在 REAPER 点击 **Options** → **Show REAPER resource path in explorer/finder...**，放入 `UserPlugins` 目录后重启 REAPER。
3. 点击 **Extensions** → **ReaPack** → **Browse packages...**，搜索并安装 `ReaImGui: ReaScript binding for Dear ImGui`，重启后导入 `REAPER_UVR_Panel.lua`。

### 纯快捷键多预设派生

导入 `REAPER_UVR_Separate.lua` 后可在动作列表直接绑定快捷键。脚本顶部提供 `CONFIG` 区，复制多份并改写参数即可同时绑定「仅人声」「去混响」「直读降噪」等不同快捷键：

```lua
local CONFIG = {
    follow_server_config = true,            -- true=自动读取配置工具 (config.json) 中的默认设置
    model_name           = "",              -- 非空时覆盖默认模型文件名
    single_stem          = nil,             -- 非 nil 时覆盖目标音轨（如 "Vocals"、"" 表示全部）
    mute_original        = nil,             -- 非 nil 时覆盖静音原 Item 开关（true / false）
    output_subdir        = "UVR_Processed", -- 工程媒体目录下的输出子目录
    timeout_ms           = 600000,          -- 单次推理最大等待时间（毫秒）
    no_glue_source_mode  = false,           -- true=不使用粘合，直读源文件去重降噪并克隆属性
    force_rerun          = false,           -- 仅直读模式生效：true=忽略工程内缓存强制重跑
}
```

### 配置文件说明

首次运行后自动在根目录生成 `config.json`（模板见 `config.example.json`），日常建议直接用配置工具修改，也可手动编辑：

| 字段 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `model_file_dir` | `./models` | 模型根目录，支持相对路径或现有 UVR5 模型目录 |
| `default_model` | `""` | 默认模型文件名 |
| `default_single_stem` | `""` | 默认目标音轨，空字符串表示输出全部音轨 |
| `default_mute_original` | `false` | 分离完成后是否默认静音原 Item |
| `host` | `127.0.0.1` | 本地监听地址 |
| `start_port` / `max_port` | `18700` / `18800` | 端口自动探测范围（全占用时回退系统随机端口） |
| `output_format` | `WAV` | 输出音频格式 |
| `preload_on_startup` | `false` | 启动服务时是否自动预加载默认模型 |

## 常见问题

- **提示「模型尚未下载到本地目录」或预设带 `[缺模型]`**：所选模型不在当前 `model_file_dir` 中。打开 `UVR_Config_Tool.exe` 或 `config_gui.py` 指向正确目录，或切换到下载页签把权重下到本地。
- **打开 `.mp4` / `.mkv` 提示无法解码或找不到 FFmpeg**：未安装 FFmpeg 或未加入系统 `PATH`。运行 `winget install Gyan.FFmpeg` 后重启终端和 `start_server.bat`。
- **分离报错 `No module named 'audioread'`**：激活对应 Python 环境后补装 `pip install audioread>=3.0.0`。
- **`.venv` 报错权限不足或无法写入 `server.json`**：若 `.venv` 创建在受限低完整性目录下，在 PowerShell 执行以下命令恢复正常权限即可：

```powershell
icacls "<项目目录>\.venv" /setintegritylevel "(OI)(CI)Medium" /T
```

- **8GB 显存切换模型会爆显存吗**：服务端默认单模型热常驻，切换模型时会自动释放旧实例并清理 CUDA 缓存，多请求串行排队；面板顶部也提供一键**释放显存**按钮。
- **开着系统代理连不上本地服务**：脚本和服务端均已内置回环直连绕过代理，如遇端口冲突或服务版本过旧提示，关掉旧 `start_server.bat` 窗口重开即可。

## 目录结构与开发者参考

| 文件 | 用途 |
| :--- | :--- |
| `REAPER_UVR_GFX.lua` | 默认推荐，零插件浅色原生 `gfx` 面板 |
| `REAPER_UVR_Separate.lua` | 纯快捷键无界面脚本 |
| `REAPER_UVR_Panel.lua` | 可选 ReaImGui 停靠面板 |
| `lib/uvr_bridge_core.lua` | 三套 Lua 脚本共用的核心库（JSON、HTTP、去重、无损克隆与插轨） |
| `server.py` | 本地常驻推理服务与工程内缓存管理 |
| `config_gui.py` | 纯标准库桌面配置与模型下载工具 |
| `config_wizard.py` | 供 `install.bat` 调用的命令行首次配置向导 |
| `install.bat` / `start_server.bat` | 一键安装依赖与一键启动服务脚本 |
| `build_config_exe.bat` / `build_release_zip.py` | 打包 `UVR_Config_Tool.exe` 与干净分发压缩包 |
| `tests/test_release_suite.py` | 双引擎（FastAPI / Starlette）与缓存自动化验收套件 |
| `docs/API.md` | 本地 HTTP 接口、服务发现、缓存协议与错误码完整文档 |

**开发者常用命令：**

```powershell
# 运行全套自动化测试（隔离临时目录，不干扰正在运行的服务）
python tests\test_release_suite.py

# 打包干净的分发压缩包至 dist\reaper-uvr-bridge-release.zip
python build_release_zip.py

# 打包轻量桌面配置工具至 dist\UVR_Config_Tool.exe
build_config_exe.bat
```

完整的内部 HTTP 接口清单、`server.json` 服务发现契约、协议版本与错误码说明请参阅 [docs/API.md](docs/API.md)。

## 依赖的开源项目与生态

- **REAPER** 及 ReaScript API
- **python-audio-separator** 与 **UVR5** 模型生态
- **FastAPI / Starlette / Uvicorn / Pydantic**
- **PyTorch / ONNX Runtime / audioread / FFmpeg**
- **PyInstaller**（可选，用于打包配置工具）
- **ReaPack / ReaImGui**（可选，仅停靠面板使用）
