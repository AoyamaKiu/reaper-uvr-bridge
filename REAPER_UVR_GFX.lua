--[[
    REAPER - UVR5 本地音频分离 / 降噪面板（零插件浅色原生 gfx 版）  v2.2

    用途
        零外部扩展依赖（无需 ReaPack、无需 ReaImGui、无需浏览器），
        直接利用 REAPER 原生 gfx + showmenu + GetUserInputs 提供极简现代浅色控制面板：
        - 实时查看服务状态与显存常驻模型，支持一键释放 8GB 显存（POST /unload）
        - 预设管理：原生中文菜单切换、GetUserInputs 新建预设、更新与删除，并标注 [缺模型]
        - 架构筛选（全部 / MDX-Net / VR Arch / Demucs）与本地已就绪模型选择
        - 非阻塞异步分离（POST /separate/async + defer 轮询 GET /jobs/{job_id}）
        - 在原轨紧下方建轨插入结果（含原轨被删时的 [UVR - 恢复] 防崩溃兜底），支持 Ctrl+Z 撤销
        - 纯本地就绪模型工作流：绝不在分离中途隐式下载模型

    前置条件
        1. 运行 `start_server.bat` 启动本地 UVR5 推理服务。
        2. 如本地尚无模型，请先运行 `UVR_Config_Tool.exe` 或 `config_gui.py` 配置目录并下载权重。
        3. 保持同级 `lib\uvr_bridge_core.lua` 文件完整存在。
]]--

local R = reaper

-- ============================================================ 配置与常量
local CONFIG = {
    output_subdir      = "UVR_Processed", -- 在工程媒体目录下创建的输出子目录
    health_interval_ok = 2.5,             -- 在线时健康检查间隔（秒）
    health_interval_ng = 8.0,             -- 离线时自动重试间隔（秒）
    poll_interval      = 0.4,             -- 异步任务状态轮询间隔（秒）
    default_w          = 430,
    default_h          = 595,
}

local EXT_SECTION = "REAPER_UVR_GFX"
local UNDO_TITLE  = "UVR Separate (GFX)"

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

