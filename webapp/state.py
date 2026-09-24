"""server.py 共享状态与核心 helper（2026-09-23 blueprint 化）。

所有蓝图模块经此共享：路径常量、运行态 dict、会话/配置读写、
安全 helper。config 在此定义并允许整体重赋值（S.config = ...）。
"""
import json
import os
import re
import sys
import threading
import time
import uuid

import agent.harness as harness
import agent.providers as providers


# 项目根 = webapp/ 的上一级（本文件位于 <root>/webapp/state.py）
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
CONV_DIR = os.path.join(DATA_DIR, "conversations")
TRASH_DIR = os.path.join(CONV_DIR, ".trash")
os.makedirs(CONV_DIR, exist_ok=True)
os.makedirs(TRASH_DIR, exist_ok=True)

# DSH-inspired trace store: every agent run's full trajectory lives under data/traces
harness.set_trace_dir(os.path.join(DATA_DIR, "traces"))

CONFIG_PATH = os.path.join(BASE_DIR, "config.json")

def _log(msg):
    """Lightweight timestamped log to stdout (captured by run_with_log.py into log/)."""
    try:
        print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)
    except Exception:
        pass

# cross-request state
PENDING = {}          # perm_id -> {"event": Event, "decision": bool}
# ABORT 按 turn_id（每轮唯一）标记，而不是按 conv_id：
# 旧实现（conv_id -> bool）下，两个标签页打开同一个会话时，A 标签的流会被
# B 标签的"停止"误中止，B 发新消息复位标记又会弄丢 A 的中止请求。
# ACTIVE_TURNS 记录每个会话当前活跃的 turn，兼容"不带 turn_id 的整会话中止"。
ABORT = {}            # turn_id -> bool
ACTIVE_TURNS = {}     # conv_id -> set(turn_id)
PLAN_APPROVAL = {}    # plan_id -> {"event": Event, "decision": bool}
# ★ 插话信箱：turn_id -> list[str]
#   用户可以在 agent 还在跑的时候补充信息，这些文本先存这里，由 loop 在
#   下一个轮次边界取走并作为一条 user 消息追加进 messages —— 不打断当前这一轮，
#   AI 带着新信息继续回答原来的问题。
#   与 ACTIVE_TURNS / ABORT 同样按 turn_id 键控，生命周期一致（_unregister_turn 清理）。
INJECT = {}           # turn_id -> list[str]
# 插话正文的硬上限：注入是加进 messages 的，无上限时一条长文本能被反复重发给模型。
MAX_INJECT_CHARS = 4000
# 后台任务的 turn 集合：它们跑在独立线程、没有实时回执通道，插话进去了用户也
# 看不到"已收到"，所以明确拒绝而不是收下再丢。
BG_TURNS = set()
_LOCK = threading.Lock()

def _register_turn(conv_id, turn_id):
    """一轮开始：登记 turn 并确保其中止标记为 False。"""
    with _LOCK:
        ACTIVE_TURNS.setdefault(conv_id, set()).add(turn_id)
        ABORT[turn_id] = False

def _unregister_turn(conv_id, turn_id):
    """一轮结束：清理登记与标记，防止 dict 无限增长。

    返回该 turn 信箱里**还没被取走**的插话文本（正常结束时信箱已被取空，
    返回空 list；只有"任务先结束、插话晚到"的竞态下才有残留）。
    调用方拿到残留必须明确告知用户"这条没送进去"——静默丢弃 = 缺陷。
    """
    with _LOCK:
        s = ACTIVE_TURNS.get(conv_id)
        if s:
            s.discard(turn_id)
            if not s:
                ACTIVE_TURNS.pop(conv_id, None)
        ABORT.pop(turn_id, None)
        leftover = INJECT.pop(turn_id, None) or []
        BG_TURNS.discard(turn_id)
        return leftover

# background agent: server -> browser push bus (used when no chat SSE stream is open,
# e.g. to notify the UI that a background task finished). One EventSource per tab subscribes.
NOTIFY_QUEUES = set()
NOTIFY_LOCK = threading.Lock()

