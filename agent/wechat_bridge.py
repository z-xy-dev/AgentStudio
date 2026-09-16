"""微信桥接层：把后端消息接到 AgentStudio 的 agent 内核(run_agent)。

关键点：
- 复用 agent.loop.run_agent，不重写任何 agent 逻辑（与 /api/chat/agent 同内核）。
- "谁都能加" ≠ "谁都能指挥"：非白名单用户一律拒绝并礼貌回一句。
- 微信里没有"弹窗授权"。v1 默认拒绝所有工具执行（纯问答），
  危险/破坏类操作绝不自动放行；后续可加"回微信审批"状态机。
- 为避免阻塞收消息循环，agent 在后台线程跑，跑完再发回复。
- recent_senders：记录最近给自己发过消息的 wxid，方便 owner 首次配置时查到自己的 wxid。
- **必须落盘**：微信侧跑完的产出要写回会话文件，否则本机 UI 里看不到任何痕迹，
  用户会以为"像另一个进程"（2026-09-16 实际踩到：会话文件只有标题、messages 为空）。
"""
import os
import re
import threading
import time

from agent.wechat_backend import IncomingMessage, MessageBackend
from agent.wechat_session import WeChatSessionManager
from agent import loop as agent_loop

# ── 敏感路径黑名单 ───────────────────────────────────────────────
# 为什么需要它：手机侧放开了破坏性操作（删除文件等）后，微信里**没有确认通道**，
# 一句话误发就可能造成不可逆损失。白名单保证"只有本人能指挥"，黑名单再兜一层
# "即便是本人，也别碰系统关键位置和自己程序的配置/数据"。
#
# 原则：宁可少放行，不可多放行 —— 命中即拒绝，并在 denials 里留痕。
_SENSITIVE_DIR_ENV = "AGENTSTUDIO_WECHAT_SENSITIVE_DIRS"


def _default_sensitive_dirs():
    """默认黑名单：系统关键目录 + 自启动位置 + 本程序自身的配置与数据。

    刻意**不**把整个 `%LOCALAPPDATA%` / `~\\AppData` 拉黑：那太宽，会连带
    挡住用户自己放在 AppData 下的正经项目（本机 tempfile 就在那下面），
    导致"黑名单把正常干活也拦了"。只锁真正不可逆的位置：
    系统目录、自启动（开机即执行，最容易被拿来做持久化）、以及本程序自身。
    """
    out = []
    if os.name == "nt":
        sysroot = os.environ.get("SystemRoot") or r"C:\Windows"
        appdata = os.path.expanduser("~\\AppData")
        out += [
            sysroot,
            os.path.join(sysroot, "System32"),
            r"C:\Program Files",
            r"C:\Program Files (x86)",
            r"C:\ProgramData",
            # 自启动目录：往里写文件等于获得开机执行权，从手机侧绝不该碰
            os.path.join(appdata, "Roaming", "Microsoft", "Windows",
                         "Start Menu", "Programs", "Startup"),
        ]
    else:
        out += ["/etc", "/usr", "/bin", "/sbin", "/boot", "/dev", "/proc", "/sys", "/var"]
        out += [
            os.path.expanduser("~/.ssh"),
            os.path.expanduser("~/.bashrc"),
            os.path.expanduser("~/.profile"),
            os.path.expanduser("~/.config/systemd"),
        ]
    # 本程序自己的配置与运行数据：改坏了服务直接起不来，且无法从微信侧恢复
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    out += [
        os.path.join(base, "config.json"),
        os.path.join(base, "data"),
        os.path.join(base, ".agentstudio"),
        os.path.join(base, ".state"),
    ]
    # 额外目录可用环境变量追加（分号分隔），方便用户自己加
    extra = os.environ.get(_SENSITIVE_DIR_ENV) or ""
    for p in extra.split(os.pathsep):
        p = p.strip()
        if p:
            out.append(p)
    return out


def _norm(p):
    """路径归一：统一分隔符、去掉尾部分隔符、Windows 下忽略大小写。"""
    if not p or not isinstance(p, str):
        return ""
    s = os.path.normpath(p.replace("/", os.sep).replace("\\", os.sep))
    if os.name == "nt":
        s = s.lower()
    return s.rstrip(os.sep) or s


