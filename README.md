# REAPER UVR5 音频分离桥接工具

## 项目概述

本工具连接 REAPER 与本地 UVR5（人声伴奏分离工具）推理服务。在 REAPER 内选中音频后，可直接执行人声提取、伴奏分离、去混响与降噪。处理采用非破坏性流程，原轨道与原 Item 保持不变。

### 开源声明

> [!NOTE]
> 本项目由 **AI 生成 / 辅助开发**，署名作者为 **青山奇宇（AoyamaKiu）**，遵循 **MIT** 开源协议发布。详情见仓库根目录 [LICENSE](LICENSE) 文件。

### 目录结构

| 文件名 | 类型 | 用途说明 |
| :--- | :--- | :--- |
| `config.example.json` | 配置模板 | 通用默认配置模板；首次启动时生成 `config.json` |
| `server.py` | 服务端程序 | 提供基于 HTTP（超文本传输协议）的本地推理服务 |
| `config_gui.py` | 桌面配置工具 | 纯标准库浅色工具，负责目录配置、模型下载与环境体检 |
| `config_wizard.py` | 命令行向导 | 供 `install.bat` 调用的首次目录配置脚本 |
| `install.bat` | 安装脚本 | 一键创建虚拟环境、安装依赖并运行配置向导 |
| `start_server.bat` | 启动脚本 | 自动探测环境并启动本地常驻推理服务 |
| `build_config_exe.bat` | 打包脚本 | 将 `config_gui.py` 打包为轻量 `UVR_Config_Tool.exe` |
| `build_release_zip.py` | 分发脚本 | 生成干净的分发压缩包至 `dist` 目录 |
| `requirements.txt` | 依赖清单 | 定义服务端运行所需的 Python 第三方库 |
| `lib/uvr_bridge_core.lua` | Lua 核心库 | 封装 JSON 编解码、`curl.exe` 通信、Glue 提取与防崩溃插轨 |
| `REAPER_UVR_GFX.lua` | 浅色面板脚本 | 默认推荐，零外部扩展的极简浅色原生 `gfx` 图形面板 |
| `REAPER_UVR_Separate.lua` | 快捷键脚本 | 纯快捷键模式，跟随配置工具设定一键分离 |
| `REAPER_UVR_Panel.lua` | 停靠面板脚本 | 可选 ReaImGui 停靠面板，适合已安装 ReaPack 的用户 |
| `LICENSE` | 许可文件 | MIT 开源许可证 |
| `.gitignore` / `.gitattributes` | Git 配置 | 排除运行产物并锁定 `.bat` 文件的换行符格式 |

### 使用方式对比

根据使用习惯选择以下任意一种方案即可：

| 使用方案 | 适用人群 | 所需组件 | 核心特点 |
| :--- | :--- | :--- | :--- |
| 零插件极简浅色界面（默认推荐） | 大多数用户 | `REAPER_UVR_GFX.lua` | 无需 ReaPack、ReaImGui 与浏览器，原生浅色界面选模型与预设 |
| 纯快捷键模式 | 固定工作流用户 | `REAPER_UVR_Separate.lua` | 无界面一键触发，默认跟随配置工具设定的模型与音轨 |
| 进阶停靠面板（可选） | 已装 ReaPack 用户 | ReaImGui + `REAPER_UVR_Panel.lua` | 可停靠至 REAPER 边缘，支持内置交互与异步进度显示 |

### 界面预览

左侧为基于 ReaPack / ReaImGui 的深色停靠面板（`REAPER_UVR_Panel.lua`），右侧为零插件 REAPER 原生浅色界面（`REAPER_UVR_GFX.lua`）：

![界面对比：左侧为 ReaPack / ReaImGui 停靠面板，右侧为 REAPER 原生浅色界面](docs/gui_comparison.png)

### 交互流程