def notify_all(ev):
    """Push an event to every connected notification subscriber (EventSource)."""
    with NOTIFY_LOCK:
        dead = []
        for q in list(NOTIFY_QUEUES):
            try:
                q.put(ev)
            except Exception:
                dead.append(q)
        for q in dead:
            NOTIFY_QUEUES.discard(q)

# read-only tools: auto-approved in background mode; write/exec tools are gated by
# config.background.allow_write (default False) so unattended tasks stay safe by default.
READONLY_TOOLS = {
    "Read", "Grep", "Glob", "SearchCodebase", "GitStatus", "GitDiff", "GitLog",
    "ListFiles", "ViewFile", "WebFetch", "ListDir",
}

# ---------- security helpers ----------
def _safe_project_dir(project_dir):
    """安全校验 project_dir，防止路径穿越。校验失败返回 None。"""
    # 空路径直接拒绝
    if not project_dir or not isinstance(project_dir, str):
        return None
    # 规范化路径
    normalized = os.path.normpath(os.path.abspath(project_dir))
    # 检查是否包含路径穿越符。
    # 注意：不能用 `".." in path` 这种子串判断——合法目录名如
    # `D:\work\foo..bar` 会被误杀。改为按路径分量精确比较。
    if any(part == ".." for part in normalized.split(os.sep)):
        return None
    # 确保是存在的目录
    if not os.path.isdir(normalized):
        return None
    return normalized

def _resolve_in_project(path, project_dir):
    """把用户传入的 path 严格限制在 project_dir 内。

    返回 (full_path, error_msg)；error_msg 非空表示应拒绝该请求。

    相比原先的 `full.startswith(project_dir)`，用 os.path.commonpath
    才能避免 `<项目目录>/proj` 被当成 `<项目目录>/project2` 的父目录这种前缀误判；
    同时绝对路径、以及 `a/../../etc/passwd` 这类相对穿越都会被拦下。
    """
    if not path or not isinstance(path, str):
        return None, "path required"
    if not project_dir:
        return None, "project_dir required"
    project_root = os.path.abspath(project_dir)
    candidate = path if os.path.isabs(path) else os.path.join(project_root, path)
    full = os.path.normpath(os.path.abspath(candidate))
    try:
        if os.path.commonpath([full, project_root]) != project_root:
            return None, "路径越界"
    except ValueError:
        # Windows 下跨盘符时 commonpath 会抛 ValueError，同样视为越界
        return None, "路径越界"
    return full, None

# ---------- config ----------
def load_config():
    """读取 config.json。

    两个刻意的设计（都踩过坑）：
    1. 用 utf-8-sig 读 —— 用户用记事本保存时可能写入 UTF-8 BOM，
       用 utf-8 读会让 json.load 直接抛错。
    2. 文件**存在但解析失败**时不再静默回退默认配置 ——
       那会让用户表现为"我的设置全没了"，且完全无从排查。
       现在明确打印错误并在配置里挂 `_config_error`，让界面能提示用户。
    """
    if not os.path.isfile(CONFIG_PATH):
        # 首次运行：没有配置文件是正常的，回退默认值
        return _default_config()

    try:
        with open(CONFIG_PATH, "r", encoding="utf-8-sig") as f:
            cfg = json.load(f)
        if not isinstance(cfg, dict):
            raise ValueError("config.json 顶层必须是 JSON 对象")
        return cfg
    except Exception as e:
        err = ("读取 config.json 失败（已回退为默认配置）：%s: %s\n"
               "  文件：%s\n"
               "  常见原因：JSON 语法错误（多余逗号 / 引号不配对）、"
               "被其它程序写坏、或编码异常。\n"
               "  修复：用编辑器打开检查，或删除该文件让程序重建。"
               % (type(e).__name__, e, CONFIG_PATH))
        # 坏文件隔离：把损坏的原文件改名留底（os.rename 不动内容）。
        # 不隔离的话，用户后续保存任何设置都会把原始字节直接覆盖掉，
        # 想手工抢救都来不及。
        quarantined = ""
        try:
            base = CONFIG_PATH + ".bad-" + time.strftime("%Y%m%d-%H%M%S")
            bad_path = base
            n = 1
            # Windows 的 os.rename 目标已存在会抛 FileExistsError，
            # 同一秒内坏两次（或多个实例并发）都要能隔离成功
            while os.path.exists(bad_path):
                n += 1
                bad_path = "%s-%d" % (base, n)
            os.rename(CONFIG_PATH, bad_path)
            quarantined = ("\n  损坏的原文件已隔离为：%s（内容未改动，可手工抢救后恢复）"
                           % bad_path)
            print("[config] 损坏的原文件已隔离为：%s" % bad_path,
                  file=sys.stderr, flush=True)
        except OSError as re:
            print("[config] 隔离坏文件失败（不影响回退默认值）：%r" % re,
                  file=sys.stderr, flush=True)
        print("[config] " + err, file=sys.stderr, flush=True)
        cfg = _default_config()
        # 挂上错误标记：配置接口会把它透出到界面，而不是静默吞掉
        cfg["_config_error"] = err + quarantined
        return cfg

