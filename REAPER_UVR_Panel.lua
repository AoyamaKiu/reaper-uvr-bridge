--[[
    REAPER - UVR5 本地音频分离 / 降噪停靠面板 (ReaImGui 可选版)  v2.2

    用途
        为已安装 ReaPack + ReaImGui 的用户提供 REAPER 内置可停靠（Dockable）图形面板：
        - 实时查看服务状态与 api_version 兼容性，支持一键释放 8GB 显存（POST /unload）
        - 折叠区「模型目录设置」支持直接切换本地 UVR5 模型目录并热刷新（POST /config）
        - 预设方案管理：支持识别 [缺模型] 状态、一键更新、删除与常显新建预设
        - 按架构（MDX-Net / VR Arch / Demucs）筛选本地已就绪模型（绝不在分离中途隐式下载）
        - 非阻塞异步提交与轮询（POST /separate/async + GET /jobs/{job_id}），推理时不卡死界面
        - 在原 Item 所在轨道紧下方建轨插入，支持处理完成后静音原 Item 与 Ctrl+Z 一键撤销

    前置条件
        1. 安装 ReaPack 与 ReaImGui（ReaScript binding for Dear ImGui）并重启 REAPER。
           （若不想安装 ReaPack/ReaImGui，可直接使用零插件浅色面板 REAPER_UVR_GFX.lua）
        2. 运行 `start_server.bat` 启动本地 UVR5 推理服务；如需下载权重请先运行 `config_gui.py` / `UVR_Config_Tool.exe`。
        3. 保持同级 `lib\uvr_bridge_core.lua` 文件完整存在。
]]--

local R = reaper

-- ============================================================ 配置与常量
local CONFIG = {
    output_subdir      = "UVR_Processed", -- 在工程媒体目录下创建的输出子目录
    health_interval_ok = 2.5,             -- 在线时健康检查间隔（秒）
    health_interval_ng = 8.0,             -- 离线时自动重试间隔（秒，避免频繁连接超时卡顿）
    poll_interval      = 0.4,             -- 异步任务状态轮询间隔（秒）
    font_name          = "Microsoft YaHei",
    font_size          = 14,
}

local EXT_SECTION = "REAPER_UVR_Panel"
local UNDO_TITLE  = "UVR Separate (Panel)"

-- ============================================================ 相对加载共享核心模块
local function load_core_module()
    local src = debug.getinfo(1, "S").source or ""
    if src:sub(1, 1) == "@" then
        src = src:sub(2)
    end
    local script_dir = src:match("^(.*)[\\/][^\\/]+$") or "."
    local sep = script_dir:find("\\", 1, true) and "\\" or "/"
    local core_path = script_dir .. sep .. "lib" .. sep .. "uvr_bridge_core.lua"
    local f = io.open(core_path, "rb")
    if not f then
        R.ShowMessageBox(
            "未找到共享核心模块：\n" .. core_path .. "\n\n请确认已将 lib\\uvr_bridge_core.lua 一并解压在同一目录下。",
            "UVR 面板加载失败", 0
        )
        return nil
    end
    f:close()
    local ok, mod = pcall(dofile, core_path)
    if not ok or type(mod) ~= "table" then
        R.ShowMessageBox(
            "加载核心模块失败：\n" .. tostring(mod),
            "UVR 面板加载失败", 0
        )
        return nil
    end
    return mod
end

local core = load_core_module()
if not core then return end

-- ============================================================ ReaImGui 兼容层
if not R.ImGui_CreateContext then
    R.ShowMessageBox(
        "未检测到 ReaImGui 扩展，无法打开 REAPER ReaImGui 停靠面板。\n\n"
        .. "推荐替代方案（零插件开箱即用）：\n"
        .. "  直接运行同目录的 REAPER_UVR_GFX.lua，无需安装 ReaPack 或 ReaImGui！\n\n"
        .. "若仍希望使用 ReaImGui 停靠面板，请按以下步骤安装：\n"
        .. "  1. 通过 ReaPack 安装：ReaImGui: ReaScript binding for Dear ImGui\n"
        .. "  2. 安装完成后重启 REAPER，再重新运行本脚本。\n\n"
        .. "（模型目录与权重下载可使用配置工具 config_gui.py / UVR_Config_Tool.exe）",
        "未安装 ReaImGui 扩展", 0
    )
    return
end

local using_shim = false
local IG = nil
do
    local shim_path = core.join_path(R.GetResourcePath(), "Scripts\\ReaTeam Extensions\\API\\imgui.lua")
    local ok_shim, loaded = pcall(function()
        local f = io.open(shim_path, "rb")
        if not f then return nil end
        f:close()
        return dofile(shim_path)('0.9.3')
    end)
    if ok_shim and type(loaded) == "table" then
        IG = loaded
        using_shim = true
    else
        IG = setmetatable({}, {
            __index = function(t, k)
                local fn = R["ImGui_" .. k]
                t[k] = fn
                return fn
            end
        })
    end
end

local function detect_imgui_010_direct()
    if using_shim then return false end
    if not IG.GetVersion then return false end
    local ok, _, _, reaim_ver = pcall(IG.GetVersion)
    if not ok or type(reaim_ver) ~= "string" then return false end
    local maj, min = reaim_ver:match("^(%d+)%.(%d+)")
    maj = tonumber(maj) or 0
    min = tonumber(min) or 0
    return maj > 0 or (maj == 0 and min >= 10)
end

local imgui_010_direct = detect_imgui_010_direct()

local function ig_const(name, fallback)
    local v = IG[name]
    if type(v) == "number" then
        return v
    elseif type(v) == "function" then
        local ok, res = pcall(v)
        if ok and res ~= nil then return res end
    end
    return fallback
end

