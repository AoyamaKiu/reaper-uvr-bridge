--[[
    REAPER - UVR5 桥接共享核心模块  (lib/uvr_bridge_core.lua)

    供 REAPER_UVR_Separate.lua 与 REAPER_UVR_Panel.lua 相对加载复用：
    - 纯 Lua JSON 编解码（完整支持 UTF-8 中文路径、反斜杠与 \uXXXX 代理对）
    - 基于 curl.exe --noproxy "*" 与 UTF-8 临时文件的 HTTP GET/POST 封装
    - server.json 服务发现与 /health (含 api_version >= 2.1) 兼容性检测
    - REAPER 工程目录解析、临时静音轨 Glue (40362) 提取、原轨下方建轨插回与资源清理
]]--

local R = reaper

local M = {
    SERVICE_NAME      = "reaper-uvr-bridge",
    MIN_API_VERSION   = "2.1",
    active_temp_files = {},
}

-- ============================================================ 纯 Lua JSON 编解码
local json = {}

local function utf8_from_codepoint(cp)
    if cp <= 0x7F then
        return string.char(cp)
    elseif cp <= 0x7FF then
        return string.char(
            0xC0 + math.floor(cp / 64),
            0x80 + (cp % 64)
        )
    elseif cp <= 0xFFFF then
        return string.char(
            0xE0 + math.floor(cp / 4096),
            0x80 + (math.floor(cp / 64) % 64),
            0x80 + (cp % 64)
        )
    elseif cp <= 0x10FFFF then
        return string.char(
            0xF0 + math.floor(cp / 262144),
            0x80 + (math.floor(cp / 4096) % 64),
            0x80 + (math.floor(cp / 64) % 64),
            0x80 + (cp % 64)
        )
    end
    error("无效的 Unicode 码点: " .. tostring(cp))
end

local ENCODE_ESCAPE_MAP = {
    ['"']  = '\\"',
    ['\\'] = '\\\\',
    ['\b'] = '\\b',
    ['\f'] = '\\f',
    ['\n'] = '\\n',
    ['\r'] = '\\r',
    ['\t'] = '\\t',
}