def _default_config():
    return {
        "main": {"provider": "deepseek", "api_key": "", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-chat"},
        "vision": {"provider": "qwen", "api_key": "", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen3-vl-plus"},
        "image": {"provider": "wanx", "api_key": "", "base_url": "https://dashscope.aliyuncs.com/api/v1/services/aigc/text2image/image-synthesis", "model": "wanx2.1-t2i-turbo", "default_size": "1024*1024"},
        "search": {"provider": "tavily", "api_key": ""},
        # permission_mode: ask=写文件/命令前询问；auto=自动放行；unattended=无人值守
        # （睡觉/离开时跑长任务用 —— 连破坏性操作也不弹窗，只硬拦"删盘/格式化"这类
        #   没有回滚余地的高危命令，安全兜底见 agent/loop.py 的 _is_catastrophic）
        "agent": {"permission_mode": "ask", "max_turns": 50, "max_tokens": 32768, "history_compress_threshold": 20000, "auto_context": True, "auto_context_top_k": 6},
        "server": {"host": "127.0.0.1", "port": 8999, "default_project_dir": os.path.expanduser("~")},
    }

def save_config(cfg):
    """原子写入配置文件：先写临时文件再替换，写入失败时保留旧配置。"""
    import tempfile
    tmp_path = None
    try:
        # 在同一目录下创建临时文件，保证 os.replace 可以原子操作
        tmp_fd, tmp_path = tempfile.mkstemp(
            dir=os.path.dirname(CONFIG_PATH),
            prefix=".config_tmp_",
            suffix=".json",
        )
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())  # 确保数据落盘
        # 原子替换：Windows 下 os.replace 也支持原子替换
        os.replace(tmp_path, CONFIG_PATH)
        tmp_path = None  # 成功后标记无需清理
    except Exception as e:
        # 写入失败，旧配置文件保持不变
        raise RuntimeError(f"failed to save config: {e}") from e
    finally:
        # 失败时清理临时文件
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass

config = load_config()

# ---------- api_key 掩码 ----------
# GET /api/config 曾明文返回全部 api_key。本机使用问题不大，但一旦
# host 改成 0.0.0.0 放行局域网（设置面板支持），所有 key 就在局域网里裸奔。
# 方案：GET 时把非空 api_key 换成 "$masked$***abcd"（只露末 4 位）；
# POST 收到这种掩码值时还原为当前配置里的真实值，用户感知不到任何变化。
_MASK_PREFIX = "$masked$"

def _mask_key_value(v):
    v = v or ""
    if not v:
        return ""
    tail = v[-4:] if len(v) > 8 else "***"
    return _MASK_PREFIX + "***" + tail

def _mask_config(obj):
    """深拷贝并掩码所有 api_key 字段（空值保持空，不伪装成已配置）。"""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k == "api_key" and isinstance(v, str):
                out[k] = _mask_key_value(v)
            else:
                out[k] = _mask_config(v)
        return out
    if isinstance(obj, list):
        return [_mask_config(x) for x in obj]
    return obj

def _unmask_config(new, cur):
    """把提交数据里的掩码 api_key 还原为当前配置的真实值。

    以位置对位置的方式在 cur（当前真实配置）里找同路径的旧值：
    - 找得到 → 沿用旧值（用户没改这个 key）；
    - 找不到（新增槽位带了个掩码值，理论不该发生）→ 整个字段丢弃，
      绝不能把掩码字符串当真实 key 写进磁盘。
    空字符串 / 普通字符串原样保留——用户清空或填新 key 都正常生效。
    """
    if isinstance(new, dict):
        out = {}
        for k, v in new.items():
            if k == "api_key" and isinstance(v, str) and v.startswith(_MASK_PREFIX):
                old = cur.get("api_key") if isinstance(cur, dict) else None
                if isinstance(old, str):
                    out[k] = old
                # else: 丢弃字段，保持 merge 语义下"没提就不动"
            else:
                sub = cur.get(k) if isinstance(cur, dict) else None
                out[k] = _unmask_config(v, sub)
        return out
    if isinstance(new, list):
        cur_list = cur if isinstance(cur, list) else []
        # 列表还原优先按 id 匹配（models 数组顺序可能被前端重排/增删，
        # 纯按位置会把 A 槽的掩码还原成 B 槽的 key）；没有 id 才退回按位置。
        def _find_cur(i, item):
            if isinstance(item, dict) and item.get("id") is not None:
                for c in cur_list:
                    if isinstance(c, dict) and c.get("id") == item.get("id"):
                        return c
                return None
            return cur_list[i] if i < len(cur_list) else None

        return [
            _unmask_config(x, _find_cur(i, x))
            for i, x in enumerate(new)
        ]
    return new

# ---------- conversations ----------
# conv_id 合法字符正则：只允许字母、数字、横线、下划线
_CONV_ID_RE = re.compile(r'^[a-zA-Z0-9_-]+$')

def conv_path(cid):
    """安全地构造会话文件路径，校验 cid 防止路径穿越。"""
    if not cid or not isinstance(cid, str) or not _CONV_ID_RE.match(cid):
        raise ValueError(f"invalid conversation id: {cid!r}")
    return os.path.join(CONV_DIR, f"{cid}.json")

def new_conversation(project_dir, first_text):
    cid = uuid.uuid4().hex[:12]
    title = (first_text or "新对话").strip().replace("\n", " ")[:30] or "新对话"
    conv = {
        "id": cid,
        "title": title,
        "project_dir": project_dir,
        "messages": [],
        "images": [],
        "created_at": time.time(),
        "updated_at": time.time(),
    }
    save_conversation(conv)
    return conv

def save_conversation(conv):
    """原子写：先写临时文件再 os.replace，避免写入中途崩溃导致会话丢失。"""
    p = conv_path(conv["id"])
    # 临时文件名必须带 pid + 随机串：并发保存（前台轮次 + 后台任务）时
    # 两个线程会争用同一个 .tmp，互相覆盖导致会话内容丢失。
    tmp = f"{p}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(conv, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    except Exception:
        # 写失败时清理残留 tmp，避免污染会话目录
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        raise

def load_conversation(cid):
    try:
        p = conv_path(cid)
    except ValueError:
        return None
    if not os.path.isfile(p):
        return None
    try:
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None

def _as_bool(v):
    """严格解析布尔值。

    为什么不用 bool()：`bool("false") == True`。对"是否放开删除文件权限"这类
    开关，把字符串 "false" 当成 True 等于**朝危险方向出错**，且不可逆。
    因此只认真正的 True / "true" / "1" / 1 / "yes" / "on"，其余全部当 False。
    """
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, str):
        return v.strip().lower() in ("true", "1", "yes", "on", "y")
    return False