```text
事前准备：运行 config_gui.py 或 UVR_Config_Tool.exe 配置目录并下载模型
  │
  ▼
REAPER 选中音频 Item
  ├─> 默认粘合模式：复制至临时静音轨并执行 Glue（动作 40362）烘焙效果，随后删临时轨
  └─> 直读源文件模式：按唯一源文件路径去重分组，跳过 Glue 直接提交源文件
        └─> 读取 %LOCALAPPDATA%\reaper_uvr_bridge\server.json 获取服务端口
              └─> 通过 curl.exe --noproxy "*" 调用本地 HTTP 接口（allow_download=false）
                    ├─> 快捷键脚本：读取 GET /config 并调用 POST /separate
                    └─> GFX / ReaImGui 面板：POST /separate/async 入队 + 轮询 GET /jobs/{job_id}
                          └─> server.py 校验本地模型（按需 ffmpeg 解封装并命中工程内缓存）
                                └─> Lua 在原轨下方新建轨道插入（或无损克隆原片段属性），随后清理临时文件
```

## 安装部署

### 准备基础软件

1. **REAPER**：安装任意版本（标准安装版或便携版均兼容）。
2. **Python 3.10+**：安装 Python 3.10 及以上版本，安装时勾选 **Add Python to PATH**。
3. **FFmpeg**：用于音频格式解码（如 MP3、FLAC、M4A）。在终端执行以下命令安装：

```powershell
winget install Gyan.FFmpeg
```

安装完成后重启终端，确保 `ffmpeg` 命令可用。

### 运行安装脚本

1. 将仓库解压或克隆至本地目录（如 `D:\Tools\reaper-uvr-bridge`）。
2. 双击运行根目录下的 `install.bat`。
3. 根据提示选择 Python 环境位置：
   - 输入 `1`（默认）：在当前目录创建 `.venv` 虚拟环境，不占用系统盘且不污染全局环境。
   - 输入 `2`：安装至系统全局 Python 环境。
4. 根据硬件选择推理后端：
   - 输入 `1`（默认）：安装支持 NVIDIA GPU（图形处理器）的 CUDA（统一计算设备架构）12.4 版本 PyTorch。
   - 输入 `2`：安装纯 CPU（中央处理器）推理版本。
5. 依赖安装并自检完成后，`install.bat` 自动启动 `config_wizard.py` 完成初始配置。

### 获取分离模型

模型获取支持以下两条路径，可在向导或 `config_gui.py` 中随时切换：

- **复用已有 UVR5 模型目录**：若已安装 UVR5 客户端，工具会自动扫描 `C:` 至 `G:` 盘常见目录，也可直接浏览或拖入已有 `models` 文件夹。
- **独立工具下载权重**：无需安装 UVR5 客户端。保持默认 `./models` 目录后，运行 `config_gui.py` 或 `UVR_Config_Tool.exe` 预先下载模型权重。

### 配置可选扩展

若使用默认推荐的 `REAPER_UVR_GFX.lua` 或纯快捷键模式 `REAPER_UVR_Separate.lua`，可跳过本节。仅使用可选的 `REAPER_UVR_Panel.lua` 时需要安装扩展：

1. 下载 Windows 64 位 ReaPack 扩展 `reaper_reapack-x64.dll`。
2. 在 REAPER 点击 **Options** → **Show REAPER resource path in explorer/finder...**。
3. 将文件放入资源目录下的 `UserPlugins` 文件夹，随后重启 REAPER。
4. 点击 **Extensions** → **ReaPack** → **Browse packages...**，搜索 `ReaImGui: ReaScript binding for Dear ImGui`。
5. 右键选择 **Install** 并点击 **Apply**，安装完成后重启 REAPER。

## 独立配置工具

### 职责解耦设计

本工具采用「事前下载模型与 DAW（数字音频工作站）分离解耦」的防崩溃设计。

模型权重下载统一在 REAPER 外部的独立工具中完成。音频分离接口默认设置 `allow_download = false`，若本地缺少目标模型，服务端立即返回 HTTP 404，防止分离中途联网下载导致 REAPER 长时间阻塞或崩溃。