local function encode_string(s)
    local out = { '"' }
    local i = 1
    local len = #s
    while i <= len do
        local b = s:byte(i)
        local ch = s:sub(i, i)
        if ENCODE_ESCAPE_MAP[ch] then
            out[#out + 1] = ENCODE_ESCAPE_MAP[ch]
            i = i + 1
        elseif b < 0x20 then
            out[#out + 1] = string.format("\\u%04x", b)
            i = i + 1
        elseif b == 0x7F then
            out[#out + 1] = ch
            i = i + 1
        else
            local j = s:find('["\\%c]', i)
            if not j then
                out[#out + 1] = s:sub(i)
                break
            else
                if j > i then
                    out[#out + 1] = s:sub(i, j - 1)
                end
                i = j
            end
        end
    end
    out[#out + 1] = '"'
    return table.concat(out)
end

local function is_json_array(tbl)
    local max_idx = 0
    local count = 0
    for k, _ in pairs(tbl) do
        if type(k) ~= "number" or k < 1 or k % 1 ~= 0 then
            return false, 0
        end
        if k > max_idx then max_idx = k end
        count = count + 1
    end
    if count == 0 then
        return false, 0
    end
    return max_idx == count, max_idx
end

local function encode_value(val, seen)
    local t = type(val)
    if val == nil then
        return "null"
    elseif t == "boolean" then
        return val and "true" or "false"
    elseif t == "number" then
        if val ~= val or val == math.huge or val == -math.huge then
            error("JSON 不支持 NaN 或 Infinity")
        end
        return tostring(val)
    elseif t == "string" then
        return encode_string(val)
    elseif t == "table" then
        if seen[val] then
            error("JSON 编码检测到循环引用")
        end
        seen[val] = true
        local is_arr, arr_len = is_json_array(val)
        local parts = {}
        if is_arr then
            for i = 1, arr_len do
                parts[#parts + 1] = encode_value(val[i], seen)
            end
            seen[val] = nil
            return "[" .. table.concat(parts, ",") .. "]"
        else
            for k, v in pairs(val) do
                if type(k) ~= "string" then
                    seen[val] = nil
                    error("JSON 对象键必须为字符串，当前类型: " .. type(k))
                end
                if v ~= nil then
                    parts[#parts + 1] = encode_string(k) .. ":" .. encode_value(v, seen)
                end
            end
            seen[val] = nil
            return "{" .. table.concat(parts, ",") .. "}"
        end
    else
        error("JSON 不支持编码类型: " .. t)
    end
end

function json.encode(val)
    return encode_value(val, {})
end

local DECODE_ESCAPE_MAP = {
    ['"']  = '"',
    ['\\'] = '\\',
    ['/']  = '/',
    ['b']  = '\b',
    ['f']  = '\f',
    ['n']  = '\n',
    ['r']  = '\r',
    ['t']  = '\t',
}

function json.decode(str)
    if type(str) ~= "string" then
        return nil, "JSON 输入必须为字符串"
    end
    if str:sub(1, 3) == "\239\187\191" then
        str = str:sub(4)
    end

    local pos = 1
    local len = #str

    local function skip_ws()
        local next_pos = str:find("[^ \t\r\n]", pos)
        pos = next_pos or (len + 1)
    end

    local function parse_error(msg)
        error(string.format("JSON 解析错误 (位置 %d): %s", pos, msg), 0)
    end

    local parse_value

    local function parse_hex4(idx)
        local hex = str:sub(idx, idx + 3)
        if #hex < 4 or not hex:match("^[0-9a-fA-F]+$") then
            parse_error("非法的 \\uXXXX 转义")
        end
        return tonumber(hex, 16)
    end

    local function parse_string()
        pos = pos + 1
        local chunks = {}
        while pos <= len do
            local j, _, ch = str:find('(["\\%c])', pos)
            if not j then
                parse_error("字符串未闭合")
            end
            if j > pos then
                chunks[#chunks + 1] = str:sub(pos, j - 1)
            end
            local b = ch:byte(1)
            if b < 0x20 then
                parse_error("字符串包含未转义控制字符")
            elseif b == 0x7F then
                chunks[#chunks + 1] = ch
                pos = j + 1
            elseif ch == '"' then
                pos = j + 1
                return table.concat(chunks)
            else
                local esc = str:sub(j + 1, j + 1)
                if esc == "" then
                    parse_error("字符串转义不完整")
                end
                if DECODE_ESCAPE_MAP[esc] then
                    chunks[#chunks + 1] = DECODE_ESCAPE_MAP[esc]
                    pos = j + 2
                elseif esc == "u" then
                    local cp = parse_hex4(j + 2)
                    pos = j + 6
                    if cp >= 0xD800 and cp <= 0xDBFF then
                        if str:sub(pos, pos + 1) == "\\u" then
                            local cp2 = parse_hex4(pos + 2)
                            if cp2 >= 0xDC00 and cp2 <= 0xDFFF then
                                cp = 0x10000 + (cp - 0xD800) * 0x400 + (cp2 - 0xDC00)
                                pos = pos + 6
                            else
                                parse_error("非法的 UTF-16 低代理项")
                            end
                        else
                            parse_error("孤立的 UTF-16 高代理项")
                        end
                    elseif cp >= 0xDC00 and cp <= 0xDFFF then
                        parse_error("孤立的 UTF-16 低代理项")
                    end
                    chunks[#chunks + 1] = utf8_from_codepoint(cp)
                else
                    parse_error("未知的转义字符 \\" .. esc)
                end
            end
        end
        parse_error("字符串未闭合")
    end

    local function parse_number()
        local num_str = str:match("^%-?%d+%.?%d*[eE]?[+-]?%d*", pos)
        if not num_str then
            parse_error("非法数字")
        end
        local valid = num_str:match("^%-?0$")
            or num_str:match("^%-?[1-9]%d*$")
            or num_str:match("^%-?0%.%d+$")
            or num_str:match("^%-?[1-9]%d*%.%d+$")
            or num_str:match("^%-?0[eE][+-]?%d+$")
            or num_str:match("^%-?[1-9]%d*[eE][+-]?%d+$")
            or num_str:match("^%-?0%.%d+[eE][+-]?%d+$")
            or num_str:match("^%-?[1-9]%d*%.%d+[eE][+-]?%d+$")
        if not valid then
            parse_error("非法数字格式: " .. num_str)
        end
        local n = tonumber(num_str)
        if not n then
            parse_error("数字转换失败: " .. num_str)
        end
        pos = pos + #num_str
        return n
    end

    local function parse_array()
        pos = pos + 1
        skip_ws()
        local arr = {}
        if str:sub(pos, pos) == "]" then
            pos = pos + 1
            return arr
        end
        local idx = 1
        while true do
            arr[idx] = parse_value()
            idx = idx + 1
            skip_ws()
            local ch = str:sub(pos, pos)
            if ch == "]" then
                pos = pos + 1
                return arr
            elseif ch == "," then
                pos = pos + 1
                skip_ws()
            else
                parse_error("数组期望 ',' 或 ']'")
            end
        end
    end

    local function parse_object()
        pos = pos + 1
        skip_ws()
        local obj = {}
        if str:sub(pos, pos) == "}" then
            pos = pos + 1
            return obj
        end
        while true do
            if str:sub(pos, pos) ~= '"' then
                parse_error("对象期望字符串键")
            end
            local key = parse_string()
            skip_ws()
            if str:sub(pos, pos) ~= ":" then
                parse_error("对象键后期望 ':'")
            end
            pos = pos + 1
            local val = parse_value()
            obj[key] = val
            skip_ws()
            local ch = str:sub(pos, pos)
            if ch == "}" then
                pos = pos + 1
                return obj
            elseif ch == "," then
                pos = pos + 1
                skip_ws()
            else
                parse_error("对象期望 ',' 或 '}'")
            end
        end
    end

    parse_value = function()
        skip_ws()
        if pos > len then
            parse_error("意外的输入结束")
        end
        local ch = str:sub(pos, pos)
        if ch == '"' then
            return parse_string()
        elseif ch == "{" then
            return parse_object()
        elseif ch == "[" then
            return parse_array()
        elseif ch == "t" then
            if str:sub(pos, pos + 3) == "true" then
                pos = pos + 4
                return true
            end
            parse_error("非法关键字")
        elseif ch == "f" then
            if str:sub(pos, pos + 4) == "false" then
                pos = pos + 5
                return false
            end
            parse_error("非法关键字")
        elseif ch == "n" then
            if str:sub(pos, pos + 3) == "null" then
                pos = pos + 4
                return nil
            end
            parse_error("非法关键字")
        elseif ch == "-" or (ch >= "0" and ch <= "9") then
            return parse_number()
        else
            parse_error("意外字符 '" .. ch .. "'")
        end
    end

    local ok, res = pcall(function()
        local v = parse_value()
        skip_ws()
        if pos <= len then
            parse_error("JSON 末尾存在多余内容")
        end
        return v
    end)

    if not ok then
        return nil, res
    end
    return res, nil
end

M.json        = json
M.json_encode = json.encode
M.json_decode = json.decode

-- ============================================================ 文件与路径工具
function M.read_text_file(path)
    local f, err = io.open(path, "rb")
    if not f then return nil, err end
    local content = f:read("*a")
    f:close()
    return content, nil
end

function M.write_binary_file(path, data)
    local f, err = io.open(path, "wb")
    if not f then return false, err end
    local ok, werr = f:write(data)
    f:close()
    if not ok then return false, werr end
    return true, nil
end

function M.join_path(a, b)
    a = (a or ""):gsub("[\\/]+$", "")
    b = (b or ""):gsub("^[\\/]+", "")
    if a == "" then return b end
    if b == "" then return a end
    return a .. "\\" .. b
end

function M.norm_path(p)
    if not p then return "" end
    return (p:gsub("/", "\\"):lower())
end

function M.basename(p)
    if not p then return "" end
    return p:match("([^\\/]+)$") or p
end

function M.dirname(p)
    if not p or p == "" then return "" end
    local d = p:match("^(.*)[\\/][^\\/]+$")
    return d or ""
end

function M.is_abs_path(p)
    if not p or p == "" then return false end
    return p:match("^[A-Za-z]:[\\/]") ~= nil or p:match("^\\\\") ~= nil
end

function M.resolve_project_dir()
    local media_path = R.GetProjectPath("") or ""
    media_path = media_path:gsub("[\\/]+$", "")

    local _, proj_file = R.EnumProjects(-1, "")
    local proj_file_dir = M.dirname(proj_file or "")

    if M.is_abs_path(media_path) then
        return media_path
    end
    if media_path ~= "" and M.is_abs_path(proj_file_dir) then
        return M.join_path(proj_file_dir, media_path)
    end
    if M.is_abs_path(proj_file_dir) then
        return proj_file_dir
    end
    return ""
end

function M.safe_remove_file(p)
    if p and p ~= "" then
        pcall(os.remove, p)
    end
end

local rng_seeded = false
function M.make_temp_json_path(fallback_dir)
    if not rng_seeded then
        local seed = os.time() + math.floor((R.time_precise and R.time_precise() or 0) * 1000000)
        math.randomseed(seed)
        rng_seeded = true
    end
    local temp_dir = os.getenv("TEMP") or os.getenv("TMP") or fallback_dir or "."
    local fname = string.format("reaper_uvr_req_%d_%06d.json", os.time(), math.random(0, 999999))
    return M.join_path(temp_dir, fname)
end

function M.cleanup_temp_files()
    for p, _ in pairs(M.active_temp_files) do
        M.safe_remove_file(p)
        M.active_temp_files[p] = nil
    end
end

function M.format_duration(sec)
    sec = math.max(0, sec or 0)
    local mins = math.floor(sec / 60)
    local rem = sec - mins * 60
    return string.format("%02d:%04.1f", mins, rem)
end

-- ============================================================ HTTP / curl 通信与服务发现
function M.exec_curl(cmd, timeout_ms)
    local raw = R.ExecProcess(cmd, timeout_ms)
    if not raw or raw == "" then
        return false, nil, "", "调用 curl.exe 失败或等待超时（ExecProcess 返回空）"
    end

    local code_str, body = raw:match("^(%-?%d+)\r?\n(.*)$")
    if not code_str then
        local only_code = raw:match("^(%-?%d+)$")
        if only_code then
            code_str = only_code
            body = ""
        else
            return false, nil, raw, "无法解析 curl.exe 返回格式"
        end
    end

    local exit_code = tonumber(code_str)
    return exit_code == 0, exit_code, body or "", nil
end

function M.load_server_endpoint()
    local local_app_data = os.getenv("LOCALAPPDATA")
    if not local_app_data or local_app_data == "" then
        return nil, "无法读取环境变量 LOCALAPPDATA。"
    end
    local status_path = M.join_path(M.join_path(local_app_data, "reaper_uvr_bridge"), "server.json")
    local raw, rerr = M.read_text_file(status_path)
    if not raw then
        return nil, string.format("未找到服务状态文件 (%s)", tostring(rerr or "文件不存在"))
    end
    local info, jerr = json.decode(raw)
    if type(info) ~= "table" then
        return nil, string.format("server.json 解析失败 (%s)", tostring(jerr or "格式无效"))
    end
    if type(info.host) ~= "string" or info.host == "" or type(info.port) ~= "number" or info.port <= 0 then
        return nil, "server.json 缺少有效的 host/port 字段"
    end
    return {
        host = info.host,
        port = math.floor(info.port),
        default_model = info.default_model or "",
    }, nil
end

function M.parse_http_json_response(ok, exit_code, resp_body, exec_err)
    if not ok then
        return nil, string.format("HTTP 请求失败 (curl 退出码 %s): %s",
            tostring(exit_code), tostring(exec_err or resp_body))
    end
    local resp, jerr = json.decode(resp_body)
    if type(resp) ~= "table" then
        return nil, string.format("服务端返回非 JSON 响应: %s (%s)",
            tostring(jerr), tostring(resp_body):sub(1, 200))
    end
    if resp.detail ~= nil then
        local detail_str = (type(resp.detail) == "table") and json.encode(resp.detail) or tostring(resp.detail)
        return nil, detail_str
    end
    return resp, nil
end

function M.http_get_json(host, port, path, timeout_sec)
    local tsec = timeout_sec or 3
    local url = string.format("http://%s:%d%s", host, port, path)
    local cmd = string.format('curl.exe -s --noproxy "*" --connect-timeout 1 --max-time %d "%s"', tsec, url)
    local ok, exit_code, body, exec_err = M.exec_curl(cmd, tsec * 1000 + 1000)
    return M.parse_http_json_response(ok, exit_code, body, exec_err)
end

function M.http_post_json(host, port, path, payload_tbl, timeout_sec, fallback_dir)
    local tsec = timeout_sec or 10
    local url = string.format("http://%s:%d%s", host, port, path)
    local cmd
    local temp_json_path = nil

    if payload_tbl ~= nil then
        local body_json = json.encode(payload_tbl)
        temp_json_path = M.make_temp_json_path(fallback_dir)
        local wok, werr = M.write_binary_file(temp_json_path, body_json)
        if not wok then
            return nil, "写入临时请求 JSON 失败: " .. tostring(werr)
        end
        M.active_temp_files[temp_json_path] = true
        cmd = string.format(
            'curl.exe -s --noproxy "*" -X POST -H "Content-Type: application/json" --data-binary "@%s" --connect-timeout 1 --max-time %d "%s"',
            temp_json_path, tsec, url
        )
    else
        cmd = string.format(
            'curl.exe -s --noproxy "*" -X POST --connect-timeout 1 --max-time %d "%s"',
            tsec, url
        )
    end

    local ok, exit_code, body, exec_err = M.exec_curl(cmd, tsec * 1000 + 1500)

    if temp_json_path then
        M.safe_remove_file(temp_json_path)
        M.active_temp_files[temp_json_path] = nil
    end

    return M.parse_http_json_response(ok, exit_code, body, exec_err)
end

function M.is_api_version_compatible(ver_str, min_ver_str)
    if type(ver_str) ~= "string" or ver_str == "" then
        return false
    end
    local min_ver = min_ver_str or M.MIN_API_VERSION
    local v_maj, v_min = ver_str:match("^(%d+)%.(%d+)")
    local m_maj, m_min = min_ver:match("^(%d+)%.(%d+)")
    v_maj = tonumber(v_maj)
    v_min = tonumber(v_min)
    m_maj = tonumber(m_maj) or 2
    m_min = tonumber(m_min) or 1
    if not v_maj or not v_min then
        return false
    end
    return (v_maj > m_maj) or (v_maj == m_maj and v_min >= m_min)
end

-- 返回值：ok, err_msg, health_resp, version_outdated
function M.check_health(host, port)
    local resp, err = M.http_get_json(host, port, "/health", 2)
    if not resp then
        return false, string.format("无法连接本地推理服务 http://%s:%d/health（%s）",
            tostring(host), tonumber(port) or 0, tostring(err)), nil, false
    end
    if resp.service ~= M.SERVICE_NAME or resp.status ~= "ok" then
        return false, string.format("端口 %d 上的服务标识不匹配（service=%s, status=%s）",
            tonumber(port) or 0, tostring(resp.service), tostring(resp.status)), resp, false
    end
    if not M.is_api_version_compatible(resp.api_version, M.MIN_API_VERSION) then
        local ver_disp = (resp.api_version and resp.api_version ~= "") and tostring(resp.api_version) or "未提供"
        local msg = string.format(
            "服务端版本过旧（当前 api_version=%s，需要 >= %s），请关闭旧服务窗口后重新运行 start_server.bat。",
            ver_disp, M.MIN_API_VERSION
        )
        return false, msg, resp, true
    end
    return true, nil, resp, false
end

-- ============================================================ REAPER 轨道与 Item 操作
function M.save_selection_state()
    local items = {}
    for i = 0, R.CountSelectedMediaItems(0) - 1 do
        items[#items + 1] = R.GetSelectedMediaItem(0, i)
    end
    local tracks = {}
    for i = 0, R.CountSelectedTracks(0) - 1 do
        tracks[#tracks + 1] = R.GetSelectedTrack(0, i)
    end
    return {
        items  = items,
        tracks = tracks,
        cursor = R.GetCursorPosition(),
    }
end

function M.restore_selection_state(state)
    if not state then return end
    R.SelectAllMediaItems(0, false)
    for _, item in ipairs(state.items) do
        if R.ValidatePtr(item, "MediaItem*") then
            R.SetMediaItemSelected(item, true)
        end
    end
    for i = 0, R.CountTracks(0) - 1 do
        local tr = R.GetTrack(0, i)
        if tr then R.SetTrackSelected(tr, false) end
    end
    for _, tr in ipairs(state.tracks) do
        if R.ValidatePtr(tr, "MediaTrack*") then
            R.SetTrackSelected(tr, true)
        end
    end
    if state.cursor then
        R.SetEditCurPos(state.cursor, false, false)
    end
end

function M.file_exists(path)
    if type(path) ~= "string" or path == "" then
        return false
    end
    local f = io.open(path, "rb")
    if not f then return false end
    f:close()
    return true
end

function M.resolve_take_source_file(take)
    if not take then return nil, false end
    local src = R.GetMediaItemTake_Source(take)
    if not src then return nil, false end

    local st1 = R.GetMediaSourceType(src, "")
    local is_section = (st1 == "SECTION")
    local cur = src
    local file_path = ""

    for _ = 1, 8 do
        local p = R.GetMediaSourceFileName(cur, "")
        if p and p ~= "" then
            file_path = p
            break
        end
        local parent = R.GetMediaSourceParent(cur)
        if not parent or parent == cur then
            break
        end
        cur = parent
        is_section = true
    end

    if file_path ~= "" then
        return file_path, is_section
    end
    return nil, is_section
end

function M.get_active_source_path(item)
    local take = R.GetActiveTake(item)
    if not take then return nil end
    local file_path = M.resolve_take_source_file(take)
    return file_path
end

function M.get_selection_audio_stats()
    local stats = {
        audio_count = 0,
        midi_count = 0,
        total_dur = 0.0,
        unique_source_count = 0,
        missing_source_count = 0,
    }
    local seen_keys = {}
    for i = 0, R.CountSelectedMediaItems(0) - 1 do
        local item = R.GetSelectedMediaItem(0, i)
        local take = item and R.GetActiveTake(item)
        if take and R.TakeIsMIDI(take) then
            stats.midi_count = stats.midi_count + 1
        elseif item and take then
            stats.audio_count = stats.audio_count + 1
            stats.total_dur = stats.total_dur + (R.GetMediaItemInfo_Value(item, "D_LENGTH") or 0)
            local src_path = M.get_active_source_path(item)
            if src_path and src_path ~= "" and M.file_exists(src_path) then
                local key = M.norm_path(src_path):lower()
                if not seen_keys[key] then
                    seen_keys[key] = true
                    stats.unique_source_count = stats.unique_source_count + 1
                end
            else
                stats.missing_source_count = stats.missing_source_count + 1
            end
        end
    end
    return stats
end

function M.collect_selected_audio_targets()
    local sel_count = R.CountSelectedMediaItems(0)
    local targets = {}
    local skipped_midi = 0
    for i = 0, sel_count - 1 do
        local item = R.GetSelectedMediaItem(0, i)
        local take = item and R.GetActiveTake(item)
        if take and R.TakeIsMIDI(take) then
            skipped_midi = skipped_midi + 1
        elseif item and take then
            local tr = R.GetMediaItem_Track(item)
            local _, tr_name = R.GetSetMediaTrackInfo_String(tr, "P_NAME", "", false)
            local tr_num = math.floor(R.GetMediaTrackInfo_Value(tr, "IP_TRACKNUMBER"))
            targets[#targets + 1] = {
                item     = item,
                track    = tr,
                tr_name  = tr_name or "",
                tr_num   = tr_num,
                pos      = R.GetMediaItemInfo_Value(item, "D_POSITION"),
                len      = R.GetMediaItemInfo_Value(item, "D_LENGTH"),
                orig_src = M.get_active_source_path(item) or "",
            }
        end
    end
    return targets, skipped_midi
end

function M.group_targets_by_source(targets)
    local groups = {}
    local group_by_key = {}

    for i, t in ipairs(targets or {}) do
        local tr_name = t.tr_name or ""
        local tr_num = t.tr_num or 0

        if not t.orig_src or t.orig_src == "" or not M.file_exists(t.orig_src) then
            return nil, string.format(
                "第 %d 个目标 Item 无法处理：轨道 [%s] 第 %s 轨上的 Item 源文件缺失或离线（路径：%s）。\n请恢复该源文件后再运行。",
                i, tr_name ~= "" and tr_name or string.format("Track %d", tr_num),
                tostring(tr_num), tostring(t.orig_src or "（空）")
            )
        end
        if not R.ValidatePtr(t.item, "MediaItem*") then
            return nil, string.format(
                "第 %d 个目标 Item 指针失效（轨道 [%s]），请重新选择后再运行。",
                i, tr_name
            )
        end

        local ok_chunk, chunk = R.GetItemStateChunk(t.item, "", false)
        if not ok_chunk or not chunk or chunk == "" then
            return nil, string.format(
                "第 %d 个目标 Item 无法读取状态块 (GetItemStateChunk 失败，轨道 [%s])。",
                i, tr_name
            )
        end

        local active_take = R.GetActiveTake(t.item)
        local snap = {
            item             = t.item,
            track            = t.track,
            tr_name          = tr_name,
            tr_num           = tr_num,
            pos              = t.pos,
            len              = t.len,
            orig_src         = t.orig_src,
            chunk            = chunk,
            orig_startoffs   = active_take and R.GetMediaItemTakeInfo_Value(active_take, "D_STARTOFFS") or nil,
            orig_playrate    = active_take and R.GetMediaItemTakeInfo_Value(active_take, "D_PLAYRATE") or nil,
            orig_pitch       = active_take and R.GetMediaItemTakeInfo_Value(active_take, "D_PITCH") or nil,
            orig_ppitch      = active_take and R.GetMediaItemTakeInfo_Value(active_take, "B_PPITCH") or nil,
            orig_take_vol    = active_take and R.GetMediaItemTakeInfo_Value(active_take, "D_VOL") or nil,
            orig_take_pan    = active_take and R.GetMediaItemTakeInfo_Value(active_take, "D_PAN") or nil,
        }

        local key = M.norm_path(t.orig_src):lower()
        local grp = group_by_key[key]
        if not grp then
            grp = {
                source_key   = key,
                source_path  = t.orig_src,
                items        = {},
                job_id       = nil,
                output_files = nil,
                cache_hit    = false,
            }
            group_by_key[key] = grp
            groups[#groups + 1] = grp
        end
        grp.items[#grp.items + 1] = snap
    end

    return groups, nil
end

function M.clone_item_with_new_source(dest_tr, target, out_path)
    local new_item = R.AddMediaItemToTrack(dest_tr)
    if not new_item then
        error("在目标轨道创建克隆 Item 失败")
    end
    if not R.SetItemStateChunk(new_item, target.chunk, false) then
        error("克隆原 Item 状态块失败 (SetItemStateChunk)")
    end

    R.SetMediaItemInfo_Value(new_item, "C_LOCK", 0)
    R.SetMediaItemInfo_Value(new_item, "B_MUTE", 0)

    -- 仅保留当前激活 Take（Crop to active take in items）
    if R.CountTakes(new_item) > 1 then
        R.SelectAllMediaItems(0, false)
        R.SetMediaItemSelected(new_item, true)
        R.Main_OnCommand(40131, 0)
    end

    local new_take = R.GetActiveTake(new_item)
    if not new_take then
        error("克隆 Item 后未找到激活 Take")
    end
    local cur_src = R.GetMediaItemTake_Source(new_take)
    local st1, _ = cur_src and R.GetMediaSourceType(cur_src, "") or nil
    local stype = (st1 and st1 ~= "") and st1 or ""

    local replaced = false

    if stype == "SECTION" then
        -- 分支 A：SECTION 源（反转 / Section 裁剪），按 REAPER RPP 块语法替换嵌套内层 <SOURCE ...> 块
        local ext = (out_path:match("%.([%w]+)$") or ""):lower()
        local src_type_map = {
            wav  = "WAVE",
            flac = "FLAC",
            mp3  = "MP3",
            ogg  = "VORBIS",
        }
        local src_type = src_type_map[ext] or "WAVE"

        local ok_chunk, cropped_chunk = R.GetItemStateChunk(new_item, "", false)
        if ok_chunk and cropped_chunk and cropped_chunk ~= "" then
            local sec_pos = cropped_chunk:find("<SOURCE SECTION", 1, true)
            if sec_pos then
                local inner_start = cropped_chunk:find("<SOURCE ", sec_pos + #"<SOURCE SECTION", true)
                if inner_start then
                    -- 从 inner_start 起逐行匹配嵌套块深度，直到闭合该内层 <SOURCE ...> 的单独 '>' 行
                    local depth = 0
                    local pos = inner_start
                    local inner_end = nil
                    local chunk_len = #cropped_chunk
                    while pos <= chunk_len do
                        local nl = cropped_chunk:find("\n", pos, true)
                        local line_end = nl or chunk_len
                        local line = cropped_chunk:sub(pos, line_end):gsub("\r?\n$", "")
                        local trimmed = line:match("^%s*(.-)%s*$")
                        if trimmed:sub(1, 1) == "<" then
                            depth = depth + 1
                        elseif trimmed == ">" then
                            depth = depth - 1
                            if depth == 0 then
                                inner_end = line_end
                                break
                            end
                        end
                        if not nl then break end
                        pos = nl + 1
                    end

                    if inner_end then
                        local new_block = string.format('<SOURCE %s\nFILE "%s"\n>\n', src_type, out_path)
                        local patched_chunk = cropped_chunk:sub(1, inner_start - 1)
                            .. new_block
                            .. cropped_chunk:sub(inner_end + 1)
                        if R.SetItemStateChunk(new_item, patched_chunk, false) then
                            replaced = true
                            -- SetItemStateChunk 会重建 Take 指针，必须重新获取
                            new_take = R.GetActiveTake(new_item)
                        end
                    end
                end
            end
        end
    end

    if not replaced then
        -- 分支 B：普通音频/视频源，或分支 A 回退
        local new_src = R.PCM_Source_CreateFromFile(out_path)
        if not new_src then
            error("无法加载分离输出音频文件: " .. tostring(out_path))
        end
        if not R.SetMediaItemTake_Source(new_take, new_src) then
            if R.PCM_Source_Destroy then
                R.PCM_Source_Destroy(new_src)
            end
            error("绑定输出音频源到 Take 失败: " .. tostring(out_path))
        end

        -- 双保险回写 Take 快照属性（防止视频换音频等场景重置参数）
        if target.orig_startoffs ~= nil then
            R.SetMediaItemTakeInfo_Value(new_take, "D_STARTOFFS", target.orig_startoffs)
        end
        if target.orig_playrate ~= nil then
            R.SetMediaItemTakeInfo_Value(new_take, "D_PLAYRATE", target.orig_playrate)
        end
        if target.orig_pitch ~= nil then
            R.SetMediaItemTakeInfo_Value(new_take, "D_PITCH", target.orig_pitch)
        end
        if target.orig_ppitch ~= nil then
            R.SetMediaItemTakeInfo_Value(new_take, "B_PPITCH", target.orig_ppitch)
        end
        if target.orig_take_vol ~= nil then
            R.SetMediaItemTakeInfo_Value(new_take, "D_VOL", target.orig_take_vol)
        end
        if target.orig_take_pan ~= nil then
            R.SetMediaItemTakeInfo_Value(new_take, "D_PAN", target.orig_take_pan)
        end
    end

    if new_take then
        R.GetSetMediaItemTakeInfo_String(new_take, "P_NAME", M.basename(out_path), true)
    end
    R.UpdateItemInProject(new_item)
    return new_item
end

function M.extract_item_via_glue(orig_item, tmp_track_holder)
    if not R.ValidatePtr(orig_item, "MediaItem*") then
        error("原 Item 指针已失效")
    end

    local ok_chunk, chunk = R.GetItemStateChunk(orig_item, "", false)
    if not ok_chunk or not chunk or chunk == "" then
        error("无法读取原 Item 的状态块 (GetItemStateChunk)")
    end

    local tmp_idx = R.CountTracks(0)
    R.InsertTrackAtIndex(tmp_idx, false)
    local tmp_tr = R.GetTrack(0, tmp_idx)
    if not tmp_tr then
        error("创建临时 Glue 轨道失败")
    end
    tmp_track_holder.track = tmp_tr

    R.SetMediaTrackInfo_Value(tmp_tr, "B_MUTE", 1)
    R.GetSetMediaTrackInfo_String(tmp_tr, "P_NAME", "__UVR_TMP_GLUE__", true)

    local tmp_item = R.AddMediaItemToTrack(tmp_tr)
    if not tmp_item then
        error("在临时轨道上创建 Item 失败")
    end
    if not R.SetItemStateChunk(tmp_item, chunk, false) then
        error("复制 Item 状态到临时轨道失败")
    end
    R.SetMediaItemInfo_Value(tmp_item, "C_LOCK", 0)

    R.SelectAllMediaItems(0, false)
    R.SetMediaItemSelected(tmp_item, true)
    R.Main_OnCommand(40362, 0) -- Item: Glue items

    local glued_count = R.CountTrackMediaItems(tmp_tr)
    if glued_count < 1 then
        error("Glue (40362) 后临时轨道上未生成有效 Item")
    end

    local glued_item = R.GetTrackMediaItem(tmp_tr, 0)
    local glued_take = glued_item and R.GetActiveTake(glued_item)
    local glued_src  = glued_take and R.GetMediaItemTake_Source(glued_take)
    local glue_wav   = glued_src and R.GetMediaSourceFileName(glued_src, "") or ""

    R.DeleteTrack(tmp_tr)
    tmp_track_holder.track = nil

    if not glue_wav or glue_wav == "" then
        error("Glue 产物缺少有效的音频源文件路径")
    end

    return glue_wav
end

function M.extract_stem_label(out_path, idx, total_count)
    local name = M.basename(out_path)
    local stem = name:match(".*_%(([^%)]+)%)")
    if stem and stem ~= "" then
        return stem
    end
    if total_count > 1 then
        return "Stem " .. tostring(idx)
    end
    return "UVR"
end

function M.get_or_create_uvr_track(dest_cache, insert_offsets, orig_track, orig_name, orig_num, stem_label, is_multi_stem, merge_same_track, item_idx)
    local orig_valid = (orig_track ~= nil) and R.ValidatePtr(orig_track, "MediaTrack*")
    local cur_track_num = orig_valid and math.floor(R.GetMediaTrackInfo_Value(orig_track, "IP_TRACKNUMBER")) or 0
    if cur_track_num < 1 then
        orig_valid = false
    end

    local stem_part = is_multi_stem and stem_label or "__SINGLE__"
    local track_tag = orig_valid and tostring(orig_track) or ("__ORPHAN__" .. tostring(orig_track or orig_num or 0))
    local cache_key
    if merge_same_track ~= false then
        cache_key = track_tag .. "|" .. stem_part
    else
        cache_key = tostring(item_idx or 1) .. "|" .. track_tag .. "|" .. stem_part
    end

    local existing = dest_cache[cache_key]
    if existing and R.ValidatePtr(existing, "MediaTrack*") then
        return existing
    end

    local base_title = (orig_name ~= "") and orig_name or string.format("Track %d", orig_num or 0)
    local new_title
    local insert_idx
    if orig_valid then
        if is_multi_stem then
            new_title = string.format("%s [UVR - %s]", base_title, stem_label)
        else
            new_title = string.format("%s [UVR]", base_title)
        end
        local orig_idx_0 = cur_track_num - 1
        local offset = insert_offsets[orig_track] or 0
        insert_idx = orig_idx_0 + 1 + offset
        insert_offsets[orig_track] = offset + 1
    else
        if is_multi_stem then
            new_title = string.format("[UVR - 恢复 - %s] %s", stem_label, base_title)
        else
            new_title = string.format("[UVR - 恢复] %s", base_title)
        end
        insert_idx = R.CountTracks(0)
    end

    R.InsertTrackAtIndex(insert_idx, true)
    local new_tr = R.GetTrack(0, insert_idx)
    if not new_tr then
        error("插入 UVR 目标轨道失败")
    end
    R.GetSetMediaTrackInfo_String(new_tr, "P_NAME", new_title, true)

    dest_cache[cache_key] = new_tr
    return new_tr
end

function M.safe_mute_item(item)
    if item and R.ValidatePtr(item, "MediaItem*") then
        R.SetMediaItemInfo_Value(item, "B_MUTE", 1)
        return true
    end
    return false
end

function M.insert_separated_item(dest_tr, pos, len, out_path)
    local new_item = R.AddMediaItemToTrack(dest_tr)
    if not new_item then
        error("在目标轨道创建 Item 失败")
    end

    R.SetMediaItemInfo_Value(new_item, "D_POSITION", pos)
    R.SetMediaItemInfo_Value(new_item, "D_LENGTH", len)
    R.SetMediaItemInfo_Value(new_item, "D_FADEINLEN", 0)
    R.SetMediaItemInfo_Value(new_item, "D_FADEOUTLEN", 0)

    local new_take = R.AddTakeToMediaItem(new_item)
    if not new_take then
        error("为新 Item 添加 Take 失败")
    end

    local src = R.PCM_Source_CreateFromFile(out_path)
    if not src then
        error("无法加载分离输出音频文件: " .. tostring(out_path))
    end

    if not R.SetMediaItemTake_Source(new_take, src) then
        if R.PCM_Source_Destroy then
            R.PCM_Source_Destroy(src)
        end
        error("绑定输出音频源到 Take 失败: " .. tostring(out_path))
    end

    R.SetMediaItemTakeInfo_Value(new_take, "D_STARTOFFS", 0)
    R.SetMediaItemTakeInfo_Value(new_take, "D_PLAYRATE", 1.0)
    R.GetSetMediaItemTakeInfo_String(new_take, "P_NAME", M.basename(out_path), true)
    R.SetActiveTake(new_take)

    return new_item
end

function M.build_peaks()
    if R.BuildPeaks then
        R.BuildPeaks()
    else
        R.Main_OnCommand(40047, 0) -- Peaks: Build any missing peaks
    end
end

function M.cleanup_glue_artifacts(glue_records)
    if not glue_records then return end
    for _, rec in ipairs(glue_records) do
        local gpath = rec.wav
        local opath = rec.orig_src
        if gpath and gpath ~= "" and M.norm_path(gpath) ~= M.norm_path(opath) then
            M.safe_remove_file(gpath)
            M.safe_remove_file(gpath .. ".reapeaks")
        end
    end
end

return M