def _norm_dir_key(p):
    """把项目目录归一成可比较的键（分隔符统一、去尾斜杠、Windows 下忽略大小写）。"""
    if not p or not isinstance(p, str):
        return ""
    s = os.path.normpath(p.replace("/", os.sep).replace("\\", os.sep))
    if os.name == "nt":
        s = s.lower()
    return s

def list_conversations(project_dir):
    out = []
    # 路径比较要归一再比：会话文件里的 project_dir 可能来自不同来源，
    # 分隔符/大小写/尾斜杠不一致（如 "C:/a/b" vs "C:\\a\\b"）时用 == 会
    # 静默漏掉整个会话 —— 表现为"聊过的东西没了"，极难排查（2026-09-16 踩到）。
    want = _norm_dir_key(project_dir)
    for fn in os.listdir(CONV_DIR):
        if not fn.endswith(".json") or fn.startswith("."):
            continue
        try:
            with open(os.path.join(CONV_DIR, fn), "r", encoding="utf-8") as f:
                c = json.load(f)
        except Exception:
            continue
        if _norm_dir_key(c.get("project_dir")) == want:
            out.append(c)
    out.sort(key=lambda x: x.get("updated_at", 0), reverse=True)
    return out

def _trash(path):
    """Move a file to .trash (rename, avoids unlink interception)."""
    try:
        dst = os.path.join(TRASH_DIR, os.path.basename(path) + f".{int(time.time()*1000)}")
        os.rename(path, dst)
        return True
    except Exception:
        try:
            os.remove(path)
            return True
        except Exception:
            return False

