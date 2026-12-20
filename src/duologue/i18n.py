"""Lightweight zero-dependency Simplified Chinese / English localization for Duologue."""
import locale

LANGS = ('zh', 'en')
DEFAULT_LANG = 'zh'


def detect_os_lang() -> str:
    """Return 'zh' on Chinese OS locales and 'en' on non-Chinese locales."""
    try:
        loc = (locale.getlocale()[0] or '').lower()
    except Exception:
        loc = ''
    return 'zh' if (not loc or loc.startswith(('zh', 'chinese'))) else 'en'


VOICE_LABELS_EN = {
    'auto': ('Auto Clone My Voice', 'Gemini mirrors your live timbre, rhythm, and pitch with zero recording'),
    'Erinome': ('Female · Clear & Precise', 'Crisp articulation, steady and professional, locked female timbre'),
    'Kore': ('Female · Executive Crisp', 'Firm, direct business cadence for pitches and negotiations'),
    'Sulafat': ('Female · Warm & Friendly', 'Warm and natural tone for everyday calls'),
    'Gacrux': ('Female · Mature Authority', 'Grounded, confident voice for client meetings'),
    'Aoede': ('Female · Light & Natural', 'Relaxed, conversational delivery'),
    'Algieba': ('Male · Steady Business', 'Warm, grounded male voice for advisory calls'),
    'Iapetus': ('Male · Crisp & Technical', 'Clear, fast delivery for product and engineering calls'),
    'Achird': ('Male · Friendly Natural', 'Approachable tone for team collaboration'),
}

ENGINE_LABELS_EN = {
    'fast': ('Fast S2S', 'Simultaneous speech-to-speech (~1.9s TTFA) for rapid back-and-forth'),
    'smart': ('High-Precision', 'Dedicated ASR + LLM cleanup + streaming TTS for exact terms & zero fillers'),
}

ISSUE_LABELS_EN = {
    '数字': 'Numbers',
    '币种': 'Currency',
    '百分比': 'Percent',
    '否定': 'Negation',
}