### 界面与核心功能

运行 `python config_gui.py`（或打包后的 `UVR_Config_Tool.exe`）可打开浅色桌面配置界面，包含两个页签：

- **基础配置页签**：
  - **目录选择**：支持手动输入、原生文件夹浏览、`C:`–`G:` 盘自动探测 UVR5 目录及切换内置 `./models`。
  - **模型清单与默认项**：实时列出本地已就绪模型，支持设置默认模型、默认音轨、静音原 Item 开关、起始端口与输出格式。
  - **同步与体检**：点击**保存配置**可原子写入 `config.json` 并热同步在线服务；支持**按本地模型同步预设**（更新 `presets.json`）与**环境体检**。
- **模型权重下载页签**：
  - **官方直链清单**：内置常用 UVR5 单文件模型的真实官方直链，实时标识「已就绪」或「未下载」，并支持自定义 `https://` 直链下载。
  - **原子落盘**：后台流式下载至 `*.part` 临时文件，完成后原子重命名为正式模型；支持实时进度显示与取消清理。

### 独立文件打包

`config_gui.py` 仅使用 Python 标准库开发，不引入 `torch`、`onnxruntime` 与 `audio-separator`。执行以下命令可将其打包为轻量单文件可执行程序：

```powershell
build_config_exe.bat
```

打包完成后，会在 `dist\UVR_Config_Tool.exe` 生成独立程序，并自动清理临时构建文件。将该 `.exe` 复制到工具根目录即可直接双击运行。

## REAPER 脚本配置

### 导入动作列表

1. 启动 REAPER，按快捷键 `?` 或点击 **Actions** → **Show action list...**。
2. 点击右下角 **New action...** → **Load ReaScript...**。
3. 按需导入目标脚本（需保持同级 `lib\uvr_bridge_core.lua` 文件存在）：
   - 默认浅色面板：`REAPER_UVR_GFX.lua`。
   - 纯快捷键模式：`REAPER_UVR_Separate.lua`。
   - 进阶停靠面板：`REAPER_UVR_Panel.lua`。

### 绑定快捷键与工具栏

1. 在动作列表中选中已导入的脚本条目。
2. 点击 **Shortcuts for selected action** 区域的 **Add...**，绑定快捷键并点击 **OK**。
3. 若需加入工具栏，右键主工具栏空白处选择 **Customize toolbar...**，添加脚本并保存。

### 派生多预设

`REAPER_UVR_Separate.lua` 顶部提供 `CONFIG` 配置区。默认开启 `follow_server_config = true`，运行时自动读取配置工具保存的默认模型与音轨。

```lua
local CONFIG = {
    follow_server_config = true,            -- true=自动读取配置工具 (config.json) 中保存的配置
    model_name           = "",              -- 非空时强制覆盖服务端默认模型
    single_stem          = nil,             -- 非 nil 时覆盖音轨（如 "Vocals"、"" 表示全部）
    mute_original        = nil,             -- 非 nil 时覆盖静音开关（true / false）
    output_subdir        = "UVR_Processed", -- 工程媒体目录下的输出子目录
    timeout_ms           = 600000,          -- 单次推理超时上限（毫秒）
    no_glue_source_mode  = false,           -- true=不使用粘合，直读源文件去重降噪并克隆原 Item 属性
    force_rerun          = false,           -- 仅直读模式生效：true=忽略工程内已有缓存强制重跑
}
```

复制多份 `REAPER_UVR_Separate.lua` 并修改 `model_name`、`single_stem` 与 `mute_original`，即可绑定多个独立快捷键。

## 日常使用

### 启动常驻服务

1. 双击运行 `start_server.bat`。
2. 脚本按序探测 `.venv`、`venv`、自定义环境、Conda 与系统 Python。
3. 终端输出服务监听地址与 PID（进程标识符）后，表示服务就绪。

