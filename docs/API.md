# REAPER UVR5 桥接服务接口文档

本文档描述 `server.py` 提供的本地 HTTP 接口、服务发现机制与错误处理约定。服务同时兼容 FastAPI 与 Starlette 运行模式，请求与响应均采用 UTF-8 编码的 JSON 格式。

## 通信与发现机制

### 服务状态文件

服务端启动就绪后，会在 `%LOCALAPPDATA%\reaper_uvr_bridge\server.json` 原子写入运行状态。写入过程使用同目录临时文件配合 `os.replace`，避免客户端读取到半成品。

`server.json` 字段说明：

| 参数名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `host` | string | 是 | 服务监听地址，默认 `127.0.0.1` |
| `port` | integer | 是 | 实际绑定的本地端口 |
| `pid` | integer | 是 | 服务端进程 PID |
| `service` | string | 是 | 固定服务标识 `reaper-uvr-bridge` |
| `api_version` | string | 是 | 服务端接口协议版本，当前为 `2.3` |
| `default_model` | string | 是 | 当前配置的默认模型文件名 |

服务正常退出时，`lifespan` 与 `atexit` 回调会核对 `pid` 一致性后自动删除 `server.json`。

### 端口探测与协议版本

- **端口探测与独占绑定**：服务启动时按 `start_port` 至 `max_port`（默认 `18700`–`18800`）依次扫描，并在 Windows 启用 `SO_EXCLUSIVEADDRUSE` 独占绑定。若区间全部被占用，则回退至 `port=0` 由系统分配端口。
- **防重复启动**：启动前会读取既有 `server.json` 并绕过系统代理直连 `/health`。若旧实例仍存活，则打印提示并以退出码 `0` 退出。
- **协议版本校验**：客户端检查 `/health` 返回的 `api_version >= "2.1"`。当前 `v2.3` 兼容 `v2.1` 及以上版本的客户端。
- **代理绕过**：客户端使用 `curl.exe --noproxy "*"`，服务端内置调用使用 `urllib.request.ProxyHandler({})`，防止本机系统代理拦截回环请求。

## 接口清单

### 健康检查

- **接口路径**：`GET /health`
- **响应字段**（HTTP 200）：

| 参数名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `status` | string | 是 | 健康状态，正常固定返回 `ok` |
| `service` | string | 是 | 固定服务标识 `reaper-uvr-bridge` |
| `api_version` | string | 是 | 接口协议版本，当前为 `2.3` |
| `loaded_model` | string | 是 | 当前驻留显存的模型文件名；未加载时为空字符串 `""` |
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
| `api_version` | string | 是 | 接口协议版本，当前为 `2.3` |
| `config` | object | 是 | 当前生效配置对象，含解析后的 `resolved_model_file_dir` |
| `model_count` | integer | 是 | 当前模型目录扫描到的模型总数 |

#### 更新配置

- **接口路径**：`POST /config`
- **请求参数**：

| 参数名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `model_file_dir` | string | 否 | 新模型根目录，支持相对路径如 `./models` |
| `default_model` | string | 否 | 默认模型文件名 |
| `default_single_stem` | string | 否 | 默认目标音轨名 |
| `default_mute_original` | boolean | 否 | 默认是否静音原 Item |
| `output_format` | string | 否 | 输出音频格式，如 `WAV`、`FLAC` |
| `preload_on_startup` | boolean | 否 | 启动时是否预加载默认模型 |

- **响应字段**（HTTP 200）：原子写入 `config.json` 与 `server.json` 并热更新服务目录，返回 `status`、`api_version`、`config`、`model_count`、`models`、`recommended_downloads` 与 `presets`。

### 模型列表

- **接口路径**：`GET /models`
- **行为说明**：实时递归扫描 `resolved_model_file_dir` 下的 `.onnx`、`.pth`、`.ckpt`、`.yaml` 文件（跳过 `model_data`、`mdx_c_configs` 与纯 `.th` 权重），并推断推荐音轨。
- **响应字段**（HTTP 200）：