-- ============================================================ 面板状态与持久化
local state = {
    online               = false,
    version_outdated     = false,
    version_warning      = "",
    host                 = "127.0.0.1",
    port                 = 18700,
    loaded_model         = "",
    default_model        = "",
    api_version          = "",
    last_health_check    = -100,

    -- 模型目录与配置
    config_loaded        = false,
    model_dir_input      = "./models",
    resolved_model_dir   = "",

    models               = {},
    models_loaded        = false,
    presets              = {},
    presets_loaded       = false,

    arch_filter          = "全部",
    selected_preset_name = "",
    selected_model       = "",
    single_stem          = "Vocals",
    custom_stem_mode     = false,
    custom_stem_text     = "",
    mute_original        = false,
    merge_same_track     = true,

    -- 不粘合（直读源文件）模式
    no_glue_source_mode  = false,
    force_rerun          = false,

    preset_name_input    = "",

    status_msg           = "",
    error_msg            = "",

    -- 选中 Item 缓存
    sel_proj_state_cnt   = -1,
    sel_audio_count      = 0,
    sel_midi_count       = 0,
    sel_total_dur        = 0,
    sel_unique_sources   = 0,
    sel_missing_sources  = 0,

    -- 非阻塞任务状态机
    job = {
        phase          = "idle", -- idle | submitting | polling | finishing
        proj_path      = "",
        output_dir     = "",
        model_name     = "",
        single_stem    = "",
        mute_original  = false,
        merge_same     = true,
        no_glue_mode   = false,
        force_rerun    = false,
        cache_hits     = 0,
        source_groups  = {},
        tasks          = {},
        glue_records   = {},
        current_idx    = 0,
        active_job_id  = nil,
        current_status = "",
        elapsed_sec    = 0,
        last_poll      = 0,
    },
}

local function load_ext_state()
    local function get_ext(k, default)
        local v = R.GetExtState(EXT_SECTION, k)
        if v == nil or v == "" then return default end
        return v
    end

    state.arch_filter          = get_ext("arch_filter", "全部")
    state.selected_preset_name = get_ext("preset_name", "")
    state.selected_model       = get_ext("model_name", "")
    local saved_stem           = R.GetExtState(EXT_SECTION, "single_stem")
    if saved_stem ~= nil and R.HasExtState and R.HasExtState(EXT_SECTION, "single_stem") then
        state.single_stem = saved_stem
    else
        state.single_stem = ""
    end
    state.mute_original    = (get_ext("mute_original", "0") == "1")
    state.merge_same_track = (get_ext("merge_same_track", "1") ~= "0")
    state.no_glue_source_mode = (get_ext("no_glue_source_mode", "0") == "1")
    state.force_rerun         = (get_ext("force_rerun", "0") == "1")
end

local function save_ext_state()
    R.SetExtState(EXT_SECTION, "arch_filter", state.arch_filter or "全部", true)
    R.SetExtState(EXT_SECTION, "preset_name", state.selected_preset_name or "", true)
    R.SetExtState(EXT_SECTION, "model_name", state.selected_model or "", true)
    R.SetExtState(EXT_SECTION, "single_stem", state.custom_stem_mode and (state.custom_stem_text or "") or (state.single_stem or ""), true)
    R.SetExtState(EXT_SECTION, "mute_original", state.mute_original and "1" or "0", true)
    R.SetExtState(EXT_SECTION, "merge_same_track", state.merge_same_track and "1" or "0", true)
    R.SetExtState(EXT_SECTION, "no_glue_source_mode", state.no_glue_source_mode and "1" or "0", true)
    R.SetExtState(EXT_SECTION, "force_rerun", state.force_rerun and "1" or "0", true)
end

-- ============================================================ 模型 / 音轨 / 预设辅助
local function find_model_entry(filename)
    for _, m in ipairs(state.models) do
        if m.filename == filename then
            return m
        end
    end
    return nil
end

local function find_preset_entry(name)
    for _, p in ipairs(state.presets) do
        if p.name == name then
            return p
        end
    end
    return nil
end

local function get_current_recommended_stems()
    local m = find_model_entry(state.selected_model)
    if m and type(m.recommended_stems) == "table" and #m.recommended_stems > 0 then
        return m.recommended_stems
    end
    return { "", "Vocals", "Instrumental" }
end

local function sync_stem_ui_mode(stem_val)
    local target = stem_val or ""
    local stems = get_current_recommended_stems()
    for _, s in ipairs(stems) do
        if s == target then
            state.single_stem = target
            state.custom_stem_mode = false
            return
        end
    end
    if target == "" then
        state.single_stem = ""
        state.custom_stem_mode = false
    else
        state.custom_stem_mode = true
        state.custom_stem_text = target
        state.single_stem = target
    end
end

local function get_effective_single_stem()
    if state.custom_stem_mode then
        return (state.custom_stem_text or ""):gsub("^%s+", ""):gsub("%s+$", "")
    end
    return state.single_stem or ""
end

