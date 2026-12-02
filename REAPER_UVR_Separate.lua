--[[
    REAPER - UVR5 本地音频分离 / 降噪脚本（纯快捷键版）  v2.2

    用途
        无需安装 ReaPack 或 ReaImGui，即可在 REAPER 中一键分离/降噪选中音频 Item：
        - 默认自动跟随配置工具（UVR_Config_Tool / config_gui.py）或 config.json 中设置的
          默认模型、目标音轨与静音原 Item 开关；
        - 如需图形界面选模型与预设，推荐使用零插件浅色面板 `REAPER_UVR_GFX.lua`；
        - 也可在顶部 CONFIG 中手动覆盖参数，复制多份脚本绑定不同快捷键
          （如「仅提取人声」「仅提取伴奏」「去混响」「轻量降噪」）；
        - 通过临时静音轨 Glue（40362）安全提取选中片段，在原轨紧下方新建轨道插入结果，
          原轨道与原 Item 保持不动，支持 Ctrl+Z 一键撤销。

    前置条件
        1. 请先运行 `start_server.bat` 启动本地 UVR5 推理服务。
        2. 当前 REAPER 工程必须已保存（用于在工程目录生成 `UVR_Processed` 输出目录）。
        3. 保持同级 `lib\uvr_bridge_core.lua` 文件完整存在。

    安装方法
        REAPER 动作列表（?）→ New action → Load ReaScript → 选中本文件 → 绑定快捷键。
]]--

local R = reaper

-- ============================================================ 用户配置区
local CONFIG = {
    follow_server_config = true,            -- true=自动读取配置工具 (config.json) 中保存的当前配置
    model_name           = "",              -- 非空时强制覆盖服务端默认模型
                                            -- 示例："UVR-MDX-NET-Inst_HQ_3.onnx"、"UVR-DeEcho-DeReverb.pth"
    single_stem          = nil,             -- 非 nil 时覆盖服务端默认音轨（示例："Vocals"、"" 表示输出全部音轨）
    mute_original        = nil,             -- 非 nil 时覆盖静音原 Item 开关（true / false）
    output_subdir        = "UVR_Processed", -- 在工程媒体目录下创建的输出子目录
    timeout_ms           = 600000,          -- 单次推理最大等待时间（毫秒，默认 10 分钟）
    no_glue_source_mode  = false,           -- true=不使用粘合，直读源文件去重降噪并克隆原 Item 全部属性
    force_rerun          = false,           -- 仅 no_glue_source_mode=true 时生效：true=忽略工程内已有缓存强制重跑
}

local UNDO_TITLE = "UVR Separate (Insert on New Track)"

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
            "UVR 脚本加载失败", 0
        )
        return nil
    end
    f:close()
    local ok, mod = pcall(dofile, core_path)
    if not ok or type(mod) ~= "table" then
        R.ShowMessageBox(
            "加载核心模块失败：\n" .. tostring(mod),
            "UVR 脚本加载失败", 0
        )
        return nil
    end
    return mod
end

local core = load_core_module()
if not core then return end