### 打开浅色面板

1. 在 REAPER 运行 `Script: REAPER_UVR_GFX.lua`（或可选的 `Script: REAPER_UVR_Panel.lua`）。
2. 在顶部状态栏确认服务在线状态与当前驻留显存的模型，必要时点击**释放显存**。
3. 通过「全部」「MDX-Net」「VR Arch」「Demucs」胶囊按钮筛选本地模型，并选择预设与目标音轨。
4. `REAPER_UVR_GFX.lua` 采用原生中文菜单与 `GetUserInputs` 弹窗管理预设，支持 `Enter` 触发分离与 `Esc` 关闭窗口。

### 执行音频分离

1. 在 REAPER 中保存工程（`Ctrl+S`），确保工程媒体目录或 `.rpp` 工程路径有效。
2. 选中一个或多个音频 Item（脚本自动忽略纯 MIDI（乐器数字接口）Item）。
3. 点击面板**分离选中采样并新建轨道**，或触发 `REAPER_UVR_Separate.lua` 快捷键。
4. 推理完成后，脚本在每个原轨道紧下方新建 `<原轨名> [UVR]` 或 `<原轨名> [UVR - <stem>]` 轨道并对齐插入结果，输出文件位于 `<工程媒体目录>\UVR_Processed`。

> [!TIP]
> 异步分离期间若原轨道被意外删除，脚本会自动在工程末尾新建 `[UVR - 恢复]` 轨道插入产物，避免报错或丢失音频。

### 撤销处理结果

建轨、插入采样及静音原 Item 均纳入单个撤销块。浅色面板块名为 `UVR Separate (GFX)`，停靠面板为 `UVR Separate (Panel)`，快捷键脚本为 `UVR Separate (Insert on New Track)`。在 REAPER 按 `Ctrl+Z` 即可一键撤销。

## 直读源文件与工程内缓存

针对同一原始素材被多次切片的场景，工具提供直读源文件去重模式与工程内缓存机制。

### 适用场景

制作音 MAD 或人声切片时，大量 Item 常共用同一原始媒体文件。在图形面板勾选「不使用粘合（直接处理源文件，保留原片段属性）」（或将 `REAPER_UVR_Separate.lua` 的 `no_glue_source_mode` 设为 `true`），即可跳过 Glue 烘焙并按唯一源文件去重推理。

直读模式避免同一素材重复降噪，并防止原片段的音高与变速烘焙后造成分离质量劣化。

### 无损属性克隆

直读模式下，脚本在原轨紧下方新建 UVR 轨道后，通过 `Item State Chunk` 无损克隆原片段属性：

- **完整保留属性**：位置、长度、源内偏移（`D_STARTOFFS`）、音高、播放速率、拉伸标记、淡入淡出、反转、裁剪、Take FX 与包络。
- **激活 Take 裁切**：新片段仅保留当前激活 Take（执行动作 `40131`）并替换媒体源，原轨道与原 Item 保持完全不动。

### 视频容器兼容

对于 `.mp4`、`.mkv`、`.mov`、`.m4a` 等非 `soundfile` 原生支持格式，服务端自动调用本机 `ffmpeg` 提取首条音轨。临时提取文件存放在工程输出目录下，不占用系统盘 `%TEMP%`，推理完成后立即清理。

### 缓存索引与自愈