-- ============================================================ 浅色扁平配色板
local PALETTE = {
    bg          = { 0xF7, 0xF8, 0xFA }, -- #F7F8FA 柔白浅灰背景
    card        = { 0xFF, 0xFF, 0xFF }, -- #FFFFFF 纯白卡片
    border      = { 0xE2, 0xE8, 0xF0 }, -- #E2E8F0 1px 浅灰描边
    border_dark = { 0xCB, 0xD5, 0xE1 }, -- #CBD5E1 控件描边
    btn_sec     = { 0xF1, 0xF5, 0xF9 }, -- #F1F5F9 次按钮底色
    btn_sec_hov = { 0xE2, 0xE8, 0xF0 }, -- #E2E8F0 次按钮悬停
    btn_pri     = { 0x25, 0x63, 0xEB }, -- #2563EB 主题蓝主按钮
    btn_pri_hov = { 0x1D, 0x4E, 0xD8 }, -- #1D4ED8 主题蓝悬停
    btn_dis     = { 0xF1, 0xF5, 0xF9 }, -- #F1F5F9 禁用底色
    text        = { 0x1E, 0x29, 0x3B }, -- #1E293B 深石板灰主文字
    text_muted  = { 0x64, 0x74, 0x8B }, -- #64748B 辅助文字
    text_dis    = { 0x94, 0xA3, 0xB8 }, -- #94A3B8 禁用文字
    white       = { 0xFF, 0xFF, 0xFF }, -- #FFFFFF 纯白文字
    green       = { 0x16, 0xA3, 0x4A }, -- #16A34A 在线绿
    red         = { 0xDC, 0x26, 0x26 }, -- #DC2626 离线/错误红
    amber       = { 0xD9, 0x77, 0x06 }, -- #D97706 警告琥珀色
    prog_bg     = { 0xE2, 0xE8, 0xF0 }, -- #E2E8F0 进度条底槽
}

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

    models               = {},
    models_loaded        = false,
    presets              = {},
    presets_loaded       = false,

    arch_filter          = "全部",
    selected_preset_name = "",
    selected_model       = "",
    single_stem          = "",
    mute_original        = false,
    merge_same_track     = true,
    no_glue_source_mode  = false,
    force_rerun          = false,

    status_msg           = "",
    error_msg            = "",

    -- 选中统计缓存
    sel_proj_state_cnt   = -1,
    sel_audio_count      = 0,
    sel_midi_count       = 0,
    sel_total_dur        = 0,
    sel_unique_sources   = 0,
    sel_missing_sources  = 0,

    -- UI 交互状态
    hot_id               = nil,
    active_id            = nil,
    prev_mouse_cap       = 0,
    dock_state           = 0,
    win_x                = 120,
    win_y                = 120,
    win_w                = CONFIG.default_w,
    win_h                = CONFIG.default_h,

    -- 非阻塞任务状态机
    job = {
        phase          = "idle", -- idle | submitting | polling | finishing
        proj_path      = "",
        output_dir     = "",
        model_name     = "",
        single_stem    = "",
        mute_original  = false,
        merge_same     = true,
        tasks          = {},
        glue_records   = {},
        no_glue_mode   = false,
        force_rerun    = false,
        cache_hits     = 0,
        source_groups  = {},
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
    if R.HasExtState and R.HasExtState(EXT_SECTION, "single_stem") then
        state.single_stem = R.GetExtState(EXT_SECTION, "single_stem") or ""
    else
        state.single_stem = ""
    end
    state.mute_original    = (get_ext("mute_original", "0") == "1")
    state.merge_same_track = (get_ext("merge_same_track", "1") ~= "0")
    state.no_glue_source_mode = (get_ext("no_glue_source_mode", "0") == "1")
    state.force_rerun = (get_ext("force_rerun", "0") == "1")

    state.dock_state = tonumber(get_ext("dock_state", "0")) or 0
    state.win_x      = tonumber(get_ext("win_x", "120")) or 120
    state.win_y      = tonumber(get_ext("win_y", "120")) or 120
    state.win_w      = math.max(360, tonumber(get_ext("win_w", tostring(CONFIG.default_w))) or CONFIG.default_w)
    state.win_h      = math.max(520, tonumber(get_ext("win_h", tostring(CONFIG.default_h))) or CONFIG.default_h)
end

local function save_ext_state()
    R.SetExtState(EXT_SECTION, "arch_filter", state.arch_filter or "全部", true)
    R.SetExtState(EXT_SECTION, "preset_name", state.selected_preset_name or "", true)
    R.SetExtState(EXT_SECTION, "model_name", state.selected_model or "", true)
    R.SetExtState(EXT_SECTION, "single_stem", state.single_stem or "", true)
    R.SetExtState(EXT_SECTION, "mute_original", state.mute_original and "1" or "0", true)
    R.SetExtState(EXT_SECTION, "merge_same_track", state.merge_same_track and "1" or "0", true)
    R.SetExtState(EXT_SECTION, "no_glue_source_mode", state.no_glue_source_mode and "1" or "0", true)
    R.SetExtState(EXT_SECTION, "force_rerun", state.force_rerun and "1" or "0", true)
end

local function save_window_state()
    if gfx.w <= 0 or gfx.h <= 0 then return end
    local d, x, y, w, h = gfx.dock(-1, 0, 0, 0, 0)
    R.SetExtState(EXT_SECTION, "dock_state", tostring(math.floor(d or 0)), true)
    if (d or 0) == 0 then
        R.SetExtState(EXT_SECTION, "win_x", tostring(math.floor(x or state.win_x)), true)
        R.SetExtState(EXT_SECTION, "win_y", tostring(math.floor(y or state.win_y)), true)
        R.SetExtState(EXT_SECTION, "win_w", tostring(math.floor(w or gfx.w)), true)
        R.SetExtState(EXT_SECTION, "win_h", tostring(math.floor(h or gfx.h)), true)
    end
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
    state.single_stem          = p.single_stem or ""
    state.mute_original        = (p.mute_original == true)

    local m = find_model_entry(state.selected_model)
    if m and state.arch_filter ~= "全部" and m.arch ~= state.arch_filter then
        state.arch_filter = "全部"
    end
    save_ext_state()
end

-- ============================================================ 服务端通信动作
local function refresh_models()
    if not state.online then return false end
    local resp, err = core.http_get_json(state.host, state.port, "/models", 5)
    if not resp then
        state.error_msg = "获取模型列表失败: " .. tostring(err)
        return false
    end
    state.models = type(resp.models) == "table" and resp.models or {}
    state.models_loaded = true
    if state.selected_model == "" then
        if state.default_model ~= "" and find_model_entry(state.default_model) then
            state.selected_model = state.default_model
        elseif #state.models > 0 then
            state.selected_model = state.models[1].filename
        end
    end
    return true
end

local function refresh_presets()
    if not state.online then return false end
    local resp, err = core.http_get_json(state.host, state.port, "/presets", 5)
    if not resp then
        state.error_msg = "获取预设列表失败: " .. tostring(err)
        return false
    end
    state.presets = type(resp.presets) == "table" and resp.presets or {}
    state.presets_loaded = true
    if state.selected_preset_name ~= "" and not find_preset_entry(state.selected_preset_name) then
        state.selected_preset_name = ""
    end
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

    if just_connected or force_sync_lists or not state.models_loaded then
        refresh_models()
    end
    if just_connected or force_sync_lists or not state.presets_loaded then
        refresh_presets()
    end
    return true, nil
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
    if (state.selected_model or "") == "" then
        state.error_msg = "请先选择一个本地模型后再保存预设"
        return
    end
    local payload = {
        name          = trimmed,
        model_name    = state.selected_model,
        single_stem   = state.single_stem or "",
        mute_original = state.mute_original,
    }
    local resp, err = core.http_post_json(state.host, state.port, "/presets", payload, 5, core.resolve_project_dir())
    if not resp then
        state.error_msg = "保存预设失败: " .. tostring(err)
        return
    end
    if type(resp.presets) == "table" then
        state.presets = resp.presets
        state.presets_loaded = true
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
        state.presets = resp.presets
        state.presets_loaded = true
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
        state.error_msg = "当前没有可用的本地模型，请先运行 UVR_Config_Tool / config_gui.py 下载或设置目录。"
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
        state.job.single_stem    = state.single_stem or ""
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
    state.job.single_stem    = state.single_stem or ""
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
            model_name     = j.model_name,
            single_stem    = j.single_stem,
            allow_download = false,
        }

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