def _is_under(path, root):
    """path 是否等于 root 或位于 root 之下（按路径分量比，避免前缀误判）。"""
    a, b = _norm(path), _norm(root)
    if not a or not b:
        return False
    if a == b:
        return True
    return a.startswith(b + os.sep)


def _as_bool(v):
    """严格解析布尔值。

    `bool("false") == True`，而配置文件是用户手改的：写成 `"open_destructive": "false"`
    （带引号）是极其常见的笔误。对"是否允许删除文件"这种开关，朝 True 方向误判
    会直接放开不可逆操作，所以只认明确表示真的写法，其余一律 False。
    """
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, str):
        return v.strip().lower() in ("true", "1", "yes", "on", "y")
    return False


class WeChatBridge:
    def __init__(self, backend: MessageBackend, session: WeChatSessionManager,
                 create_conv, load_conv, config, project_dir,
                 owner_allowlist=None, run_agent_fn=None, save_conv=None,
                 notify_fn=None):
        self.backend = backend
        self.session = session
        self.create_conv = create_conv      # (project_dir, text) -> conv dict
        self.load_conv = load_conv          # (conv_id) -> conv dict | None
        # (conv dict) -> None：落盘钩子。缺省时退化为只跑不存（测试桩可用）。
        self.save_conv = save_conv
        # (event dict) -> None：事件推送钩子（服务端注入 notify_all），
        # 让已打开的浏览器实时刷新会话列表，不必手动刷新页面。
        self._notify = notify_fn or (lambda ev: None)
        self.config = config or {}
        self.project_dir = project_dir
        self.owner_allowlist = owner_allowlist or []
        # v1 默认纯问答：allow_tools 控制是否放开工具执行（实时可在 /api/wechat/config 改）
        self.allow_tools = self.config.get("wechat", {}).get("allow_tools", False)
        self.run_agent_fn = run_agent_fn or agent_loop.run_agent
        self._debug = bool(self.config.get("wechat", {}).get("debug", False))
        self._stop_flags = {}              # conv_id -> bool
        self.denials = []                  # 被闸门拦下的工具调用记录（供 UI 解释"为什么没干活"）
        self._lock = threading.Lock()
        self.recent_senders = []           # [{"wxid":..., "ts":...}]，最多保留最近 20 个
        # 敏感路径黑名单（系统关键目录 + 本程序配置数据）。可用环境变量追加。
        self.sensitive_dirs = _default_sensitive_dirs()
        # 是否放开破坏性操作（删除文件、rm -rf 等）。默认 False 保持安全；
        # 用户明确要求"操控者就是我、放开"时在 config.wechat 里设 open_destructive=true。
        wcfg = self.config.get("wechat", {})
        self.open_destructive = _as_bool(wcfg.get("open_destructive", False))
        # 手机侧可选项目列表：config.wechat.projects = ["C:\\path\\a", ...]
        # 用于手机发 /项目 时按序号切换。
        self.projects = self._load_projects(wcfg)
        backend.on_message(self.handle_message)

    def _load_projects(self, wcfg):
        """读取手机侧可选项目列表（config.wechat.projects），去重并只保留存在的目录。"""
        raw = wcfg.get("projects") or []
        out = []
        for p in raw:
            if not isinstance(p, str) or not p.strip():
                continue
            p = p.strip()
            if not os.path.isdir(p):
                continue
            if not any(_norm(x) == _norm(p) for x in out):
                out.append(p)
        return out

    # ---- 敏感路径检查 ----
    def _hit_sensitive(self, text):
        """检查文本里是否出现黑名单路径（用于 DeleteFile 的 path / Bash 的命令行）。

        返回命中的那个目录字符串；未命中返回 None。
        """
        if not text or not isinstance(text, str):
            return None
        # 先把文本里的路径候选抠出来：Windows 盘符路径 / UNC / POSIX 绝对路径
        cands = re.findall(r"[A-Za-z]:[\\/][^\s\"'`;|&<>]*", text)
        cands += re.findall(r"\\\\[^\s\"'`;|&<>]+", text)
        if os.name != "nt":
            cands += re.findall(r"(?<![\w.])/[^\s\"'`;|&<>]+", text)
        # 文本本身也可能就是一条纯路径（DeleteFile 的 path 参数）
        cands.append(text)
        for c in cands:
            for d in self.sensitive_dirs:
                if _is_under(c, d):
                    return d
        return None

    # ---- 安全闸门 ----
    def _safe_permission(self, name, args, reason="", force=False):
        # 放开后：白名单用户 + 未命中敏感路径 → 一律放行（含破坏性操作）。
        # 没放开时沿用旧策略：默认拒绝所有工具；开了 allow_tools 也只放行非破坏性。
        #
        # force=True 表示"删除文件 / 破坏性命令"这类不可逆操作。旧策略里它连
        # "总是允许"白名单都不给放，因为微信没有弹窗通道 —— 现在由 open_destructive
        # 显式接管：开了就等于用户确认"操控者是我，我自己负责"。
        if not self.allow_tools:
            self._deny(name, reason or "未开启工具执行")
            return False

        if force:
            if not self.open_destructive:
                self._deny(name, reason or "破坏性操作不自动放行（未开启 open_destructive）")
                return False
            # 放开破坏性操作时，黑名单是最后一道兜底：绝不碰系统关键位置
            target = ""
            if name == "DeleteFile":
                target = str(args.get("path") or args.get("file_path") or "")
            elif name == "Bash":
                target = str(args.get("command") or "")
            if not target:
                target = " ".join(str(v) for v in (args or {}).values() if isinstance(v, str))
            hit = self._hit_sensitive(target)
            if hit:
                self._deny(name, "命中敏感目录保护：%s" % hit)
                return False
        return True

    def _deny(self, name, reason):
        """记录一次被拦下的调用。

        明确记账是必须的：否则 agent 拿不到工具结果，只能凭上下文编一个回答，
        用户在手机上看到的就是"答得像模像样但根本没干活"（2026-09-16 实际踩到）。
        """
        try:
            with self._lock:
                self.denials.append({"tool": name, "reason": reason, "ts": time.time()})
        except Exception:  # noqa: BLE001
            pass

    def _safe_plan(self, plan_data):
        """手机通道的计划审批钩子。

        返回 **None** 而不是 False —— 这是关键区别（2026-09-16 修正）：
          False = "用户看到了计划并点了拒绝"
          None  = "这条通道没有审批能力，用户根本看不到计划"

        以前这里写死 `return False`，tools.py 只有 True/False 两态，于是把
        "手机上没弹窗" 报成了 "计划被用户拒绝"。agent 收到后信以为真，以为
        用户不满意方案，重做了一版更深度的计划再提交、又被秒拒，白烧两轮
        token 才转而提问。返回 None 后 tools.py 会明确告诉 agent "别再规划了，
        直接干活或直接提问"，不会再空转。

        同时把计划落一条通知，让电脑端 UI 能看到"手机侧提交过计划"这件事，
        否则手机上发生的一切在电脑上完全无痕。
        """
        try:
            summary = (plan_data or {}).get("summary") or ""
            steps = (plan_data or {}).get("steps") or []
            self._deny("Plan", "手机通道无审批弹窗，计划未执行（共 %d 步）" % len(steps))
            cb = getattr(self, "on_plan_submitted", None)
            if callable(cb):
                cb(plan_data)
            if self._debug:
                print(f"[wechat] 计划未审批（通道无弹窗）：{summary[:60]}")
        except Exception:  # noqa: BLE001
            pass
        return None

    # ---- 发送者记录（用于 owner 首次发现自己的 wxid）----
    def _record_sender(self, wxid):
        now = time.time()
        with self._lock:
            self.recent_senders = [s for s in self.recent_senders if s["wxid"] != wxid][-19:]
            self.recent_senders.append({"wxid": wxid, "ts": now})

    # ---- 消息入口 ----
    def handle_message(self, msg: IncomingMessage):
        key = self.session.user_key(self.backend.name, msg.from_user)
        self._record_sender(msg.from_user)

        # 1) 去重
        if msg.msg_id and not self.session.dedup(msg.msg_id):
            return
        # 2) 限流
        cfg = self.config.get("wechat", {})
        if not self.session.rate_ok(key, max_per_min=cfg.get("max_per_min", 10)):
            self.backend.send_text(msg.from_user, "⏳ 你发太快了，稍等一下再试。")
            return
        # 3) 白名单（第一道锁，最重要）
        if not self.session.is_allowed(key, self.owner_allowlist):
            self.backend.send_text(msg.from_user, "🚫 你没有权限使用这个助手。")
            return

        # 4) 会话映射（多轮上下文）
        conv_id = self.session.get_conv(key)
        if not conv_id or not self.load_conv(conv_id):
            conv = self.create_conv(self.project_dir, msg.text)
            conv_id = conv["id"]
            self.session.set_conv(key, conv_id)
        else:
            conv = self.load_conv(conv_id)

        # 5) 手机侧指令：/项目 —— 在进入 agent 之前拦下并处理。
        #    必须拦在这里：这是一条"控制指令"，不是要让 AI 干活的提问，
        #    递给 agent 只会浪费一轮 token 且它也无权改自己的 project_dir。
        if self._handle_project_cmd(msg, conv, conv_id):
            return

        history = (conv.get("messages") if isinstance(conv, dict) else []) or []

        self._run_agent_async(conv_id, msg, history, conv)

    # ---- /项目 指令 ----
    def _conv_project_dir(self, conv):
        """该会话当前生效的项目目录。

        优先用会话文件里记着的 project_dir（用户可能用 /项目 切过），
        没有才回退到构造时的默认值。这样"切过的项目"能跨多轮保持。
        """
        pd = ""
        if isinstance(conv, dict):
            pd = conv.get("project_dir") or ""
        if pd and os.path.isdir(pd):
            return pd
        return self.project_dir

    def _handle_project_cmd(self, msg, conv, conv_id):
        """处理 /项目 指令。返回 True 表示已处理（不要再进 agent）。

        用法：
          /项目            → 列出可选项目（带序号）和当前项目
          /项目 2          → 切到第 2 个
          /项目 C:\\path   → 切到该绝对路径（目录必须存在）
        """
        text = (msg.text or "").strip()
        if not text.startswith("/项目"):
            return False
        # 分隔符兼容全角空格
        rest = text[len("/项目"):].replace("\u3000", " ").strip()
        cur = self._conv_project_dir(conv)

        def reply(s):
            try:
                self.backend.send_text(msg.from_user, s)
            except Exception:  # noqa: BLE001
                pass

        if not rest:
            lines = ["📁 当前项目：", "  %s" % cur, ""]
            if not self.projects:
                lines += [
                    "没有预置可选项目。",
                    "",
                    "可以直接发：",
                    "  /项目 C:\\完整的\\项目路径",
                    "",
                    "或在设置页「手机远程控制」里配置可选项目列表。",
                ]
            else:
                lines.append("可选项目（发 /项目 序号 切换）：")
                for i, p in enumerate(self.projects, 1):
                    mark = " ← 当前" if _norm(p) == _norm(cur) else ""
                    lines.append("  %d. %s%s" % (i, p, mark))
            reply("\n".join(lines))
            return True

        # 指定绝对路径
        target = None
        if re.match(r"^[A-Za-z]:[\\/]", rest) or rest.startswith("/") or rest.startswith("\\\\"):
            if os.path.isdir(rest):
                target = rest
            else:
                reply("❌ 目录不存在：%s" % rest)
                return True
        # 序号
        elif rest.isdigit():
            idx = int(rest)
            if 1 <= idx <= len(self.projects):
                target = self.projects[idx - 1]
            else:
                reply("❌ 序号超出范围（1-%d）。发 /项目 看列表。" % len(self.projects))
                return True
        else:
            reply("❌ 用法：\n  /项目           查看列表\n  /项目 2         切到第 2 个\n  /项目 C:\\路径   切到指定目录")
            return True

        # 写入会话文件：这样多轮保持，本机 UI 也能看到该会话属于哪个项目
        try:
            latest = self.load_conv(conv_id) if self.load_conv else None
            if isinstance(latest, dict):
                latest["project_dir"] = target
                latest["updated_at"] = time.time()
                if self.save_conv:
                    self.save_conv(latest)
        except Exception:  # noqa: BLE001
            reply("⚠️ 项目已切到 %s，但写入会话文件失败，重启后可能丢失。" % target)
            return True

        # 让已打开的浏览器刷新列表（该项目下可能还没有这条会话）
        try:
            self._notify({
                "type": "background_done",
                "conversation_id": conv_id,
                "summary": "已切换到项目 %s" % target,
                "via": "wechat",
                "source": "手机（企业微信）",
                "sender": msg.from_user,
            })
        except Exception:  # noqa: BLE001
            pass

        reply("✅ 已切换项目：\n%s\n\n接下来我就在这个目录里干活了。" % target)
        return True

    # ---- 手机侧进度播报（2026-09-16 用户反馈"不知道有没有卡"）----
    #
    # 背景：以前 emit() 只接 text/done，工具调用、思考、通知全被丢弃，手机侧
    # 只有一个"发出去就没了"的黑箱。长任务（写 1500 行文件要跑 20+ 轮）动辄
    # 几分钟，用户完全无法区分"在跑"和"卡死了"。
    #
    # 设计约束（都很重要）：
    #  1. **必须节流**：一轮 agent 可能 emit 上百个事件，原样转发会刷屏 + 触发
    #     企业微信侧限流。这里按"最小间隔 + 同状态去重"收敛。
    #  2. **只播报里程碑，不播报噪音**：用户关心"在干嘛"，不关心 usage/turn_usage
    #     这类记账事件。
    #  3. **失败静默**：进度推送只是锦上添花，发不出去绝不能影响主流程。
    _PROGRESS_MIN_INTERVAL = 8.0     # notice 类两条之间至少间隔 N 秒
    _TOOL_MIN_INTERVAL = 3.0         # 工具进度更密一点：这是用户最关心的"在干嘛"
    _HEARTBEAT_IDLE = 45.0           # 静默超过 N 秒就发一条"还在跑"
    _PROGRESS_TOOL_LABEL = {
        "Read": "读取文件", "Write": "写入文件", "Edit": "修改代码",
        "MultiEdit": "批量修改", "Bash": "执行命令", "Glob": "查找文件",
        "Grep": "搜索代码", "WebSearch": "联网搜索", "WebFetch": "抓取网页",
        "Plan": "制定计划", "TodoWrite": "整理任务清单",
        "SubAgent": "启动子任务", "Skill": "调用技能",
        "DeleteFile": "删除文件", "ImageGen": "生成图片",
    }

    def _progress_sender(self, to_user, state):
        """构造一个进度播报器。state 是 dict，跨事件保存节流状态。

        返回的函数签名 (text) -> None，内部自己判断要不要真的发出去。
        """
        def send(text, important=False, slot=None):
            """important=True 表示"工具正在干什么"这类用户最关心的实时进度，
            用更短的节流间隔（否则一整套 Read/Write/Edit 会被压成一条）。

            节流按**槽位**分别计数，默认工具类走 "tool"、通知类走 "notice"。
            槽位必须分开：若共用计数，开头的"收到"招呼会把紧随其后的第一个
            工具事件挤掉 —— 用户看到"回了个招呼然后又没动静了"（2026-09-16
            实测踩到；测试 test_progress_tool_slot_is_independent 锁住这点）。
            打招呼请显式传 slot="hello"，别占用 tool 槽。
            """
            now = time.time()
            if not text:
                return
            if text == state.get("last_text"):
                return                      # 内容没变，不重复发
            slot = slot or ("tool" if important else "notice")
            gap = self._TOOL_MIN_INTERVAL if important else self._PROGRESS_MIN_INTERVAL
            # 每槽首条必发：用户最需要看到"开始动手了"
            if (state.get(slot + "_count", 0) > 0
                    and now - state.get(slot + "_ts", 0) < gap):
                return                      # 太密，跳过（关键状态会在下一条补上）
            state[slot + "_ts"] = now
            state[slot + "_count"] = state.get(slot + "_count", 0) + 1
            state["last_ts"] = now          # 心跳用它判断"多久没动静了"
            state["last_text"] = text
            try:
                self.backend.send_text(to_user, text)
            except Exception:  # noqa: BLE001
                pass

        return send

    def _progress_text(self, ev, state):
        """把 loop 事件翻译成一句给手机用户看的人话。返回 None 表示不播报。"""
        t = ev.get("type")
        if t == "notice":
            # notice 已经是给用户看的中文，直接透传（去掉过长内容）
            s = str(ev.get("text") or "").strip()
            return s[:300] if s else None
        if t == "thinking":
            # 思考内容逐块来，节流后只在"新一轮思考开始"时有意义
            return None
        if t == "tool":
            name = ev.get("name") or "工具"
            status = ev.get("status")
            if status == "running":
                label = self._PROGRESS_TOOL_LABEL.get(name, name)
                n = state.get("tool_seq", 0) + 1
                state["tool_seq"] = n
                target = ""
                inp = ev.get("input") or {}
                if isinstance(inp, dict):
                    for k in ("path", "file_path", "pattern", "command"):
                        if inp.get(k):
                            target = str(inp[k]).replace("\\", "/").split("/")[-1][:40]
                            break
                return "🔧 %s%s（第 %d 步）" % (label, ("：" + target) if target else "", n)
            if status == "denied":
                return "⛔ 操作被拦下：%s" % name
            if status == "error":
                return "⚠️ %s 执行出错，正在换方法重试" % name
            return None
        if t == "error":
            return "⚠️ 出错：%s" % str(ev.get("message") or "")[:200]
        return None

    def _run_agent_async(self, conv_id, msg, history, conv):
        def worker():
            parts = []
            final = None
            produced = []
            # 进度节流状态（跨 emit 调用共享）
            pstate = {}
            psend = self._progress_sender(msg.from_user, pstate)
            # 开头立刻播一条，让用户知道"收到了、开始了"。
            # 走独立的 hello 槽：若占用 tool 槽，紧随其后的第一个工具事件
            # 会因为"同槽首条已发 + 间隔不足"被丢弃，用户又变成"收了个招呼
            # 就没动静了"（2026-09-16 实测踩到）。
            psend("🤖 收到，正在处理…", slot="hello")

            def emit(ev):
                nonlocal final
                t = ev.get("type")
                if t == "text":
                    parts.append(ev.get("text", ""))
                elif t == "done":
                    final = ev.get("text")
                # 进度播报（静默失败，绝不影响主流程）
                try:
                    line = self._progress_text(ev, pstate)
                    if line:
                        psend(line, important=(t == "tool"))
                except Exception as e:  # noqa: BLE001
                    if self._debug:
                        print(f"[wechat] 进度播报异常: {type(e).__name__}: {e}")

            def abort_check():
                with self._lock:
                    return bool(self._stop_flags.get(conv_id))

            with self._lock:
                self._stop_flags[conv_id] = False

            # ★ 心跳：agent 静默超过 _HEARTBEAT_IDLE 秒就主动报一声。
            #   长任务里最让人焦虑的不是"慢"，而是"完全没动静"—— 模型一次
            #   大文件生成可能耗时 30s+ 且中间零事件，用户会以为卡死了。
            #   心跳走独立线程，直接 send_text，不受进度节流影响。
            done_flag = threading.Event()

            def heartbeat():
                idle = 0
                while not done_flag.wait(5.0):
                    last = pstate.get("last_ts", 0)
                    if time.time() - last >= self._HEARTBEAT_IDLE:
                        try:
                            mins = int((time.time() - (pstate.get("start_ts") or time.time())) // 60)
                            self.backend.send_text(
                                msg.from_user,
                                "⏳ 还在跑（已 %d 分钟）。长任务会比较慢，我完成或需要你决策时会立刻回你。"
                                % max(mins, 1),
                            )
                        except Exception:  # noqa: BLE001
                            pass
                        pstate["last_ts"] = time.time()   # 重置，避免连发
                        idle += 1
                        if idle > 60:                      # 兜底，别无限跑
                            return

            pstate["start_ts"] = time.time()
            hb = threading.Thread(target=heartbeat, daemon=True)
            hb.start()

            # ★ 用会话自己的 project_dir（可能被 /项目 切过），而不是构造时的固定值。
            #   否则手机上发 /项目 会"回你一句已切换、实际还在老目录里干活"。
            run_pd = self._conv_project_dir(conv)
            try:
                produced = self.run_agent_fn(
                    new_user={"content": msg.text, "images": []},
                    history=history,
                    project_dir=run_pd,
                    config=self.config,
                    emit=emit,
                    permission_callback=self._safe_permission,
                    abort_check=abort_check,
                    conv_id=conv_id,
                    plan_callback=self._safe_plan,
                ) or []
            except Exception as e:  # noqa: BLE001
                final = f"⚠️ agent 执行出错：{e}"
            finally:
                done_flag.set()

            # ★ 落盘：把本轮产出写回会话文件，这样本机 UI 里能看到微信侧干了什么。
            #   以磁盘最新内容为底再追加，避免与前台轮次并发时互相覆盖。
            try:
                self._persist(conv_id, conv, produced or [])
            except Exception as e:  # noqa: BLE001
                if self._debug:
                    print(f"[wechat] 会话落盘失败: {e}")

            reply = (final or "").strip() or "".join(parts).strip() or "（无回复）"
            # ★ 回显提问（2026-09-16 用户反馈："怎么看不到我的提问，只有回答"）。
            #   微信聊天窗口里用户自己那条消息是能看到的，但 AI 的回答往往很长、
            #   又分成好几条 1800 字的消息发出；用户往上翻几屏就只能看到回答，
            #   分不清这段在答哪一句。在回答最前面加一行引用，成本几乎为零。
            ask = (msg.text or "").strip().replace("\n", " ")
            if len(ask) > 60:
                ask = ask[:60] + "…"
            if ask:
                reply = f"「{ask}」\n────────\n{reply}"

            # ★ 推送：告诉已打开的浏览器"手机侧刚跑完一条"，让会话列表立刻刷新，
            #   而不是等用户手动刷新页面才看见（2026-09-16 用户反馈）。
            #   与后台任务共用同一条 SSE 通道，前端复用 handleBackgroundDone。
            try:
                self._notify({
                    "type": "background_done",
                    "conversation_id": conv_id,
                    "summary": reply[:140],
                    "via": "wechat",
                    "source": "手机（企业微信）",
                    "sender": msg.from_user,
                })
            except Exception as e:  # noqa: BLE001
                if self._debug:
                    print(f"[wechat] 通知推送失败: {e}")

            for chunk in self.session.split_long(reply, limit=1800):
                try:
                    self.backend.send_text(msg.from_user, chunk)
                except Exception:  # noqa: BLE001
                    pass

        threading.Thread(target=worker, daemon=True).start()

    def _persist(self, conv_id, conv, produced):
        """把本轮产出合并进会话文件（追加语义，不覆盖前台并发写入）。"""
        if not self.save_conv:
            return
        latest = None
        try:
            latest = self.load_conv(conv_id)
        except Exception:  # noqa: BLE001
            latest = None
        base_conv = latest if isinstance(latest, dict) else dict(conv or {})
        base_msgs = base_conv.get("messages") or []
        now = time.time()
        for m in produced:
            if not isinstance(m, dict):
                continue
            if "timestamp" not in m:
                m["timestamp"] = now
        merged = dict(base_conv)
        merged["messages"] = list(base_msgs) + list(produced)
        merged["updated_at"] = now
        # 打标：本机会话列表里要能一眼看出这是微信侧来的
        merged["via"] = "wechat"
        self.save_conv(merged)

    def stop_conv(self, conv_id):
        with self._lock:
            self._stop_flags[conv_id] = True

    def start(self):
        self.backend.start()

    def stop(self):
        self.backend.stop()

    def status(self):
        return {
            "enabled": True,
            "backend": self.backend.name,
            "logged_in": self.backend.is_logged_in(),
            "qr": self.backend.get_login_qr(),
            "allowed": self.owner_allowlist,
            "allow_tools": self.allow_tools,
            # 放开破坏性操作后会真删文件，必须让设置页能看出当前是什么状态
            "open_destructive": self.open_destructive,
            "projects": list(self.projects),
            "default_project_dir": self.project_dir,
            "recent_senders": [s["wxid"] for s in self.recent_senders],
            "denials": list(self.denials[-20:]),
        }