# ---------- routes ----------


_MAIN_CFG_KEYS = ("provider", "api_key", "base_url", "model", "id", "proxy",
                  "prompt_cache", "use_max_tokens")

def _build_fallback_cfgs(models, sel, limit=2):
    """给主模型挑备用模型，用于 providers.chat 的自动降级。

    选择策略：
      - 跳过主模型自身、以及显式 enabled=False 的模型；
      - 必须有 base_url 和 model（本地模型可以没有 api_key）；
      - 优先挑【不同 provider】的：同一家服务出问题往往一挂全挂，
        换一家才有意义；同 provider 的排在后面兜底；
      - 最多 limit 个，按 config.models 里的顺序稳定选取。
    """
    if not sel:
        return []
    primary = (sel.get("provider") or "openai-compatible").lower()
    cands = [m for m in (models or [])
             if m.get("enabled") is not False
             and m.get("id") != sel.get("id")
             and m.get("base_url") and m.get("model")]
    cands.sort(key=lambda m: 0 if (m.get("provider") or "").lower() != primary else 1)
    out = []
    for m in cands[:limit]:
        out.append({k: m.get(k) for k in
                    ("provider", "api_key", "base_url", "model", "id", "proxy") if k in m})
    return out

def _resolve_active_main(model_id=None):
    """解析出「当前生效」的主模型配置，逻辑与 /api/chat/agent 保持一致。

    优化提示词、翻译这类小功能若直接用顶层 config["main"] 静态槽位，用户在下拉
    框切换模型后它们不会跟着变（甚至可能用的是已被删掉 key 的旧槽位）。返回
    (main_cfg, sel)；models 为空时回退到 config["main"]。
    """
    models = config.get("models") or []
    mid = model_id or config.get("active_model_id")
    sel = None
    if mid:
        sel = next((m for m in models if m.get("id") == mid), None)
    if not sel:
        sel = next((m for m in models if m.get("enabled")), None) or (models[0] if models else None)
    if not sel:
        return dict(config.get("main") or {}), None
    main_cfg = {k: sel.get(k) for k in _MAIN_CFG_KEYS if k in sel}
    main_cfg["_fallback_cfgs"] = _build_fallback_cfgs(models, sel)
    return main_cfg, sel


def _safe_seg(s):
    """Allow only [A-Za-z0-9_-] in a trace path segment (anti-traversal)."""
    if not s:
        return ""
    return "".join(c for c in str(s) if c.isalnum() or c in "-_")[:64]