- **工程内自包含存储**：分离结果存放在 `<工程媒体目录>\UVR_Processed\source_cache\<12位哈希>\`，并在 `UVR_Processed\.uvr_cache.json` 记录正斜杠相对路径索引。
- **零双倍拷贝与防冲突**：缓存键结合完整源路径、模型、目标音轨与输出格式计算，避免同名异目录文件冲突，工程整体移动后仍可按相对路径解析。
- **自动失效与强制重跑**：服务端实时校验源文件大小与修改时间戳（`size` 与 `mtime_ns`），源文件变更或产物缺失时自动失效重跑；勾选「忽略已有缓存，强制重新推理」（或设置 `force_rerun = true`）可主动跳过命中缓存。

## 配置文件说明

首次启动 `server.py` 时，若缺少 `config.json`，程序自动从 `config.example.json` 生成配置。

| 参数名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `model_file_dir` | string | 否 | 模型根目录，支持相对路径，默认 `./models` |
| `default_model` | string | 否 | 默认模型文件名，默认为空字符串 `""` |
| `default_single_stem` | string | 否 | 默认目标音轨，默认 `""`（输出全部音轨） |
| `default_mute_original` | boolean | 否 | 处理完成后是否默认静音原 Item，默认 `false` |
| `host` | string | 否 | 本地监听地址，默认 `127.0.0.1` |
| `start_port` | integer | 否 | 端口探测起始值，默认 `18700` |
| `max_port` | integer | 否 | 端口探测上限值，默认 `18800` |
| `output_format` | string | 否 | 输出音频格式，默认 `WAV`（波形音频格式） |
| `preload_on_startup` | boolean | 否 | 启动时是否预加载默认模型，默认 `false` |

## 接口说明

本地服务提供以下 HTTP API（应用程序编程接口），兼容 FastAPI 与 Starlette 模式，统一使用 UTF-8（通用字符集转换格式）编码的 JSON（JavaScript 对象表示法）。

### 健康检查

- **接口路径**：`GET /health`
- **响应字段**（HTTP 200）：

| 参数名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `status` | string | 是 | 健康状态，正常返回 `ok` |
| `service` | string | 是 | 固定服务标识 `reaper-uvr-bridge` |
| `api_version` | string | 是 | 接口协议版本，当前为 `2.3`（客户端兼容 `>= 2.1`） |
| `loaded_model` | string | 是 | 当前驻留显存的模型文件名，未加载为 `""` |
| `default_model` | string | 是 | 当前配置的默认模型文件名 |
| `port` | integer | 是 | 服务实际监听端口 |
| `pid` | integer | 是 | 服务端进程 PID |

### 运行配置

#### 读取配置

- **接口路径**：`GET /config`
- **响应字段**（HTTP 200）：

| 参数名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `status` | string | 是 | 执行状态，固定返回 `ok` |
| `api_version` | string | 是 | 接口协议版本 `2.3` |
| `config` | object | 是 | 当前生效配置对象（含解析后的 `resolved_model_file_dir`） |
| `model_count` | integer | 是 | 当前模型目录扫描到的模型总数 |

#### 更新配置

- **接口路径**：`POST /config`
- **请求参数**：

| 参数名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `model_file_dir` | string | 否 | 新模型根目录（支持相对路径如 `./models`） |
| `default_model` | string | 否 | 默认模型文件名 |
| `default_single_stem` | string | 否 | 默认目标音轨名 |
| `default_mute_original` | boolean | 否 | 默认是否静音原 Item |
| `output_format` | string | 否 | 输出音频格式 |
| `preload_on_startup` | boolean | 否 | 启动时是否预加载默认模型 |

- **响应字段**（HTTP 200）：原子写入 `config.json` 与 `server.json` 并热更新服务目录，返回 `status`、`api_version`、`config`、`model_count`、`models`、`recommended_downloads` 与 `presets`。

### 模型列表

- **接口路径**：`GET /models`
- **响应字段**（HTTP 200）：

| 参数名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `status` | string | 是 | 执行状态，固定返回 `ok` |
| `model_file_dir` | string | 是 | 配置中的模型目录字符串 |
| `resolved_model_file_dir` | string | 是 | 解析后的模型目录绝对路径 |
| `models` | array[object] | 是 | 本地模型列表（含 `filename`、`arch`、`rel_path`、`size_mb`、`recommended_stems`） |
| `recommended_downloads` | array[object] | 是 | 精选推荐模型元信息列表 |

### 预设管理

#### 查询预设

- **接口路径**：`GET /presets`
- **响应字段**（HTTP 200）：

| 参数名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `status` | string | 是 | 执行状态，固定返回 `ok` |
| `presets` | array[object] | 是 | 预设列表；每项含 `name`、`model_name`、`single_stem`、`mute_original` 与实时校验字段 `available`（boolean） |

#### 保存预设

- **接口路径**：`POST /presets`
- **请求参数**：

| 参数名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `name` | string | 是 | 预设名称（同名覆盖，新名追加） |
| `model_name` | string | 是 | 模型文件名 |
| `single_stem` | string | 否 | 目标音轨名，默认 `""` |
| `mute_original` | boolean | 否 | 是否静音原 Item，默认 `true` |

- **响应字段**（HTTP 200）：返回 `status` 与更新后的 `presets`（含 `available` 状态）。

#### 删除预设

- **接口路径**：`POST /presets/delete`
- **请求参数**：

| 参数名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `name` | string | 是 | 待删除预设名称；不存在时返回 HTTP 404 |

- **响应字段**（HTTP 200）：返回 `status` 与删除后的 `presets`。

### 显存释放

- **接口路径**：`POST /unload`
- **响应字段**（HTTP 200）：释放当前常驻模型并清理 CUDA 缓存，返回 `status`（`ok`）与 `loaded_model`（`""`）。

### 同步音频分离

- **接口路径**：`POST /separate`
- **请求参数**：

| 参数名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `input_path` | string | 是 | 待分离音频文件的绝对路径 |
| `output_dir` | string | 是 | 输出目录绝对路径；不存在时自动创建 |
| `model_name` | string | 否 | 指定模型文件名；缺省时回退 `default_model` |
| `single_stem` | string | 否 | 指定单音轨名；为空或 `null` 时输出全部音轨 |
| `allow_download` | boolean | 否 | 是否允许分离中途自动下载缺失模型，默认 `false`（未下载时立即返回 HTTP 404 防阻塞） |
| `use_cache` | boolean | 否 | 是否启用工程内源文件去重缓存，默认 `false` |
| `force_rerun` | boolean | 否 | 启用缓存时是否忽略已有缓存强制重新推理，默认 `false` |

- **响应字段**（HTTP 200）：

| 参数名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `status` | string | 是 | 执行状态，固定返回 `ok` |
| `model_name` | string | 是 | 本次推理使用的模型文件名 |
| `output_files` | array[string] | 是 | 输出音频绝对路径列表 |
| `cache_hit` | boolean | 是 | 本次请求是否命中工程内缓存 |

### 异步音频分离

- **接口路径**：`POST /separate/async`
- **请求参数**：与 `POST /separate` 一致（含 `allow_download`、`use_cache` 与 `force_rerun`，均默认 `false`）。先同步校验路径与本地模型存在性，随后提交后台队列。
- **响应字段**（HTTP 200）：

| 参数名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `status` | string | 是 | 入队状态，固定返回 `queued` |
| `job_id` | string | 是 | 12 位十六进制任务标识符 |

### 任务状态查询

- **接口路径**：`GET /jobs/{job_id}`
- **路径参数**：`job_id`（string，必填，异步任务标识符）。未知 ID 返回 HTTP 404，内存保留最近 100 条已完成任务。
- **响应字段**（HTTP 200）：

| 参数名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `job_id` | string | 是 | 异步任务标识符 |
| `status` | string | 是 | 任务状态：`queued`、`running`、`done` 或 `error` |
| `model_name` | string | 是 | 任务使用的模型文件名 |
| `elapsed_sec` | number | 是 | 当前或总推理耗时（单位秒） |
| `output_files` | array[string] | 是 | 输出音频绝对路径列表 |
| `cache_hit` | boolean | 是 | 本次任务是否命中工程内缓存 |
| `error` | string | 是 | 失败错误信息；成功或进行中为 `""` |

## 打包与分发

### 生成压缩包

在仓库根目录执行以下命令，可生成不含虚拟环境、个人配置与模型权重的可分发压缩包：

```powershell
python build_release_zip.py
```

脚本将在 `dist\reaper-uvr-bridge-release.zip` 输出干净的分发包。

### 运行测试套件

运行以下自动化验收脚本（使用隔离临时目录，不干扰正在运行的服务）：

```powershell
python tests\test_release_suite.py
```

## 维护与故障排查

### 端口回退与状态清理

- **端口自动回退**：服务启动时通过 `SO_EXCLUSIVEADDRUSE` 扫描 `18700` 至 `18800`。全占用时回退至 `port=0` 获取系统分配端口。
- **状态文件与防重复启动**：服务就绪后原子写入 `%LOCALAPPDATA%\reaper_uvr_bridge\server.json`。启动前跳过代理直连 `/health`，若旧实例存活则直接退出。
- **异常残留清理**：正常退出时按 `pid` 校验删除 `server.json`；异常强杀残留时，下次启动会自动探测超时并覆盖，也可手动删除 `%LOCALAPPDATA%\reaper_uvr_bridge\server.json`。

### 显存保护机制

`ModelManager` 针对 8GB 显存显卡实施三层保护：

1. **单模型热常驻**：首次加载后缓存 `Separator` 实例，同模型请求仅刷新输出配置。
2. **切模主动释放**：切换模型时清除旧实例，调用 `gc.collect()`、`torch.cuda.empty_cache()` 与 `torch.cuda.ipc_collect()`。
3. **串行队列锁**：通过 `threading.Lock` 串行执行模型加载与推理，避免并发导致 OOM（显存溢出）。

### 代理拦截与版本兼容

- **系统代理拦截**：若本机开启系统代理，普通本机请求可能返回 HTTP 400。本工具的 Lua 脚本已启用 `curl.exe --noproxy "*"`，服务端已配置 `ProxyHandler({})` 直连。
- **服务端版本过旧**：若 REAPER 提示 `api_version` 过旧或缺少 `/config` 接口，关闭旧版服务窗口并重新运行 `start_server.bat` 即可。

### 依赖缺失与权限异常

- **`audioread` 依赖缺失**：若分离时提示 `No module named 'audioread'`，激活环境后执行 `pip install audioread>=3.0.0`。
- **`.venv` 低完整性级别写入拒绝**：在受限权限环境中创建的 `.venv` 可能携带 `Low Mandatory Level`（低完整性级别），导致写入 `%LOCALAPPDATA%\reaper_uvr_bridge\server.json` 失败。执行以下命令修复目录及子文件为中完整性级别：

```powershell
icacls "<项目目录>\.venv" /setintegritylevel "(OI)(CI)Medium" /T
```

### 缺失模型预设处理

当请求的模型或 `presets.json` 中记录的模型不存在于当前 `model_file_dir` 时，服务端立即返回 HTTP 404，REAPER 面板也会标注 `[缺模型]`（`available: false`）。此时运行 `config_gui.py` 或 `UVR_Config_Tool.exe` 切换模型目录或预先下载权重即可。

## 开源组件说明

本项目的运行与扩展依赖以下宿主软件与开源项目：

- **REAPER**：数字音频工作站宿主环境及 ReaScript API。
- **python-audio-separator**：音频分离模型加载与推理引擎。
- **Ultimate Vocal Remover (UVR5)**：开源音频分离模型生态与模型规范。
- **FastAPI / Starlette / Uvicorn / Pydantic**：本地 HTTP 服务与数据校验框架。
- **PyTorch / ONNX Runtime / audioread / FFmpeg**：深度学习推理后端与音频编解码支持。
- **PyInstaller**：用于将独立配置工具打包为可执行文件（可选）。
- **ReaPack / ReaImGui**：REAPER 扩展包管理器与 Dear ImGui 图形界面绑定（仅可选面板使用）。