-- ============================================================ 原生 gfx 扁平绘图原语
local function set_col(c, a)
    gfx.set(c[1] / 255, c[2] / 255, c[3] / 255, a or 1.0)
end

local function fill_rect(x, y, w, h, c)
    set_col(c)
    gfx.rect(x, y, w, h, 1)
end

local function stroke_rect(x, y, w, h, c)
    set_col(c)
    gfx.rect(x, y, w, h, 0)
end

local function draw_card(x, y, w, h)
    fill_rect(x, y, w, h, PALETTE.card)
    stroke_rect(x, y, w, h, PALETTE.border)
end

local function mouse_in(x, y, w, h)
    return gfx.mouse_x >= x and gfx.mouse_x <= (x + w)
       and gfx.mouse_y >= y and gfx.mouse_y <= (y + h)
end

-- 截断过长 UTF-8/ASCII 文本以适配指定像素宽度
local function fit_text(text, max_w)
    text = tostring(text or "")
    if max_w <= 10 then return "" end
    local w = gfx.measurestr(text)
    if w <= max_w then return text end
    local ell = "..."
    local ell_w = gfx.measurestr(ell)
    local out = text
    while #out > 0 do
        -- 退掉最后一个完整 UTF-8 字符
        local n = #out
        while n > 1 and (out:byte(n) >= 0x80 and out:byte(n) < 0xC0) do
            n = n - 1
        end
        out = out:sub(1, n - 1)
        if gfx.measurestr(out) + ell_w <= max_w then
            return out .. ell
        end
    end
    return ell
end

local function draw_text(x, y, text, color, font_id, max_w)
    gfx.setfont(font_id or 1)
    set_col(color or PALETTE.text)
    local disp = max_w and fit_text(text, max_w) or tostring(text or "")
    gfx.x = x
    gfx.y = y
    gfx.drawstr(disp)
end

local function draw_wrapped_text(x, y, w, text, color, font_id, max_lines)
    gfx.setfont(font_id or 2)
    set_col(color or PALETTE.text)
    local line_h = gfx.texth + 3
    local cur_y = y
    local drawn = 0
    local limit = max_lines or 3

    local para = tostring(text or "")
    for raw_line in (para .. "\n"):gmatch("([^\r\n]*)\r?\n") do
        local s = raw_line
        while #s > 0 do
            if drawn >= limit then return cur_y end
            if gfx.measurestr(s) <= w then
                gfx.x = x
                gfx.y = cur_y
                gfx.drawstr(s)
                cur_y = cur_y + line_h
                drawn = drawn + 1
                break
            end
            -- 按 UTF-8 字符边界切分换行
            local cut = #s
            while cut > 1 do
                local prev = cut - 1
                while prev > 1 and (s:byte(prev) >= 0x80 and s:byte(prev) < 0xC0) do
                    prev = prev - 1
                end
                cut = prev
                if gfx.measurestr(s:sub(1, cut)) <= w then
                    break
                end
            end
            if cut < 1 then cut = 1 end
            gfx.x = x
            gfx.y = cur_y
            gfx.drawstr(s:sub(1, cut))
            cur_y = cur_y + line_h
            drawn = drawn + 1
            s = s:sub(cut + 1)
        end
    end
    return cur_y
end

local function hit_button(id, x, y, w, h, disabled)
    if disabled then return false end
    local over = mouse_in(x, y, w, h)
    if over then
        state.hot_id = id
    end
    local l_down = (gfx.mouse_cap & 1) == 1
    local prev_down = (state.prev_mouse_cap & 1) == 1
    if l_down and not prev_down and over then
        state.active_id = id
    elseif not l_down and prev_down then
        if state.active_id == id and over then
            state.active_id = nil
            return true
        end
    end
    return false