-- ============================================================ 直读源文件模式（不使用粘合，按源文件去重）
local function run_no_glue_mode(targets, effective_model, effective_stem, effective_mute,
                                endpoint, output_dir, proj_path, skipped_midi)
    -- 1. 按源文件去重分组（缺失源文件直接报错退出，不开启 Undo 块）
    local groups, group_err = core.group_targets_by_source(targets)
    if not groups then
        R.ShowMessageBox(tostring(group_err or "源文件分组失败"), "UVR 音频分离失败", 0)
        return
    end

    -- 2. 开启 Undo 块执行
    local saved_state    = core.save_selection_state()
    local dest_cache     = {}
    local insert_offsets = {}
    local created_items  = 0
    local used_model     = effective_model
    local cache_hits     = 0
    local max_sec        = math.max(10, math.ceil((CONFIG.timeout_ms or 600000) / 1000))

    R.Undo_BeginBlock()
    R.PreventUIRefresh(1)

    local ok, err = xpcall(function()
        for gi, grp in ipairs(groups) do
            local payload = {
                input_path     = grp.source_path,
                output_dir     = output_dir,
                model_name     = effective_model,
                single_stem    = effective_stem,
                use_cache      = true,
                force_rerun    = (CONFIG.force_rerun == true),
                allow_download = false,
            }
            local resp, req_err = core.http_post_json(
                endpoint.host, endpoint.port, "/separate", payload, max_sec, proj_path
            )
            if not resp then
                error(string.format("源文件 [%d/%d] %s：调用 /separate 失败（%s）",
                    gi, #groups, grp.source_path, tostring(req_err or "响应无效")))
            end
            if resp.status ~= "ok" then
                error(string.format("源文件 [%d/%d] %s：推理失败，服务端返回状态 %s",
                    gi, #groups, grp.source_path, tostring(resp.status)))
            end
            if type(resp.output_files) ~= "table" or #resp.output_files == 0 then
                error(string.format("源文件 [%d/%d] %s：推理成功但未返回任何输出文件",
                    gi, #groups, grp.source_path))
            end
            if resp.model_name and resp.model_name ~= "" then
                used_model = resp.model_name
            end

            grp.output_files = resp.output_files
            if resp.cache_hit == true or resp.from_cache == true then
                grp.cache_hit = true
                cache_hits = cache_hits + 1
            end

            local out_files = grp.output_files
            local is_multi_stem = (#out_files > 1)

            for ti, snap in ipairs(grp.items) do
                for s_idx, out_path in ipairs(out_files) do
                    local stem_label = core.extract_stem_label(out_path, s_idx, #out_files)
                    local dest_tr = core.get_or_create_uvr_track(
                        dest_cache, insert_offsets,
                        snap.track, snap.tr_name, snap.tr_num,
                        stem_label, is_multi_stem,
                        true, ti
                    )
                    core.clone_item_with_new_source(dest_tr, snap, out_path)
                    created_items = created_items + 1
                end
                if effective_mute then
                    core.safe_mute_item(snap.item)
                end
            end
        end

        core.build_peaks()
    end, debug.traceback)

    core.cleanup_temp_files()
    core.restore_selection_state(saved_state)

    R.PreventUIRefresh(-1)
    R.UpdateArrange()
    R.TrackList_AdjustWindows(false)
    R.Undo_EndBlock(UNDO_TITLE, -1)

    if not ok then
        R.ShowMessageBox("UVR 分离处理失败：\n\n" .. tostring(err), "UVR 音频分离失败", 0)
        return
    end

    local summary = {
        string.format("UVR 分离完成 | 模式：直读源文件（去重 %d 个源文件，缓存命中 %d 个）",
            #groups, cache_hits),
        string.format("模型：%s | 新建 Item：%d 个", tostring(used_model), created_items),
        "输出目录：" .. output_dir,
    }
    if skipped_midi > 0 then
        summary[#summary + 1] = string.format("已跳过 %d 个 MIDI Item", skipped_midi)
    end
    R.ShowConsoleMsg(table.concat(summary, "\n") .. "\n\n")
end

-- ============================================================ 主流程
local function main()
    -- 1. 前置校验（未通过前不开启 Undo 与 PreventUIRefresh）
    local sel_count = R.CountSelectedMediaItems(0)
    if sel_count == 0 then
        R.ShowMessageBox("请先在工程中选中至少一个音频 Item。", "UVR 音频分离", 0)
        return
    end

    local proj_path = core.resolve_project_dir()
    if proj_path == "" then
        R.ShowMessageBox(
            "当前工程尚未保存（工程媒体目录与工程路径均为空），请先保存工程（Ctrl+S）后再运行本脚本，\n以避免分离产物写入临时路径丢失。",
            "UVR 音频分离", 0
        )
        return
    end

    local output_dir = core.join_path(proj_path, CONFIG.output_subdir or "UVR_Processed")
    R.RecursiveCreateDirectory(output_dir, 0)

    local endpoint, ep_err = core.load_server_endpoint()
    if not endpoint then
        R.ShowMessageBox(
            ep_err .. "\n\n请先运行 start_server.bat 启动本地 UVR5 常驻推理服务。",
            "UVR 服务未启动", 0
        )
        return
    end

    local healthy, health_err, health_resp, version_outdated = core.check_health(endpoint.host, endpoint.port)
    if not healthy then
        local title = version_outdated and "UVR 服务端版本过旧" or "UVR 服务健康检查失败"
        local tip = version_outdated and "" or "\n\n请先运行 start_server.bat 启动本地 UVR5 常驻推理服务。"
        R.ShowMessageBox(health_err .. tip, title, 0)
        return
    end

    -- 2. 解析本次使用的模型、目标音轨与静音设置
    local effective_model = (CONFIG.model_name and CONFIG.model_name ~= "") and CONFIG.model_name or ""
    local effective_stem = CONFIG.single_stem
    local effective_mute = CONFIG.mute_original

    if CONFIG.follow_server_config ~= false then
        local cfg_resp, cfg_err = core.http_get_json(endpoint.host, endpoint.port, "/config", 5)
        if not cfg_resp or type(cfg_resp.config) ~= "table" then
            R.ShowMessageBox(
                "读取服务端配置 (GET /config) 失败：\n" .. tostring(cfg_err or "响应无效"),
                "UVR 读取配置失败", 0
            )
            return
        end
        local srv_cfg = cfg_resp.config
        if effective_model == "" then
            effective_model = srv_cfg.default_model or ""
        end
        if effective_stem == nil then
            effective_stem = srv_cfg.default_single_stem or ""
        end
        if effective_mute == nil then
            effective_mute = (srv_cfg.default_mute_original == true)
        end
    else
        if effective_model == "" then
            effective_model = (health_resp and health_resp.default_model) or endpoint.default_model or ""
        end
        if effective_stem == nil then effective_stem = "" end
        if effective_mute == nil then effective_mute = false end
    end

    if effective_model == "" then
        R.ShowMessageBox(
            "尚未设置默认分离模型。\n\n"
            .. "请先运行配置工具（UVR_Config_Tool.exe 或 config_gui.py）设置模型目录、下载模型权重并保存默认模型；\n"
            .. "或改用零插件浅色面板 REAPER_UVR_GFX.lua 手动选择本地已有模型。\n\n"
            .. "也可以直接编辑本脚本顶部 CONFIG.model_name 填入本地模型文件名。",
            "尚未选择分离模型", 0
        )
        return
    end

    -- 3. 收集选中音频 Item 元数据
    local targets, skipped_midi = core.collect_selected_audio_targets()
    if #targets == 0 then
        local msg = (skipped_midi > 0)
            and "选中的均为 MIDI Item，请选择包含音频的 Media Item。"
            or "选中的 Item 中没有包含有效激活 Take 的音频片段。"
        R.ShowMessageBox(msg, "UVR 音频分离", 0)
        return
    end

    -- 3.5 直读源文件模式：不使用粘合，按唯一源文件去重处理
    if CONFIG.no_glue_source_mode == true then
        run_no_glue_mode(
            targets, effective_model, effective_stem, effective_mute,
            endpoint, output_dir, proj_path, skipped_midi
        )
        return
    end

    -- 4. 执行阶段（异常安全兜底：保证清理临时轨、临时文件并恢复 UI 刷新与 Undo 块）
    local saved_state      = core.save_selection_state()
    local tmp_track_holder = { track = nil }
    local glue_records     = {}
    local dest_cache       = {}
    local insert_offsets   = {}
    local created_items    = 0
    local used_model       = effective_model
    local results_log      = {}
    local max_sec          = math.max(10, math.ceil((CONFIG.timeout_ms or 600000) / 1000))

    R.Undo_BeginBlock()
    R.PreventUIRefresh(1)

    local ok, err = xpcall(function()
        for idx, t in ipairs(targets) do
            local glue_wav = core.extract_item_via_glue(t.item, tmp_track_holder)
            glue_records[#glue_records + 1] = {
                wav      = glue_wav,
                orig_src = t.orig_src,
            }

            local payload = {
                input_path     = glue_wav,
                output_dir     = output_dir,
                model_name     = effective_model,
                single_stem    = effective_stem,
                allow_download = false,
            }
            local resp, req_err = core.http_post_json(
                endpoint.host, endpoint.port, "/separate", payload, max_sec, proj_path
            )
            if not resp then
                error(tostring(req_err or "调用 /separate 失败"))
            end
            if resp.status ~= "ok" then
                error("推理失败，服务端返回状态: " .. tostring(resp.status))
            end
            if type(resp.output_files) ~= "table" or #resp.output_files == 0 then
                error("推理成功但未返回任何输出文件路径 (output_files 为空)")
            end
            if resp.model_name and resp.model_name ~= "" then
                used_model = resp.model_name
            end

            local out_files = resp.output_files
            local is_multi_stem = (#out_files > 1)

            for s_idx, out_path in ipairs(out_files) do
                local stem_label = core.extract_stem_label(out_path, s_idx, #out_files)
                local dest_tr = core.get_or_create_uvr_track(
                    dest_cache, insert_offsets,
                    t.track, t.tr_name, t.tr_num,
                    stem_label, is_multi_stem,
                    true, idx
                )
                core.insert_separated_item(dest_tr, t.pos, t.len, out_path)
                created_items = created_items + 1
                results_log[#results_log + 1] = string.format(
                    "[%d/%d] %s -> %s",
                    idx, #targets, stem_label, core.basename(out_path)
                )
            end

            if effective_mute then
                core.safe_mute_item(t.item)
            end
        end

        core.build_peaks()
    end, debug.traceback)

    -- 无论成功或失败都必须执行的资源与状态清理
    if tmp_track_holder.track and R.ValidatePtr(tmp_track_holder.track, "MediaTrack*") then
        pcall(R.DeleteTrack, tmp_track_holder.track)
        tmp_track_holder.track = nil
    end
    core.cleanup_temp_files()
    core.cleanup_glue_artifacts(glue_records)
    core.restore_selection_state(saved_state)

    R.PreventUIRefresh(-1)
    R.UpdateArrange()
    R.TrackList_AdjustWindows(false)
    R.Undo_EndBlock(UNDO_TITLE, -1)

    if not ok then
        R.ShowMessageBox("UVR 分离处理失败：\n\n" .. tostring(err), "UVR 音频分离失败", 0)
        return
    end

    local summary = {
        string.format("UVR 分离完成 | 模型：%s | 新建 Item：%d 个", tostring(used_model), created_items),
        "输出目录：" .. output_dir,
    }
    if skipped_midi > 0 then
        summary[#summary + 1] = string.format("已跳过 %d 个 MIDI Item", skipped_midi)
    end
    for _, line in ipairs(results_log) do
        summary[#summary + 1] = "  " .. line
    end
    R.ShowConsoleMsg(table.concat(summary, "\n") .. "\n\n")
end

main()