_STRINGS: dict[str, tuple[str, str]] = {
    # Top bar & modes
    'mode_duplex': ('双向同传', 'Two-way'),
    'mode_subtitles': ('只看字幕', 'Subtitles'),
    'btn_guide': ('引导', 'Guide'),
    'tip_guide': ('60 秒快速上手：配置密钥、零驱动试听自己说英语与会议接线', '60-sec Quick Start: API key, zero-cable voice try & meeting setup'),
    'btn_refresh': ('刷新', 'Refresh'),
    'tip_refresh': ('待机时每 3 秒自动检测。点击立即刷新，并检查本机 Gemini 凭据。', 'Auto-scans every 3s while idle. Click to refresh devices and Gemini key now.'),
    'btn_pin': ('置顶', 'Pin'),
    'btn_lang_toggle': ('EN', '中文'),
    'tip_lang_toggle': ('切换为英文界面 (Switch to English)', '切换为简体中文界面 (Switch to Chinese)'),

    # Setup panel
    'lbl_meeting': ('会议应用', 'Meeting'),
    'lbl_mic': ('麦克风', 'Mic'),
    'lbl_cable': ('虚拟线', 'Cable'),
    'lbl_voice': ('译出音色', 'Voice'),
    'lbl_context': ('会议背景', 'Context'),
    'btn_install_mac': ('获取 BlackHole', 'Get BlackHole'),
    'btn_install_win': ('获取 VB-CABLE', 'Get VB-CABLE'),
    'tip_install': ('查看虚拟麦克风安装说明和官方下载入口', 'View virtual microphone setup guide and official download'),
    'btn_clone_voice': ('克隆声线', 'Clone Voice'),
    'tip_clone_voice': ('录制 15 秒本人语音与授权声明，永久克隆专属英文声线（高精精译专用）', 'Record 15s speech + consent phrase to permanently clone your voice (High-Precision mode)'),
    'btn_more_open': ('更多设置 ▾', 'Options ▾'),
    'btn_more_close': ('收起 ▴', 'Hide ▴'),
    'tip_more': ('展开或收起音色、引擎模式、个人声线克隆与会议背景设置', 'Expand or collapse voice, engine mode, personal voice cloning, and meeting context'),
    'ph_context': ('选填：本次会议主题或客户背景（如 TikTok 达人报价、SaaS 续约）', 'Optional: meeting topic or client context (e.g. Q3 pricing, SaaS renewal)'),
    'tip_context': ('会前一句话说明主题、客户或产品背景，显著减少同音专名与语境歧义', 'One-line meeting context improves domain terms, names, and pronoun accuracy'),
    'detecting': ('正在检测…', 'Scanning…'),
    'empty_meeting': ('请打开会议应用，列表会自动更新', 'Open your meeting app; list updates automatically'),
    'empty_mic': ('请连接实体麦克风', 'Connect a physical microphone'),
    'empty_cable': ('未检测到 {cable}', '{cable} not detected'),
    'lost_meeting': ('原会议进程已退出，请重新选择', 'Previous meeting app exited; select again'),
    'lost_device': ('原设备已断开，请重新选择', 'Previous device disconnected; select again'),
    'pick_meeting_mac': ('请选择会议应用或浏览器', 'Select meeting app or browser'),
    'pick_meeting_win': ('请选择会议应用，优先选「正在播放」的进程', 'Select meeting app (prefer one marked Playing)'),

    # Toolbar & status
    'st_idle': ('待机', 'Idle'),
    'st_starting': ('正在连接', 'Connecting'),
    'st_live': ('同传中', 'Live'),
    'st_subtitles': ('字幕中', 'Subtitles'),
    'st_demo': ('样本体验', 'Sample'),
    'st_stopping': ('正在停止', 'Stopping'),
    'st_error': ('出错了', 'Error'),
    'st_check': ('需检查', 'Check'),
    'st_reconnecting': ('重连中', 'Reconnecting'),
    'btn_key': ('设置密钥', 'API Key'),
    'btn_glossary': ('术语库', 'Glossary'),
    'btn_glossary_count': ('术语库 · {count}', 'Glossary · {count}'),
    'btn_glossary_err': ('术语库异常', 'Glossary Error'),
    'zoom_out': ('缩小字幕', 'Smaller text'),
    'zoom_in': ('放大字幕', 'Larger text'),

    # Bottom actions
    'btn_preflight': ('会前检查', 'Preflight'),
    'tip_preflight': ('检查设备和输入电平，或单独确认后试听自己的英文声线', 'Inspect devices, check input levels, or test your English voice'),
    'btn_demo': ('样本体验', 'Sample'),
    'tip_demo': ('由本机播放器播放合成音频并展示字幕，不接入会议', 'Play local synthetic demo audio and captions without joining a meeting'),
    'btn_compact': ('悬浮字幕', 'Overlay'),
    'tip_compact': ('置顶显示最近三句对方字幕，按 Esc 返回主窗口', 'Pin last 3 incoming captions on top (Esc to return)'),
    'btn_interrupt': ('打断译音', 'Interrupt'),
    'tip_interrupt': ('立即清空当前正在播报的英文译音（不静音，可随时继续说）({key})', 'Immediately flush queued/playing English speech without muting ({key})'),
    'btn_mute': ('静音本机译出', 'Mute Out'),
    'btn_unmute': ('恢复本机译出', 'Resume Out'),
    'tip_mute': ('停止发送我的语音并清空译音，不控制会议软件静音。对方字幕继续。', 'Stop translating your mic and clear outgoing audio; does not mute the meeting app.'),
    'btn_start_duplex': ('开始同传', 'Start Two-way'),
    'btn_start_subtitles': ('开始字幕', 'Start Subtitles'),
    'btn_stop': ('停止', 'Stop'),
    'btn_stopping': ('正在停止…', 'Stopping…'),

    # Transcript & overlay
    'tr_me': ('我说普通话 · 对方听英语', 'Me · Mandarin → English'),
    'tr_them': ('对方说英语 · 我看简体中文', 'Remote · English → Chinese'),
    'tr_add_term': ('将选中文字加入术语库…', 'Add selection to glossary…'),
    'empty_them': ('对方说英语   →   我看简体字幕', 'Remote English   →   Chinese Subtitles'),
    'empty_me': ('我说普通话   →   对方听英语', 'My Mandarin   →   English Speech'),
    'sample_banner': ('本机已测合成样本，非实时通话', 'Local synthetic sample (not a live call)'),
    'sample_ear_only': ('仅耳机试听', 'Headphones only'),
    'caption_count': ('{count} 条字幕', '{count} lines'),
    'caption_count_tip': ('最多保留 200 条。关闭窗口、开始新会话或试听样本后清空。', 'Keeps up to 200 lines in memory; cleared on exit, new call, or sample.'),
    'footer_idle': ('字幕仅在本人桌面显示 · 通话音频发送至 Gemini · 不保存录音', 'Local captions only · Live audio goes to Gemini · No recordings saved'),
    'footer_live_no_hotkey': ('全局快捷键不可用，请用窗口按钮 · 不控制会议软件静音', 'Global shortcuts unavailable · Use window buttons · Does not mute meeting app'),
    'footer_live_tail': ('不控制会议软件静音', 'Does not mute meeting app'),
    'hk_mute': ('{key} 静音', '{key} Mute'),
    'hk_interrupt': ('{key} 打断译音', '{key} Interrupt'),
    'mismatch_banner': ('请核对刚译出的{items}，建议口头确认。', 'Double-check {items} in the last line and confirm verbally.'),
    'badge_prefix': ('核对：', 'Check: '),

    # Overlay
    'ov_title': ('Duologue · 会议字幕', 'Duologue · Captions'),
    'ov_incoming': ('对方英语 → 简体中文', 'English → Chinese'),
    'ov_outgoing': ('本机译出：中 → 英', 'Outgoing: ZH → EN'),
    'ov_subtitles_only': ('仅字幕 · 本机不译出', 'Subtitles only'),
    'ov_placeholder': ('等待简体中文译文…', 'Waiting for captions…'),
    'ov_restore': ('回主窗', 'Main'),
    'ov_restore_tip': ('返回主窗口，继续当前会话 (Esc)', 'Return to main window (Esc)'),
    'ov_english': ('英文原文', 'English'),
    'ov_muted': ('已静音', 'Muted'),
    'ov_unmuted': ('未静音', 'Live'),

    # Issues & guides
    'err_scan_mac': ('设备检测失败，正在重试。请检查 Mac 声音设置。', 'Device scan failed, retrying. Check macOS Sound settings.'),
    'err_scan_win': ('设备检测失败，正在重试。请检查 Windows 音频服务。', 'Device scan failed, retrying. Check Windows Audio service.'),
    'err_cable_default_mac': ('请将 Mac 默认播放和系统提示音都改为实体设备，避免其他声音外发。', 'Set macOS default output & alerts to physical headphones, not BlackHole.'),
    'err_cable_default_win': ('虚拟线是默认播放设备。请立即在会议中静音，将默认播放和通信设备改回耳机。', 'VB-CABLE is your default output. Mute in meeting & switch Windows output back to headphones.'),
    'err_cable_unknown': ('无法核实默认播放设备。请先在会议中静音，检查声音设置后刷新。', 'Could not verify default output. Mute in meeting, check sound settings, then refresh.'),
    'err_cable_loop': ('会议正向虚拟线播放。请先在会议中静音，把会议扬声器改为耳机。', 'Meeting app is playing into the virtual cable. Mute in meeting & set its speaker to headphones.'),
    'err_no_key_mac': ('点「设置密钥」，将 Gemini API 密钥存入本机钥匙串。', 'Click "API Key" to save your Gemini API key in macOS Keychain.'),
    'err_no_key_win': ('点「设置密钥」保存 Gemini API 密钥。', 'Click "API Key" to save your Gemini API key in Windows Credential Manager.'),
    'err_no_output_mac': ('请检查 BlackHole 2ch 输入和输出端，或选择「只看字幕」。', 'Check BlackHole 2ch input/output, or switch to Subtitles mode.'),
    'err_no_output_win': ('请在 Windows 声音设置中启用 CABLE Output，或选择「只看字幕」。', 'Enable CABLE Output in Windows Sound settings, or switch to Subtitles mode.'),
    'guide_subtitles': ('会议内请自行静音麦克风，否则对方仍会听到你的原声。', 'Mute yourself in the meeting app so others do not hear your raw mic.'),
    'guide_missing_cable': ('双向同传需安装 {driver}，暂不安装可选「只看字幕」。', 'Two-way mode requires {driver}. Use Subtitles mode to start without a virtual cable.'),
    'guide_duplex': ('会议内：麦克风选 {endpoint} · 扬声器选耳机', 'In meeting app: Mic → {endpoint} · Speaker → Headphones'),
    'guide_mac_perm': ('首次请允许屏幕与系统音频录制，双向模式另需麦克风权限。', 'Grant Screen & System Audio Recording (plus Mic for two-way) on first run.'),
    'guide_browser': ('浏览器按{scope}采集，其他标签页的声音也可能发送至 Gemini。', 'Browsers are captured per {scope}; audio from other tabs may also be sent to Gemini.'),
    'scope_mac': ('应用', 'app'),
    'scope_win': ('进程', 'process'),
    'detail_error_fallback': ('请检查设备和连接后重试', 'Check devices and network, then retry'),
    'detail_idle_empty': ('自动检测中 · 尚未采集音频', 'Auto-scanning · Idle, not capturing'),
    'detail_idle_stopped': ('自动检测中 · 已停止采集音频', 'Auto-scanning · Capture stopped'),
    'warn_out_reconnect': ('英文译音正在重连，请先暂停发言。', 'Outgoing English reconnecting — pause speaking briefly.'),
    'warn_in_reconnect': ('对方字幕正在重连，这段话可能缺失。', 'Incoming captions reconnecting — a phrase may be missed.'),
    'cloned_prefix': ('本人克隆 · ', 'Cloned · '),
    'cloned_desc': ('15 秒永久克隆的本人专属声线（自动启用高精精译，音色稳定不漂移）', '15s permanently cloned personal voice (auto-selects High-Precision mode)'),

    # Quick Start Onboarding dialog
    'qs_title': ('Duologue · 60 秒快速上手', 'Duologue · 60-Second Quick Start'),
    'qs_heading': ('60 秒听见自己说流利英语', 'Hear Yourself Speak English in 60 Seconds'),
    'qs_sub': ('先不装虚拟声卡、不进会议，三步跑通首体验', 'No virtual cable or live call needed for your first test'),
    'qs_step1': ('第 1 步 · 填入 Gemini API 密钥', 'Step 1 · Add Your Gemini API Key'),
    'qs_key_ok': ('已就绪：本机凭据库已保存密钥（仅存在当前系统钥匙串/凭据管理器，绝不上传第三方）', 'Ready: API key saved in your OS keychain/credential store (never sent to any third-party server).'),
    'qs_key_missing': ('尚未设置。Duologue 直连 Google Gemini（无中间服务器），支持使用个人 AI Studio 额度。', 'Not set yet. Duologue connects directly to Google Gemini (BYOK, no middleman server).'),
    'qs_get_key': ('获取免费/开发者密钥 ↗', 'Get Gemini API Key ↗'),
    'qs_step2': ('第 2 步 · 零驱动 5 秒试听（核心体验）', 'Step 2 · 5-Second Voice Try (No Cable Needed)'),
    'qs_try_desc': ('戴好实体耳机，选好麦克风，说一句普通话——立刻在耳机里听见自己的英文译音。', 'Wear physical headphones, pick your mic, speak 5s of Mandarin, and hear English back immediately.'),
    'qs_try_btn': ('说 5 秒普通话，听英文效果', 'Speak 5s Mandarin → Hear English'),
    'qs_try_stop': ('停止试听', 'Stop'),
    'qs_step3': ('第 3 步 · 接入正式会议（两条路径）', 'Step 3 · Join Any Meeting (Two Paths)'),
    'qs_path_sub': ('路径 A · 立即「只看字幕」（0 驱动）：回到主窗口切「只看字幕」，选中 Zoom / Meet / Teams / 腾讯会议即可看实时简体中文字幕。', 'Path A · Subtitles Only (0 drivers): Switch to Subtitles mode, pick Zoom / Meet / Teams / Tencent Meeting, and start immediately.'),
    'qs_path_dup': ('路径 B · 「双向同传」让对方听英文：安装 {driver}，会议麦克风选 {endpoint}、扬声器选实体耳机；如想 100% 锁定本人音色，可随时点「克隆声线」。', 'Path B · Two-way Speech: Install {driver}, set meeting Mic to {endpoint} and Speaker to headphones. Use "Clone Voice" anytime to lock your own timbre.'),
    'qs_use_sub': ('先用「只看字幕」', 'Start with Subtitles'),
    'qs_close': ('进入主界面', 'Open Duologue'),

    # Glossary dialog
    'gl_title': ('Duologue · 个人术语库', 'Duologue · Personal Glossary'),
    'gl_heading': ('个人术语库', 'Personal Glossary'),
    'gl_search': ('搜索术语、译法或分组', 'Search term, translation, or group'),
    'gl_tip': ('名称只填一次（如 GitHub）。需固定译法时填「指定译法」（如 起订量 ↔ MOQ），按场景分组一键切换。', 'Enter brand names once (e.g. GitHub). Add optional target mapping (e.g. 起订量 ↔ MOQ) and organize by meeting group.'),
    'gl_all_groups': ('全部分组', 'All groups'),
    'gl_default_group': ('通用', 'General'),
    'gl_col_use': ('启用', 'On'),
    'gl_col_term': ('术语', 'Term'),
    'gl_col_map': ('指定译法（选填）', 'Translation (optional)'),
    'gl_col_group': ('分组', 'Group'),
    'gl_enable_group': ('启用本组', 'Enable group'),
    'gl_disable_group': ('停用本组', 'Disable group'),
    'gl_add': ('添加术语', 'Add'),
    'gl_paste': ('批量粘贴', 'Paste'),
    'gl_remove': ('删除选中', 'Delete'),
    'gl_export': ('加密导出…', 'Export…'),
    'gl_import': ('导入合并…', 'Import…'),
    'gl_cancel': ('取消', 'Cancel'),
    'gl_save': ('保存术语库', 'Save Glossary'),
    'gl_notice': ('本机加密保存；支持用口令加密导出并在 Windows / Mac 间安全合并。', 'Encrypted locally; export with a passphrase to sync safely between Windows and macOS.'),
    'gl_count': ('已启用 {active} 条  ·  共 {total} 条', '{active} active  ·  {total} total'),
    'gl_empty_match': ('没有匹配的词条', 'No matching terms'),
    'gl_empty_init': ('添加常用名称，或粘贴一列术语', 'Add terms or paste a list'),
    'gl_dblclick': ('双击编辑 · 支持 1–3 列粘贴', 'Double-click to edit · Paste 1–3 cols'),
}


def tr(msg_id: str, lang: str = DEFAULT_LANG, /, **kwargs) -> str:
    pair = _STRINGS.get(msg_id)
    if pair is None:
        return msg_id
    text = pair[1] if lang == 'en' else pair[0]
    return text.format(**kwargs) if kwargs else text


def route_label(state_zh: str, lang: str = DEFAULT_LANG) -> str:
    if lang != 'en':
        return state_zh
    return {
        '已连接': 'Connected',
        '连接中': 'Connecting',
        '重连中': 'Reconnecting',
        '已暂停': 'Paused',
        '合成样本': 'Sample',
    }.get(state_zh, state_zh)