end

local function draw_button(id, x, y, w, h, label, opts)
    opts = opts or {}
    local disabled = opts.disabled == true
    local primary  = opts.primary == true
    local active   = opts.active == true
    local font_id  = opts.font_id or 1

    local clicked = hit_button(id, x, y, w, h, disabled)
    local over = (not disabled) and mouse_in(x, y, w, h)

    local bg, fg, bd
    if disabled then
        bg = PALETTE.btn_dis
        fg = PALETTE.text_dis
        bd = PALETTE.border
    elseif primary or active then
        bg = over and PALETTE.btn_pri_hov or PALETTE.btn_pri
        fg = PALETTE.white
        bd = bg
    else
        bg = over and PALETTE.btn_sec_hov or PALETTE.btn_sec
        fg = PALETTE.text
        bd = PALETTE.border_dark
    end

    fill_rect(x, y, w, h, bg)
    stroke_rect(x, y, w, h, bd)

    gfx.setfont(font_id)
    local disp = fit_text(label, w - 10)
    local tw, th = gfx.measurestr(disp)
    set_col(fg)
    gfx.x = math.floor(x + (w - tw) / 2)
    gfx.y = math.floor(y + (h - th) / 2)
    gfx.drawstr(disp)

    return clicked
end

local function draw_dropdown(id, x, y, w, h, preview_text, disabled)
    local clicked = hit_button(id, x, y, w, h, disabled)
    local over = (not disabled) and mouse_in(x, y, w, h)

    local bg = disabled and PALETTE.btn_dis or PALETTE.card
    local bd = (over and not disabled) and PALETTE.btn_pri or PALETTE.border_dark
    local fg = disabled and PALETTE.text_dis or PALETTE.text

    fill_rect(x, y, w, h, bg)
    stroke_rect(x, y, w, h, bd)

    draw_text(x + 9, y + math.floor((h - 15) / 2), preview_text, fg, 1, w - 30)

    -- 右侧小三角
    local cx = x + w - 14
    local cy = y + math.floor(h / 2) - 2
    set_col(disabled and PALETTE.text_dis or PALETTE.text_muted)
    gfx.triangle(cx - 4, cy, cx + 4, cy, cx, cy + 5)

    return clicked
end

local function draw_checkbox(id, x, y, w, h, label, checked, disabled)
    local clicked = hit_button(id, x, y, w, h, disabled)
    local over = (not disabled) and mouse_in(x, y, w, h)
    local box_sz = 15
    local bx = x
    local by = y + math.floor((h - box_sz) / 2)

    if checked then
        fill_rect(bx, by, box_sz, box_sz, disabled and PALETTE.border_dark or PALETTE.btn_pri)
        set_col(PALETTE.white)
        -- 绘制简洁对勾
        gfx.line(bx + 3, by + 8, bx + 6, by + 11, 1)
        gfx.line(bx + 6, by + 11, bx + 12, by + 4, 1)
        gfx.line(bx + 3, by + 7, bx + 6, by + 10, 1)
        gfx.line(bx + 6, by + 10, bx + 12, by + 3, 1)
    else
        fill_rect(bx, by, box_sz, box_sz, disabled and PALETTE.btn_dis or PALETTE.card)
        stroke_rect(bx, by, box_sz, box_sz, (over and not disabled) and PALETTE.btn_pri or PALETTE.border_dark)
    end

    draw_text(bx + box_sz + 8, y + math.floor((h - 15) / 2), label, disabled and PALETTE.text_dis or PALETTE.text, 1, w - box_sz - 10)
    return clicked
end

-- ============================================================ 原生菜单与弹窗交互
local function sanitize_menu_label(s)
    s = tostring(s or "")
    s = s:gsub("|", "/")
    if s:match("^[!#<>]") then
        s = " " .. s
    end
    return s
end