| 参数名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `status` | string | 是 | 执行状态，固定返回 `ok` |
| `model_file_dir` | string | 是 | 配置中的模型目录字符串 |
| `resolved_model_file_dir` | string | 是 | 解析后的模型目录绝对路径 |
| `models` | array[object] | 是 | 本地模型列表，含 `filename`、`arch`、`rel_path`、`size_mb`、`recommended_stems` |
| `recommended_downloads` | array[object] | 是 | 推荐模型元信息列表，含 `filename`、`arch`、`description`、`recommended_stems`、`default_stem` |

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
| `name` | string | 是 | 预设名称；与现有预设同名时覆盖，否则追加 |
| `model_name` | string | 是 | 模型文件名 |
| `single_stem` | string | 否 | 目标音轨名，默认空字符串 `""` |
| `mute_original` | boolean | 否 | 处理后是否静音原 Item，默认 `true` |

- **响应字段**（HTTP 200）：原子更新 `presets.json`，返回 `status` 与最新 `presets`（含 `available` 状态）。

#### 删除预设

- **接口路径**：`POST /presets/delete`
- **请求参数**：

| 参数名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `name` | string | 是 | 待删除预设名称；不存在时返回 HTTP 404 |

- **响应字段**（HTTP 200）：返回 `status` 与删除后的 `presets`。

### 显存释放

- **接口路径**：`POST /unload`
- **响应字段**（HTTP 200）：释放当前常驻 `Separator` 实例并执行 `gc.collect()`、`torch.cuda.empty_cache()` 与 `torch.cuda.ipc_collect()`，返回 `status`（`ok`）与 `loaded_model`（`""`）。

### 同步音频分离

- **接口路径**：`POST /separate`
- **请求参数**：

| 参数名 | 类型 | 必填 | 说明 |
| :--- | :--- | :--- | :--- |
| `input_path` | string | 是 | 待分离音频或视频文件的绝对路径 |
| `output_dir` | string | 是 | 输出目录绝对路径；目录不存在时自动创建 |
| `model_name` | string | 否 | 指定模型文件名；缺省或为空时回退 `default_model` |
| `single_stem` | string | 否 | 指定单音轨名；为空或 `null` 时输出全部音轨 |
| `allow_download` | boolean | 否 | 是否允许分离中途自动下载缺失模型，默认 `false`（缺模立即返回 HTTP 404） |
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
- **请求参数**：与 `POST /separate` 完全一致（含 `allow_download`、`use_cache` 与 `force_rerun`，均默认 `false`）。服务端先同步校验路径与本地模型存在性，随后提交后台串行队列。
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
| `error` | string | 是 | 失败错误信息；成功或进行中为空字符串 `""` |

## 错误码说明

所有 HTTP 错误均返回标准 JSON 对象 `{"detail": "..."}`：

| 状态码 | 触发场景 |
| :--- | :--- |
| `400` | 必填路径为空、未配置默认模型、模型目录无效或请求体 JSON 格式错误 |
| `404` | 输入文件不存在、目标模型未下载（`allow_download=false`）、预设或 `job_id` 不存在 |
| `422` | 请求体字段类型不符合 Pydantic 校验规则 |
| `500` | 创建输出目录失败或推理过程中发生内部异常 |
| `503` | 当前运行环境缺少 `audio-separator` 推理依赖 |

## 工程内缓存协议

当 `use_cache=true` 时，服务端在传入的 `output_dir` 内维护工程自包含缓存：

- **产物目录**：`<output_dir>/source_cache/<bucket_id>/`，其中 `bucket_id` 为缓存键前 12 位十六进制哈希（由归一化源路径、解析后模型名、目标音轨与输出格式共同计算）。
- **索引文件**：`<output_dir>/.uvr_cache.json`（原子写入），保存 `version: 1` 与 `entries` 映射；每条记录包含 `source_path`、`source_size`、`source_mtime_ns`、`model_name`、`single_stem`、`output_format`、`output_files`（相对 `output_dir` 的正斜杠路径）与 `updated_at`。
- **命中与失效**：仅当源文件 `size` 与 `mtime_ns` 未变化且记录的产物文件全部存在、非空且归属 `output_dir` 内部时判定命中（`cache_hit: true`）；写入新条目时自动清理孤儿失效记录。