local function get_filtered_models()
    local list = {}
    for _, m in ipairs(state.models) do
        if state.arch_filter == "全部" or m.arch == state.arch_filter then
            list[#list + 1] = m
        end
    end
    return list
end

local function apply_preset(p)
    state.selected_preset_name = p.name or ""
    state.selected_model       = p.model_name or ""
    state.mute_original        = (p.mute_original == true)

    local m = find_model_entry(state.selected_model)
    if m and state.arch_filter ~= "全部" and m.arch ~= state.arch_filter then
        state.arch_filter = "全部"
    end

    sync_stem_ui_mode(p.single_stem or "")
    save_ext_state()
end

-- ============================================================ 服务端通信动作
local function apply_models_payload(resp)
    state.models = type(resp.models) == "table" and resp.models or {}
    state.models_loaded = true
    if state.selected_model == "" then
        if state.default_model ~= "" then
            state.selected_model = state.default_model
        elseif #state.models > 0 then
            state.selected_model = state.models[1].filename
        end
    end
    sync_stem_ui_mode(get_effective_single_stem())
end

local function apply_presets_payload(resp)
    state.presets = type(resp.presets) == "table" and resp.presets or {}
    state.presets_loaded = true
    if state.selected_preset_name ~= "" and not find_preset_entry(state.selected_preset_name) then
        state.selected_preset_name = ""
    end
end

local function apply_config_payload(resp)
    if type(resp.config) == "table" then
        local c = resp.config
        state.model_dir_input    = c.model_file_dir or state.model_dir_input
        state.resolved_model_dir = c.resolved_model_file_dir or state.resolved_model_dir
        state.default_model      = c.default_model or state.default_model
        state.config_loaded      = true
    end
end

local function refresh_config()
    if not state.online then return false end
    local resp, err = core.http_get_json(state.host, state.port, "/config", 5)
    if not resp then
        state.error_msg = "获取配置失败: " .. tostring(err)
        return false
    end
    apply_config_payload(resp)
    return true
end

local function refresh_models()
    if not state.online then return false end
    local resp, err = core.http_get_json(state.host, state.port, "/models", 5)
    if not resp then
        state.error_msg = "获取模型列表失败: " .. tostring(err)
        return false
    end
    apply_models_payload(resp)
    return true
end

local function refresh_presets()
    if not state.online then return false end
    local resp, err = core.http_get_json(state.host, state.port, "/presets", 5)
    if not resp then
        state.error_msg = "获取预设列表失败: " .. tostring(err)
        return false
    end
    apply_presets_payload(resp)
    return true
end

local function check_health(force_sync_lists)
    state.last_health_check = R.time_precise()
    local ep, ep_err = core.load_server_endpoint()
    if not ep then
        state.online = false
        state.version_outdated = false
        state.version_warning = ""
        state.loaded_model = ""
        return false, ep_err
    end

    local ok, err, resp, outdated = core.check_health(ep.host, ep.port)
    if outdated then
        state.online           = false
        state.version_outdated = true
        state.version_warning  = err or "服务端版本过旧，请重启 start_server.bat。"
        state.host             = ep.host
        state.port             = ep.port
        state.api_version      = (resp and resp.api_version) or ""
        state.loaded_model     = (resp and resp.loaded_model) or ""
        return false, state.version_warning
    end

    if not ok or not resp then
        state.online           = false
        state.version_outdated = false
        state.version_warning  = ""
        state.loaded_model     = ""
        return false, err or "服务未响应"
    end

    local just_connected = not state.online
    state.online           = true
    state.version_outdated = false
    state.version_warning  = ""
    state.host             = ep.host
    state.port             = ep.port
    state.api_version      = resp.api_version or ""
    state.loaded_model     = resp.loaded_model or ""
    state.default_model    = resp.default_model or ep.default_model or ""

    if just_connected or force_sync_lists or not state.config_loaded then
        refresh_config()
    end
    if just_connected or force_sync_lists or not state.models_loaded then
        refresh_models()
    end
    if just_connected or force_sync_lists or not state.presets_loaded then
        refresh_presets()
    end
    return true, nil
end

local function action_save_model_dir()
    if not state.online then return end
    local dir_val = (state.model_dir_input or ""):gsub("^%s+", ""):gsub("%s+$", "")
    -- 自动去除拖拽路径可能带上的首尾双引号
    dir_val = dir_val:gsub('^"(.*)"$', "%1")
    if dir_val == "" then
        state.error_msg = "模型目录路径不能为空（默认可填 ./models）"
        return
    end
    state.model_dir_input = dir_val
    state.error_msg = ""

    local resp, err = core.http_post_json(
        state.host, state.port, "/config",
        { model_file_dir = dir_val }, 10, core.resolve_project_dir()
    )
    if not resp then
        state.error_msg = "更新模型目录失败: " .. tostring(err)
        return
    end

    apply_config_payload(resp)
    if type(resp.models) == "table" then
        apply_models_payload(resp)
    else
        refresh_models()
    end
    if type(resp.presets) == "table" then
        apply_presets_payload(resp)
    else
        refresh_presets()
    end

    state.status_msg = string.format("已切换模型目录并扫描到 %d 个模型", #state.models)
end

local function action_unload_model()
    if not state.online then return end
    state.error_msg = ""
    local resp, err = core.http_post_json(state.host, state.port, "/unload", nil, 10, nil)
    if not resp then
        state.error_msg = "释放显存失败: " .. tostring(err)
        return
    end
    state.loaded_model = resp.loaded_model or ""
    state.status_msg = "已释放显存中的常驻模型"
end

local function action_save_preset(name)
    local trimmed = (name or ""):gsub("^%s+", ""):gsub("%s+$", "")
    if trimmed == "" then
        state.error_msg = "预设名称不能为空"
        return
    end
    local payload = {
        name          = trimmed,
        model_name    = state.selected_model,
        single_stem   = get_effective_single_stem(),
        mute_original = state.mute_original,
    }
    local resp, err = core.http_post_json(state.host, state.port, "/presets", payload, 5, core.resolve_project_dir())
    if not resp then
        state.error_msg = "保存预设失败: " .. tostring(err)
        return
    end
    if type(resp.presets) == "table" then
        apply_presets_payload(resp)
    else
        refresh_presets()
    end
    state.selected_preset_name = trimmed
    state.error_msg = ""
    state.status_msg = "已保存预设: " .. trimmed
    save_ext_state()
end

local function action_delete_preset(name)
    if not name or name == "" then return end
    local resp, err = core.http_post_json(state.host, state.port, "/presets/delete", { name = name }, 5, core.resolve_project_dir())
    if not resp then
        state.error_msg = "删除预设失败: " .. tostring(err)
        return
    end
    if type(resp.presets) == "table" then
        apply_presets_payload(resp)
    else
        refresh_presets()
    end
    state.selected_preset_name = ""
    state.error_msg = ""
    state.status_msg = "已删除预设: " .. name
    save_ext_state()
end

-- ============================================================ 任务执行与异步状态机
local tmp_track_holder = { track = nil }

local function cleanup_active_job_artifacts()
    if tmp_track_holder.track and R.ValidatePtr(tmp_track_holder.track, "MediaTrack*") then
        pcall(R.DeleteTrack, tmp_track_holder.track)
        tmp_track_holder.track = nil
    end
    core.cleanup_temp_files()
    core.cleanup_glue_artifacts(state.job.glue_records)
    state.job.glue_records = {}
    state.job.tasks = {}
    state.job.source_groups = {}
    state.job.cache_hits = 0
    state.job.no_glue_mode = false
    state.job.active_job_id = nil
    state.job.current_idx = 0
    state.job.phase = "idle"
end

local function start_separation_job()
    state.error_msg = ""
    state.status_msg = ""

    if not state.online then
        state.error_msg = state.version_outdated and state.version_warning or "服务未连接，请先启动 start_server.bat。"
        return
    end

    if (state.selected_model or "") == "" then
        state.error_msg = "当前没有可用的本地模型，请先运行配置工具（UVR_Config_Tool / config_gui.py）下载或配置模型目录。"
        return
    end

    local proj_path = core.resolve_project_dir()
    if proj_path == "" then
        state.error_msg = "当前工程尚未保存（工程媒体目录与工程路径均为空），请先保存工程（Ctrl+S）。"
        return
    end

    local output_dir = core.join_path(proj_path, CONFIG.output_subdir or "UVR_Processed")
    R.RecursiveCreateDirectory(output_dir, 0)

    local targets, skipped_midi = core.collect_selected_audio_targets()
    if #targets == 0 then
        state.error_msg = (skipped_midi > 0)
            and "选中的均为 MIDI Item，请选择包含音频的 Media Item。"
            or "请先选中至少一个有效音频 Item。"
        return
    end

    -- 不粘合模式：直接分组去重源文件，不做任何 Glue 操作
    if state.no_glue_source_mode == true then
        local groups, grp_err = core.group_targets_by_source(targets)
        if not groups then
            state.error_msg = grp_err or "按源文件分组失败"
            return
        end

        state.job.phase          = "submitting"
        state.job.proj_path      = proj_path
        state.job.output_dir     = output_dir
        state.job.model_name     = state.selected_model or ""
        state.job.single_stem    = get_effective_single_stem()
        state.job.mute_original  = state.mute_original
        state.job.merge_same     = state.merge_same_track
        state.job.no_glue_mode   = true
        state.job.force_rerun    = (state.force_rerun == true)
        state.job.source_groups  = groups
        state.job.tasks          = {}
        state.job.glue_records   = {}
        state.job.cache_hits     = 0
        state.job.current_idx    = 1
        state.job.active_job_id  = nil
        state.job.current_status = "queued"
        state.job.elapsed_sec    = 0
        state.job.last_poll      = 0
        return
    end

    state.job.no_glue_mode = false

    -- 1. 提取阶段：独立 Undo 块 + PreventUIRefresh，防止 Glue 残留孤立临时轨历史
    local saved_state = core.save_selection_state()
    local glue_records = {}
    local tasks = {}

    R.Undo_BeginBlock()
    R.PreventUIRefresh(1)
    local glue_ok, glue_err = xpcall(function()
        for _, t in ipairs(targets) do
            local glue_wav = core.extract_item_via_glue(t.item, tmp_track_holder)
            glue_records[#glue_records + 1] = {
                wav      = glue_wav,
                orig_src = t.orig_src,
            }
            tasks[#tasks + 1] = {
                item         = t.item,
                track        = t.track,
                tr_name      = t.tr_name,
                tr_num       = t.tr_num,
                pos          = t.pos,
                len          = t.len,
                orig_src     = t.orig_src,
                glue_wav     = glue_wav,
                job_id       = nil,
                output_files = nil,
            }
        end
    end, debug.traceback)

    if tmp_track_holder.track and R.ValidatePtr(tmp_track_holder.track, "MediaTrack*") then
        pcall(R.DeleteTrack, tmp_track_holder.track)
        tmp_track_holder.track = nil
    end
    core.restore_selection_state(saved_state)
    R.PreventUIRefresh(-1)
    R.UpdateArrange()
    R.Undo_EndBlock("UVR Separate (Prepare Glue)", -1)

    if not glue_ok then
        core.cleanup_glue_artifacts(glue_records)
        state.error_msg = "Glue 导出音频失败:\n" .. tostring(glue_err)
        return
    end

    -- 2. 初始化异步队列
    state.job.phase          = "submitting"
    state.job.proj_path      = proj_path
    state.job.output_dir     = output_dir
    state.job.model_name     = state.selected_model or ""
    state.job.single_stem    = get_effective_single_stem()
    state.job.mute_original  = state.mute_original
    state.job.merge_same     = state.merge_same_track
    state.job.no_glue_mode   = false
    state.job.force_rerun    = false
    state.job.source_groups  = {}
    state.job.cache_hits     = 0
    state.job.tasks          = tasks
    state.job.glue_records   = glue_records
    state.job.current_idx    = 1
    state.job.active_job_id  = nil
    state.job.current_status = "queued"
    state.job.elapsed_sec    = 0
    state.job.last_poll      = 0
end

local function finish_all_jobs_insert_tracks()
    local j = state.job
    -- 坑 1：先快照再清理，绝不在 cleanup_active_job_artifacts() 之后读取这些字段
    local was_no_glue = (j.no_glue_mode == true)
    local src_count = #(j.source_groups or {})
    local hit_count = j.cache_hits or 0
    local dest_cache = {}
    local insert_offsets = {}
    local created_items = 0
    local used_model = j.model_name ~= "" and j.model_name or state.default_model

    -- 不粘合模式：保存并保护选区（clone 内部多 Take 裁剪 40131 会改当前选中）
    local saved_sel = was_no_glue and core.save_selection_state() or nil

    R.Undo_BeginBlock()
    R.PreventUIRefresh(1)

    local ok, err = xpcall(function()
        if was_no_glue then
            -- 坑 2：merge_same == false 时用独立递增序号 item_seq，而不是组索引
            local item_seq = 0
            for _, grp in ipairs(j.source_groups) do
                local out_files = grp.output_files or {}
                local is_multi_stem = (#out_files > 1)
                for _, snap in ipairs(grp.items) do
                    item_seq = item_seq + 1
                    for s_idx, out_path in ipairs(out_files) do
                        local stem_label = core.extract_stem_label(out_path, s_idx, #out_files)
                        local dest_tr = core.get_or_create_uvr_track(
                            dest_cache, insert_offsets,
                            snap.track, snap.tr_name, snap.tr_num,
                            stem_label, is_multi_stem,
                            j.merge_same, item_seq
                        )
                        core.clone_item_with_new_source(dest_tr, snap, out_path)
                        created_items = created_items + 1
                    end
                    if j.mute_original then
                        core.safe_mute_item(snap.item)
                    end
                end
            end

            core.build_peaks()
            return
        end

        for idx, t in ipairs(j.tasks) do
            local out_files = t.output_files or {}
            local is_multi_stem = (#out_files > 1)
            for s_idx, out_path in ipairs(out_files) do
                local stem_label = core.extract_stem_label(out_path, s_idx, #out_files)
                local dest_tr = core.get_or_create_uvr_track(
                    dest_cache, insert_offsets,
                    t.track, t.tr_name, t.tr_num,
                    stem_label, is_multi_stem,
                    j.merge_same, idx
                )
                core.insert_separated_item(dest_tr, t.pos, t.len, out_path)
                created_items = created_items + 1
            end

            if j.mute_original then
                core.safe_mute_item(t.item)
            end
        end

        core.build_peaks()
    end, debug.traceback)

    if saved_sel then
        core.restore_selection_state(saved_sel)
    end
    R.PreventUIRefresh(-1)
    R.UpdateArrange()
    R.TrackList_AdjustWindows(false)
    R.Undo_EndBlock(UNDO_TITLE, -1)

    cleanup_active_job_artifacts()

    if not ok then
        state.error_msg = "插入分离轨道失败:\n" .. tostring(err)
        return
    end

    if state.loaded_model ~= "" then
        used_model = state.loaded_model
    end
    if was_no_glue then
        state.status_msg = string.format(
            "完成！已克隆新建 %d 个 Item（去重 %d 个源文件，缓存命中 %d 个，模型：%s）",
            created_items, src_count, hit_count, tostring(used_model))
    else
        state.status_msg = string.format("完成！已新建 %d 个 Item（模型：%s）", created_items, tostring(used_model))
    end
end

local function tick_async_job()
    local j = state.job
    if j.phase == "idle" then return end

    local now = R.time_precise()

    if j.phase == "submitting" then
        if j.no_glue_mode == true then
            local grp = j.source_groups[j.current_idx]
            if not grp then
                finish_all_jobs_insert_tracks()
                return
            end

            local payload = {
                input_path     = grp.source_path,
                output_dir     = j.output_dir,
                model_name     = j.model_name,
                single_stem    = j.single_stem,
                use_cache      = true,
                force_rerun    = (j.force_rerun == true),
                allow_download = false,
            }

            local resp, err = core.http_post_json(state.host, state.port, "/separate/async", payload, 10, j.proj_path)
            if not resp or not resp.job_id then
                cleanup_active_job_artifacts()
                state.error_msg = "提交推理任务失败: " .. tostring(err or "未返回 job_id")
                return
            end

            grp.job_id       = resp.job_id
            j.active_job_id  = resp.job_id
            j.current_status = resp.status or "queued"
            j.elapsed_sec    = 0
            j.last_poll      = now
            j.phase          = "polling"
            return
        end

        local t = j.tasks[j.current_idx]
        if not t then
            finish_all_jobs_insert_tracks()
            return
        end

        local payload = {
            input_path     = t.glue_wav,
            output_dir     = j.output_dir,
            single_stem    = j.single_stem,
            allow_download = false,
        }
        if j.model_name ~= "" then
            payload.model_name = j.model_name
        end

        local resp, err = core.http_post_json(state.host, state.port, "/separate/async", payload, 10, j.proj_path)
        if not resp or not resp.job_id then
            cleanup_active_job_artifacts()
            state.error_msg = "提交推理任务失败: " .. tostring(err or "未返回 job_id")
            return
        end

        t.job_id         = resp.job_id
        j.active_job_id  = resp.job_id
        j.current_status = resp.status or "queued"
        j.elapsed_sec    = 0
        j.last_poll      = now
        j.phase          = "polling"
        return
    end

    if j.phase == "polling" then
        if (now - j.last_poll) < CONFIG.poll_interval then
            return
        end
        j.last_poll = now

        local resp, err = core.http_get_json(state.host, state.port, "/jobs/" .. tostring(j.active_job_id), 5)
        if not resp then
            cleanup_active_job_artifacts()
            state.error_msg = "查询任务状态失败: " .. tostring(err)
            return
        end

        j.current_status = resp.status or "running"
        j.elapsed_sec    = resp.elapsed_sec or j.elapsed_sec
        if resp.model_name and resp.model_name ~= "" then
            state.loaded_model = resp.model_name
        end

        if resp.status == "done" then
            if j.no_glue_mode == true then
                local grp = j.source_groups[j.current_idx]
                if type(resp.output_files) ~= "table" or #resp.output_files == 0 then
                    cleanup_active_job_artifacts()
                    state.error_msg = "推理完成但服务端未返回任何输出文件"
                    return
                end
                grp.output_files = resp.output_files
                if resp.cache_hit == true then
                    grp.cache_hit = true
                    j.cache_hits = (j.cache_hits or 0) + 1
                end
                if j.current_idx < #j.source_groups then
                    j.current_idx = j.current_idx + 1
                    j.active_job_id = nil
                    j.phase = "submitting"
                else
                    j.phase = "finishing"
                    finish_all_jobs_insert_tracks()
                end
                return
            end

            local t = j.tasks[j.current_idx]
            if type(resp.output_files) ~= "table" or #resp.output_files == 0 then
                cleanup_active_job_artifacts()
                state.error_msg = "推理完成但服务端未返回任何输出文件"
                return
            end
            t.output_files = resp.output_files
            if j.current_idx < #j.tasks then
                j.current_idx = j.current_idx + 1
                j.active_job_id = nil
                j.phase = "submitting"
            else
                j.phase = "finishing"
                finish_all_jobs_insert_tracks()
            end
        elseif resp.status == "error" then
            local err_msg = (resp.error and resp.error ~= "") and resp.error or "未知推理错误"
            cleanup_active_job_artifacts()
            state.error_msg = "推理任务失败: " .. tostring(err_msg)
        end
    end
end

-- ============================================================ 选中统计缓存
local function update_selection_summary()
    local cnt = R.GetProjectStateChangeCount(0)
    if cnt == state.sel_proj_state_cnt then
        return
    end
    state.sel_proj_state_cnt = cnt

    local stats = core.get_selection_audio_stats()
    state.sel_audio_count     = stats.audio_count
    state.sel_midi_count      = stats.midi_count
    state.sel_total_dur       = stats.total_dur
    state.sel_unique_sources  = stats.unique_source_count
    state.sel_missing_sources = stats.missing_source_count
end

-- ============================================================ ImGui 绘制
local ctx
local font
local font_enabled = false

local function init_imgui_context()
    local cfg_flags = ig_const("ConfigFlags_DockingEnable", 0)
    ctx = IG.CreateContext("REAPER UVR5 音频分离", cfg_flags)

    if IG.CreateFont then
        local ok_f, f
        if imgui_010_direct then
            ok_f, f = pcall(IG.CreateFont, CONFIG.font_name, 0)
        else
            ok_f, f = pcall(IG.CreateFont, CONFIG.font_name, CONFIG.font_size)
        end
        if ok_f and f then
            local ok_att = true
            if IG.Attach then
                ok_att = pcall(IG.Attach, ctx, f)
            end
            if ok_att then
                font = f
                font_enabled = true
            end
        end
    end
end

local function try_push_font()
    if not font_enabled or not font or not IG.PushFont then return false end
    local ok
    if imgui_010_direct then
        ok = pcall(IG.PushFont, ctx, font, CONFIG.font_size)
        if not ok then
            ok = pcall(IG.PushFont, ctx, font)
        end
    else
        ok = pcall(IG.PushFont, ctx, font)
        if not ok then
            ok = pcall(IG.PushFont, ctx, font, CONFIG.font_size)
        end
    end
    if not ok then
        font_enabled = false
        return false
    end
    return true
end

local function begin_disabled(cond)
    if cond and IG.BeginDisabled then
        IG.BeginDisabled(ctx, true)
        return true
    end
    return false
end

local function end_disabled(was_disabled)
    if was_disabled and IG.EndDisabled then
        IG.EndDisabled(ctx)
    end
end

local function draw_wrapped_text(color_rgba, text)
    local col_text = ig_const("Col_Text", nil)
    if color_rgba and IG.PushStyleColor and col_text ~= nil then
        IG.PushStyleColor(ctx, col_text, color_rgba)
    end
    if IG.TextWrapped then
        IG.TextWrapped(ctx, text)
    else
        IG.Text(ctx, text)
    end
    if color_rgba and IG.PopStyleColor and col_text ~= nil then
        IG.PopStyleColor(ctx)
    end
end

local function format_preset_display(p)
    if p.available == false then
        return "[缺模型] " .. tostring(p.name or "")
    end
    return tostring(p.name or "")
end

local function draw_content()
    local is_busy = (state.job.phase ~= "idle")
    local avail_w = IG.GetContentRegionAvail(ctx)

    -- 1. 顶部状态与 8GB 显存控制栏
    if state.online then
        local ver_tag = (state.api_version ~= "") and (" · v" .. state.api_version) or ""
        IG.TextColored(ctx, 0x4ADE80FF, string.format("● 在线 :%d%s", state.port, ver_tag))
    elseif state.version_outdated then
        IG.TextColored(ctx, 0xFBBF24FF, string.format("● 服务版本过旧 :%d", state.port))
    else
        IG.TextColored(ctx, 0xF87171FF, "● 未连接")
    end
    IG.SameLine(ctx)
    local d_reconn = begin_disabled(is_busy)
    if IG.SmallButton(ctx, "重连") then
        state.error_msg = ""
        local ok, err = check_health(true)
        if not ok then
            state.error_msg = "连接失败: " .. tostring(err)
        end
    end
    end_disabled(d_reconn)

    if state.version_outdated and state.version_warning ~= "" then
        draw_wrapped_text(0xF87171FF, state.version_warning)
    elseif not state.online then
        draw_wrapped_text(0xFBBF24FF, "请先双击运行 start_server.bat 启动本地 UVR5 推理服务。")
    end

    local loaded_text = (state.loaded_model ~= "") and state.loaded_model or "未加载"
    IG.Text(ctx, "常驻显存: " .. loaded_text)
    IG.SameLine(ctx)
    local d_unload = begin_disabled((not state.online) or (state.loaded_model == "") or is_busy)
    if IG.SmallButton(ctx, "释放显存") then
        action_unload_model()
    end
    end_disabled(d_unload)

    -- 可折叠区：模型目录设置
    if IG.CollapsingHeader and IG.CollapsingHeader(ctx, "模型目录设置") then
        local d_dir = begin_disabled((not state.online) or is_busy)
        IG.Text(ctx, "模型目录 (model_file_dir)")
        IG.SetNextItemWidth(ctx, math.max(120, avail_w))
        local _, new_dir = IG.InputText(ctx, "##model_dir_input", state.model_dir_input or "")
        state.model_dir_input = new_dir
        if state.resolved_model_dir ~= "" then
            draw_wrapped_text(0x9CA3AFFF, "当前解析路径: " .. state.resolved_model_dir)
        end
        if IG.Button(ctx, "保存并重新扫描") then
            action_save_model_dir()
        end
        end_disabled(d_dir)
    end

    IG.Separator(ctx)

    -- 2. 预设方案区（支持 [缺模型] 标注、一键更新、删除与常显新建预设）
    IG.Text(ctx, "预设方案")
    local sel_preset_entry = (state.selected_preset_name ~= "") and find_preset_entry(state.selected_preset_name) or nil
    local preset_preview
    if sel_preset_entry then
        preset_preview = format_preset_display(sel_preset_entry)
    elseif state.selected_preset_name ~= "" then
        preset_preview = state.selected_preset_name
    elseif #state.presets == 0 then
        preset_preview = "(暂无预设，可在下方新建)"
    else
        preset_preview = "(自定义 / 未选预设)"
    end

    local can_delete = (sel_preset_entry ~= nil)
    local d_preset = begin_disabled((not state.online) or is_busy)
    IG.SetNextItemWidth(ctx, math.max(120, avail_w - 96))
    if IG.BeginCombo(ctx, "##preset_combo", preset_preview) then
        if #state.presets == 0 then
            IG.TextDisabled(ctx, "暂无已保存预设")
        else
            for _, p in ipairs(state.presets) do
                local is_sel = (p.name == state.selected_preset_name)
                if IG.Selectable(ctx, format_preset_display(p), is_sel) then
                    apply_preset(p)
                end
                if is_sel and IG.SetItemDefaultFocus then
                    IG.SetItemDefaultFocus(ctx)
                end
            end
        end
        IG.EndCombo(ctx)
    end
    IG.SameLine(ctx)
    local d_upd = begin_disabled(not can_delete)
    if IG.Button(ctx, "更新") then
        action_save_preset(state.selected_preset_name)
    end
    end_disabled(d_upd)
    IG.SameLine(ctx)
    local d_del = begin_disabled(not can_delete)
    if IG.Button(ctx, "删除") then
        action_delete_preset(state.selected_preset_name)
    end
    end_disabled(d_del)

    if sel_preset_entry and sel_preset_entry.available == false then
        draw_wrapped_text(0xFBBF24FF, "当前预设的模型不在本地目录中：可展开「模型目录设置」切换目录，或运行配置工具 (config_gui.py) 下载权重。")
    end

    -- 常显新建预设输入栏
    IG.SetNextItemWidth(ctx, math.max(120, avail_w - 78))
    local enter_flag = ig_const("InputTextFlags_EnterReturnsTrue", 0)
    local submitted, new_pname
    if IG.InputTextWithHint then
        submitted, new_pname = IG.InputTextWithHint(
            ctx,
            "##new_preset_name",
            "输入新预设名称，保存当前模型与音轨...",
            state.preset_name_input or "",
            enter_flag
        )
    else
        submitted, new_pname = IG.InputText(
            ctx,
            "##new_preset_name",
            state.preset_name_input or "",
            enter_flag
        )
    end
    state.preset_name_input = new_pname
    IG.SameLine(ctx)
    if IG.Button(ctx, "新建预设") or (submitted and enter_flag ~= 0) then
        action_save_preset(state.preset_name_input)
        if state.error_msg == "" then
            state.preset_name_input = ""
        end
    end
    end_disabled(d_preset)

    IG.Separator(ctx)

    -- 3. 模型与音轨选择区
    IG.Text(ctx, "模型架构筛选")
    local arch_list = { "全部", "MDX-Net", "VR Arch", "Demucs" }
    local d_model_ui = begin_disabled(is_busy)
    for i, a in ipairs(arch_list) do
        if i > 1 then IG.SameLine(ctx) end
        if IG.RadioButton(ctx, a, state.arch_filter == a) then
            state.arch_filter = a
            save_ext_state()
        end
    end

    IG.Text(ctx, "分离模型")
    local filtered_models = get_filtered_models()
    local cur_entry = find_model_entry(state.selected_model)
    local model_preview
    if cur_entry then
        local fmt = (cur_entry.size_mb and cur_entry.size_mb < 10) and "%s (%.1f MB)" or "%s (%.0f MB)"
        model_preview = string.format(fmt, cur_entry.filename, cur_entry.size_mb or 0)
    elseif state.selected_model ~= "" then
        model_preview = "[未就绪] " .. state.selected_model
    else
        model_preview = "(暂无本地可用模型)"
    end

    IG.SetNextItemWidth(ctx, math.max(120, avail_w - 78))
    if IG.BeginCombo(ctx, "##model_combo", model_preview) then
        if #filtered_models == 0 then
            IG.TextDisabled(ctx, "当前筛选下暂无本地模型")
        else
            for _, m in ipairs(filtered_models) do
                local fmt = (m.size_mb and m.size_mb < 10) and "%s (%.1f MB)" or "%s (%.0f MB)"
                local label = string.format(fmt, m.filename, m.size_mb or 0)
                local is_sel = (m.filename == state.selected_model)
                if IG.Selectable(ctx, label, is_sel) then
                    state.selected_model = m.filename
                    state.selected_preset_name = ""
                    if not state.custom_stem_mode then
                        local matched = false
                        for _, rs in ipairs(m.recommended_stems or {}) do
                            if rs == state.single_stem then matched = true break end
                        end
                        if not matched then
                            state.single_stem = ""
                        end
                    end
                    save_ext_state()
                end
                if is_sel and IG.SetItemDefaultFocus then
                    IG.SetItemDefaultFocus(ctx)
                end
            end
        end
        IG.EndCombo(ctx)
    end
    IG.SameLine(ctx)
    local d_refresh = begin_disabled(not state.online)
    if IG.Button(ctx, "刷新模型") then
        state.error_msg = ""
        if refresh_models() then
            refresh_presets()
            state.status_msg = string.format("已刷新模型列表（本地 %d 个）", #state.models)
        end
    end
    end_disabled(d_refresh)

    if state.online and #state.models == 0 then
        draw_wrapped_text(0xD97706FF, "当前模型目录暂无可用模型，请先运行 UVR_Config_Tool / config_gui.py 配置目录或下载模型权重。")
    end

    IG.Text(ctx, "目标音轨 (single_stem)")
    local stems = get_current_recommended_stems()
    local stem_preview
    if state.custom_stem_mode then
        stem_preview = "自定义输入..."
    elseif state.single_stem == "" then
        stem_preview = "全部音轨 (分别建轨)"
    else
        stem_preview = state.single_stem
    end

    IG.SetNextItemWidth(ctx, math.max(120, avail_w))
    if IG.BeginCombo(ctx, "##stem_combo", stem_preview) then
        for _, s in ipairs(stems) do
            local label = (s == "") and "全部音轨 (分别建轨)" or s
            local is_sel = (not state.custom_stem_mode) and (state.single_stem == s)
            if IG.Selectable(ctx, label, is_sel) then
                state.custom_stem_mode = false
                state.single_stem = s
                state.selected_preset_name = ""
                save_ext_state()
            end
            if is_sel and IG.SetItemDefaultFocus then
                IG.SetItemDefaultFocus(ctx)
            end
        end
        if IG.Selectable(ctx, "自定义输入...", state.custom_stem_mode) then
            state.custom_stem_mode = true
            state.selected_preset_name = ""
            save_ext_state()
        end
        IG.EndCombo(ctx)
    end

    if state.custom_stem_mode then
        IG.SetNextItemWidth(ctx, math.max(120, avail_w))
        local changed, new_stem = IG.InputText(ctx, "##custom_stem_input", state.custom_stem_text or "")
        if changed then
            state.custom_stem_text = new_stem
            state.selected_preset_name = ""
            save_ext_state()
        end
    end
    end_disabled(d_model_ui)

    IG.Separator(ctx)

    -- 4. REAPER 插入选项
    local d_opts = begin_disabled(is_busy)
    local ch_mute, new_mute = IG.Checkbox(ctx, "处理完成后静音原 Item", state.mute_original)
    if ch_mute then
        state.mute_original = new_mute
        save_ext_state()
    end
    local ch_merge, new_merge = IG.Checkbox(ctx, "同轨多选合并输出到同一新建 UVR 轨道", state.merge_same_track)
    if ch_merge then
        state.merge_same_track = new_merge
        save_ext_state()
    end
    local ch_ng, new_ng = IG.Checkbox(ctx, "不使用粘合（直接处理源文件，保留原片段属性）", state.no_glue_source_mode)
    if ch_ng then
        state.no_glue_source_mode = new_ng
        save_ext_state()
    end
    if state.no_glue_source_mode then
        IG.Indent(ctx, 18)
        local ch_fr, new_fr = IG.Checkbox(ctx, "忽略已有缓存，强制重新推理", state.force_rerun)
        if ch_fr then
            state.force_rerun = new_fr
            save_ext_state()
        end
        IG.Unindent(ctx, 18)
    end
    end_disabled(d_opts)

    IG.Separator(ctx)

    -- 5. 实时选中状态与非阻塞执行区
    update_selection_summary()
    if state.no_glue_source_mode and state.sel_audio_count > 0 then
        local sel_text = string.format("已选音频: %d 个（去重后 %d 个源文件）",
            state.sel_audio_count, state.sel_unique_sources)
        if state.sel_midi_count > 0 then
            sel_text = sel_text .. string.format(" (忽略 %d 个 MIDI)", state.sel_midi_count)
        end
        IG.Text(ctx, sel_text)
        if state.sel_missing_sources > 0 then
            IG.SameLine(ctx)
            IG.TextColored(ctx, 0xFBBF24FF, string.format("· %d 个源文件离线", state.sel_missing_sources))
        end
    elseif state.sel_audio_count > 0 then
        local sel_text = string.format("已选音频: %d 个 · 总时长 %s",
            state.sel_audio_count, core.format_duration(state.sel_total_dur))
        if state.sel_midi_count > 0 then
            sel_text = sel_text .. string.format(" (忽略 %d 个 MIDI)", state.sel_midi_count)
        end
        IG.Text(ctx, sel_text)
    else
        local empty_text = (state.sel_midi_count > 0)
            and string.format("当前仅选中 %d 个 MIDI Item，请选择音频 Item", state.sel_midi_count)
            or "未选中音频 Item（请在时间轴选中音频片段）"
        IG.TextColored(ctx, 0x9CA3AFFF, empty_text)
    end

    local can_run = state.online and (state.sel_audio_count > 0) and ((state.selected_model or "") ~= "") and (not is_busy)
    local d_run = begin_disabled(not can_run)
    local btn_label
    if is_busy then
        local jb = state.job
        if jb.no_glue_mode == true then
            btn_label = string.format("处理源文件 (%d/%d) · %.1fs",
                jb.current_idx, math.max(1, #jb.source_groups), jb.elapsed_sec or 0)
        else
            btn_label = "正在推理中..."
        end
    else
        btn_label = "分离选中采样并新建轨道"
    end
    if IG.Button(ctx, btn_label, math.max(120, avail_w), 34) then
        start_separation_job()
    end
    end_disabled(d_run)

    if is_busy then
        local j = state.job
        local total = (j.no_glue_mode == true) and math.max(1, #j.source_groups) or math.max(1, #j.tasks)
        local status_line = string.format("推理中 (%d/%d) · %.1fs (%s)",
            j.current_idx, total, j.elapsed_sec or 0, tostring(j.current_status or "running"))
        if (j.no_glue_mode == true) and (j.cache_hits or 0) > 0 then
            status_line = status_line .. string.format("（缓存已命中 %d）", j.cache_hits)
        end
        IG.TextColored(ctx, 0x60A5FAFF, status_line)
        if IG.ProgressBar then
            local frac = math.min(1.0, math.max(0.0, (j.current_idx - 0.5) / total))
            IG.ProgressBar(ctx, frac, math.max(120, avail_w), 14, "")
        end
    end

    if state.status_msg ~= "" then
        draw_wrapped_text(0x4ADE80FF, state.status_msg)
    end

    if state.error_msg ~= "" then
        draw_wrapped_text(0xF87171FF, state.error_msg)
        if IG.SmallButton(ctx, "清除提示") then
            state.error_msg = ""
        end
    end
end

-- ============================================================ 主循环与退出兜底
local function on_exit_cleanup()
    cleanup_active_job_artifacts()
end

local function loop()
    if state.job.phase ~= "idle" then
        tick_async_job()
    else
        local now = R.time_precise()
        local interval = state.online and CONFIG.health_interval_ok or CONFIG.health_interval_ng
        if (now - state.last_health_check) >= interval then
            check_health(false)
        end
    end

    IG.SetNextWindowSize(ctx, 380, 580, ig_const("Cond_FirstUseEver", 4))
    local win_flags = ig_const("WindowFlags_None", 0)
    local visible, open = IG.Begin(ctx, "REAPER UVR5 音频分离##uvr_panel", true, win_flags)

    if visible then
        local pushed_font = try_push_font()
        local ok_draw, draw_err = xpcall(draw_content, debug.traceback)
        if pushed_font and IG.PopFont then
            pcall(IG.PopFont, ctx)
        end
        if not ok_draw then
            state.error_msg = "面板渲染异常:\n" .. tostring(draw_err)
        end
        -- ReaImGui 规范：仅当 Begin 返回 visible=true 时调用 End
        IG.End(ctx)
    end

    if open then
        R.defer(loop)
    else
        on_exit_cleanup()
    end
end

load_ext_state()
init_imgui_context()
check_health(true)
if R.atexit then
    R.atexit(on_exit_cleanup)
end
R.defer(loop)