local function open_preset_menu(x, y)
    if #state.presets == 0 then
        gfx.x = x
        gfx.y = y
        gfx.showmenu("#暂无预设，请点击「+ 新建」创建")
        state.prev_mouse_cap = 0
        state.active_id = nil
        return
    end

    local parts = {}
    for _, p in ipairs(state.presets) do
        local prefix = (p.name == state.selected_preset_name) and "!" or ""
        local tag = (p.available == false) and "[缺模型] " or ""
        parts[#parts + 1] = prefix .. tag .. sanitize_menu_label(p.name)
    end

    gfx.x = x
    gfx.y = y
    local idx = gfx.showmenu(table.concat(parts, "|"))
    state.prev_mouse_cap = 0
    state.active_id = nil

    if idx > 0 and state.presets[idx] then
        apply_preset(state.presets[idx])
    end
end

local function open_model_menu(x, y)
    local filtered = get_filtered_models()
    if #filtered == 0 then
        gfx.x = x
        gfx.y = y
        gfx.showmenu("#当前目录暂无可用模型，请先运行 UVR_Config_Tool 下载")
        state.prev_mouse_cap = 0
        state.active_id = nil
        return
    end

    local parts = {}
    for _, m in ipairs(filtered) do
        local prefix = (m.filename == state.selected_model) and "!" or ""
        local fmt = (m.size_mb and m.size_mb < 10) and "%s (%.1f MB)" or "%s (%.0f MB)"
        local label = string.format(fmt, sanitize_menu_label(m.filename), m.size_mb or 0)
        parts[#parts + 1] = prefix .. label
    end

    gfx.x = x
    gfx.y = y
    local idx = gfx.showmenu(table.concat(parts, "|"))
    state.prev_mouse_cap = 0
    state.active_id = nil

    if idx > 0 and filtered[idx] then
        local m = filtered[idx]
        state.selected_model = m.filename
        state.selected_preset_name = ""
        local matched = false
        for _, rs in ipairs(m.recommended_stems or {}) do
            if rs == state.single_stem then matched = true break end
        end
        if not matched then
            state.single_stem = ""
        end
        save_ext_state()
    end
end

local function open_stem_menu(x, y)
    local stems = get_current_recommended_stems()
    local parts = {}
    local in_recommended = false

    for _, s in ipairs(stems) do
        local is_cur = (state.single_stem == s)
        if is_cur then in_recommended = true end
        local prefix = is_cur and "!" or ""
        local disp = (s == "") and "全部音轨 (分别建轨)" or sanitize_menu_label(s)
        parts[#parts + 1] = prefix .. disp
    end

    local custom_prefix = (not in_recommended and state.single_stem ~= "") and "!" or ""
    local custom_label = (not in_recommended and state.single_stem ~= "")
        and ("自定义: " .. sanitize_menu_label(state.single_stem))
        or "自定义输入..."
    parts[#parts + 1] = "" -- 分割线
    parts[#parts + 1] = custom_prefix .. custom_label

    gfx.x = x
    gfx.y = y
    local idx = gfx.showmenu(table.concat(parts, "|"))
    state.prev_mouse_cap = 0
    state.active_id = nil

    if idx <= 0 then return end
    if idx <= #stems then
        state.single_stem = stems[idx]
        state.selected_preset_name = ""
        save_ext_state()
    else
        -- 自定义输入
        local ok, ret = R.GetUserInputs("自定义目标音轨", 1, "音轨名称 (留空为全部音轨):,extrawidth=160", state.single_stem or "")
        state.prev_mouse_cap = 0
        state.active_id = nil
        if ok then
            state.single_stem = (ret or ""):gsub("^%s+", ""):gsub("%s+$", "")
            state.selected_preset_name = ""
            save_ext_state()
        end
    end
end

-- ============================================================ 界面绘制
local function setup_fonts(scale)
    local f1 = math.max(12, math.floor(14 * scale + 0.5))
    local f2 = math.max(11, math.floor(12 * scale + 0.5))
    local f3 = math.max(13, math.floor(15 * scale + 0.5))
    gfx.setfont(1, "Microsoft YaHei", f1)
    gfx.setfont(2, "Microsoft YaHei", f2)
    gfx.setfont(3, "Microsoft YaHei", f3, string.byte("b"))
end

local function draw_ui()
    local w, h = gfx.w, gfx.h
    local scale = math.max(0.9, math.min(1.2, w / 430))
    setup_fonts(scale)

    fill_rect(0, 0, w, h, PALETTE.bg)
    state.hot_id = nil

    local pad = 12
    local cw = math.max(200, w - pad * 2)
    local is_busy = (state.job.phase ~= "idle")
    local y = 10

    -- -------------------------------------------------------- 卡片 1：服务状态与显存控制
    local c1_h = 68
    draw_card(pad, y, cw, c1_h)

    local dot_col = state.online and PALETTE.green or (state.version_outdated and PALETTE.amber or PALETTE.red)
    set_col(dot_col)
    gfx.circle(pad + 15, y + 18, 4.5, 1, 1)

    local status_title
    if state.online then
        local vtag = (state.api_version ~= "") and (" · v" .. state.api_version) or ""
        status_title = string.format("服务在线 :%d%s", state.port, vtag)
    elseif state.version_outdated then
        status_title = string.format("服务版本过旧 :%d（需重启 start_server.bat）", state.port)
    else
        status_title = "未连接（请先启动 start_server.bat）"
    end
    draw_text(pad + 26, y + 10, status_title, state.online and PALETTE.text or dot_col, 1, cw - 96)

    if draw_button("btn_reconn", pad + cw - 64, y + 7, 54, 24, "重连", { disabled = is_busy, font_id = 2 }) then
        state.error_msg = ""
        local ok, err = check_health(true)
        if not ok then
            state.error_msg = "连接失败: " .. tostring(err)
        end
    end

    local loaded_text = (state.loaded_model ~= "") and state.loaded_model or "未加载"
    draw_text(pad + 12, y + 40, "常驻显存: " .. loaded_text, PALETTE.text_muted, 2, cw - 100)

    if draw_button("btn_unload", pad + cw - 80, y + 36, 70, 24, "释放显存", {
        disabled = (not state.online) or (state.loaded_model == "") or is_busy,
        font_id  = 2,
    }) then
        action_unload_model()
    end

    y = y + c1_h + 8

    -- -------------------------------------------------------- 卡片 2：预设方案
    local sel_preset = (state.selected_preset_name ~= "") and find_preset_entry(state.selected_preset_name) or nil
    local has_missing_preset = (sel_preset ~= nil and sel_preset.available == false)
    local c2_h = has_missing_preset and 90 or 72
    draw_card(pad, y, cw, c2_h)

    draw_text(pad + 12, y + 10, "预设方案", PALETTE.text, 3, 120)

    local btn_del_x = pad + cw - 54
    local btn_upd_x = btn_del_x - 50
    local btn_new_x = btn_upd_x - 62

    if draw_button("btn_preset_new", btn_new_x, y + 7, 56, 23, "+ 新建", { disabled = (not state.online) or is_busy, font_id = 2 }) then
        local def_name = (state.selected_preset_name ~= "")
            and state.selected_preset_name
            or (core.basename(state.selected_model):gsub("%.[^%.]+$", ""))
        local ok, ret = R.GetUserInputs("新建预设", 1, "预设名称:,extrawidth=180", def_name)
        state.prev_mouse_cap = 0
        state.active_id = nil
        if ok and ret ~= "" then
            action_save_preset(ret)
        end
    end

    local can_edit_preset = (sel_preset ~= nil) and state.online and (not is_busy)
    if draw_button("btn_preset_upd", btn_upd_x, y + 7, 44, 23, "更新", { disabled = not can_edit_preset, font_id = 2 }) then
        action_save_preset(state.selected_preset_name)
    end
    if draw_button("btn_preset_del", btn_del_x, y + 7, 44, 23, "删除", { disabled = not can_edit_preset, font_id = 2 }) then
        action_delete_preset(state.selected_preset_name)
    end

    local preset_preview
    if sel_preset then
        preset_preview = (sel_preset.available == false and "[缺模型] " or "") .. tostring(sel_preset.name)
    elseif state.selected_preset_name ~= "" then
        preset_preview = state.selected_preset_name
    elseif #state.presets == 0 then
        preset_preview = "(暂无本地预设，可点击「+ 新建」)"
    else
        preset_preview = "(自定义 / 未选预设)"
    end

    local p_dd_x, p_dd_y, p_dd_w, p_dd_h = pad + 12, y + 36, cw - 24, 28
    if draw_dropdown("dd_preset", p_dd_x, p_dd_y, p_dd_w, p_dd_h, preset_preview, (not state.online) or is_busy) then
        open_preset_menu(p_dd_x, p_dd_y + p_dd_h)
    end

    if has_missing_preset then
        draw_text(pad + 12, y + 68, "提示：该预设模型不在本地目录，请用 UVR_Config_Tool 下载或重设目录", PALETTE.amber, 2, cw - 24)
    end

    y = y + c2_h + 8

    -- -------------------------------------------------------- 卡片 3：模型与音轨选择
    local no_local_models = (state.online and state.models_loaded and #state.models == 0)
    local c3_h = no_local_models and 180 or 154
    draw_card(pad, y, cw, c3_h)

    draw_text(pad + 12, y + 12, "模型架构", PALETTE.text, 1, 70)
    local arch_list = { "全部", "MDX-Net", "VR Arch", "Demucs" }
    local pill_x = pad + 82
    local pill_gap = 6
    local pill_w = math.floor((cw - 94 - pill_gap * 3) / 4)
    for _, a in ipairs(arch_list) do
        if draw_button("arch_" .. a, pill_x, y + 8, pill_w, 24, a, {
            active   = (state.arch_filter == a),
            disabled = is_busy,
            font_id  = 2,
        }) then
            state.arch_filter = a
            save_ext_state()
        end
        pill_x = pill_x + pill_w + pill_gap
    end

    draw_text(pad + 12, y + 40, "本地就绪模型", PALETTE.text_muted, 2, cw - 24)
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

    local m_dd_x, m_dd_y, m_dd_w, m_dd_h = pad + 12, y + 58, cw - 86, 28
    if draw_dropdown("dd_model", m_dd_x, m_dd_y, m_dd_w, m_dd_h, model_preview, (not state.online) or is_busy) then
        open_model_menu(m_dd_x, m_dd_y + m_dd_h)
    end

    if draw_button("btn_refresh_models", pad + cw - 68, y + 58, 56, 28, "刷新", { disabled = (not state.online) or is_busy, font_id = 2 }) then
        state.error_msg = ""
        if refresh_models() then
            refresh_presets()
            state.status_msg = string.format("已刷新模型列表（本地 %d 个）", #state.models)
        end
    end

    draw_text(pad + 12, y + 94, "目标音轨 (single_stem)", PALETTE.text_muted, 2, cw - 24)
    local stem_preview = (state.single_stem ~= "") and state.single_stem or "全部音轨 (分别建轨)"
    local s_dd_x, s_dd_y, s_dd_w, s_dd_h = pad + 12, y + 112, cw - 24, 28
    if draw_dropdown("dd_stem", s_dd_x, s_dd_y, s_dd_w, s_dd_h, stem_preview, is_busy) then
        open_stem_menu(s_dd_x, s_dd_y + s_dd_h)
    end

    if no_local_models then
        draw_wrapped_text(pad + 12, y + 145, cw - 24,
            "当前模型目录暂无可用模型，请先运行 UVR_Config_Tool（config_gui.py）配置目录或下载模型权重。",
            PALETTE.amber, 2, 2)
    end

    y = y + c3_h + 8

    -- -------------------------------------------------------- 卡片 4：插入选项与执行
    local chk_mute_y  = y + 8
    local chk_merge_y = y + 32
    local chk_ng_y    = y + 56
    local chk_fr_y    = y + 80

    local opt_bottom_y
    if state.no_glue_source_mode then
        opt_bottom_y = chk_fr_y + 22 -- 不粘合模式额外展示 force_rerun 子复选框
    else
        opt_bottom_y = chk_ng_y + 22
    end

    local sep_y      = opt_bottom_y + 4
    local summary_y  = sep_y + 8
    local btn_y      = summary_y + 26
    local prog_y     = btn_y + 44
    local prog_txt_y = prog_y + 10
    local c4_h = is_busy and ((prog_txt_y + 16 + 12) - y) or ((btn_y + 36 + 12) - y)
    draw_card(pad, y, cw, c4_h)

    if draw_checkbox("chk_mute", pad + 12, chk_mute_y, cw - 24, 22, "处理完成后静音原 Item", state.mute_original, is_busy) then
        state.mute_original = not state.mute_original
        save_ext_state()
    end
    if draw_checkbox("chk_merge", pad + 12, chk_merge_y, cw - 24, 22, "同轨多选合并输出到同一新建 UVR 轨道", state.merge_same_track, is_busy) then
        state.merge_same_track = not state.merge_same_track
        save_ext_state()
    end
    if draw_checkbox("chk_no_glue", pad + 12, chk_ng_y, cw - 24, 22, "不使用粘合（直接处理源文件，保留原片段属性）", state.no_glue_source_mode, is_busy) then
        state.no_glue_source_mode = not state.no_glue_source_mode
        save_ext_state()
    end
    if state.no_glue_source_mode then
        if draw_checkbox("chk_force_rerun", pad + 12 + 28, chk_fr_y, cw - 24 - 28, 22, "忽略已有缓存，强制重新推理", state.force_rerun, is_busy) then
            state.force_rerun = not state.force_rerun
            save_ext_state()
        end
    end

    fill_rect(pad + 12, sep_y, cw - 24, 1, PALETTE.border)

    update_selection_summary()
    if state.no_glue_source_mode and state.sel_audio_count > 0 then
        local main_text = string.format("已选音频: %d 个（去重后 %d 个源文件）",
            state.sel_audio_count, state.sel_unique_sources)
        local warn_text = ""
        if state.sel_missing_sources > 0 then
            warn_text = string.format(" · %d 个源文件离线", state.sel_missing_sources)
        end
        if state.sel_midi_count > 0 then
            warn_text = warn_text .. string.format(" (忽略 %d 个 MIDI)", state.sel_midi_count)
        end
        gfx.setfont(2)
        draw_text(pad + 12, summary_y, main_text, PALETTE.text, 2, cw - 24)
        if warn_text ~= "" then
            local main_w = gfx.measurestr(main_text)
            draw_text(pad + 12 + main_w + 4, summary_y, warn_text, PALETTE.amber, 2,
                math.max(10, cw - 24 - main_w - 4))
        end
    elseif state.sel_audio_count > 0 then
        local sel_text = string.format("已选音频: %d 个 · 总时长 %s",
            state.sel_audio_count, core.format_duration(state.sel_total_dur))
        if state.sel_midi_count > 0 then
            sel_text = sel_text .. string.format(" (忽略 %d 个 MIDI)", state.sel_midi_count)
        end
        draw_text(pad + 12, summary_y, sel_text, PALETTE.text, 2, cw - 24)
    else
        local empty_text = (state.sel_midi_count > 0)
            and string.format("当前仅选中 %d 个 MIDI Item，请选择音频 Item", state.sel_midi_count)
            or "未选中音频 Item（请在时间轴选中音频片段）"
        draw_text(pad + 12, summary_y, empty_text, PALETTE.text_muted, 2, cw - 24)
    end

    local can_run = state.online and (state.sel_audio_count > 0) and ((state.selected_model or "") ~= "") and (not is_busy)
    local btn_label
    if is_busy then
        local j = state.job
        if j.no_glue_mode == true then
            btn_label = string.format("处理源文件 (%d/%d) · %.1fs",
                j.current_idx, math.max(1, #j.source_groups), j.elapsed_sec or 0)
        else
            btn_label = string.format("正在推理 (%d/%d) · %.1fs", j.current_idx, math.max(1, #j.tasks), j.elapsed_sec or 0)
        end
    else
        btn_label = "分离选中采样并新建轨道"
    end

    if draw_button("btn_run", pad + 12, btn_y, cw - 24, 36, btn_label, {
        primary  = true,
        disabled = not can_run,
        font_id  = 3,
    }) then
        start_separation_job()
    end

    if is_busy then
        local j = state.job
        local total = (j.no_glue_mode == true) and math.max(1, #j.source_groups) or math.max(1, #j.tasks)
        local frac = math.min(1.0, math.max(0.05, (j.current_idx - 0.5) / total))
        fill_rect(pad + 12, prog_y, cw - 24, 8, PALETTE.prog_bg)
        fill_rect(pad + 12, prog_y, math.floor((cw - 24) * frac), 8, PALETTE.btn_pri)
        local status_line = string.format("状态: %s", tostring(j.current_status or "running"))
        if (j.no_glue_mode == true) and (j.cache_hits or 0) > 0 then
            status_line = status_line .. string.format("（缓存已命中 %d）", j.cache_hits)
        end
        draw_text(pad + 12, prog_txt_y, status_line, PALETTE.text_muted, 2, cw - 24)
    end

    y = y + c4_h + 8

    -- -------------------------------------------------------- 底部状态/错误提示区
    if state.error_msg ~= "" then
        draw_wrapped_text(pad + 2, y, cw - 4, state.error_msg, PALETTE.red, 2, 3)
    elseif state.status_msg ~= "" then
        draw_wrapped_text(pad + 2, y, cw - 4, state.status_msg, PALETTE.green, 2, 2)
    else
        draw_text(pad + 2, y, "快捷键：Enter 开始分离 · Esc 关闭窗口（非推理中）", PALETTE.text_muted, 2, cw - 4)
    end

    state.prev_mouse_cap = gfx.mouse_cap
    if (gfx.mouse_cap & 1) == 0 then
        state.active_id = nil
    end
end

-- ============================================================ 主循环与退出兜底
local function on_exit_cleanup()
    save_window_state()
    cleanup_active_job_artifacts()
end

local function loop()
    local ch = gfx.getchar()
    if ch == -1 then
        on_exit_cleanup()
        return
    end

    local is_busy = (state.job.phase ~= "idle")
    if ch == 27 and not is_busy then -- Esc 关闭窗口
        on_exit_cleanup()
        gfx.quit()
        return
    elseif ch == 13 and not is_busy then -- Enter 触发分离
        update_selection_summary()
        local can_run = state.online and (state.sel_audio_count > 0) and ((state.selected_model or "") ~= "")
        if can_run then
            start_separation_job()
        end
    end

    if state.job.phase ~= "idle" then
        tick_async_job()
    else
        local now = R.time_precise()
        local interval = state.online and CONFIG.health_interval_ok or CONFIG.health_interval_ng
        if (now - state.last_health_check) >= interval then
            check_health(false)
        end
    end

    local ok_draw, draw_err = xpcall(draw_ui, debug.traceback)
    if not ok_draw then
        state.error_msg = "界面绘制异常: " .. tostring(draw_err)
    end

    gfx.update()
    R.defer(loop)
end

load_ext_state()
gfx.init("REAPER UVR5 音频分离", state.win_w, state.win_h, state.dock_state, state.win_x, state.win_y)
check_health(true)
if R.atexit then
    R.atexit(on_exit_cleanup)
end
R.defer(loop)
