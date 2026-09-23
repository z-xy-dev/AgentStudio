"""Flask server for the local AI coding client (Agent Studio)."""
import os
import sys
import re
import json
import uuid
import time
import threading
import queue
import copy
import subprocess

# 强制标准输出使用 UTF-8，避免 Windows 下中文乱码
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
os.environ.setdefault("PYTHONIOENCODING", "utf-8")

from flask import Flask, request, jsonify, Response, send_from_directory

import agent.loop as agent_loop
import agent.billing as billing
import agent.usage_store as usage_store
import agent.providers as providers
import agent.harness as harness
import agent.runstate as runstate
import agent.substate as substate

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
CONV_DIR = os.path.join(DATA_DIR, "conversations")
TRASH_DIR = os.path.join(CONV_DIR, ".trash")
os.makedirs(CONV_DIR, exist_ok=True)
os.makedirs(TRASH_DIR, exist_ok=True)

# DSH-inspired trace store: every agent run's full trajectory lives under data/traces
harness.set_trace_dir(os.path.join(DATA_DIR, "traces"))

CONFIG_PATH = os.path.join(BASE_DIR, "config.json")

app = Flask(__name__, static_folder=None)
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0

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
@app.after_request
def no_cache(resp):
    resp.headers["Cache-Control"] = "no-store, max-age=0"
    return resp

@app.route("/")
def index():
    resp = send_from_directory(BASE_DIR, "index.html")
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    return resp

@app.route("/static/<path:path>")
def static_files(path):
    resp = send_from_directory(os.path.join(BASE_DIR, "static"), path)
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    return resp

@app.route("/api/health")
def health():
    return jsonify({"ok": True})

@app.route("/api/config", methods=["GET"])
def get_config():
    # _config_error 让界面能把"配置读取失败"明确告诉用户，而不是静默用默认值
    # api_key 做掩码：局域网场景下 GET 明文回 key 等于裸奔；前端把掩码值
    # 原样传回时 POST 会还原成真实值，用户无感。
    out = _mask_config(config)
    # ★ 把"本进程内已被判定为 thinking 档（要求回传 reasoning_content）"的
    #   模型标注出来。这只是**提示**，绝不改动用户的选择——界面加个警示图标，
    #   让用户自己决定换不换（历史教训：曾经自作主张推荐/替换模型，结果把用户
    #   推向另一个同样不可用的档位）。
    try:
        from agent.providers import is_reasoning_blocked
        for m in (out.get("models") or []):
            if isinstance(m, dict) and is_reasoning_blocked(m.get("model")):
                m["reasoning_blocked"] = True
        _am = out.get("active_model_id")
        _active = next((m for m in (out.get("models") or [])
                        if isinstance(m, dict) and m.get("id") == _am), None)
        if _active and _active.get("reasoning_blocked"):
            out["active_model_blocked"] = True
    except Exception:
        pass
    return jsonify(out)

@app.route("/api/config", methods=["POST"])
def post_config():
    global config
    data = request.json or {}
    # merge to preserve keys not present in the form
    merged = load_config()
    # 先把前端原样传回的掩码 key 还原为真实值，再 merge。
    # baseline 必须用 merged（磁盘基线）而不是进程内 config：
    # 两者理论一致，但万一漂移，按进程内还原会把别的来源的真实 key 写进磁盘。
    data = _unmask_config(data, merged)
    for k, v in data.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k].update(v)
        else:
            merged[k] = v
    # 错误标记只是运行时提示，不该被写回磁盘
    wrote_ok = merged.pop("_config_error", None)
    config = merged
    save_config(config)
    return jsonify({"ok": True, "config_error": wrote_ok})

# 搜索额度缓存（Tavily /usage 官方限流：10 次 / 10 分钟）
_SEARCH_USAGE_CACHE = {"ts": 0.0, "data": None}
_SEARCH_USAGE_TTL = 60

@app.route("/api/balance", methods=["GET"])
def api_balance():
    """Query account balance for every enabled model (where supported).

    同时下发 ``peak_windows``（峰值计价时段，北京时间）：前端展示"预估花费"时
    需要按 peak_multiplier 加倍，但**时段判定必须由后端给出**——前端时钟可能是
    错的（时区/时间不准），且两份硬编码的"9-12 算高峰"迟早会漂移。
    """
    try:
        pw = harness.peak_windows_bj()
    except Exception:
        pw = []
    return jsonify({"balances": billing.query_all_balances(config),
                    "peak_windows": pw})

@app.route("/api/search/usage", methods=["GET"])
def api_search_usage():
    """联网搜索额度（Tavily 等）。官方 /usage 限流 10 次/10 分钟，故缓存 60s。"""
    import time as _time
    import requests as _rq
    cfg = config.get("search") or {}
    provider = (cfg.get("provider") or "auto").strip().lower()
    key = (cfg.get("api_key") or "").strip()
    eff = "tavily" if (provider in ("", "auto") and key) else provider
    if eff not in ("tavily", "brave"):
        return jsonify({"ok": True, "supported": False, "provider": eff or "bing",
                        "note": "当前为免 key 后端，不计费、无额度限制"})
    if not key:
        return jsonify({"ok": False, "supported": True, "provider": eff,
                        "error": "未配置 api_key"})
    now = _time.time()
    cached = _SEARCH_USAGE_CACHE.get("data")
    if cached and now - _SEARCH_USAGE_CACHE.get("ts", 0) < _SEARCH_USAGE_TTL:
        return jsonify(cached)
    try:
        proxy = (config.get("main") or {}).get("proxy") or None
        proxies = ({"http": proxy, "https": proxy} if proxy else None)
        if eff == "tavily":
            r = _rq.get("https://api.tavily.com/usage",
                        headers={"Authorization": "Bearer " + key,
                                 "Accept": "application/json"},
                        timeout=(5, 15), proxies=proxies)
            if r.status_code != 200:
                raise RuntimeError("HTTP %s: %s" % (r.status_code, (r.text or "")[:200]))
            d = r.json() or {}
            k = d.get("key") or {}
            acct = d.get("account") or {}
            used = k.get("usage")
            limit = k.get("limit")
            if limit is None:  # key 不限量时看账户套餐额度
                limit = acct.get("plan_limit")
                used = acct.get("plan_usage")
            used = int(used or 0)
            limit = int(limit) if limit is not None else None
            data = {
                "ok": True, "supported": True, "provider": "tavily",
                "plan": acct.get("current_plan") or "",
                "used": used, "limit": limit,
                "remaining": (max(0, limit - used) if limit is not None else None),
                "console_url": "https://app.tavily.com",
            }
        else:  # brave 没有公开的用量接口
            data = {"ok": True, "supported": False, "provider": "brave",
                    "note": "Brave 无公开用量接口，请到控制台查看",
                    "console_url": "https://brave.com/search/api/"}
        _SEARCH_USAGE_CACHE["ts"] = now
        _SEARCH_USAGE_CACHE["data"] = data
        return jsonify(data)
    except Exception as e:
        return jsonify({"ok": False, "supported": True, "provider": eff, "error": str(e)})

@app.route("/api/model_threshold", methods=["POST"])
def api_model_threshold():
    """Set the balance threshold (in the model's own currency) below which
    sending is hard-blocked. threshold <= 0 disables the block."""
    data = request.json or {}
    mid = data.get("model_id")
    try:
        thr = float(data.get("threshold"))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "bad threshold"}), 400
    if thr < 0:
        thr = 0
    models = config.get("models") or []
    found = False
    for m in models:
        if m.get("id") == mid:
            m["balance_threshold"] = thr
            found = True
            break
    if not found:
        return jsonify({"ok": False, "error": "unknown model"}), 404
    save_config(config)
    return jsonify({"ok": True, "threshold": thr})

@app.route("/api/usage", methods=["GET"])
def api_usage():
    """Return cumulative token usage per model id."""
    return jsonify({"usage": usage_store.get_all()})


# ── 省 token ROI 看板（2026-09-23 优化 #3）────────────────────────────
# 聚合 data/traces 下所有 run，算出：提示词缓存命中率、累计压缩/老化/移除
# 回收的上下文 token、按输入单价折算的预估节省。带 30s 进程内缓存，
# 避免前端每次轮询都扫 2500+ 个 trace 文件。
_TOKEN_STATS_CACHE = {"ts": 0, "data": None}
_TOKEN_STATS_TTL = 30


@app.route("/api/token-stats", methods=["GET"])
def api_token_stats():
    """Return cumulative token-saving ROI metrics aggregated from run traces."""
    now = time.time()
    if _TOKEN_STATS_CACHE["data"] is not None and now - _TOKEN_STATS_CACHE["ts"] < _TOKEN_STATS_TTL:
        return jsonify(_TOKEN_STATS_CACHE["data"])
    root = harness._root()
    prompt = cache_hit = saved = 0
    runs = model_steps = budget_steps = 0
    try:
        for conv in os.listdir(root):
            cd = os.path.join(root, conv)
            if not os.path.isdir(cd):
                continue
            for fn in os.listdir(cd):
                if not fn.endswith(".json"):
                    continue
                fp = os.path.join(cd, fn)
                try:
                    with open(fp, "r", encoding="utf-8", errors="replace") as f:
                        j = json.load(f)
                except Exception:
                    continue
                runs += 1
                for s in (j.get("steps") or []):
                    if s.get("kind") == "model":
                        model_steps += 1
                        prompt += int(s.get("prompt_tokens", 0) or 0)
                        cache_hit += int(s.get("cache_hit_tokens", 0) or 0)
                    elif s.get("kind") == "budget":
                        budget_steps += 1
                        saved += int(s.get("saved_tokens", 0) or 0)
    except Exception:
        pass
    cache_rate = round(cache_hit / prompt * 100, 2) if prompt else 0.0
    # 预估节省成本：压缩/老化回收的上下文 token，按当前主模型输入单价折算
    # （保守口径 —— 这些 token 原本会在后续每一轮都被重发，真实节省更大）。
    est_cost = 0.0
    try:
        active_id = (config or {}).get("active_model_id") or "main"
        price = harness.resolve_pricing(config, active_id)
        if price:
            unit = price["unit"] or 1000000
            est_cost = round(saved / unit * price["input"]
                             * harness.usd_to_cny_rate(config), 4)
    except Exception:
        est_cost = 0.0
    data = {
        "runs": runs,
        "model_steps": model_steps,
        "prompt_tokens": prompt,
        "cache_hit_tokens": cache_hit,
        "cache_hit_rate": cache_rate,
        "saved_tokens": saved,
        "budget_steps": budget_steps,
        "est_saved_cost_cny": est_cost,
        "usage": usage_store.get_all(),
    }
    _TOKEN_STATS_CACHE["ts"] = now
    _TOKEN_STATS_CACHE["data"] = data
    return jsonify(data)

@app.route("/api/conversations", methods=["GET"])
def api_list_conv():
    # ★ scope=all：跨项目列出**手机侧（企业微信）**的会话。
    #   手机侧会话固定挂在 default_project_dir 名下，用户一旦在界面上切了项目，
    #   它就彻底从列表里消失 —— 用户看到的是"手机上刚聊完，电脑列表里找不到"。
    #   这里只多带出 via=="wechat" 的，避免把别的项目的普通对话混进来。
    if request.args.get("scope") == "all":
        out = []
        for fn in os.listdir(CONV_DIR):
            if not fn.endswith(".json") or fn.startswith("."):
                continue
            try:
                with open(os.path.join(CONV_DIR, fn), "r", encoding="utf-8") as f:
                    c = json.load(f)
            except Exception:
                continue
            if c.get("via") == "wechat":
                out.append(c)
        out.sort(key=lambda x: x.get("updated_at", 0), reverse=True)
        return jsonify({"conversations": [{"id": c["id"], "title": c["title"],
                                           "updated_at": c.get("updated_at", 0),
                                           "via": c.get("via", "")} for c in out]})
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    convs = list_conversations(project_dir)
    # via 字段（如 "wechat"）带出去，前端才能在列表里标出"这条是手机微信那边来的"，
    # 否则微信会话混在普通会话里，用户根本认不出自己在手机上让它干了什么。
    return jsonify({"conversations": [{"id": c["id"], "title": c["title"],
                                       "updated_at": c.get("updated_at", 0),
                                       "via": c.get("via", "")} for c in convs]})

@app.route("/api/conversations/search", methods=["GET"])
def api_search_conv():
    """按关键词做会话全文检索。

    列表接口只返回 id/title/updated_at，而 title 默认是首条消息的前 30 字，
    于是"我记得聊过某个东西但忘了是哪次"就完全找不到——后续对话内容搜不到。
    这里补一个正文检索：标题命中就不必再扫正文（快），否则逐条 messages 找。

    做了两级上限：最多扫 200 个会话、每个会话最多 5 个片段，
    避免会话很多时把请求拖住。
    """
    project_dir = _safe_project_dir(request.args.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    q = (request.args.get("q") or "").strip()
    if not q:
        return jsonify({"results": []})
    q_lower = q.lower()
    max_conv, max_hits, ctx = 200, 5, 60
    results = []
    for c in list_conversations(project_dir)[:max_conv]:
        title = c.get("title") or ""
        title_hit = q_lower in title.lower()
        snippets = []
        if not title_hit:
            for m in (c.get("messages") or []):
                content = m.get("content")
                if not isinstance(content, str):
                    continue
                idx = content.lower().find(q_lower)
                if idx < 0:
                    continue
                start = max(0, idx - ctx)
                end = min(len(content), idx + len(q) + ctx)
                snippets.append(("…" if start > 0 else "")
                                + content[start:end]
                                + ("…" if end < len(content) else ""))
                if len(snippets) >= max_hits:
                    break
        if title_hit or snippets:
            results.append({
                "id": c["id"],
                "title": title,
                "updated_at": c.get("updated_at", 0),
                "title_hit": title_hit,
                "snippets": snippets,
            })
    return jsonify({"results": results})

@app.route("/api/conversations", methods=["POST"])
def api_new_conv():
    body = request.json or {}
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(body.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    conv = new_conversation(project_dir, body.get("message", ""))
    return jsonify({"id": conv["id"], "title": conv["title"]})

@app.route("/api/conversations/<cid>", methods=["GET"])
def api_get_conv(cid):
    conv = load_conversation(cid)
    if not conv:
        return jsonify({"error": "not found"}), 404
    return jsonify(conv)

@app.route("/api/conversations/<cid>", methods=["DELETE"])
def api_delete_conv(cid):
    try:
        p = conv_path(cid)
    except ValueError:
        return jsonify({"error": "invalid conversation id"}), 400
    if os.path.isfile(p):
        _trash(p)
    return jsonify({"ok": True})

@app.route("/api/conversations/<cid>", methods=["PUT"])
def api_update_conv(cid):
    """更新会话：支持重命名（title）与分叉写入（messages）。"""
    try:
        conv_path(cid)
    except ValueError:
        return jsonify({"error": "invalid conversation id"}), 400
    conv = load_conversation(cid)
    if not conv:
        return jsonify({"error": "not found"}), 404
    body = request.json or {}
    changed = False
    if "title" in body:
        t = (body.get("title") or "").strip()
        if t:
            conv["title"] = t[:200]
            changed = True
    if "messages" in body:
        msgs = body.get("messages")
        if isinstance(msgs, list):
            conv["messages"] = msgs
            changed = True
    if not changed:
        return jsonify({"error": "nothing to update"}), 400
    conv["updated_at"] = time.time()
    save_conversation(conv)
    return jsonify({"ok": True, "id": conv["id"], "title": conv["title"]})

@app.route("/api/conversations/clear", methods=["POST"])
def api_clear_conv():
    body = request.json or {}
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(body.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    for c in list_conversations(project_dir):
        _trash(conv_path(c["id"]))
    return jsonify({"ok": True})

@app.route("/api/conversations/clear_all", methods=["POST"])
def api_clear_all_conv():
    """Delete every conversation file regardless of project_dir (moved to .trash)."""
    deleted = 0
    for fn in os.listdir(CONV_DIR):
        if not fn.endswith(".json") or fn.startswith("."):
            continue
        if _trash(os.path.join(CONV_DIR, fn)):
            deleted += 1
    return jsonify({"ok": True, "deleted": deleted})

def _opt_len_limit(src: str) -> int:
    """「优化提示词」结果允许的最大字符数（启发式护栏）。

    ⚠️ 不能用「<= 原文 2 倍」一刀切：中文信息密度高，同一句话翻成英文往往是
    2~3 倍字符数，硬套 2 倍会把**正常的优化结果**判成"没优化"而原样退回，
    表现为按钮点了没反应（短中文提示词几乎必中）。这里按是否以中文为主放宽。
    """
    n = len(src or "")
    if not n:
        return 0
    cjk = sum(1 for ch in src if "\u4e00" <= ch <= "\u9fff")
    if cjk >= n * 0.3:            # 以中文为主：允许 4 倍，且至少 +60 字符余量
        return max(n * 4, n + 60)
    return max(int(n * 2.5), n + 40)   # 拉丁文为主：2.5 倍

@app.route("/api/optimize-prompt", methods=["POST"])
def optimize_prompt():
    """Optimize user prompt: compress + translate to English to save tokens."""
    body = request.json or {}
    text = body.get("text", "").strip()
    if not text:
        return jsonify({"optimized": "", "original": ""})
    if len(text) < 3:
        return jsonify({"optimized": text, "original": text, "note": "too_short"})

    try:
        from agent import providers
        main_cfg, _sel = _resolve_active_main(body.get("model_id"))
        sys_prompt = (
            "You are a prompt optimizer. Rewrite the user's input into a concise English instruction. "
            "Rules: (1) Keep the exact same intent and key details. (2) Remove pleasantries, "
            "redundancy, and filler. (3) Translate Chinese to English. (4) Keep it under 50% of the "
            "original length if possible. (5) Do not add extra instructions not in the original. "
            "(6) Output ONLY the optimized prompt, no explanation."
        )
        messages = [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": text},
        ]
        parts = []
        for ev in providers.chat(main_cfg, messages, max_tokens=300, temperature=0.3):
            if ev.get("type") == "text":
                parts.append(ev["text"])
            elif ev.get("type") == "error":
                return jsonify({"optimized": text, "original": text, "error": ev["message"]})
        optimized = "".join(parts).strip()
        if not optimized or len(optimized) > _opt_len_limit(text):
            optimized = text
        return jsonify({"optimized": optimized, "original": text})
    except Exception as e:
        return jsonify({"optimized": text, "original": text, "error": str(e)})

def _complete_cfg():
    """解析 Tab 补全用的模型配置：tab_complete 自配 > helper 槽位 > main 槽位。"""
    tc = config.get("tab_complete") or {}
    base = config.get("helper") or config.get("main") or {}
    return {
        "provider": tc.get("provider") or base.get("provider") or "",
        "model": tc.get("model") or base.get("model") or "",
        "base_url": tc.get("base_url") or base.get("base_url") or "",
        "api_key": tc.get("api_key") or base.get("api_key") or "",
        "proxy": tc.get("proxy") or base.get("proxy") or "",
    }

def _fim_wanted(cfg):
    """FIM（fill-in-the-middle）开关：auto=仅 DeepSeek（其 /beta/completions
    原生支持 prompt+suffix）；on=强制走任意 OpenAI 兼容 /completions；off=从不。"""
    mode = str((config.get("tab_complete") or {}).get("fim", "auto")).lower()
    if mode in ("off", "false", "0"):
        return False
    if mode in ("on", "true", "1"):
        return True
    return "deepseek.com" in (cfg.get("base_url") or "")

def _fim_url(base_url):
    """由 base_url 推导 FIM 端点。

    - DeepSeek：官方 FIM 挂在 https://api.deepseek.com/beta/completions，
      用户配置的 base_url 常带 /v1 后缀（chat 用），这里剥掉再拼 /beta/completions；
    - 其它 provider：OpenAI 旧式 /completions 同样支持 prompt+suffix。
    """
    base = (base_url or "").rstrip("/")
    if "deepseek.com" in base:
        return re.sub(r"/v1$", "", base) + "/beta/completions"
    return base + "/completions"

def _fim_complete(cfg, prefix, suffix):
    """FIM 补全：光标前文 prompt + 光标后文 suffix，中段由模型填。

    - DeepSeek 用 /beta/completions（官方 FIM 端点）；
    - 其它 provider（tab_complete.fim="on" 时）走通用 /completions；
    - 任何失败（HTTP 非 200 / 空响应 / 异常）返回空串，由调用方回退 chat 路径。
    """
    import requests as _rq
    url = _fim_url(cfg.get("base_url"))
    payload = {
        "model": cfg.get("model"),
        "prompt": prefix[-2000:],
        "suffix": suffix[:2000],
        "max_tokens": 96,
        "temperature": 0.1,
        "stream": False,
    }
    try:
        r = _rq.post(url, headers={
            "Authorization": "Bearer " + (cfg.get("api_key") or ""),
            "Content-Type": "application/json",
        }, json=payload, timeout=(5, 15),
            proxies=(({"http": cfg["proxy"], "https": cfg["proxy"]} if cfg.get("proxy") else None)))
        if r.status_code != 200:
            return ""
        text_out = ""
        try:
            text_out = ((r.json().get("choices") or [{}])[0].get("text")) or ""
        except Exception:
            return ""
        if not text_out:
            return ""
        text_out = text_out.replace("\r", "")
        # 模型偶尔会把前文整段回吐，去掉与输入尾部重叠的部分
        tail = prefix[-2000:]
        for n in range(min(200, len(tail)), 4, -1):
            if text_out.startswith(tail[-n:]):
                text_out = text_out[n:]
                break
        text_out = text_out.lstrip("\n")
        lines = text_out.split("\n")
        if len(lines) > 2:
            text_out = "\n".join(lines[:2])     # 与 ghost 展示一致：最多两行
        if len(text_out) > 160:
            text_out = text_out[:160]
        return text_out.rstrip()
    except Exception:
        return ""

@app.route("/api/complete", methods=["POST"])
def api_complete():
    """Tab 行内补全：用廉价快模型续写光标处内容，只返回「续写片段」本身。

    设计要点（对标 Cursor Tab 的本地轻量版）：
    - 只走 helper 槽位（免费/极低价模型，默认 GLM-4.5-Flash），不占用主模型额度；
    - max_tokens 很小 + temperature 低，追求快而不是全；
    - 编辑器场景带 suffix（光标后文）→ 优先 FIM 补全（中段填空，质量显著
      高于纯续写，尤其光标在函数中间时）；FIM 不可用自动回退 chat 路径；
    - 任何异常都静默返回空串，绝不影响正常输入。
    """
    body = request.json or {}
    text = body.get("text") or ""
    suffix = body.get("suffix") or ""
    lang = (body.get("lang") or "").strip()
    if len(text.strip()) < 6:
        return jsonify({"completion": ""})
    if not bool((config.get("tab_complete") or {}).get("enabled", True)):
        return jsonify({"completion": "", "note": "disabled"})
    try:
        cfg = _complete_cfg()
        if not cfg.get("api_key"):
            return jsonify({"completion": "", "error": "未配置可用模型"})
        # ---- FIM 优先：编辑器场景有光标后文，中段填空比纯续写准得多 ----
        if suffix and _fim_wanted(cfg):
            comp = _fim_complete(cfg, text, suffix)
            if comp:
                return jsonify({"completion": comp, "via": "fim"})
            # FIM 失败 → 落到下面的 chat 路径（不用 suffix，纯续写兜底）
        sys_prompt = (
            "你是一个行内自动补全引擎（类似 Cursor 的 Tab 补全）。\n"
            "严格规则：\n"
            "1. 只输出「紧接着用户光标位置继续写下去」的内容，绝对不要重复用户已经写过的部分。\n"
            "2. 不要输出任何解释、前后缀、markdown 代码围栏（```）。\n"
            "3. 长度控制在 1~2 行、不超过 120 个字符，宁可短不要长。\n"
            "4. 用户在写代码就补完这行代码并保持缩进；在写中文/自然语言就补完这句话。\n"
            "5. 不要思考，直接给出续写结果。"
        )
        tail = text[-2000:]
        user_msg = tail + (("\n\n(语言：%s)" % lang) if lang else "")
        # 直连 OpenAI 兼容端点：可以关掉推理模型的 thinking，避免 token 全烧在思考上、正文返回空
        import requests as _rq
        url = (cfg.get("base_url") or "").rstrip("/") + "/chat/completions"
        payload = {
            "model": cfg.get("model"),
            "messages": [{"role": "system", "content": sys_prompt},
                         {"role": "user", "content": user_msg}],
            "max_tokens": 72,
            "temperature": 0.1,
            "stream": False,
        }
        if "bigmodel.cn" in (cfg.get("base_url") or ""):
            payload["thinking"] = {"type": "disabled"}
        r = _rq.post(url, headers={
            "Authorization": "Bearer " + (cfg.get("api_key") or ""),
            "Content-Type": "application/json",
        }, json=payload, timeout=(5, 15),
            proxies=(({"http": cfg["proxy"], "https": cfg["proxy"]} if cfg.get("proxy") else None)))
        j = r.json()
        comp = ""
        try:
            comp = ((j.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        except Exception:
            comp = ""
        if not comp:
            # 兜底：某些推理模型把内容放在 reasoning_content
            try:
                comp = ((j.get("choices") or [{}])[0].get("message") or {}).get("reasoning_content") or ""
            except Exception:
                comp = ""
        comp = comp.replace("```", "").replace("\r", "")
        # 模型偶尔会把输入整段回吐，去掉与输入尾部重叠的部分
        for n in range(min(200, len(tail)), 4, -1):
            if comp.startswith(tail[-n:]):
                comp = comp[n:]
                break
        comp = comp.lstrip("\n")
        lines = comp.split("\n")
        if len(lines) > 2:
            comp = "\n".join(lines[:2])
        if len(comp) > 160:
            comp = comp[:160]
        return jsonify({"completion": comp.rstrip()})
    except Exception as e:
        return jsonify({"completion": "", "error": str(e)})

@app.route("/api/translate", methods=["POST"])
def api_translate():
    """Translate text. target=zh -> Chinese, target=en -> English."""
    body = request.json or {}
    text = body.get("text", "").strip()
    target = body.get("target", "zh")  # default: translate to Chinese
    if not text:
        return jsonify({"translated": "", "original": ""})

    try:
        from agent import providers
        # ★ 优先用前端选择的模型，回退到 main config
        model_id = body.get("model_id")
        model_cfg = None
        if model_id:
            for m in config.get("models", []):
                if m.get("id") == model_id and m.get("enabled", True):
                    model_cfg = m
                    break
        if not model_cfg:
            model_cfg = config.get("main") or {}
        # ★ 用线程+超时防止翻译卡死整个请求
        import threading, queue as _q
        result_q = _q.Queue()
        def _do_translate():
            try:
                if target == "zh":
                    sys_prompt = (
                        "You are a translator. Translate the following text into natural, fluent Chinese. "
                        "Rules: (1) Keep technical terms in English when appropriate. (2) Output ONLY the translation. "
                        "(3) Preserve code blocks, variable names, and file paths as-is."
                    )
                else:
                    sys_prompt = (
                        "You are a translator. Translate the following text into natural, concise English. "
                        "Rules: (1) Keep technical terms appropriate for developers. (2) Output ONLY the translation. "
                        "(3) Preserve code blocks, variable names, and file paths as-is."
                    )
                messages = [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": text},
                ]
                parts = []
                for ev in providers.chat(model_cfg, messages, max_tokens=800, temperature=0.2):
                    if ev.get("type") == "text":
                        parts.append(ev["text"])
                    elif ev.get("type") == "error":
                        result_q.put({"translated": text, "original": text, "error": ev["message"]})
                        return
                translated = "".join(parts).strip()
                if not translated:
                    translated = text
                result_q.put({"translated": translated, "original": text})
            except Exception as e:
                result_q.put({"translated": text, "original": text, "error": str(e)})

        t = threading.Thread(target=_do_translate, daemon=True)
        t.start()
        try:
            result = result_q.get(timeout=10)  # 10秒超时
            return jsonify(result)
        except Exception:
            return jsonify({"translated": text, "original": text, "error": "translate_timeout"})
    except Exception as e:
        return jsonify({"translated": text, "original": text, "error": str(e)})

# 从 models 槽位复制到 runtime["main"] 的字段白名单。
# ⚠️ 任何「按模型配置、且 providers 层会读」的开关都必须登记在这里，
#    否则用户在模型里配了也传不到 providers —— proxy 曾漏在这里，导致需要
#    走代理的模型直接连不上；prompt_cache / use_max_tokens 是同一类坑。
#    两个构造点（对话 / 后台自动化）共用此常量，避免以后再漏改一处。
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

@app.route("/api/chat/agent", methods=["POST"])
def chat_agent():
    body = request.json or {}
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(body.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    new_user = {"content": body.get("message", ""), "images": body.get("images") or []}
    cid = body.get("conversation_id") or ""
    if cid and load_conversation(cid):
        conv = load_conversation(cid)
    else:
        conv = new_conversation(project_dir, new_user["content"])
    # 按 turn（而非会话）登记中止标记：多标签打开同一会话互不干扰。
    # turn_id 会随 conv_created 事件下发，前端停止时带回，只停自己这一轮。
    turn_id = uuid.uuid4().hex
    _register_turn(conv["id"], turn_id)
    # 长任务运行态：立刻落盘。这样即使这一轮跑到一半服务没了（崩溃 / 宿主回收
    # 进程），下次启动也能告诉用户"有个任务没跑完、做到哪了"，而不是一片空白。
    runstate.start(conv["id"], turn_id,
                   user_text=str(new_user.get("content") or ""),
                   project_dir=project_dir,
                   model_id=str(config.get("active_model_id") or ""))
    history = conv.get("messages", [])
    q = queue.Queue()
    # 让前端尽早拿到会话 id，便于立即停止（新建会话的第一条也能立刻 abort）
    q.put({"type": "conv_created", "conversation_id": conv["id"], "turn_id": turn_id})
    turn_images = []

    def emit(ev):
        if ev.get("type") == "image":
            turn_images.append({k: ev.get(k) for k in ("url", "data", "prompt")})
        if ev.get("type") == "usage":
                try:
                    u = ev.get("usage") or {}
                    usage_store.record(
                        ev.get("model_id") or "main",
                        u.get("prompt_tokens", 0),
                        u.get("completion_tokens", 0),
                        u.get("total_tokens", 0),
                        u.get("prompt_cache_hit_tokens", 0),
                    )
                except Exception:
                    pass
        # ── 长任务运行态：从事件流里捡进度 ──
        # 刻意放在 server 侧而不是 loop.py 里：loop 一行都不用改，回归面最小。
        try:
            _ty = ev.get("type")
            if _ty == "tool":
                _nm = str(ev.get("name") or "")
                _inp = ev.get("input")
                _hint = ""
                if isinstance(_inp, dict):
                    for _k in ("path", "file_path", "command", "query", "pattern"):
                        if _inp.get(_k):
                            _hint = str(_inp[_k])[:120]
                            break
                runstate.update(turn_id,
                                last_action=(("%s %s" % (_nm, _hint)).strip() if _hint else _nm),
                                bump=1)
            elif _ty == "text":
                runstate.update(turn_id, last_text=str(ev.get("text") or ""), bump=1)
            elif _ty == "done":
                runstate.update(turn_id, last_text=str(ev.get("text") or ""), force=True)
                runstate.finish(turn_id, runstate.STATUS_DONE)
            elif _ty == "aborted":
                runstate.finish(turn_id, runstate.STATUS_ABORTED, "用户中止")
            elif _ty == "error":
                runstate.update(turn_id,
                                last_text=str(ev.get("message") or ""), force=True)
                runstate.finish(turn_id, runstate.STATUS_ERROR,
                                str(ev.get("message") or "")[:200])
        except Exception:
            # 运行态只是"事后查断点"的辅助信息，绝不能因为它把主流程搞挂
            pass
        q.put(ev)

    # 直生图标记：前端生图按钮设为 true，绕过主模型直接调 Wanx
    direct_image = bool(body.get("direct_image"))
    img_prompt = body.get("image_prompt") or new_user["content"]
    img_size = body.get("image_size")

    # 继续生成标记：前端点击"继续生成"时为 true，AI 将基于已有的历史继续输出
    is_continue = bool(body.get("continue"))
    if is_continue:
        # 继续模式：不添加新用户消息，添加一个内部"请继续"的提示
        # 让 AI 从上次停止的地方继续
        new_user = {"content": "请继续刚才的回答，从你上次停下的地方接着说。", "images": []}

    def permission_callback(name, args, reason="", force=False):
        perm_id = uuid.uuid4().hex
        # 加锁创建 PENDING 条目
        with _LOCK:
            PENDING[perm_id] = {"event": threading.Event(), "decision": None}
        # force=True 表示破坏性/高风险操作，前端的"总是允许"白名单不得自动放行
        q.put({"type": "permission_request", "perm_id": perm_id, "tool": name,
               "input": args, "reason": reason or "", "force": bool(force)})
        # event.wait 不需要锁（阻塞操作）
        PENDING[perm_id]["event"].wait(timeout=600)
        # 加锁读取结果并清理条目
        with _LOCK:
            d = PENDING[perm_id].get("decision")
            del PENDING[perm_id]
        return d is True

    def plan_callback(plan_data):
        """Submit a plan for user approval. Blocks until user decides.

        ★ 三态返回（与 agent/tools/task.py 的 _plan 契约一致）：
          True  → 用户点了批准；
          False → 用户**显式**点了拒绝（他看到了计划）；
          None  → 等待超时，或事件没能送达（页面刷新/SSE 断连）——
                  这**不是**用户拒绝了方案，绝不能伪装成 False。

        旧实现是 `return d is True`，把「超时」和「显式拒绝」压成同一个
        False，agent 于是收到"❌ 计划被用户拒绝，请根据用户反馈调整方案"，
        在一个压根没人看过计划的情况下，跑去向用户索要"调整意见"——
        白烧一轮 token，用户还一头雾水（2026-09-18 实测踩到）。
        """
        plan_id = uuid.uuid4().hex
        # 加锁创建 PLAN_APPROVAL 条目
        # plan 内容一并存进来：plan_ready 是一次性 SSE 事件，页面刷新后就丢了，
        # 留着内容才能让前端重连/刷新后通过 /api/plan/pending 把它捞回来。
        with _LOCK:
            PLAN_APPROVAL[plan_id] = {"event": threading.Event(), "decision": None,
                                      "plan": plan_data, "conv_id": conv["id"],
                                      "created_at": time.time()}
        q.put({"type": "plan_ready", "plan_id": plan_id, "plan": plan_data})
        # event.wait 不需要锁（阻塞操作）
        # ★ 超时给了 3600s（原 600s）：用户可能在长任务里离开一会儿再回来，
        #   10 分钟就判「无人审批」太急；wakeup 由 plan_ready 驱动，长一点无成本。
        _timeout = float((config.get("agent") or {}).get("plan_approval_timeout", 3600) or 3600)
        got = PLAN_APPROVAL[plan_id]["event"].wait(timeout=_timeout)
        # 加锁读取结果并清理条目
        with _LOCK:
            ent = PLAN_APPROVAL.get(plan_id) or {}
            d = ent.get("decision")
            PLAN_APPROVAL.pop(plan_id, None)
        if not got or d is None:
            # 超时 / 通道没送达：明确告诉上层"这次没人审批"，由 _plan 决定怎么措辞
            _log(f"[Plan] 未在 {int(_timeout)}s 内收到审批（plan_id={plan_id}），按“通道无法确认”返回")
            return None
        return d is True

    def abort_check():
        # 读取本轮自己的中止标记（加锁与其它写方互斥）
        with _LOCK:
            return ABORT.get(turn_id, False)

    def inject_poll():
        """取走本轮信箱里所有待注入的插话（取走即清空，避免同一句被反复注入）。

        agent 循环在每个轮次边界调用一次。返回非空 list 时，loop 会把它们作为
        user 消息追加进 messages 并回报一条 notice —— 用户由此知道"补充确实被收到了"。
        """
        with _LOCK:
            items = INJECT.pop(turn_id, None)
        if not items:
            return []
        _log(f"[插话] conv={conv['id']} turn={turn_id} 注入 {len(items)} 条补充")
        # 逐条 emit 回执：前端据此把"插话中…"的气泡转成"已送达"。
        # 走 emit（而非 q.put）是为了让这些回执也进 _turn_notices、随会话落盘。
        for _t in items:
            try:
                emit({"type": "inject_ack", "text": _t, "at": time.time()})
            except Exception:
                pass
        return items

    # resolve the chat model: prefer an explicit per-request model_id (so a single
    # conversation can be continued by different models), fall back to global active
    runtime = copy.deepcopy(config)
    models = config.get("models") or []
    req_model_id = body.get("model_id") or config.get("active_model_id")
    sel = None
    if req_model_id:
        sel = next((m for m in models if m.get("id") == req_model_id), None)
    if not sel:
        sel = next((m for m in models if m.get("enabled")), None) or (models[0] if models else None)
    if sel:
        # 必须带上 proxy：键列表里漏了它，主模型在需要走代理的环境里会直接连不上
        runtime["main"] = {k: sel.get(k) for k in _MAIN_CFG_KEYS if k in sel}
        # 主模型挂掉/限流时自动降级到其它已配置模型（providers.chat 消费）
        runtime["main"]["_fallback_cfgs"] = _build_fallback_cfgs(models, sel)

    # ── 余额实时监控回调（传给 agent 循环，每轮复查一次）──
    # 返回 (stop: bool, message: str)。设计要点：
    #   * 用带 20s 缓存的 query_balance_cached，不会每轮都打服务商接口；
    #   * 再加一层"上次查询时间"节流（30s），长任务也不会被查爆；
    #   * 跨过阈值只提醒一次 —— 记住是否已提醒，同一区间不重复发，
    #     解决"一直警告、一直截断任务"的体验问题；充值回到阈值以上后
    #     自动重置，下次再跌破会再提醒一次。
    # 余额的"事前"拦截在下方（发送前），这里是"事中"监控（任务跑起来之后）。
    _bal_state = {"last_query": 0.0, "warned": False}

    def balance_watch(run_cost_cny=0.0):
        try:
            _thr = float((sel or {}).get("balance_threshold") or 0)
            if not sel or _thr <= 0:
                return False, ""
            import time as _t
            _now = _t.time()
            if _now - _bal_state["last_query"] < 30.0:
                return False, ""
            _bal_state["last_query"] = _now
            _bres = billing.query_balance_cached(sel)
            if not (_bres.get("supported") and _bres.get("ok")
                    and _bres.get("balance") is not None):
                return False, ""   # 查不到就不误判，宁可放过
            _bal = float(_bres["balance"])
            if _bal >= _thr:
                _bal_state["warned"] = False    # 已充值恢复，下次跌破可再提醒
                return False, ""
            if _bal_state["warned"]:
                # 已经提醒过一次且还没充值 —— 不再重复发、也不再打断
                return False, ""
            _bal_state["warned"] = True
            _sym = "¥" if _bres.get("currency") == "CNY" else ("$" if _bres.get("currency") == "USD" else "")
            _lbl = sel.get("label") or sel.get("id") or "当前模型"
            _msg = (f"⛔ 余额不足，已暂停任务：{_lbl} 当前余额 "
                    f"{_sym}{_bal:.2f}，低于你设的阈值 {_sym}{_thr:.2f}。\n"
                    f"已完成的部分都保留了。充值后余额回到阈值以上，"
                    f"发送任意消息即可继续；也可以在「📊 用量/余额」面板调整阈值。")
            return True, _msg
        except Exception as _e:
            _log(f"[balance_watch] 检查失败（忽略，不打断任务）: {_e}")
            return False, ""

    # ---- 余额低于阈值：直接拦截发送（服务端权威拦截）----
    thr = float((sel or {}).get("balance_threshold") or 0)
    if sel and thr > 0:
        bres = billing.query_balance_cached(sel)
        if bres.get("supported") and bres.get("ok") and bres.get("balance") is not None:
            if float(bres["balance"]) < thr:
                sym = "¥" if bres.get("currency") == "CNY" else ("$" if bres.get("currency") == "USD" else "")
                msg = (f"⛔ 余额不足，已拦截发送：当前余额 {sym}{float(bres['balance']):.2f} "
                       f"低于阈值 {sym}{thr:.2f}。请充值，或在「📊 用量/余额」面板调高阈值。")
                # 本轮不会真正开始（没有 worker），必须清掉登记，否则泄漏
                _unregister_turn(conv["id"], turn_id)
                blocked_headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}

                def blocked_gen():
                    yield f"data: {json.dumps({'type': 'error', 'message': msg, 'code': 'balance_blocked'}, ensure_ascii=False)}\n\n"
                    yield f"data: {json.dumps({'type': 'stream_end'}, ensure_ascii=False)}\n\n"

                return Response(blocked_gen(), mimetype="text/event-stream", headers=blocked_headers)

    # ---- 后台异步 Agent：任务在独立线程跑，前端通过通知 SSE 接收完成事件 ----
    # 这样用户在后台任务运行期间仍可继续聊（原 chat SSE 已关闭）。
    if body.get("background"):
        task_id = uuid.uuid4().hex[:12]
        allow_write = bool((config.get("background") or {}).get("allow_write", False))
        bg_buf = []
        # 转后台：前台 turn 不会再有 worker 收尾（后面直接 return bgen()），
        # 先清掉前台登记，给后台任务登记自己的 turn（整会话 abort 能命中它）
        _unregister_turn(conv["id"], turn_id)
        bg_turn_id = uuid.uuid4().hex
        _register_turn(conv["id"], bg_turn_id)
        with _LOCK:
            BG_TURNS.add(bg_turn_id)

        def bemit(ev):
            if ev.get("type") == "usage":
                try:
                    u = ev.get("usage") or {}
                    usage_store.record(ev.get("model_id") or "main",
                                       u.get("prompt_tokens", 0), u.get("completion_tokens", 0),
                                       u.get("total_tokens", 0),
                                       u.get("prompt_cache_hit_tokens", 0))
                except Exception:
                    pass
            # ★ 后台任务的活动必须实时可见（2026-09-19"又停了"：后台跑 8 分钟 UI 纹丝
            #   不动、任务列表冻结、通知零条——bemit 原来只攒 bg_buf（仅收尾判产出用），
            #   运行期间前端零感知，用户必然以为卡死）。现在把用户可感知的事件实时
            #   广播到通知流（浏览器常开的 /api/notifications，notify_all 扇出）：
            #     notice      → 进度/审查/续写/限流提醒（前端 toast）
            #     todo_update → 任务面板实时刷新
            #     tool        → 状态栏显示当前工具（剥离 output/input 大载荷）
            #     error       → 失败必须立刻吭声
            #   text/thinking/tool_calls 不转发：量大且通知流只放摘要级信息；
            #   事件带 background/conversation_id/task_id，前端据此区分与归属。
            _t = ev.get("type")
            if _t in ("notice", "todo_update", "error", "tool"):
                try:
                    fwd = {"type": _t, "background": True,
                           "conversation_id": conv["id"], "task_id": task_id}
                    if _t == "notice":
                        fwd["text"] = ev.get("text", "")
                    elif _t == "todo_update":
                        fwd["todos"] = ev.get("todos") or []
                    elif _t == "tool":
                        fwd.update({"name": ev.get("name"), "status": ev.get("status"),
                                    "input": ev.get("input") or {},
                                    "tool_id": ev.get("tool_id")})
                    elif _t == "error":
                        fwd["message"] = ev.get("message", "")
                    notify_all(fwd)
                except Exception:
                    pass  # 转发失败绝不影响任务本身
            with _LOCK:
                # 后台任务可能跑很久，事件无上限地攒着会持续增长直到 OOM。
                # 只保留最近 N 条（bg_buf 仅用于收尾时判定是否有产出）。
                bg_buf.append(ev)
                if len(bg_buf) > 500:
                    del bg_buf[:250]

        def bperm(name, args):
            # 只读工具自动放行；写/执行类受 config.background.allow_write 控制
            if name in READONLY_TOOLS:
                return True
            return allow_write

        def bplan(plan_data):
            return True

        def babort():
            # 原先恒为 False，后台任务点了中止也停不下来，只能等它自然跑完。
            # 后台任务有自己的 turn 登记：不带 turn_id 的整会话 abort 能命中它。
            with _LOCK:
                return ABORT.get(bg_turn_id, False)

        def bg_worker():
            # ★ 产出共享容器（2026-09-19 根治）：之前 run_agent 抛异常时 produced
            #   是内部局部变量，server 只能拿到 [user]，跑了几十轮的产出整段丢失。
            #   传入容器后异常分支也能保留全部已产出消息，落盘不丢内容。
            _produced_box = []
            try:
                # 后台任务**不支持插话**（inject_poll 不传）：它在独立线程跑、前端
                # 的 chat SSE 已关闭，没有承载"插话回执"的通道；用户要补充信息，
                # 正常做法是等通知或直接发新消息。这不是漏改。
                produced = agent_loop.run_agent(
                    new_user, history, project_dir, runtime, bemit, bperm, babort,
                    conv_id=conv["id"], plan_callback=bplan, balance_watch=balance_watch,
                    produced_out=_produced_box, turn_id=bg_turn_id)
            except Exception as e:
                try:
                    friendly = agent_loop._friendly_error(e)
                except Exception:
                    friendly = str(e)
                # 异常时保留容器里已产出的全部消息（至少含 user_msg + 已完成轮次），
                # 而不是像旧代码那样重置成只有 user 一条。
                produced = list(_produced_box) or [
                    {"role": "user", "content": new_user.get("content", "")}]
                notify_all({"type": "notice", "text": f"⚠️ 后台任务失败：{friendly}"})
            # 落盘：以磁盘最新内容为底，追加本次任务产出，避免覆盖并发前台轮次
            _now = time.time()
            turn_model = (sel or {}).get("id") or "main"
            for m in produced:
                if m.get("role") == "assistant":
                    m["model_id"] = turn_model
                if "timestamp" not in m:
                    m["timestamp"] = _now
            latest = load_conversation(conv["id"]) or conv
            base = latest.get("messages", []) if isinstance(latest, dict) else []
            conv["messages"] = base + produced
            conv["last_model_id"] = turn_model
            conv["updated_at"] = time.time()
            save_conversation(conv)
            summary = ""
            for m in reversed(produced):
                if m.get("role") == "assistant":
                    summary = (m.get("content") or "")[:140]
                    break
            notify_all({"type": "background_done", "task_id": task_id,
                        "conversation_id": conv["id"], "summary": summary,
                        "allow_write": allow_write})

        def _bg_wrapped():
            # 收尾清理后台 turn 登记（无论成功、失败还是被中止）
            try:
                bg_worker()
            finally:
                _unregister_turn(conv["id"], bg_turn_id)

        threading.Thread(target=_bg_wrapped, daemon=True).start()

        def bgen():
            yield f"data: {json.dumps({'type': 'conv_created', 'conversation_id': conv['id'], 'turn_id': turn_id}, ensure_ascii=False)}\n\n"
            yield f"data: {json.dumps({'type': 'background_started', 'task_id': task_id, 'turn_id': bg_turn_id}, ensure_ascii=False)}\n\n"
            note = "🚀 已转入后台运行，完成后会通知你"
            if not allow_write:
                note += "（写/执行类工具本次被禁止，需在设置开启 background.allow_write）"
            yield f"data: {json.dumps({'type': 'notice', 'text': note}, ensure_ascii=False)}\n\n"
            yield f"data: {json.dumps({'type': 'stream_end'}, ensure_ascii=False)}\n\n"

        return Response(bgen(), mimetype="text/event-stream",
                        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    def worker():
        # /clear 需要在本函数内重新绑定外层的 history（让清空真正生效），
        # 没有 nonlocal 的话这里的赋值会变成 worker 的局部变量，
        # 反而让后面读取 history 的那一行抛 UnboundLocalError。
        nonlocal history
        try:
            # ── Slash command expansion ──
            raw_text = new_user.get("content", "")
            # Load user-defined custom slash commands from project config
            custom_commands = {}
            custom_cmd_path = os.path.join(project_dir, ".agentstudio", "slash_commands.json")
            if os.path.isfile(custom_cmd_path):
                try:
                    import json as _json_custom
                    with open(custom_cmd_path, "r", encoding="utf-8") as f:
                        raw_custom = _json_custom.load(f)
                    if isinstance(raw_custom, dict):
                        for k, v in raw_custom.items():
                            # Normalize: ensure keys start with /
                            if not k.startswith("/"):
                                k = "/" + k
                            if isinstance(v, str):
                                custom_commands[k] = v
                            elif isinstance(v, dict) and "prompt" in v:
                                custom_commands[k] = v["prompt"]
                except Exception:
                    pass

            # Build the full command list: built-in + custom (custom overrides built-in)
            builtin_commands = ['/fix', '/explain', '/test', '/refactor', '/review', '/compress', '/clear', '/help']
            all_command_names = builtin_commands + [c for c in custom_commands.keys() if c not in builtin_commands]

            slash_cmd = None
            raw_stripped = raw_text.strip()
            for cmd in all_command_names:
                if raw_stripped.startswith(cmd + ' ') or raw_stripped == cmd:
                    slash_cmd = cmd
                    break

            slash_prompts = {
                '/fix': "请检查并修复当前项目中的错误。先用 SearchCodebase 搜索相关代码，定位问题，然后用 Edit 工具修复。修复后说明你改了什么以及为什么。",
                '/explain': "请解释以下代码或概念。先用 SearchCodebase 搜索相关代码，然后清晰地解释其工作原理、设计意图和关键细节。",
                '/test': "请为指定功能编写测试。先搜索相关代码理解接口，然后编写覆盖主要场景的测试用例。",
                '/refactor': "请重构指定代码。先搜索理解当前实现，然后在不改变功能的前提下提升代码质量（可读性、性能、结构）。说明重构前后的对比。",
                '/review': "请审查代码。调用 CodeReview 工具对当前项目的变更进行代码审查，检查 bug、安全问题、性能问题和代码质量。审查完成后给出总结和改进建议。",
                '/compress': "请总结到目前为止的对话内容，压缩上下文以便后续继续讨论。",
                '/clear': None,
                '/help': None,
            }
            # Merge custom commands (override built-in if same name)
            slash_prompts.update(custom_commands)

            if slash_cmd == '/clear':
                # 必须同时清空 history：它持有的是旧 list 对象的引用，
                # 只给 conv["messages"] 重新绑定空 list，下面 `history + produced`
                # 又会把整段旧历史拼回来落盘，/clear 等于完全没生效。
                history = []
                conv["messages"] = []
                save_conversation(conv)
                emit({"type": "text", "text": "🧹 对话已清空，开始全新对话。"})
                _ts = time.time()
                produced = [
                    {"role": "user", "content": raw_text, "timestamp": _ts},
                    {"role": "assistant", "content": "🧹 对话已清空，开始全新对话。", "timestamp": _ts},
                ]
            elif slash_cmd == '/help':
                help_text = "📋 **可用命令：**\n\n" \
                    "| 命令 | 说明 |\n|---|---|\n" \
                    "| /fix | 搜索并修复代码错误 |\n" \
                    "| /explain | 解释代码或概念 |\n" \
                    "| /test | 编写测试用例 |\n" \
                    "| /refactor | 重构代码 |\n" \
                    "| /review | 审查代码变更 |\n" \
                    "| /compress | 压缩对话上下文 |\n" \
                    "| /clear | 清空对话 |\n" \
                    "| /help | 显示帮助 |\n\n" \
                    "也可使用 @file:路径 引用文件，@codebase:查询 搜索代码库。"
                emit({"type": "text", "text": help_text})
                _ts = time.time()
                produced = [
                    {"role": "user", "content": raw_text, "timestamp": _ts},
                    {"role": "assistant", "content": help_text, "timestamp": _ts},
                ]
            elif slash_cmd and slash_cmd in slash_prompts:
                prompt = slash_prompts[slash_cmd]
                user_extra = raw_text[len(slash_cmd):].strip()
                if user_extra:
                    new_user["content"] = f"{prompt}\n\n用户附加说明：{user_extra}"
                else:
                    new_user["content"] = prompt

            # ── @-mention context expansion ──
            raw_text = new_user.get("content", "")
            expanded_parts = []
            import re as _re_mod
            for m in _re_mod.finditer(r'@file:(\S+)', raw_text):
                # 必须做越界校验：@file:../../../../etc/passwd 会被原样 join
                # 并读进 prompt，属于任意文件读取 + 提示词注入
                fp, perr = _resolve_in_project(m.group(1), project_dir)
                if perr:
                    continue
                if os.path.isfile(fp):
                    try:
                        with open(fp, 'r', encoding='utf-8', errors='replace') as f:
                            content = f.read()[:8000]
                        expanded_parts.append(f"\n--- @file:{m.group(1)} ---\n{content}\n--- end ---")
                    except Exception:
                        pass
            for m in _re_mod.finditer(r'@folder:(\S+)', raw_text):
                folder_path, perr = _resolve_in_project(m.group(1), project_dir)
                if perr:
                    continue
                if os.path.isdir(folder_path):
                    try:
                        from agent.ignore import load_ignore
                        is_ignored = load_ignore(project_dir)
                        file_contents = []
                        total_chars = 0
                        max_total = 12000  # 单个 folder 最多 12k 字符
                        max_files = 20
                        count = 0
                        for root, dirs, fnames in os.walk(folder_path):
                            # 过滤忽略的目录
                            dirs[:] = [d for d in dirs if not is_ignored(
                                os.path.relpath(os.path.join(root, d), project_dir).replace("\\", "/"))]
                            for fn in sorted(fnames):
                                if count >= max_files or total_chars >= max_total:
                                    break
                                fp = os.path.join(root, fn)
                                rel = os.path.relpath(fp, project_dir).replace("\\", "/")
                                if is_ignored(rel):
                                    continue
                                # 只读取文本文件
                                ext = os.path.splitext(fn)[1].lower()
                                text_exts = {'.py','.js','.ts','.tsx','.jsx','.json','.md','.txt','.yaml','.yml','.toml','.ini','.cfg','.css','.scss','.less','.html','.vue','.svelte','.sql','.sh','.bat','.ps1','.go','.rs','.java','.kt','.c','.cpp','.h','.rb','.php','.swift'}
                                if ext not in text_exts:
                                    continue
                                try:
                                    with open(fp, 'r', encoding='utf-8', errors='replace') as f:
                                        content = f.read()
                                    # 每个文件最多 2000 字符
                                    if len(content) > 2000:
                                        content = content[:2000] + "\n... (truncated)"
                                    file_contents.append(f"\n--- {rel} ---\n{content}\n--- end ---")
                                    total_chars += len(content)
                                    count += 1
                                except Exception:
                                    continue
                            if count >= max_files or total_chars >= max_total:
                                break
                        if file_contents:
                            header = f"\n═══ @folder:{m.group(1)} ({count} files, ~{total_chars} chars) ═══\n"
                            expanded_parts.append(header + "\n".join(file_contents) + f"\n═══ end of @folder:{m.group(1)} ═══\n")
                    except Exception:
                        pass
            for m in _re_mod.finditer(r'@codebase:(\S+)', raw_text):
                try:
                    from agent.codeindex import search_codebase
                    results = search_codebase(project_dir, m.group(1), top_k=5, config=config)
                    if results:
                        ctx = "\n--- @codebase search results ---\n"
                        for r in results:
                            ctx += f"\n{r['path']}:{r['start_line']} (score={r['score']})\n{r.get('preview','')[:500]}\n"
                        ctx += "--- end ---\n"
                        expanded_parts.append(ctx)
                except Exception:
                    pass
            # ── $skill-name: explicit skill invocation ──
            for m in _re_mod.finditer(r'\$([a-zA-Z][\w-]*)', raw_text):
                skill_id = m.group(1).lower()
                try:
                    from agent.context import load_available_skills
                    skills = load_available_skills(project_dir)
                    skill = skills.get(skill_id)
                    if skill:
                        ctx = (
                            f"\n═══ Skill: {skill['name']} ═══\n"
                            f"{skill['content']}\n"
                            f"═══ end of skill ═══\n"
                        )
                        expanded_parts.append(ctx)
                except Exception:
                    pass
            if expanded_parts:
                new_user["content"] = raw_text + "\n" + "\n".join(expanded_parts)
            # ★ 实时保存：先把用户消息写入磁盘，避免生成过程中刷新页面导致消息丢失、
            #   显示空白欢迎页（看起来像"会话进不去"）。
            if not is_continue and slash_cmd not in ('/clear', '/help'):
                try:
                    _ts = time.time()
                    _user_msg = {
                        "role": "user",
                        "content": new_user.get("content", ""),
                        "images": new_user.get("images") or [],
                        "timestamp": _ts,
                    }
                    conv["messages"] = history + [_user_msg]
                    conv["updated_at"] = _ts
                    save_conversation(conv)
                except Exception as _e:
                    _log(f"[实时保存-用户消息] 失败: {type(_e).__name__}: {_e}")
            if slash_cmd in ('/clear', '/help'):
                pass  # already handled above, skip agent loop
            elif direct_image:
                # 直生图：绕过 LLM，直接调 Wanx（不依赖主模型工具调用能力）
                img_cfg = config.get("image") or {}
                if not img_cfg.get("api_key"):
                    raise RuntimeError("未配置生图 key（设置 → 图片生成 → API Key）")
                emit({"type": "text", "text": f"🎨 正在生成图片：{img_prompt[:80]}"})
                try:
                    urls = providers.generate_image(img_cfg, img_prompt, size=img_size, n=1)
                except Exception as e:
                    raise RuntimeError(f"{type(e).__name__}: {e}") from e
                for u in urls:
                    try:
                        data = providers.fetch_image_b64(u)
                    except Exception:
                        data = u
                    emit({"type": "image", "url": u, "data": data, "prompt": img_prompt})
                emit({"type": "text", "text": f"✅ 已生成 {len(urls)} 张图片（{img_size or '1024*1024'}）"})
                _ts = time.time()
                produced = [
                    {"role": "user", "content": new_user["content"], "images": new_user.get("images") or [], "timestamp": _ts},
                    {"role": "assistant", "content": f"已为您生成图片：{img_prompt}", "images": turn_images, "timestamp": _ts},
                ]
            else:
                produced = agent_loop.run_agent(new_user, history, project_dir, runtime,
                                               emit, permission_callback, abort_check,
                                               conv_id=conv["id"], plan_callback=plan_callback,
                                               balance_watch=balance_watch,
                                               inject_poll=inject_poll, turn_id=turn_id)
        except Exception as e:
            # ★ 以前这里只抛一句原始异常（如 "PermissionError: [WinError 32]..."）
            #   就结束，用户根本看不懂、也不知道该怎么办——表现为"AI 突然停了啥也不说"。
            #   改为：人话原因 + 可执行的下一步建议；并且保住用户这条消息，
            #   否则 produced=[] 会让用户的提问连历史都进不去，刷新页面就消失了。
            try:
                friendly = agent_loop._friendly_error(e)
            except Exception:
                friendly = str(e)
            q.put({"type": "notice", "text": f"⚠️ 执行中断：{friendly}"})
            q.put({"type": "error", "message": f"{friendly}\n\n原始信息：{type(e).__name__}: {e}"})
            produced = [{
                "role": "user",
                "content": new_user.get("content", ""),
                "images": new_user.get("images") or [],
                "timestamp": time.time(),
            }]
        # attach generated images to the assistant message that called ImageGen
        if turn_images:
            for m in produced:
                if m.get("role") == "assistant" and m.get("tool_calls"):
                    if any(tc["function"]["name"] == "ImageGen" for tc in m["tool_calls"]):
                        m["images"] = turn_images
                        # 只截断 ImageGen 自己的 tool 结果。原写法按"本轮所有
                        # tool_call_id"匹配，会把同一轮里并行执行的其它工具
                        # （Read / Bash 等）输出一并抹掉，模型下一轮就看不到
                        # 那些结果了。
                        img_ids = {tc["id"] for tc in m["tool_calls"]
                                   if tc["function"]["name"] == "ImageGen"}
                        for tm in produced:
                            if tm.get("role") == "tool" and tm.get("tool_call_id") in img_ids:
                                tm["content"] = "[已生成图片，见上方消息]"
                        break
        # tag each produced turn with the model that generated it, so a single
        # conversation can visibly mix multiple models (and resume under any of them)
        turn_model = (sel or {}).get("id") or "main"
        _now = time.time()
        for m in produced:
            if m.get("role") == "assistant":
                m["model_id"] = turn_model
            if "timestamp" not in m:
                m["timestamp"] = _now
        conv["last_model_id"] = turn_model
        conv["messages"] = history + produced
        conv["updated_at"] = time.time()
        # save_conversation 若抛异常，worker 会在发 stream_end 之前死掉，
        # 而 gen() 里的 `q.get()` 没有 timeout，会永久阻塞 → 前端转圈卡死、
        # 线程也泄漏。这里兜底保证 stream_end 一定送达。
        try:
            save_conversation(conv)
            q.put({"type": "saved", "conversation_id": conv["id"]})
        except Exception as e:
            _log(f"[保存会话] 失败: {type(e).__name__}: {e}")
            q.put({"type": "error", "message": f"保存会话失败: {e}"})
        q.put({"type": "stream_end"})

    def _worker_wrapped():
        # 包一层：无论 worker 正常结束、异常还是 /clear 分支退出，
        # 都要清掉本轮的 turn 登记，否则 ACTIVE_TURNS / ABORT 会缓慢泄漏
        try:
            worker()
        finally:
            # 兜底收尾：正常路径会先 finish(done/aborted/error)，这里 finish 会
            # 发现记录已被取走而直接返回；只有"异常退出、没人显式收尾"时才生效，
            # 避免留下一条永远 running 的幽灵记录。
            try:
                runstate.finish(turn_id, runstate.STATUS_ERROR, "worker 异常结束")
            except Exception:
                pass
            leftover = _unregister_turn(conv["id"], turn_id)
            if leftover:
                # ★ 插话晚到竞态：POST /api/inject 时 turn 还在登记里（POST 成功），
                #   但 worker 紧接着跑完了，文本没人取。绝不能静默丢——
                #   明确告诉前端"这条没送进去"，让它把气泡标红、提示用户重发。
                q.put({"type": "inject_rejected",
                       "reason": f"任务已结束，{len(leftover)} 条插话没来得及被 AI 取走（请作为新消息重新发送）",
                       "texts": leftover})

    threading.Thread(target=_worker_wrapped, daemon=True).start()

    def gen():
        # SSE 流式生成器：异常时发送 error 事件后优雅退出，避免连接异常断开
        try:
            while True:
                ev = q.get()
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
                if ev.get("type") == "stream_end":
                    break
        except Exception as e:
            # 生成器异常：发送错误事件通知前端，然后发送 stream_end 正常结束
            error_payload = json.dumps(
                {"type": "error", "message": f"{type(e).__name__}: {e}"},
                ensure_ascii=False,
            )
            yield f"data: {error_payload}\n\n"
            end_payload = json.dumps({"type": "stream_end"}, ensure_ascii=False)
            yield f"data: {end_payload}\n\n"

    return Response(gen(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

@app.route("/api/permission", methods=["POST"])
def api_permission():
    body = request.json or {}
    perm_id = body.get("perm_id")
    decision = body.get("decision")  # true / false
    # 加锁读取并更新 PENDING 条目
    with _LOCK:
        pend = PENDING.get(perm_id)
        if pend:
            pend["decision"] = bool(decision)
            pend["event"].set()
            return jsonify({"ok": True})
    return jsonify({"ok": False, "error": "unknown perm_id"})

@app.route("/api/plan/pending", methods=["GET"])
def api_plan_pending():
    """列出当前所有"等待用户审批"的计划。

    存在的理由：`plan_ready` 是随聊天 SSE 一次性下发的事件，用户刷新页面、
    切标签或断线重连之后，那个弹窗就再也回不来了 —— 而 agent 正在
    plan_callback 里阻塞等待（最长 plan_approval_timeout 秒）。结果是两边
    互相干等：agent 等审批，用户不知道有东西在等他。
    前端在启动 / 重连 / 切换会话时拉这个接口，把漏掉的计划补弹出来。

    可选 query: conversation_id —— 只看某个会话的待审批计划。
    """
    cid = (request.args.get("conversation_id") or "").strip()
    with _LOCK:
        items = []
        for pid, ent in PLAN_APPROVAL.items():
            if cid and ent.get("conv_id") != cid:
                continue
            items.append({
                "plan_id": pid,
                "plan": ent.get("plan") or {},
                "conversation_id": ent.get("conv_id"),
                "created_at": ent.get("created_at"),
            })
    # 新的排前面
    items.sort(key=lambda x: x.get("created_at") or 0, reverse=True)
    return jsonify({"ok": True, "plans": items})

@app.route("/api/plan", methods=["POST"])
def api_plan_approve():
    """Approve or reject a plan submitted by the agent."""
    body = request.json or {}
    plan_id = body.get("plan_id")
    decision = body.get("decision")  # true=approve, false=reject
    # 加锁读取并更新 PLAN_APPROVAL 条目
    with _LOCK:
        pa = PLAN_APPROVAL.get(plan_id)
        if pa:
            pa["decision"] = bool(decision)
            pa["event"].set()
            return jsonify({"ok": True})
    return jsonify({"ok": False, "error": "unknown plan_id"})

@app.route("/api/chat/abort/<cid>", methods=["POST"])
def api_abort(cid):
    """中止一轮（或整个会话的全部活跃轮次）。

    - 带 turn_id（body JSON）→ 只停那一轮：多标签打开同一会话时，
      各标签只停自己发出的请求，互不干扰；
    - 不带 turn_id → 兼容旧语义，停掉该会话所有活跃轮次（含后台任务）。
    """
    # 旧客户端可能不带 JSON body（fetch 无 Content-Type），silent 避免 415
    body = request.get_json(silent=True) or {}
    tid = body.get("turn_id")
    with _LOCK:
        if tid:
            ABORT[tid] = True
        else:
            for active_tid in ACTIVE_TURNS.get(cid, set()):
                ABORT[active_tid] = True
    return jsonify({"ok": True})

@app.route("/api/inject", methods=["POST"])
def api_inject():
    """插话（追加对话）：给正在执行的那一轮补充信息，不打断它。

    语义与 /api/chat/agent 的区别很关键：
      - /api/chat/agent 开一轮新的 agent 运行；
      - /api/inject **不开**新一轮，只把文本塞进该轮的信箱，由 agent 循环在
        下一个轮次边界（即将调用模型之前）取走，作为一条 user 消息追加进
        messages —— 于是模型带着这条补充继续回答**原来的问题**。

    为什么按 turn_id 而不是 conv_id：用户可能在 A 标签页跑着任务、同时在 B 标签页
    看同一个会话。按会话投递会把 B 的补充塞进 A 的任务里，和 ABORT 当初踩的是同一个坑。

    返回 ok=False 是**正常结果**而非异常：那一轮恰好已经结束（turn_id 已被清理）时，
    正确做法是告诉用户"这条没送进去"，让他作为新消息发送 —— 绝不能假装成功。
    """
    body = request.json or {}
    cid = body.get("conversation_id") or ""
    tid = body.get("turn_id") or ""
    text = (body.get("text") or "").strip()
    if not text:
        return jsonify({"ok": False, "error": "补充内容为空"}), 400
    if len(text) > MAX_INJECT_CHARS:
        return jsonify({"ok": False,
                        "error": f"补充内容过长（{len(text)} 字，上限 {MAX_INJECT_CHARS} 字）"}), 400
    with _LOCK:
        # turn_id 缺失时退化为"该会话唯一活跃轮"（只有一个时才能确定投给谁）；
        # 有多个活跃轮却让调用方瞎猜，宁可明确拒绝。
        if not tid:
            actives = list(ACTIVE_TURNS.get(cid, set()))
            if len(actives) == 1:
                tid = actives[0]
            elif len(actives) > 1:
                return jsonify({"ok": False,
                                "error": "该会话有多个任务在跑，无法确定插话目标（请刷新页面后重试）"}), 409
        if not tid or tid not in ACTIVE_TURNS.get(cid, set()):
            return jsonify({"ok": False,
                            "error": "这一轮已经结束了，插话没有落脚点（请直接作为新消息发送）"}), 409
        if tid in BG_TURNS:
            # 后台任务明确不支持插话：它跑在独立线程，没有实时回执通道，
            # "收下但用户永远看不到回执"和静默丢失一样糟。
            return jsonify({"ok": False,
                            "error": "后台任务暂不支持插话（无实时回执通道）。请等任务完成通知后再发新消息"}), 409
        INJECT.setdefault(tid, []).append(text)
        _log(f"[插话] conv={cid} turn={tid} 已入信箱（{len(text)} 字，待注入 {len(INJECT[tid])} 条）")
    return jsonify({"ok": True, "turn_id": tid})

def _find_interrupted_run(turn_id, conv_id=""):
    for r in runstate.list_interrupted(conv_id=conv_id or None, limit=200):
        if str(r.get("turn_id")) == str(turn_id):
            return r
    return None


@app.route("/api/runs/interrupted", methods=["GET"])
def api_runs_interrupted():
    """列出被中断的长任务，供前端弹「继续」卡片。"""
    cid = request.args.get("conv_id") or ""
    try:
        items = runstate.list_interrupted(conv_id=cid or None)
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500
    return jsonify({"runs": items, "count": len(items)})


@app.route("/api/runs/<turn_id>/resume", methods=["POST"])
def api_runs_resume(turn_id):
    """把断点翻译成一条「继续」指令文本，交回前端发送。

    刻意不在这里自动开新一轮：中断时的上下文未必可信（半截工具输出、未落盘的
    diff、做到一半的编辑），让机器自己接着跑容易在错误前提上狂奔。这里只负责
    把"做到哪了"摆清楚，按不按下发送键由用户决定。
    """
    body = request.json or {}
    cid = body.get("conversation_id") or request.args.get("conv_id") or ""
    rec = _find_interrupted_run(turn_id, cid)
    if not rec:
        return jsonify({"error": "找不到这条未完成的任务（可能已被清理或已恢复）"}), 404
    # ★ 子任务断点并入续跑指令（2026-09-23）：主任务的 resume 只知道"做到哪"，
    #   不知道"派出去的子任务各自做到哪"。没有这一段，续跑会把已跑 20 轮的
    #   子任务从零重做。summarize_for_resume 只摆事实 + 给建议，不自动续跑，
    #   与"由用户决定要不要继续"的哲学一致。
    resume_text = runstate.build_resume_prompt(rec)
    try:
        _sub_sum = substate.summarize_for_resume(rec.get("conv_id", ""), str(turn_id))
        if _sub_sum:
            resume_text = resume_text + "\n" + _sub_sum
    except Exception:
        pass  # 子任务断点只是辅助信息，取不到不影响主任务续跑
    return jsonify({
        "ok": True,
        "conversation_id": rec.get("conv_id", ""),
        "turn_id": str(turn_id),
        "resume_text": resume_text,
        "run": rec,
    })


@app.route("/api/runs/<turn_id>/discard", methods=["POST"])
def api_runs_discard(turn_id):
    """用户选择「放弃」：删掉记录，不再提示。"""
    try:
        ok = runstate.discard(turn_id)
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500
    return jsonify({"ok": bool(ok)})


@app.route("/api/notifications")
def api_notifications():
    """Server -> browser push channel for out-of-band events (background task done, notices).

    The chat stream is per-request and closes when a run finishes; background tasks need a
    separate long-lived channel to tell the UI they completed. The browser opens one
    EventSource to this endpoint and we fan out every notify_all() event to all subscribers.
    """
    q = queue.Queue(maxsize=500)
    with NOTIFY_LOCK:
        NOTIFY_QUEUES.add(q)

    def gen():
        try:
            yield f"data: {json.dumps({'type': 'notify_hello'}, ensure_ascii=False)}\n\n"
            while True:
                try:
                    ev = q.get(timeout=15)
                except queue.Empty:
                    # 心跳：既保活连接，也让"客户端已断开"能在 yield 时被发现，
                    # 否则 q.get() 会永久阻塞、SSE 线程与 NOTIFY_QUEUES 条目都回收不掉。
                    yield ": ping\n\n"
                    continue
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        except GeneratorExit:
            pass
        finally:
            with NOTIFY_LOCK:
                NOTIFY_QUEUES.discard(q)

    return Response(gen(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

@app.route("/api/fs/list", methods=["GET"])
def api_fs_list():
    """列出子目录，供"选择项目目录"弹窗浏览使用。

    安全策略：这个接口必须能向上浏览（否则没法挑一个别的项目目录），
    但不能放任枚举整块磁盘。折中为限定在"用户 home + 当前项目目录"
    这两个根之内，超出即拒绝。
    """
    roots = []
    home = os.path.expanduser("~")
    if home and os.path.isdir(home):
        roots.append(os.path.normpath(os.path.abspath(home)))
    default_pd = _safe_project_dir(config["server"]["default_project_dir"])
    if default_pd:
        roots.append(os.path.normpath(os.path.abspath(default_pd)))
    if not roots:
        return jsonify({"path": None, "parent": None, "entries": [],
                        "error": "no browsable root"}), 400

    path = request.args.get("path") or roots[0]
    full = os.path.normpath(os.path.abspath(path))

    def _within(child, parent):
        try:
            return os.path.commonpath([child, parent]) == parent
        except ValueError:
            return False

    if not any(_within(full, r) for r in roots):
        return jsonify({"path": path, "parent": None, "entries": [],
                        "error": "路径越界"}), 403
    path = full
    try:
        entries = []
        parent = os.path.dirname(path) if os.path.abspath(path) != os.path.abspath(os.path.splitdrive(path)[0] + os.sep) else None
        for name in sorted(os.listdir(path)):
            full = os.path.join(path, name)
            if os.path.isdir(full):
                entries.append({"name": name, "path": full, "dir": True})
        return jsonify({"path": path, "parent": parent, "entries": entries})
    except Exception as e:
        return jsonify({"path": path, "parent": None, "entries": [], "error": str(e)})

@app.route("/api/fs/tree", methods=["GET"])
def api_fs_tree():
    """获取项目目录的完整文件树（带 .gitignore 过滤）"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"tree": [], "error": "invalid project_dir"}), 400
    # ?depth=abc 不是合法整数时，原写法会在 try 之外抛 ValueError 变成 500
    try:
        depth = int(request.args.get("depth", 2))
    except (TypeError, ValueError):
        depth = 2
    try:
        from agent.ignore import load_ignore
        is_ignored = load_ignore(project_dir)
        tree = _build_file_tree(project_dir, project_dir, depth, is_ignored)
        return jsonify({"tree": tree, "project_dir": project_dir})
    except Exception as e:
        return jsonify({"tree": [], "error": str(e)}), 500

@app.route("/api/memory", methods=["GET", "POST"])
def api_memory():
    """读取或更新项目记忆"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent.memory import load_memory_md, load_memory_json, save_memory_md, add_lesson
    if request.method == "GET":
        md = load_memory_md(project_dir)
        data = load_memory_json(project_dir)
        return jsonify({"markdown": md, "structured": data})
    elif request.method == "POST":
        body = request.get_json(force=True)
        action = body.get("action", "save")
        if action == "save":
            cat = body.get("category", "project_facts")
            text = body.get("text", "")
            add_lesson(project_dir, cat, text)
            return jsonify({"ok": True, "message": f"已保存到 {cat}"})
        elif action == "rewrite":
            save_memory_md(project_dir, body.get("content", ""))
            return jsonify({"ok": True, "message": "记忆已更新"})
        return jsonify({"ok": False, "message": f"未知 action: {action}"}), 400

@app.route("/api/fs/whitelist", methods=["GET"])
def api_fs_whitelist():
    """获取文件系统白名单配置"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent.fs_access import load_whitelist_config, get_allowed_dirs
    cfg = load_whitelist_config(project_dir)
    allowed = get_allowed_dirs(project_dir)
    return jsonify({
        "mode": cfg.get("mode", "project_only"),
        "enabled": cfg.get("enabled", True),
        "directories": cfg.get("directories", []),
        "allowed_dirs": allowed,
    })

@app.route("/api/fs/whitelist", methods=["POST"])
def api_fs_whitelist_add():
    """添加目录到白名单"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    body = request.get_json(force=True)
    directory = body.get("directory", "").strip()
    if not directory:
        return jsonify({"ok": False, "error": "directory 不能为空"}), 400

    from agent.fs_access import add_directory
    ok, msg = add_directory(project_dir, directory)
    return jsonify({"ok": ok, "message": msg})

@app.route("/api/fs/whitelist", methods=["DELETE"])
def api_fs_whitelist_remove():
    """从白名单移除目录"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    body = request.get_json(force=True)
    directory = body.get("directory", "").strip()
    if not directory:
        return jsonify({"ok": False, "error": "directory 不能为空"}), 400

    from agent.fs_access import remove_directory
    ok, msg = remove_directory(project_dir, directory)
    return jsonify({"ok": ok, "message": msg})

@app.route("/api/fs/whitelist/mode", methods=["POST"])
def api_fs_whitelist_mode():
    """设置访问模式：project_only | whitelist | unrestricted"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    body = request.get_json(force=True)
    mode = body.get("mode", "").strip()

    from agent.fs_access import set_mode
    ok, msg = set_mode(project_dir, mode)
    if not ok:
        return jsonify({"ok": False, "error": msg}), 400
    return jsonify({"ok": True, "message": msg})

@app.route("/api/mcp/servers", methods=["GET"])
def api_mcp_servers():
    """列出所有已配置的 MCP 服务器及状态"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent.mcp_client import get_mcp_manager, load_mcp_config
    mgr = get_mcp_manager(project_dir)
    servers = mgr.list_servers()
    return jsonify({"servers": servers})

@app.route("/api/mcp/servers", methods=["POST"])
def api_mcp_servers_add():
    """添加 MCP 服务器配置"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    body = request.get_json(force=True)
    name = body.get("name", "").strip()
    command = body.get("command", "").strip()
    args_list = body.get("args", []) or []
    env = body.get("env", {}) or {}
    # 远程传输：http（Streamable HTTP）/ sse（旧版 HTTP+SSE）
    transport = (body.get("transport") or "").strip().lower()
    url = (body.get("url") or "").strip()
    headers = body.get("headers", {}) or {}
    proxy = (body.get("proxy") or "").strip()
    timeout = body.get("timeout")

    if not name:
        return jsonify({"ok": False, "error": "name 不能为空"}), 400
    if "/" in name or "\\" in name or ".." in name:
        return jsonify({"ok": False, "error": "非法的服务器名称"}), 400
    # 没显式给 transport 时按配置形状推断（有 url → http，有 command → stdio）
    if not transport:
        transport = "http" if url else ("stdio" if command else "")
    if transport not in ("stdio", "http", "sse"):
        return jsonify({"ok": False, "error": f"不支持的传输类型: {transport}"}), 400
    if transport == "stdio" and not command:
        return jsonify({"ok": False, "error": "stdio 传输需要填写 command"}), 400
    if transport in ("http", "sse") and not url:
        return jsonify({"ok": False, "error": "http / sse 传输需要填写 url"}), 400
    if transport in ("http", "sse") and not str(url).lower().startswith(("http://", "https://")):
        return jsonify({"ok": False, "error": "url 必须是 http:// 或 https:// 开头"}), 400

    from agent.mcp_client import load_mcp_config, save_mcp_config, normalize_server_cfg
    servers = load_mcp_config(project_dir)
    entry = {
        "transport": transport,
        "command": command,
        "args": args_list,
        "env": env,
        "url": url,
        "headers": headers,
        "proxy": proxy,
    }
    if timeout:
        entry["timeout"] = timeout
    servers[name] = normalize_server_cfg(entry)
    save_mcp_config(project_dir, servers)
    # 否则 MCPManager 的缓存配置不会更新，界面上"加了看不到"
    try:
        from agent.mcp_client import get_mcp_manager
        get_mcp_manager(project_dir).reload()
    except Exception:
        pass
    return jsonify({"ok": True, "name": name, "transport": transport})

@app.route("/api/mcp/servers/<name>", methods=["DELETE"])
def api_mcp_servers_remove(name):
    """删除 MCP 服务器配置"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    if "/" in name or "\\" in name or ".." in name:
        return jsonify({"ok": False, "error": "非法的服务器名称"}), 400

    from agent.mcp_client import load_mcp_config, save_mcp_config, get_mcp_manager
    servers = load_mcp_config(project_dir)
    if name not in servers:
        return jsonify({"ok": False, "error": "服务器不存在"}), 404

    del servers[name]
    save_mcp_config(project_dir, servers)

    # Stop the server if running，并让缓存的配置重新读盘（否则界面上"删了还在"）
    mgr = get_mcp_manager(project_dir)
    if name in mgr._servers:
        try:
            mgr._servers[name].stop()
        except Exception:
            pass
        del mgr._servers[name]
    mgr.reload()

    return jsonify({"ok": True})

@app.route("/api/mcp/servers/<name>/tools", methods=["GET"])
def api_mcp_server_tools(name):
    """获取某个 MCP 服务器提供的工具列表"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent.mcp_client import get_mcp_manager
    mgr = get_mcp_manager(project_dir)
    client = mgr._get_or_start_server(name)
    if not client:
        return jsonify({"error": "无法连接到 MCP 服务器"}), 500
    tools = client.list_tools()
    return jsonify({"tools": tools})

# ============ 工作流（Workflow） ============

def _wf_model_override(model_id):
    """工作流步骤指定 model_id 时构建运行时配置（复用主链路的解析与 fallback）。"""
    runtime = copy.deepcopy(config)
    main_cfg, _sel = _resolve_active_main(model_id)
    runtime["main"] = main_cfg
    return runtime

@app.route("/api/workflows", methods=["GET"])
def api_workflows_list():
    """列出工作流 + 最近运行记录"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import workflow as agent_workflow
    return jsonify({
        "workflows": agent_workflow.load_workflows(project_dir),
        "runs": agent_workflow.list_runs(project_dir, limit=20),
    })

@app.route("/api/workflows", methods=["POST"])
def api_workflows_save():
    """新建 / 更新工作流（按 id upsert）"""
    body = request.json or {}
    project_dir = _safe_project_dir(body.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import workflow as agent_workflow
    ok, err = agent_workflow.upsert_workflow(project_dir, body.get("workflow") or {})
    if not ok:
        return jsonify({"error": err}), 400
    return jsonify({"ok": True})

@app.route("/api/workflows/<wf_id>", methods=["DELETE"])
def api_workflows_delete(wf_id):
    project_dir = _safe_project_dir(request.args.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import workflow as agent_workflow
    ok = agent_workflow.delete_workflow(project_dir, wf_id)
    return jsonify({"ok": bool(ok)})

@app.route("/api/workflows/<wf_id>/run", methods=["POST"])
def api_workflows_run(wf_id):
    """后台运行一个工作流，立即返回 run_id（前端轮询进度）"""
    body = request.json or {}
    project_dir = _safe_project_dir(body.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import workflow as agent_workflow
    wf = next((w for w in agent_workflow.load_workflows(project_dir) if w.get("id") == wf_id), None)
    if not wf:
        return jsonify({"error": "工作流不存在"}), 404

    variables = body.get("variables") or {}
    allow_write = bool((config.get("background") or {}).get("allow_write", False))
    run_id = agent_workflow.new_run_id()

    def _worker():
        agent_workflow.run_workflow(
            project_dir, wf, config, variables=variables,
            readonly_tools=READONLY_TOOLS, allow_write=allow_write,
            model_override_fn=_wf_model_override, run_id=run_id,
        )

    threading.Thread(target=_worker, daemon=True).start()
    return jsonify({"ok": True, "started": True, "run_id": run_id})

@app.route("/api/workflows/runs/<run_id>", methods=["GET"])
def api_workflow_run_detail(run_id):
    project_dir = _safe_project_dir(request.args.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import workflow as agent_workflow
    run = agent_workflow.load_run(project_dir, run_id)
    if not run:
        return jsonify({"error": "运行记录不存在"}), 404
    return jsonify({"run": run})

@app.route("/api/workflows/runs/<run_id>/abort", methods=["POST"])
def api_workflow_run_abort(run_id):
    body = request.json or {}
    project_dir = _safe_project_dir(body.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import workflow as agent_workflow
    ok = agent_workflow.abort_run(run_id)
    return jsonify({"ok": bool(ok)})

# ============ Git 工作台 ============

def _git_project():
    project_dir = _safe_project_dir(request.args.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return None
    return project_dir

@app.route("/api/git/status", methods=["GET"])
def api_git_status():
    project_dir = _git_project()
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import gitpanel
    return jsonify(gitpanel.git_status(project_dir))

@app.route("/api/git/log", methods=["GET"])
def api_git_log():
    project_dir = _git_project()
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import gitpanel
    limit = min(int(request.args.get("limit", 30) or 30), 100)
    return jsonify(gitpanel.git_log(project_dir, limit))

@app.route("/api/git/remotes", methods=["GET"])
def api_git_remotes():
    project_dir = _git_project()
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import gitpanel
    return jsonify(gitpanel.git_remotes(project_dir))

@app.route("/api/git/stage", methods=["POST"])
def api_git_stage():
    body = request.json or {}
    project_dir = _safe_project_dir(body.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import gitpanel
    r = gitpanel.git_stage(project_dir, body.get("paths") or [],
                           unstage=bool(body.get("unstage")))
    return jsonify(r)

@app.route("/api/git/commit", methods=["POST"])
def api_git_commit():
    body = request.json or {}
    project_dir = _safe_project_dir(body.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import gitpanel
    return jsonify(gitpanel.git_commit(project_dir, body.get("message") or ""))

@app.route("/api/git/push", methods=["POST"])
def api_git_push():
    body = request.json or {}
    project_dir = _safe_project_dir(body.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import gitpanel
    return jsonify(gitpanel.git_push(project_dir,
                                     remote=body.get("remote") or "origin",
                                     branch=body.get("branch") or None,
                                     set_upstream=bool(body.get("set_upstream"))))

@app.route("/api/git/pull", methods=["POST"])
def api_git_pull():
    body = request.json or {}
    project_dir = _safe_project_dir(body.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import gitpanel
    return jsonify(gitpanel.git_pull(project_dir,
                                     remote=body.get("remote") or "origin",
                                     branch=body.get("branch") or None))

@app.route("/api/git/diff", methods=["POST"])
def api_git_diff():
    body = request.json or {}
    project_dir = _safe_project_dir(body.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import gitpanel
    return jsonify(gitpanel.git_diff(project_dir, body.get("path") or "",
                                     staged=bool(body.get("staged")),
                                     untracked=bool(body.get("untracked"))))

@app.route("/api/git/ai-message", methods=["POST"])
def api_git_ai_message():
    """AI 根据变更 diff 生成一条 commit message。"""
    body = request.json or {}
    project_dir = _safe_project_dir(body.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import gitpanel
    diff_text = gitpanel.collect_diff_for_ai(project_dir)
    if not diff_text.strip():
        return jsonify({"message": "", "error": "没有可生成信息的改动"})
    prompt = gitpanel.build_commit_message_prompt(diff_text)
    try:
        from agent import providers
        # providers.chat 接收的是单个模型槽位（含 base_url/model/api_key）——
        # 必须经 _resolve_active_main 解析出当前生效槽位（与主链路/工作流一致）
        main_cfg, _sel = _resolve_active_main(None)
        parts, errs = [], []
        for ev in providers.chat(main_cfg, [
                {"role": "system", "content": "你是 commit message 生成器，只输出一行 message，绝不输出多余内容。"},
                {"role": "user", "content": prompt}], tools=[], max_tokens=120, temperature=0.3):
            if ev.get("type") == "text":
                parts.append(ev["text"])
            elif ev.get("type") == "error":
                errs.append(ev.get("message") or "")
        msg = "".join(parts).strip().strip('"').splitlines()
        msg = msg[0].strip() if msg else ""
        if not msg:
            return jsonify({"message": "", "error": "模型没有返回内容" + ("：" + "; ".join(errs) if errs else "")})
        return jsonify({"message": msg})
    except Exception as e:  # noqa: BLE001
        return jsonify({"message": "", "error": "生成失败：%s" % e})

@app.route("/api/git/discard", methods=["POST"])
def api_git_discard():
    """删除按钮：丢弃工作区改动 / 删除未跟踪文件 / 丢弃暂存改动。"""
    body = request.json or {}
    project_dir = _safe_project_dir(body.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import gitpanel
    return jsonify(gitpanel.git_discard(project_dir, body.get("path") or "",
                                        untracked=bool(body.get("untracked")),
                                        staged=bool(body.get("staged"))))

@app.route("/api/git/command", methods=["POST"])
def api_git_command():
    body = request.json or {}
    project_dir = _safe_project_dir(body.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import gitpanel
    return jsonify(gitpanel.run_command(project_dir, body.get("cmd") or "",
                                        confirm=bool(body.get("confirm"))))

@app.route("/api/git/init", methods=["POST"])
def api_git_init():
    body = request.json or {}
    project_dir = _safe_project_dir(body.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent import gitpanel
    return jsonify(gitpanel.run_git(project_dir, ["init"]))

@app.route("/api/skills", methods=["GET"])
def api_skills_list():
    """列出项目中所有可用的技能"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent.context import load_available_skills
    skills = load_available_skills(project_dir)
    result = []
    for sid, skill in skills.items():
        result.append({
            "id": skill["id"],
            "name": skill["name"],
            "description": skill["description"],
            "triggers": skill["triggers"],
            "source": skill.get("source", "project"),
        })
    result.sort(key=lambda x: x["id"])
    return jsonify({"skills": result})

@app.route("/api/skills/<skill_id>", methods=["GET"])
def api_skills_get(skill_id):
    """获取单个技能的完整内容"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent.context import load_available_skills
    skills = load_available_skills(project_dir)
    skill = skills.get(skill_id)
    if not skill:
        return jsonify({"error": "技能不存在"}), 404
    return jsonify({
        "id": skill["id"],
        "name": skill["name"],
        "description": skill["description"],
        "triggers": skill["triggers"],
        "content": skill["content"],
        "source": skill.get("source", "project"),
    })

@app.route("/api/skills", methods=["POST"])
def api_skills_create():
    """创建新技能"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    body = request.get_json(force=True)
    skill_id = body.get("id", "").strip().lower()
    name = body.get("name", "").strip()
    description = body.get("description", "").strip()
    triggers = body.get("triggers", []) or []
    content = body.get("content", "").strip()

    if not skill_id:
        return jsonify({"ok": False, "error": "技能 ID 不能为空"}), 400
    if not content:
        return jsonify({"ok": False, "error": "技能内容不能为空"}), 400
    # Security: no path traversal
    if ".." in skill_id or "/" in skill_id or "\\" in skill_id:
        return jsonify({"ok": False, "error": "非法的技能 ID"}), 400

    import re as _re_skill
    if not _re_skill.match(r'^[a-z][a-z0-9_-]*$', skill_id):
        return jsonify({"ok": False, "error": "技能 ID 只能包含小写字母、数字、连字符和下划线"}), 400

    skills_dir = os.path.join(project_dir, ".agentstudio", "skills", skill_id)
    os.makedirs(skills_dir, exist_ok=True)

    # Build SKILL.md with frontmatter
    skill_md_path = os.path.join(skills_dir, "SKILL.md")
    trigger_str = ", ".join(triggers) if triggers else ""
    frontmatter = f"---\nname: {name or skill_id}\ndescription: {description}\ntriggers: {trigger_str}\n---\n\n"
    with open(skill_md_path, "w", encoding="utf-8") as f:
        f.write(frontmatter + content + "\n")

    return jsonify({"ok": True, "id": skill_id, "message": "技能已创建"})

@app.route("/api/skills/<skill_id>", methods=["DELETE"])
def api_skills_delete(skill_id):
    """删除技能"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    if ".." in skill_id or "/" in skill_id or "\\" in skill_id:
        return jsonify({"ok": False, "error": "非法的技能 ID"}), 400

    import shutil
    # 只有「项目级」技能能在这里删。内置/用户级不是本项目的资产，指向别处，删了会影响所有项目。
    from agent.context import load_available_skills
    _info = load_available_skills(project_dir).get(skill_id)
    if _info and _info.get("source") != "project":
        _label = "内置技能（随产品发布）" if _info.get("source") == "builtin" else "用户级技能（跨项目共用）"
        return jsonify({"ok": False,
                        "error": "%s不能在这里删除。它位于：%s" % (_label, _info.get("path"))}), 400
    skill_dir = os.path.join(project_dir, ".agentstudio", "skills", skill_id)
    if not os.path.isdir(skill_dir):
        return jsonify({"ok": False, "error": "技能不存在"}), 404
    try:
        shutil.rmtree(skill_dir)
        return jsonify({"ok": True, "message": "技能已删除"})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

@app.route("/api/slash-commands", methods=["GET", "POST", "DELETE"])
def api_slash_commands():
    """管理自定义 Slash 命令（.agentstudio/slash_commands.json）"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    config_dir = os.path.join(project_dir, ".agentstudio")
    config_file = os.path.join(config_dir, "slash_commands.json")

    def _load():
        if not os.path.isfile(config_file):
            return {}
        try:
            with open(config_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save(data):
        os.makedirs(config_dir, exist_ok=True)
        with open(config_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    if request.method == "GET":
        data = _load()
        commands = []
        for name, value in data.items():
            if not name.startswith("/"):
                name = "/" + name
            if isinstance(value, str):
                commands.append({"name": name, "prompt": value, "description": ""})
            elif isinstance(value, dict):
                commands.append({
                    "name": name,
                    "prompt": value.get("prompt", ""),
                    "description": value.get("description", ""),
                })
        commands.sort(key=lambda x: x["name"])
        return jsonify({"commands": commands})

    elif request.method == "POST":
        body = request.get_json(force=True)
        name = body.get("name", "").strip()
        prompt = body.get("prompt", "")
        description = body.get("description", "")
        if not name:
            return jsonify({"ok": False, "error": "命令名不能为空"}), 400
        if not name.startswith("/"):
            name = "/" + name
        if " " in name or "　" in name:
            return jsonify({"ok": False, "error": "命令名不能包含空格"}), 400
        if len(name) > 32:
            return jsonify({"ok": False, "error": "命令名不能超过 32 个字符"}), 400
        if not prompt.strip():
            return jsonify({"ok": False, "error": "提示词不能为空"}), 400
        try:
            data = _load()
            data[name] = {"prompt": prompt, "description": description}
            _save(data)
            return jsonify({"ok": True, "name": name})
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500

    elif request.method == "DELETE":
        body = request.get_json(force=True) or {}
        name = body.get("name", "").strip()
        if not name:
            return jsonify({"ok": False, "error": "命令名不能为空"}), 400
        if not name.startswith("/"):
            name = "/" + name
        data = _load()
        if name not in data:
            return jsonify({"ok": False, "error": "命令不存在"}), 404
        try:
            del data[name]
            _save(data)
            return jsonify({"ok": True, "message": "已删除"})
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500

@app.route("/api/rules", methods=["GET", "POST", "DELETE"])
def api_rules():
    """读取/创建/更新/删除项目规则文件（.agentstudio/rules/*.md）"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    rules_dir = os.path.join(project_dir, ".agentstudio", "rules")

    if request.method == "GET":
        # 列出所有规则文件及其内容
        if not os.path.isdir(rules_dir):
            return jsonify({"rules": []})
        rules = []
        try:
            for fname in sorted(os.listdir(rules_dir)):
                if not fname.lower().endswith(".md") or fname.startswith("."):
                    continue
                fp = os.path.join(rules_dir, fname)
                try:
                    with open(fp, "r", encoding="utf-8", errors="replace") as f:
                        content = f.read()
                    rules.append({
                        "name": fname,
                        "content": content,
                        "size": len(content),
                        "mtime": os.path.getmtime(fp),
                    })
                except Exception:
                    continue
        except Exception as e:
            return jsonify({"error": str(e)}), 500
        return jsonify({"rules": rules})

    elif request.method == "POST":
        # 创建或更新规则文件
        body = request.get_json(force=True)
        name = body.get("name", "").strip()
        content = body.get("content", "")
        if not name:
            return jsonify({"ok": False, "error": "文件名不能为空"}), 400
        if not name.lower().endswith(".md"):
            name += ".md"
        # 安全检查：防止路径穿越
        if ".." in name or "/" in name or "\\" in name:
            return jsonify({"ok": False, "error": "非法文件名"}), 400
        try:
            os.makedirs(rules_dir, exist_ok=True)
            fp = os.path.join(rules_dir, name)
            with open(fp, "w", encoding="utf-8") as f:
                f.write(content)
            is_new = not os.path.exists(fp) if False else os.path.getsize(fp) > 0
            return jsonify({"ok": True, "name": name, "message": "已保存"})
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500

    elif request.method == "DELETE":
        # 删除规则文件
        body = request.get_json(force=True) or {}
        name = body.get("name", "").strip()
        if not name:
            return jsonify({"ok": False, "error": "文件名不能为空"}), 400
        if ".." in name or "/" in name or "\\" in name:
            return jsonify({"ok": False, "error": "非法文件名"}), 400
        fp = os.path.join(rules_dir, name)
        if not os.path.isfile(fp):
            return jsonify({"ok": False, "error": "文件不存在"}), 404
        try:
            os.remove(fp)
            return jsonify({"ok": True, "message": "已删除"})
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500

@app.route("/api/terminal/run", methods=["POST"])
def api_terminal_run():
    """Run a shell command from user input and return output."""
    try:
        body = request.json or {}
        command = (body.get("command") or "").strip()
        # 安全校验 project_dir，防止路径穿越
        project_dir = _safe_project_dir(body.get("project_dir") or config["server"]["default_project_dir"])
        if not project_dir:
            return jsonify({"error": "invalid project_dir"}), 400
        if not command:
            return jsonify({"error": "command required"}), 400
        if not project_dir:
            return jsonify({"error": "project_dir required"}), 400

        # Security: check whitelist for cwd
        from agent.fs_access import is_path_allowed
        if not is_path_allowed(project_dir, project_dir):
            return jsonify({"error": "Permission denied"}), 403

        import subprocess
        import os
        # Windows 下用 PowerShell 执行以支持更多命令
        if os.name == 'nt':
            proc = subprocess.run(
                ['powershell', '-NoProfile', '-Command', command],
                cwd=project_dir,
                capture_output=True,
                timeout=15,
            )
        else:
            proc = subprocess.run(
                command,
                shell=True,
                cwd=project_dir,
                capture_output=True,
                timeout=15,
            )
        from agent.tools import _smart_decode
        output = _smart_decode(proc.stdout) + _smart_decode(proc.stderr)
        return jsonify({
            "output": output.strip(),
            "returncode": proc.returncode,
            "error": None if proc.returncode == 0 else "Exit code " + str(proc.returncode)
        })
    except Exception as e:
        # 必须显式判超时：subprocess.TimeoutExpired 只在文件顶部
        # `import subprocess` 时才可用。这里 subprocess 是函数内 import 的，
        # 原来的 except 子句在求值时就会抛 UnboundLocalError/NameError，
        # 反而把超时变成 500 且丢失真实原因。
        if type(e).__name__ == "TimeoutExpired":
            return jsonify({"error": "Command timed out (15s limit)"}), 408
        return jsonify({"error": str(e)}), 500

@app.route("/api/terminal/generate-command", methods=["POST"])
def api_terminal_generate_command():
    """根据自然语言描述生成终端命令"""
    body = request.json or {}
    prompt = body.get("prompt", "").strip()
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(body.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    shell_type = body.get("shell", "bash")
    os_type = body.get("os", "auto")

    if not prompt:
        return jsonify({"error": "prompt required"}), 400

    try:
        from agent import providers

        if os_type == "auto":
            import platform
            system = platform.system()
            if system == "Windows":
                os_type = "windows"
                shell_type = "powershell" if shell_type == "bash" else shell_type
            elif system == "Darwin":
                os_type = "macos"
            else:
                os_type = "linux"

        sys_prompt = (
            f"You are a terminal command generator. Generate the appropriate terminal command "
            f"for the user's natural language request.\n"
            f"Operating System: {os_type}\n"
            f"Shell: {shell_type}\n\n"
            f"Rules:\n"
            f"1. Output ONLY the command itself, no explanation, no markdown code blocks.\n"
            f"2. The command must be correct, safe, and compatible with the given OS and shell.\n"
            f"3. Use common, widely available commands and standard flags.\n"
            f"4. For destructive operations (deleting files, overwriting data), add a comment with # WARNING: ... at the end.\n"
            f"5. If the request is ambiguous, provide the most common/useful interpretation.\n"
            f"6. Do not wrap the command in quotes or code fences."
        )

        messages = [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": prompt},
        ]

        parts = []
        model_id = body.get("model_id")
        model_cfg = None
        if model_id:
            for m in config.get("models", []):
                if m.get("id") == model_id and m.get("enabled", True):
                    model_cfg = m
                    break
        if not model_cfg:
            model_cfg = config.get("main") or {}

        for ev in providers.chat(model_cfg, messages, max_tokens=200, temperature=0.1):
            if ev.get("type") == "text":
                parts.append(ev["text"])
            elif ev.get("type") == "error":
                return jsonify({"error": ev["message"]}), 500

        command = "".join(parts).strip()
        command = command.strip("`")
        import re as _re
        command = _re.sub(r'^(\$|>|PS\s+[^>]+>)\s*', '', command)
        command = command.strip()

        return jsonify({
            "command": command,
            "os": os_type,
            "shell": shell_type,
            "prompt": prompt
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/tasks", methods=["GET"])
def api_tasks_list():
    """列出所有后台任务"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    from agent.tools import bg_manager
    tasks = bg_manager().list_tasks(project_dir=project_dir)
    return jsonify({"tasks": tasks})

@app.route("/api/tasks/<task_id>", methods=["GET"])
def api_tasks_get(task_id):
    """获取单个任务详情"""
    from agent.tools import bg_manager
    task = bg_manager().get_task(task_id)
    if not task:
        return jsonify({"error": "任务不存在"}), 404
    return jsonify({"task": task})

@app.route("/api/tasks/<task_id>/output", methods=["GET"])
def api_tasks_output(task_id):
    """获取任务输出"""
    from agent.tools import bg_manager
    tail = int(request.args.get("tail", 200))
    offset = int(request.args.get("offset", 0))
    result = bg_manager().get_output(task_id, tail_lines=tail, offset=offset)
    if result is None:
        return jsonify({"error": "任务不存在"}), 404
    return jsonify(result)

@app.route("/api/tasks/<task_id>/stop", methods=["POST"])
def api_tasks_stop(task_id):
    """停止（终止）一个运行中的任务"""
    from agent.tools import bg_manager
    ok, msg = bg_manager().stop_task(task_id)
    if not ok:
        return jsonify({"ok": False, "error": msg}), 400
    return jsonify({"ok": True, "message": msg})

@app.route("/api/tasks/<task_id>", methods=["DELETE"])
def api_tasks_cleanup(task_id):
    """清理已结束的任务（从注册表移除并删除日志文件）"""
    from agent.tools import bg_manager
    ok = bg_manager().cleanup(task_id)
    if not ok:
        return jsonify({"ok": False, "error": "任务不存在"}), 404
    return jsonify({"ok": True, "message": "已清理"})

@app.route("/api/tasks/list", methods=["GET"])
def api_tasks_list_alt():
    """Alias for /api/tasks (compatibility)"""
    return api_tasks_list()

@app.route("/api/tasks/cleanup", methods=["POST"])
def api_tasks_cleanup_all():
    """Clean up all finished tasks"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    from agent.tools import bg_manager
    mgr = bg_manager()
    tasks = mgr.list_tasks(project_dir=project_dir)
    count = 0
    for t in tasks:
        if t.get("status") != "running":
            if mgr.cleanup(t["id"]):
                count += 1
    return jsonify({"ok": True, "cleaned": count})

@app.route("/api/tasks/<task_id>/remove", methods=["POST"])
def api_tasks_remove_alt(task_id):
    """Alias for DELETE /api/tasks/<id> (compatibility)"""
    from agent.tools import bg_manager
    ok = bg_manager().cleanup(task_id)
    if not ok:
        return jsonify({"ok": False, "error": "任务不存在"}), 404
    return jsonify({"ok": True, "message": "已删除"})

@app.route("/api/codebase/search", methods=["POST"])
def api_codebase_search():
    """Search the codebase using TF-IDF semantic search."""
    body = request.json or {}
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(body.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    query = body.get("query", "").strip()
    top_k = int(body.get("top_k", 10))
    if not query:
        return jsonify({"error": "query required"}), 400
    try:
        from agent.codeindex import search_codebase, get_stats
        results = search_codebase(project_dir, query, top_k=top_k, config=config)
        stats = get_stats(project_dir, config=config)
        return jsonify({"results": results, "stats": stats})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/codebase/stats", methods=["GET"])
def api_codebase_stats():
    """Get codebase index statistics."""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    try:
        from agent.codeindex import get_stats
        return jsonify(get_stats(project_dir, config=config))
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/files/search", methods=["GET"])
def api_files_search():
    """Search files for @-mention autocomplete. Returns matching file paths."""
    q = (request.args.get("q") or "").strip().lower()
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"results": [], "error": "invalid project_dir"}), 400
    if not q or len(q) < 1:
        return jsonify({"results": []})
    try:
        from agent.ignore import load_ignore
        is_ignored = load_ignore(project_dir)
        results = []
        for root, dirs, fnames in os.walk(project_dir):
            rel_root = os.path.relpath(root, project_dir).replace("\\", "/")
            if rel_root != "." and is_ignored(rel_root):
                dirs[:] = []
                continue
            dirs[:] = [d for d in dirs if not is_ignored(
                os.path.relpath(os.path.join(root, d), project_dir).replace("\\", "/"))]
            for fn in fnames:
                rel = os.path.relpath(os.path.join(root, fn), project_dir).replace("\\", "/")
                if is_ignored(rel):
                    continue
                if q in rel.lower():
                    results.append({"path": rel, "name": fn, "dir": os.path.dirname(rel)})
                    if len(results) >= 20:
                        return jsonify({"results": results})
        return jsonify({"results": results})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/lint", methods=["POST"])
def api_lint():
    """Lint a file and return errors. Supports Python and JS/TS."""
    body = request.json or {}
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(body.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    rel_path = body.get("path", "")
    if not rel_path:
        return jsonify({"error": "path required"}), 400
    # 原先直接 join 且不做越界校验，../../ 可以 lint 到项目外任意文件
    fp, perr = _resolve_in_project(rel_path, project_dir)
    if perr:
        return jsonify({"error": perr}), 403
    if not os.path.isfile(fp):
        return jsonify({"error": "file not found"}), 404
    import subprocess
    ext = os.path.splitext(fp)[1].lower()
    errors = []
    if ext == '.py':
        try:
            r = subprocess.run([sys.executable, "-m", "py_compile", fp],
                              capture_output=True, text=True, timeout=10,
                              encoding="utf-8", errors="replace")
            if r.returncode != 0:
                for line in r.stderr.split('\n'):
                    if 'Error' in line or 'error' in line:
                        errors.append({"line": 0, "message": line.strip(), "severity": "error"})
        except Exception as e:
            errors.append({"line": 0, "message": str(e), "severity": "error"})
    elif ext in ('.js', '.ts', '.tsx', '.jsx', '.mjs'):
        try:
            r = subprocess.run(["node", "--check", fp],
                              capture_output=True, text=True, timeout=10,
                              encoding="utf-8", errors="replace")
            if r.returncode != 0 and r.stderr:
                errors.append({"line": 0, "message": r.stderr.strip()[:500], "severity": "error"})
        except Exception:
            pass
    elif ext == '.json':
        try:
            with open(fp, 'r', encoding='utf-8') as f:
                json.load(f)
        except json.JSONDecodeError as e:
            errors.append({"line": e.lineno, "message": str(e), "severity": "error"})
    return jsonify({"path": rel_path, "errors": errors, "ok": len(errors) == 0})

@app.route("/api/compact/preview", methods=["POST"])
def api_compact_preview():
    """预览手动压缩：不调用模型、不写任何文件，只算出"会压掉什么"。

    为什么要有这一步（对照 Claude Code 的 `/compact Focus on X`）：
    压缩是**不可逆**的信息损失，用户按下按钮前必须能看见代价 —— 压掉多少条、
    transcript 多大、哪些消息会被保留。先给数字再给按钮，是这个项目的既有原则。
    """
    from agent import compaction as _cmp
    body = request.json or {}
    try:
        cid = body.get("conv_id") or ""
        p = conv_path(cid)
    except Exception as e:
        return jsonify({"error": str(e)}), 400
    if not os.path.isfile(p):
        return jsonify({"error": "会话不存在"}), 404
    try:
        with open(p, "r", encoding="utf-8") as f:
            conv = json.load(f)
    except Exception as e:
        return jsonify({"error": f"读取会话失败: {e}"}), 500

    msgs = conv.get("messages") or []
    project_dir = _safe_project_dir(conv.get("project_dir")
                                   or config["server"]["default_project_dir"])

    # 压缩范围：保留最后多少条不压（与循环里的策略同源，避免"预览说压 20 条、
    # 实际压 40 条"这种口径不一致 —— 口径不一致比没有预览更坏）
    try:
        keep_tail = int(body.get("keep_tail") or 12)
    except Exception:
        keep_tail = 12
    keep_tail = max(0, min(keep_tail, len(msgs)))
    old = msgs[:len(msgs) - keep_tail] if keep_tail else list(msgs)

    transcript = ""
    try:
        transcript = _cmp.build_transcript(old)
    except Exception as e:
        return jsonify({"error": f"构建 transcript 失败: {e}"}), 500

    # 逐角色统计，让用户看清"被压掉的是工具结果还是对话本身"
    by_role = {}
    for m in old:
        r = m.get("role") or "?"
        by_role[r] = by_role.get(r, 0) + 1
    tool_args_total = 0
    for m in old:
        for tc in (m.get("tool_calls") or []):
            try:
                tool_args_total += len(str((tc.get("function") or {}).get("arguments") or ""))
            except Exception:
                pass

    custom = ""
    try:
        custom = _cmp.load_custom_compact_instructions(project_dir) or ""
    except Exception:
        custom = ""

    return jsonify({
        "conv_id": cid,
        "project_dir": project_dir,
        "total_messages": len(msgs),
        "will_compress": len(old),
        "will_keep_tail": keep_tail,
        "by_role": by_role,
        "transcript_chars": len(transcript),
        "tool_args_chars": tool_args_total,
        # 归档目录是"压完还能不能找回原文"的关键，必须提前告知
        "archive_dir": _cmp.archive_dir(project_dir),
        "custom_instructions": custom[:2000],
        "has_custom": bool(custom.strip()),
    })


@app.route("/api/compact", methods=["POST"])
def api_compact():
    """手动压缩当前会话（可带 focus 指明必须保住的重点）。

    与自动压缩的差别只有两点，其余链路完全复用 loop._compress_history：
      · 触发时机由用户决定（自动压缩是预算逼近上限时被动触发）
      · 可以带 focus（"重点保留接口签名和测试命令"）
    刻意复用同一个函数而不是另写一份：压缩质量层（展开工具参数 / 6 类必留信息 /
    原文归档 / 项目自定义 compaction.md）必须两条路径完全一致，否则手动压出来的
    摘要会自动压不出来，用户看到两套行为。

    写盘是原子的（临时文件 + os.replace），压缩失败时不落盘 —— 半截会话比没压缩更坏。
    """
    from agent import compaction as _cmp

    body = request.json or {}
    try:
        cid = body.get("conv_id") or ""
        p = conv_path(cid)
    except Exception as e:
        return jsonify({"error": str(e)}), 400
    if not os.path.isfile(p):
        return jsonify({"error": "会话不存在"}), 404

    try:
        with open(p, "r", encoding="utf-8") as f:
            conv = json.load(f)
    except Exception as e:
        return jsonify({"error": f"读取会话失败: {e}"}), 500

    msgs = conv.get("messages") or []
    if len(msgs) < 4:
        return jsonify({"error": "会话太短，无需压缩"}), 400

    project_dir = _safe_project_dir(conv.get("project_dir")
                                   or config["server"]["default_project_dir"])
    focus = str(body.get("focus") or "")[:1000]

    try:
        keep_tail = int(body.get("keep_tail") or 12)
    except Exception:
        keep_tail = 12
    keep_tail = max(2, min(keep_tail, len(msgs) - 1))
    old = msgs[:len(msgs) - keep_tail]
    tail = msgs[len(msgs) - keep_tail:]

    main_cfg, _sel = _resolve_active_main(None)
    if not main_cfg:
        return jsonify({"error": "没有可用的主模型，无法压缩"}), 400

    try:
        summary = agent_loop._compress_history(
            old, main_cfg, 4096, None, None,
            project_dir=project_dir, conv_id=cid, focus=focus,
        )
    except Exception as e:
        return jsonify({"error": f"压缩失败: {e}"}), 500

    if not summary or not summary.strip():
        # ★ 绝不能返回"成功了但摘要为空" —— 那会把历史换成一条空 system 消息，
        #   相当于静默删除整段上下文。这里明确失败，且**不写盘**。
        return jsonify({"error": "压缩未能产出摘要（模型无响应或返回为空）。已放弃，会话保持原样。"}), 500

    head = ("【上下文已被手动压缩】以下是此前对话的摘要。你**没有**原始对话记忆，"
            "摘要里没写到的细节就是不知道，不要凭印象编造。\n"
            "动手改任何文件之前，先把它读一遍再改 —— 摘要可能与磁盘上的现状不一致。\n")
    new_msgs = [{"role": "system", "content": head + summary}] + tail

    # 原子写盘：先写临时文件再 replace，避免中途崩溃留下半截 JSON
    conv["messages"] = new_msgs
    conv["updated_at"] = time.time()
    try:
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(conv, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
    except Exception as e:
        return jsonify({"error": f"写入会话失败，已放弃压缩: {e}"}), 500

    return jsonify({
        "ok": True,
        "conv_id": cid,
        "before_messages": len(msgs),
        "after_messages": len(new_msgs),
        "compressed_messages": len(old),
        "kept_tail": len(tail),
        "summary_chars": len(summary),
        "archive_dir": _cmp.archive_dir(project_dir),
        "focus": focus,
    })


@app.route("/api/tokens/count", methods=["POST"])
def api_token_count():
    """Estimate token count for a conversation + new message."""
    body = request.json or {}
    messages = body.get("messages", [])
    total_chars = 0
    total_cjk = 0

    def _acc(text):
        nonlocal total_chars, total_cjk
        s = str(text or "")
        total_chars += len(s)
        # CJK 感知：中文 ~0.6 token/字（DeepSeek/Qwen 实测区间 0.5~0.7），
        # 旧版 chars//4 对中文对话会低估 4~8 倍，指示条完全失真
        for ch in s:
            if "\u4e00" <= ch <= "\u9fff":
                total_cjk += 1

    for m in messages:
        _acc(m.get("content", ""))
        for tc in (m.get("tool_calls") or []):
            _acc(tc.get("function", {}).get("arguments", ""))
    # Also count the new message
    _acc(body.get("new_message", ""))
    # 往高了估比往低了估安全（提前看到上下文要满）
    estimated_tokens = int(total_cjk * 0.7 + (total_chars - total_cjk) / 4) + 1
    # ★ 固定开销（system prompt + 工具 schema）必须计入：agent 循环每次请求都会
    #   重发它们（实测 ≈9.6K），漏算会让进度条在"新会话"就少一大截，也和后端
    #   enforce_context_budget 的口径对不上。与 loop.get_session_overhead 同源。
    try:
        from agent.loop import get_session_overhead
        proj = _safe_project_dir(body.get("project_dir")
                                 or config["server"]["default_project_dir"])
        overhead = get_session_overhead(proj, config)
        if overhead:
            estimated_tokens += int(overhead)
    except Exception:
        pass
    # 最近一次请求的真实 prompt_tokens（服务商返回，含 system+tools+缓存命中），
    # 比任何字符估算都准；前端传上来后取大者，避免低估。
    try:
        real = int(body.get("real_tokens") or 0)
        if real > estimated_tokens:
            estimated_tokens = real
    except Exception:
        pass
    # 上限与 agent 循环的上下文预算**同源**：都走 loop._resolve_context_budget
    # （窗口 × context_window_ratio）。旧代码读 agent.max_context_tokens 的绝对值，
    # 与改后的 loop 口径不一致 → 进度条会显示成"才 33%"，而实际预算已经有 60 万。
    try:
        from agent.loop import _resolve_context_budget
        _mid = body.get("model_id") or config.get("active_model_id")
        max_context = int(_resolve_context_budget(config.get("agent") or {}, config, _mid))
    except Exception:
        max_context = int((config.get("agent") or {}).get("max_context_tokens") or 200000)
    pct = round(estimated_tokens / max_context * 100, 1) if max_context > 0 else 0
    return jsonify({
        "estimated_tokens": estimated_tokens,
        "max_context": max_context,
        "percentage": pct,
    })

# （旧版简陋 /api/git/status 已移除，Git 工作台统一走上方 agent.gitpanel 的路由）

def _build_file_tree(root_dir, current_dir, max_depth, is_ignored, current_depth=0):
    """递归构建文件树"""
    if current_depth >= max_depth:
        return []
    entries = []
    try:
        items = sorted(os.listdir(current_dir))
    except Exception:
        return []
    # 先文件夹后文件
    dirs = []
    files = []
    for name in items:
        if name.startswith(".") and name != ".gitignore":
            continue
        full = os.path.join(current_dir, name)
        rel = os.path.relpath(full, root_dir).replace("\\", "/")
        if is_ignored and is_ignored(rel):
            continue
        try:
            if os.path.isdir(full):
                dirs.append(name)
            elif os.path.isfile(full):
                files.append(name)
        except Exception:
            continue
    for name in dirs:
        full = os.path.join(current_dir, name)
        rel = os.path.relpath(full, root_dir).replace("\\", "/")
        children = _build_file_tree(root_dir, full, max_depth, is_ignored, current_depth + 1)
        entries.append({
            "name": name,
            "path": rel,
            "dir": True,
            "children": children,
            # 原写法 `current_depth + 1 >= max_depth and len(children) > 0` 对深层
            # 节点永远为 False（越往下越该为真，逻辑正好反了），前端拿不到
            # "还有更多"的提示。这里按"深度已到上限且该层还有子节点"判定。
            "has_more": len(children) > 0 and current_depth + 1 >= max_depth,
        })
    for name in files:
        rel = os.path.relpath(os.path.join(current_dir, name), root_dir).replace("\\", "/")
        entries.append({
            "name": name,
            "path": rel,
            "dir": False,
        })
    return entries

# ══════════════════════════════════════════════════════════════
# 端口实时视图（界面化复用 port-doctor 技能，取数/安全逻辑单一来源）
# ══════════════════════════════════════════════════════════════
_PORT_DOCTOR = os.path.join(
    BASE_DIR, "builtin_skills", "port-doctor", "scripts", "port_doctor.py")

def _run_port_doctor(args, timeout=20):
    """以子进程调用 port_doctor 技能脚本，返回 (rc, stdout, stderr)。"""
    try:
        proc = subprocess.run(
            [sys.executable, _PORT_DOCTOR] + args,
            capture_output=True, timeout=timeout,
            encoding="utf-8", errors="replace")
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired:
        return 1, "", "port_doctor 执行超时"
    except Exception as e:  # noqa: BLE001
        return 1, "", "%s: %s" % (type(e).__name__, e)

@app.route("/api/ports", methods=["GET"])
def api_ports():
    """当前所有被监听的端口（只读，供前端端口面板轮询）。

    ?include_all=1 时附带已建立/等待关闭的连接。
    """
    args = ["--json", "scan", "--limit", "0", "--cmdline"]
    if request.args.get("include_all") in ("1", "true"):
        args.append("--all")
    rc, out, errout = _run_port_doctor(args)
    if rc != 0:
        return jsonify({"ok": False,
                        "error": ((errout or out or "port_doctor 失败").strip())[:500]}), 500
    try:
        data = json.loads(out)
    except Exception:  # noqa: BLE001
        return jsonify({"ok": False, "error": "port_doctor 输出解析失败"}), 500
    return jsonify(data)

@app.route("/api/ports/release", methods=["POST"])
def api_ports_release():
    """释放端口。两段式闸门：body 里必须 confirm=true 才真正执行。

    系统关键进程、以及本服务自己所在的进程链，由 port_doctor 的
    kill_check 硬拒绝（rc=4），这里只做透传。
    """
    body = request.get_json(silent=True) or {}
    port = body.get("port")
    if not isinstance(port, int) or port < 0 or port > 65535:
        return jsonify({"ok": False, "error": "port 必须是 0-65535 的整数"}), 400
    args = ["release", str(port)]
    if body.get("pid") is not None:
        try:
            args += ["--pid", str(int(body["pid"]))]
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "pid 必须是整数"}), 400
    if body.get("all"):
        args.append("--all")
    if body.get("confirm"):
        args.append("--confirm")
    rc, out, errout = _run_port_doctor(args, timeout=30)
    text = (out or "").strip() or (errout or "").strip()
    return jsonify({"ok": rc == 0, "preview": rc == 3, "refused": rc == 4,
                    "rc": rc, "output": text[-4000:]})

@app.route("/api/file/read", methods=["GET"])
def api_file_read():
    """读取文件内容（供右侧面板预览）"""
    path = request.args.get("path", "")
    # 安全校验 project_dir，防止路径穿越。
    # 未显式传入时回退到默认项目目录——原先 fallback 成 None 会退化成
    # “不校验”，导致 ?path=<用户主目录>/.ssh/id_rsa 这类任意文件读取。
    project_dir = _safe_project_dir(
        request.args.get("project_dir") or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    if not path:
        return jsonify({"error": "path required"}), 400
    full, perr = _resolve_in_project(path, project_dir)
    if perr:
        return jsonify({"error": perr}), 403
    try:
        if not os.path.isfile(full):
            return jsonify({"error": "文件不存在"}), 404
        with open(full, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
        if len(content) > 20000:
            content = content[:20000] + "\n... (内容过长已截断)"
        return jsonify({"content": content, "path": full})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/api/file/write", methods=["POST"])
def api_file_write():
    """把内容写入文件（供前端代码块『应用到文件』使用）。

    安全策略与 /api/file/read 保持一致：
      - 路径必须落在 project_dir 内（绝对路径 / .. 穿越一律拒绝）
      - 未传 project_dir 时回退到默认项目目录；原先 fallback 成 None
        会退化成"不校验"，等于开放的任意文件写入接口
    """
    data = request.get_json(silent=True) or {}
    path = data.get("path", "")
    content = data.get("content", "")
    create = bool(data.get("create", True))
    project_dir = _safe_project_dir(
        data.get("project_dir") or request.args.get("project_dir")
        or config["server"]["default_project_dir"])
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    if not path:
        return jsonify({"ok": False, "error": "path required"}), 400

    full, perr = _resolve_in_project(path, project_dir)
    if perr:
        return jsonify({"ok": False, "error": perr}), 403

    try:
        if not os.path.isfile(full) and not create:
            return jsonify({"ok": False, "error": "文件不存在"}), 404
        parent = os.path.dirname(full)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
        # 换行符统一为 \n，避免 Windows 上写入 CRLF 造成 diff 噪声
        if isinstance(content, str):
            content = content.replace("\r\n", "\n")
        with open(full, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        return jsonify({"ok": True, "path": full, "bytes": len(content)})
    except OSError as e:
        # Windows 上文件被占用时不要 500，给前端可读提示
        return jsonify({"ok": False, "error": f"写入失败（文件可能被占用）：{e}"}), 200
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

# ============== Checkpoint API ==============

@app.route("/api/checkpoints/<conv_id>", methods=["GET"])
def api_checkpoints_list(conv_id):
    """列出会话的所有 checkpoint"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    
    from agent.checkpoint import CheckpointManager
    mgr = CheckpointManager(project_dir, conv_id)
    cps = mgr.list()
    return jsonify({"checkpoints": cps})

@app.route("/api/checkpoints/<conv_id>/<cp_id>/diff", methods=["GET"])
def api_checkpoint_diff(conv_id, cp_id):
    """获取某个 checkpoint 的变更摘要"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    
    from agent.checkpoint import CheckpointManager
    mgr = CheckpointManager(project_dir, conv_id)
    diff_info = mgr.get_diff(cp_id)
    if not diff_info:
        return jsonify({"error": "checkpoint 不存在"}), 404
    return jsonify(diff_info)

@app.route("/api/checkpoints/<conv_id>/<cp_id>/restore", methods=["POST"])
def api_checkpoint_restore(conv_id, cp_id):
    """回滚到指定 checkpoint"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    
    from agent.checkpoint import CheckpointManager
    mgr = CheckpointManager(project_dir, conv_id)
    ok, msg, files = mgr.restore(cp_id)
    return jsonify({"ok": ok, "message": msg, "restored_files": files})

# ============== Diff / Staging API ==============

@app.route("/api/diffs/<conv_id>", methods=["GET"])
def api_diffs_list(conv_id):
    """列出会话的所有暂存 diff"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"diffs": [], "error": "invalid project_dir"}), 400
    status = request.args.get("status", "")  # 可选: pending/accepted/rejected
    
    from agent.diff_engine import StagingManager
    mgr = StagingManager(project_dir, conv_id)
    diffs = mgr.list_all()
    if status:
        diffs = [d for d in diffs if d["status"] == status]
    return jsonify({"diffs": diffs})

@app.route("/api/diffs/<conv_id>/<diff_id>", methods=["GET"])
def api_diff_detail(conv_id, diff_id):
    """获取单个 diff 的详情和 diff 文本"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"error": "invalid project_dir"}), 400
    
    from agent.diff_engine import StagingManager
    mgr = StagingManager(project_dir, conv_id)
    meta = mgr.get(diff_id)
    if not meta:
        return jsonify({"error": "diff 不存在"}), 404
    diff_text = mgr.get_diff_text(diff_id)
    original = mgr.get_original_content(diff_id)
    modified = mgr.get_modified_content(diff_id)
    return jsonify({
        "meta": meta,
        "diff_text": diff_text,
        "original": original,
        "modified": modified,
    })

@app.route("/api/diffs/<conv_id>/<diff_id>/accept", methods=["POST"])
def api_diff_accept(conv_id, diff_id):
    """接受一个 diff（写入实际文件）"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    
    from agent.diff_engine import StagingManager
    try:
        mgr = StagingManager(project_dir, conv_id)
        ok, msg = mgr.accept(diff_id)
    except OSError as e:
        # 暂存区或目标文件被占用（Windows 文件锁）时不要 500，返回可读错误让前端提示
        return jsonify({"ok": False, "message": f"无法访问暂存区：{e}"}), 200
    return jsonify({"ok": ok, "message": msg})

@app.route("/api/diffs/<conv_id>/<diff_id>/reject", methods=["POST"])
def api_diff_reject(conv_id, diff_id):
    """拒绝一个 diff"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    
    from agent.diff_engine import StagingManager
    try:
        mgr = StagingManager(project_dir, conv_id)
        ok, msg = mgr.reject(diff_id)
    except OSError as e:
        return jsonify({"ok": False, "message": f"无法访问暂存区：{e}"}), 200
    return jsonify({"ok": ok, "message": msg})

@app.route("/api/diffs/<conv_id>/groups", methods=["GET"])
def api_diff_groups(conv_id):
    """获取按模块分组的 pending diff"""
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(request.args.get("project_dir", config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"groups": {}, "error": "invalid project_dir"}), 400
    from agent.diff_engine import StagingManager
    mgr = StagingManager(project_dir, conv_id)
    groups = mgr.group_pending()
    return jsonify({"groups": groups})

@app.route("/api/diffs/<conv_id>/batch", methods=["POST"])
def api_diff_batch(conv_id):
    """批量操作：全部接受/全部拒绝/按分组接受/按分组拒绝"""
    data = request.get_json(silent=True) or {}
    # project_dir 可以从 query 参数或 body 中获取
    pd_raw = request.args.get("project_dir", "") or data.get("project_dir", "") or config["server"]["default_project_dir"]
    # 安全校验 project_dir，防止路径穿越
    project_dir = _safe_project_dir(pd_raw)
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    
    from agent.diff_engine import StagingManager
    action = data.get("action", "")
    try:
        mgr = StagingManager(project_dir, conv_id)
        if action == "accept_all":
            results = mgr.batch_accept_all()
            return jsonify({"ok": True, "results": results})
        elif action == "reject_all":
            count = mgr.batch_reject_all()
            return jsonify({"ok": True, "count": count})
        elif action == "accept_group":
            group = data.get("group", "")
            if not group:
                return jsonify({"error": "缺少 group 参数"}), 400
            results, msg = mgr.batch_accept_group(group)
            return jsonify({"ok": True, "results": results, "message": msg})
        elif action == "reject_group":
            group = data.get("group", "")
            if not group:
                return jsonify({"error": "缺少 group 参数"}), 400
            count, msg = mgr.batch_reject_group(group)
            return jsonify({"ok": True, "count": count, "message": msg})
        else:
            return jsonify({"error": "未知操作"}), 400
    except OSError as e:
        # 暂存区创建/访问失败（Windows 文件锁）时返回可读错误而不是 500，
        # 否则前端 r.json() 抛错、"全部接受"面板会一直卡住关不掉。
        return jsonify({"ok": False, "message": f"无法访问暂存区：{e}", "results": [], "count": 0}), 200

# ─── Hunk 级操作：逐块接受 / 拒绝 ───
@app.route("/api/diffs/<conv_id>/<diff_id>/hunks", methods=["GET"])
def api_diff_hunks(conv_id, diff_id):
    """获取 diff 的所有 hunk 及状态"""
    project_dir = _safe_project_dir(request.args.get("project_dir", config["server"]["default_project_dir"]))
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    from agent.diff_engine import StagingManager
    mgr = StagingManager(project_dir, conv_id)
    hunks, statuses = mgr.get_hunks(diff_id)
    # 返回精简格式，减少传输量
    simple_hunks = []
    for i, (h, s) in enumerate(zip(hunks, statuses)):
        adds = sum(1 for t, _ in h["lines"] if t == "add")
        dels = sum(1 for t, _ in h["lines"] if t == "del")
        simple_hunks.append({
            "index": i,
            "status": s,
            "old_start": h["old_start"],
            "old_count": h["old_count"],
            "new_start": h["new_start"],
            "new_count": h["new_count"],
            "additions": adds,
            "deletions": dels,
        })
    return jsonify({"ok": True, "hunks": simple_hunks})

@app.route("/api/diffs/<conv_id>/<diff_id>/hunks/<int:hunk_index>/accept", methods=["POST"])
def api_diff_hunk_accept(conv_id, diff_id, hunk_index):
    """接受单个 hunk"""
    data = request.get_json(silent=True) or {}
    pd_raw = request.args.get("project_dir", "") or data.get("project_dir", "") or config["server"]["default_project_dir"]
    project_dir = _safe_project_dir(pd_raw)
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    from agent.diff_engine import StagingManager
    mgr = StagingManager(project_dir, conv_id)
    ok, msg, meta = mgr.accept_hunk(diff_id, hunk_index)
    return jsonify({"ok": ok, "message": msg, "meta": meta})

@app.route("/api/diffs/<conv_id>/<diff_id>/hunks/<int:hunk_index>/reject", methods=["POST"])
def api_diff_hunk_reject(conv_id, diff_id, hunk_index):
    """拒绝单个 hunk"""
    data = request.get_json(silent=True) or {}
    pd_raw = request.args.get("project_dir", "") or data.get("project_dir", "") or config["server"]["default_project_dir"]
    project_dir = _safe_project_dir(pd_raw)
    if not project_dir:
        return jsonify({"ok": False, "error": "invalid project_dir"}), 400
    from agent.diff_engine import StagingManager
    mgr = StagingManager(project_dir, conv_id)
    ok, msg, meta = mgr.reject_hunk(diff_id, hunk_index)
    return jsonify({"ok": ok, "message": msg, "meta": meta})

# ─────────────────────────────────────────────────────────────────────
# DSH-style run traceability API ("Every run is traceable")
# ─────────────────────────────────────────────────────────────────────
def _safe_seg(s):
    """Allow only [A-Za-z0-9_-] in a trace path segment (anti-traversal)."""
    if not s:
        return ""
    return "".join(c for c in str(s) if c.isalnum() or c in "-_")[:64]

@app.route("/api/traces", methods=["GET"])
def api_traces_list():
    """List run summaries for a conversation, newest first."""
    conv_id = _safe_seg(request.args.get("conv_id", ""))
    return jsonify({"runs": harness.list_runs(conv_id)})

@app.route("/api/traces/<conv_id>/<run_id>", methods=["GET"])
def api_trace_detail(conv_id, run_id):
    """Return the full trajectory of a single run."""
    conv_id = _safe_seg(conv_id)
    run_id = _safe_seg(run_id)
    run = harness.get_run(conv_id, run_id)
    if not run:
        return jsonify({"error": "not found"}), 404
    return jsonify(run)

# ---- 本地自动化编排（Automations 轻量版）----
# 定时触发 agent 任务（对标 Cursor 2026 Automations）：调度器每隔一段时间检查
# config.automations 里启用且到点的任务，派发到后台线程运行，跑完通过通知通道提醒。
from agent import automation_store as _astore
AUTOMATION_STATE = _astore.StateStore(os.path.join(DATA_DIR, "automation_state.json"))
AUTOMATION_HISTORY = _astore.HistoryStore(os.path.join(DATA_DIR, "automation_history.json"))

def _spawn_automation(autom):
    """Run a single automation as a background agent task (own conversation, notifies on done)."""
    t0 = time.time()
    try:
        aid = autom.get("id") or autom.get("name")
        if not aid:
            return
        if (autom.get("kind") or "ai") == "cmd":
            threading.Thread(target=_run_cmd_task, args=(autom,), daemon=True).start()
            _log(f"[automation] spawned cmd: {aid}")
            return
        prompt = (autom.get("prompt") or "").strip()
        if not prompt:
            return
        project_dir = _safe_project_dir(autom.get("project_dir") or config["server"]["default_project_dir"])
        if not project_dir:
            project_dir = _safe_project_dir(config["server"]["default_project_dir"])
        conv = new_conversation(project_dir, prompt[:40])
        new_user = {"content": prompt, "images": []}
        history = []
        runtime = copy.deepcopy(config)
        models = config.get("models") or []
        mid = autom.get("model_id") or config.get("active_model_id")
        sel = next((m for m in models if m.get("id") == mid), None) or (models[0] if models else None)
        if sel:
            runtime["main"] = {k: sel.get(k) for k in _MAIN_CFG_KEYS if k in sel}
            runtime["main"]["_fallback_cfgs"] = _build_fallback_cfgs(models, sel)
        allow_write = bool((config.get("background") or {}).get("allow_write", False))

        def bemit(ev):
            if ev.get("type") == "usage":
                try:
                    u = ev.get("usage") or {}
                    usage_store.record(ev.get("model_id") or "main", u.get("prompt_tokens", 0),
                                       u.get("completion_tokens", 0), u.get("total_tokens", 0),
                                       u.get("prompt_cache_hit_tokens", 0))
                except Exception:
                    pass

        def bperm(name, args):
            return name in READONLY_TOOLS or allow_write

        def bplan(pd):
            return True

        def babort():
            return False

        def run():
            try:
                # 微信通道**不支持插话**（inject_poll 不传）：消息来自手机 IM，
                # 没有"当前正在看的这一轮"的概念，也无处渲染插话气泡。不是漏改。
                produced = agent_loop.run_agent(new_user, history, project_dir, runtime, bemit,
                                                bperm, babort, conv_id=conv["id"], plan_callback=bplan,
                                                balance_watch=balance_watch)
            except Exception as e:
                try:
                    friendly = agent_loop._friendly_error(e)
                except Exception:
                    friendly = str(e)
                produced = [{"role": "user", "content": new_user.get("content", ""), "timestamp": time.time()}]
                notify_all({"type": "notice", "text": f"⚠️ 自动化「{autom.get('name', '')}」失败：{friendly}"})
                AUTOMATION_HISTORY.append(aid, False, friendly, time.time() - t0)
            _now = time.time()
            tm = (sel or {}).get("id") or "main"
            for m in produced:
                if m.get("role") == "assistant":
                    m["model_id"] = tm
                if "timestamp" not in m:
                    m["timestamp"] = _now
            conv["messages"] = history + produced
            conv["last_model_id"] = tm
            conv["updated_at"] = time.time()
            save_conversation(conv)
            summary = ""
            for m in reversed(produced):
                if m.get("role") == "assistant":
                    summary = (m.get("content") or "")[:140]
                    break
            notify_all({"type": "background_done", "task_id": aid, "conversation_id": conv["id"],
                        "summary": summary, "allow_write": allow_write, "label": autom.get("name", "")})
            AUTOMATION_HISTORY.append(aid, True, summary or "（无输出）", time.time() - t0)

        threading.Thread(target=run, daemon=True).start()
        _log(f"[automation] spawned: {aid}")
    except Exception as e:
        _log(f"[automation] spawn error: {e}")

def automation_scheduler():
    """Periodically fire due automations. Reads config live so edits apply without restart."""
    while True:
        try:
            time.sleep(30)
            for autom in (config.get("automations") or []):
                if not autom.get("enabled", True):
                    continue
                aid = autom.get("id") or autom.get("name")
                if not aid:
                    continue
                if _astore.is_due(autom, AUTOMATION_STATE.get(aid)):
                    _spawn_automation(autom)
                    AUTOMATION_STATE.set(aid, time.time())
        except Exception:
            pass

def _run_cmd_task(autom):
    """命令类定时任务：本地子进程跑命令，输出进历史，完成发通知。"""
    aid = autom.get("id") or autom.get("name") or "cmd"
    cmd = (autom.get("command") or "").strip()
    t0 = time.time()
    project_dir = _safe_project_dir(autom.get("project_dir") or config["server"]["default_project_dir"]) or os.getcwd()
    try:
        timeout = min(max(float(autom.get("timeout_seconds") or 300), 5), 3600)
    except (TypeError, ValueError):
        timeout = 300
    ok, text = False, ""
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, timeout=timeout,
                           cwd=project_dir, text=True, encoding="utf-8", errors="replace")
        out = ((r.stdout or "") + (r.stderr or "")).strip()
        ok = (r.returncode == 0)
        text = ("exit %s\n%s" % (r.returncode, out)) if out else ("exit %s" % r.returncode)
    except subprocess.TimeoutExpired:
        text = "超时（超过 %s 秒）被终止" % int(timeout)
    except Exception as e:
        text = str(e)
    AUTOMATION_HISTORY.append(aid, ok, text, time.time() - t0)
    snippet = text[:120].replace("\n", " ")
    notify_all({"type": "notice",
                "text": (("✅ 定时任务「%s」完成：%s" if ok else "⚠️ 定时任务「%s」失败：%s")
                         % (autom.get("name", ""), snippet))})

# ---- 定时任务管理 API（⚡ 任务面板的"定时任务"区用） ----
def _find_autom(merged, aid):
    for a in (merged.get("automations") or []):
        if (a.get("id") or a.get("name")) == aid:
            return a
    return None

@app.route("/api/automations", methods=["GET"])
def api_automations_list():
    items = []
    for a in (config.get("automations") or []):
        aid = a.get("id") or a.get("name") or ""
        items.append({
            "id": aid, "name": a.get("name", ""), "kind": a.get("kind") or "ai",
            "prompt": a.get("prompt", ""), "command": a.get("command", ""),
            "every_minutes": a.get("every_minutes"), "daily_at": a.get("daily_at"),
            "model_id": a.get("model_id"), "enabled": bool(a.get("enabled", True)),
            "last_run": AUTOMATION_STATE.get(aid) or None,
            "schedule_desc": _astore.schedule_desc(a),
        })
    return jsonify({"automations": items})

@app.route("/api/automations", methods=["POST"])
def api_automations_save():
    global config
    body = request.json or {}
    autom = {
        "id": (body.get("id") or "").strip(),
        "name": (body.get("name") or "").strip(),
        "kind": body.get("kind") or "ai",
        "prompt": (body.get("prompt") or "").strip(),
        "command": (body.get("command") or "").strip(),
        "every_minutes": body.get("every_minutes") or None,
        "daily_at": (str(body.get("daily_at") or "").strip() or None),
        "model_id": (body.get("model_id") or "").strip() or None,
        "enabled": bool(body.get("enabled", True)),
    }
    if not autom["id"]:
        autom["id"] = "auto-" + time.strftime("%Y%m%d%H%M%S")
    err = _astore.validate(autom)
    if err:
        return jsonify({"error": err}), 400
    merged = load_config()
    existed = _find_autom(merged, autom["id"])
    lst = [a for a in (merged.get("automations") or []) if (a.get("id") or a.get("name")) != autom["id"]]
    lst.append(autom)
    merged["automations"] = lst
    config = merged
    save_config(config)
    if not existed:
        # 新建即视为"计划起点"：interval 等 N 分钟再跑，daily 从明天（或今天未到点）起跑
        AUTOMATION_STATE.set(autom["id"], time.time())
    return jsonify({"ok": True, "id": autom["id"]})

@app.route("/api/automations/history", methods=["GET"])
def api_automations_history():
    return jsonify({"history": AUTOMATION_HISTORY.data})

@app.route("/api/automations/<aid>/toggle", methods=["POST"])
def api_automations_toggle(aid):
    global config
    merged = load_config()
    a = _find_autom(merged, aid)
    if not a:
        return jsonify({"error": "任务不存在"}), 404
    a["enabled"] = not bool(a.get("enabled", True))
    merged.setdefault("automations", [])
    config = merged
    save_config(config)
    return jsonify({"ok": True, "enabled": a["enabled"]})

@app.route("/api/automations/<aid>/run", methods=["POST"])
def api_automations_run(aid):
    a = _find_autom(config, aid) or _find_autom(load_config(), aid)
    if not a:
        return jsonify({"error": "任务不存在"}), 404
    _spawn_automation(a)
    AUTOMATION_STATE.set(aid, time.time())
    return jsonify({"ok": True})

@app.route("/api/automations/<aid>", methods=["DELETE"])
def api_automations_delete(aid):
    global config
    merged = load_config()
    before = len(merged.get("automations") or [])
    lst = [a for a in (merged.get("automations") or []) if (a.get("id") or a.get("name")) != aid]
    if len(lst) == before:
        return jsonify({"error": "任务不存在"}), 404
    merged["automations"] = lst
    config = merged
    save_config(config)
    AUTOMATION_STATE.pop(aid)
    AUTOMATION_HISTORY.pop(aid)
    return jsonify({"ok": True})

# 预览通道预检缓存（同一地址 60 秒内不重复打外网；最多留 200 条防膨胀）
_PREVIEW_PROBE_CACHE = {}
_PREVIEW_PROBE_TTL = 60

# 前端版本号缓存（前端自检"是不是旧页面"用，10 秒内不重复读文件）
_APP_VER_CACHE = {"ver": "", "ts": 0.0}

@app.route("/api/version", methods=["GET"])
def api_version():
    """服务端当前的前端版本号（从 static/js/app.bootstrap.js 里读 APP_VER）。

    用途：前端拿它跟自己比对，不一致就提示"页面是旧的，点此刷新"。
    起因是"刷新了没用"这类问题——页面被浏览器缓存住时，用户根本看不出来
    自己跑的是旧代码，只会觉得"改了没生效"。

    APP_VER 在 2026-09-18 的拆分后只存在于 app.bootstrap.js（原 app.js 已拆成
    11 个模块化 classic script）；这里读取时优先 bootstrap，回退到 app.js.bak。
    """
    try:
        now = time.time()
        cached = _APP_VER_CACHE.get("ver")
        if cached and now - _APP_VER_CACHE.get("ts", 0) < 10:
            return jsonify({"ok": True, "ver": cached})
        candidates = [
            os.path.join(BASE_DIR, "static", "js", "app.bootstrap.js"),
            os.path.join(BASE_DIR, "static", "js", "app.js"),
            os.path.join(BASE_DIR, "static", "js", "app.js.bak"),
        ]
        src = None
        for path in candidates:
            if os.path.exists(path):
                with open(path, encoding="utf-8", errors="replace") as f:
                    src = f.read()
                break
        if not src:
            return jsonify({"ok": False, "ver": "", "msg": "frontend source not found"})
        m = re.search(r"const\s+APP_VER\s*=\s*'([^']+)'", src)
        ver = m.group(1) if m else ""
        _APP_VER_CACHE["ver"] = ver
        _APP_VER_CACHE["ts"] = now
        return jsonify({"ok": True, "ver": ver})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

@app.route("/api/preview/probe", methods=["GET"])
def api_preview_probe():
    """预览通道预检：判断一个地址能否走 iframe 直出；不能则提示用「在浏览器打开」。

    本地地址（localhost / 内网）一律 iframe（原生渲染 60fps，不卡）；
    外站先探一次响应头，被 X-Frame-Options / CSP frame-ancestors 拒绝的
    标记为 browser（前端提示用「在浏览器打开」按钮，内置浏览器已移除）。
    """
    import time as _t
    import socket as _sock
    import requests as _rq
    from agent.preview_route import (is_local_url, origin_of, host_of,
                                     port_of, decide_preview_mode,
                                     FALLBACK_TEXT)

    url = (request.args.get("url") or "").strip()
    if not url:
        return jsonify({"ok": False, "error": "缺少 url"}), 400
    if not url.lower().startswith(("http://", "https://")):
        url = "http://" + url

    # 我们的 origin（CSP frame-ancestors 匹配要用）
    our_origin = (request.scheme or "http") + "://" + (request.host or "127.0.0.1:8999")

    global _PREVIEW_PROBE_CACHE
    now = _t.time()
    cached = _PREVIEW_PROBE_CACHE.get(url)
    if cached and now - cached.get("ts", 0) < _PREVIEW_PROBE_TTL:
        out = dict(cached)
        out["cached"] = True
        return jsonify(out)

    local = is_local_url(url)
    res = {"ok": True, "url": url, "local": local, "cached": False}

    if local:
        # 顺带探一下端口通不通，前端可以提示"服务还没起"
        alive = False
        try:
            with _sock.create_connection((host_of(url), port_of(url)), timeout=0.5):
                alive = True
        except Exception:
            alive = False
        res.update({"mode": "iframe", "reason": "local", "alive": alive})
    else:
        headers = None
        reachable = False
        try:
            r = _rq.get(url, stream=True, timeout=6, allow_redirects=True, headers={
                "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                               "AppleWebKit/537.36 (KHTML, like Gecko) "
                               "Chrome/126.0 Safari/537.36 AgentStudio/1.0"),
                "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
            })
            try:
                headers = {k.lower(): v for k, v in r.headers.items()}
                res["status"] = r.status_code
                reachable = True
            finally:
                try:
                    r.close()
                except Exception:
                    pass
        except Exception as e:
            res["probe_error"] = str(e)[:200]

        mode, reason = decide_preview_mode(url, headers, our_origin, reachable)
        res.update({"mode": mode, "reason": reason, "reachable": reachable})
        if mode == "browser":
            res["message"] = FALLBACK_TEXT.get(reason, "该站点可能拒绝在预览中嵌入，请用「在浏览器打开」按钮")

    res["ts"] = now
    if len(_PREVIEW_PROBE_CACHE) > 200:
        _PREVIEW_PROBE_CACHE.clear()
    _PREVIEW_PROBE_CACHE[url] = res
    return jsonify(res)

_SCHED_STARTED = False
if not _SCHED_STARTED:
    _SCHED_STARTED = True
    threading.Thread(target=automation_scheduler, daemon=True).start()

# ===================== 微信桥接（微信好友式 AI 助手） =====================
# 通过个人微信/gewechat 把消息接到 agent 内核(run_agent)，复用 /api/chat/agent 同款内核。
# 安全：白名单(owner_allowlist)锁定谁能指挥；v1 默认拒绝工具执行(纯问答)；限流+去重+长消息切分。
# 后端可替换：mock(测试) / gewechat(Docker iPad 协议) / wechatferry(Windows 本地 Hook)。
wechat_bridge = None


def init_wechat_bridge():
    """根据 config.wechat 构建微信桥接；任何失败都不影响主服务启动。"""
    global wechat_bridge
    cfg = (config.get("wechat") or {})
    if not cfg.get("enabled", False):
        _log("[wechat] 未启用（config.wechat.enabled=false），跳过。")
        return
    try:
        from agent.wechat_session import WeChatSessionManager
        from agent.wechat_backend import MockBackend, GeweChatBackend, WeChatFerryBackend, WxAutoBackend, WeComBackend
        from agent.wechat_bridge import WeChatBridge

        data_dir = os.path.join(DATA_DIR, "wechat")
        os.makedirs(data_dir, exist_ok=True)
        session = WeChatSessionManager(data_dir)

        backend_name = (cfg.get("backend") or "mock").lower()
        if backend_name == "gewechat":
            g = cfg.get("gewechat") or {}
            backend = GeweChatBackend(
                base_url=g.get("base_url", "http://127.0.0.1:2531"),
                token=g.get("token", ""),
                app_id=g.get("app_id", 0),
            )
        elif backend_name == "wxauto":
            w = cfg.get("wxauto") or {}
            backend = WxAutoBackend(listen_to=w.get("listen_to") or ["文件传输助手"])
        elif backend_name == "wecom":
            c = cfg.get("wecom") or {}
            backend = WeComBackend(bot_id=c.get("bot_id", ""), secret=c.get("secret", ""))
        elif backend_name == "wechatferry":
            backend = WeChatFerryBackend()
        else:
            backend = MockBackend()

        project_dir = (config.get("server", {}).get("default_project_dir")
                       or config.get("project_dir", "") or os.path.expanduser("~"))

        wechat_bridge = WeChatBridge(
            backend=backend,
            session=session,
            create_conv=new_conversation,
            load_conv=load_conversation,
            save_conv=save_conversation,
            notify_fn=notify_all,
            config=config,
            project_dir=project_dir,
            owner_allowlist=cfg.get("owner_allowlist") or [],
            run_agent_fn=agent_loop.run_agent,
        )

        # 手机侧提交计划时，往浏览器推一条通知：让电脑端 UI 显示"手机侧提交过
        # 一份计划、但该通道无法审批"。否则手机上发生的一切在电脑上完全无痕，
        # 用户只会在会话记录里看到一句莫名的"计划被拒"（2026-09-16 用户提问）。
        def _on_plan_submitted(plan_data):
            try:
                steps = (plan_data or {}).get("steps") or []
                summary = ((plan_data or {}).get("summary") or "").strip()
                if len(summary) > 80:
                    summary = summary[:80] + "…"
                notify_all({
                    "type": "notice",
                    "text": (f"📱 手机侧提交了一份计划（{len(steps)} 步）"
                             f"{'：' + summary if summary else ''}，"
                             f"但手机通道没有审批弹窗，计划未执行。"),
                    "via": "wechat",
                })
            except Exception as e:  # noqa: BLE001
                _log(f"[wechat] 计划通知推送失败: {e}")

        wechat_bridge.on_plan_submitted = _on_plan_submitted

        connected = False
        if cfg.get("auto_start"):
            try:
                wechat_bridge.start()
                connected = True
            except Exception as e:
                _log(f"[wechat] 后端自动启动失败: {e}")
        # 明确区分"桥接已建好"与"已连上后端"：auto_start=false 时若照样打印
        # "已就绪"，用户会以为在跑，手机发消息却毫无反应（2026-09-16 实际踩到）。
        if connected:
            _log(f"[wechat] 桥接已就绪并已连接（backend={backend.name}）")
        else:
            _log(f"[wechat] 桥接已就绪，但尚未连接（backend={backend.name}, "
                 f"auto_start={bool(cfg.get('auto_start'))}）——手机发消息不会有响应，"
                 f"请打开 http://127.0.0.1:8999/static/wechat_setup.html 点「连接」")
    except Exception as e:
        _log(f"[wechat] 初始化失败（主服务不受影响）: {e}")
        wechat_bridge = None


@app.route("/api/wechat/status", methods=["GET"])
def api_wechat_status():
    if wechat_bridge is None:
        return jsonify({"enabled": False, "backend": None, "logged_in": False,
                        "qr": None, "allowed": [], "allow_tools": False,
                        "note": "未启用（config.wechat.enabled=false）"})
    cfg = config.get("wechat") or {}
    # 实时同步授权名单 / 工具开关，改配置后无需重启
    wechat_bridge.owner_allowlist = cfg.get("owner_allowlist") or []
    wechat_bridge.allow_tools = cfg.get("allow_tools", False)
    st = wechat_bridge.status()
    st["enabled"] = True
    st["max_per_min"] = cfg.get("max_per_min", 10)
    bk = wechat_bridge.backend
    if hasattr(bk, "listen_to"):
        st["listen_to"] = list(bk.listen_to)
    if hasattr(bk, "current_user"):
        st["current_user"] = bk.current_user()
    return jsonify(st)


@app.route("/api/wechat/start", methods=["POST"])
def api_wechat_start():
    if wechat_bridge is None:
        return jsonify({"ok": False, "error": "微信桥接未启用（config.wechat.enabled=false）"}), 400
    try:
        wechat_bridge.start()
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/wechat/login", methods=["GET"])
def api_wechat_login():
    if wechat_bridge is None:
        return jsonify({"ok": False, "error": "微信桥接未启用（config.wechat.enabled=false）"}), 400
    bk = wechat_bridge.backend
    if bk.name == "wecom":
        c = (config.get("wechat") or {}).get("wecom") or {}
        try:
            bk.set_credentials(c.get("bot_id", ""), c.get("secret", ""))
        except Exception:
            pass
    try:
        bk.start()
    except Exception as e:
        return jsonify({"ok": False,
                        "error": f"无法启动后端 {bk.name}：{e}（gewechat 请先启动 Docker 容器；wxauto 请确认本机微信已登录运行；wecom 请确认 BotID/Secret 正确）"}), 502
    if bk.name in ("wxauto", "wecom"):
        note = ("wxauto 免扫码：已开始监听本机微信，直接用手机给它发消息即可。"
                if bk.name == "wxauto" else
                "企业微信机器人已连接：在企微里给机器人发消息即可。")
        return jsonify({"ok": True, "qr": None, "note": note})
    qr = bk.get_login_qr()
    if not qr:
        return jsonify({"ok": False, "error": "未取到二维码（容器接口异常，确认镜像正常启动）"}), 502
    # 持久化设备号 appId：重启服务可复用同一设备，避免重复创建设备触发风控
    creds = bk.creds()
    g = config.setdefault("wechat", {}).setdefault("gewechat", {})
    if creds.get("app_id"):
        g["app_id"] = creds["app_id"]
        try:
            save_config(config)
        except Exception:
            pass
    return jsonify({"ok": True, "qr": qr,
                    "note": "用微信扫描这个二维码登录；登录成功后给它发消息即可对话。登录态与设备号已持久化。"})


@app.route("/api/wechat/stop", methods=["POST"])
def api_wechat_stop():
    if wechat_bridge is None:
        return jsonify({"ok": False, "error": "微信桥接未启用"}), 400
    cid = (request.get_json(silent=True) or {}).get("conversation_id", "")
    wechat_bridge.stop_conv(cid)
    return jsonify({"ok": True})


@app.route("/api/wechat/config", methods=["POST"])
def api_wechat_config():
    """运行时更新授权名单 / 工具执行 / 破坏性放开 / 可选项目；改动持久化到 config.json。"""
    body = request.get_json(silent=True) or {}
    cfg = config.setdefault("wechat", {})
    if "owner_allowlist" in body:
        cfg["owner_allowlist"] = body["owner_allowlist"]
    if "allow_tools" in body:
        cfg["allow_tools"] = bool(body["allow_tools"])
    if "max_per_min" in body:
        cfg["max_per_min"] = int(body["max_per_min"])
    # 放开破坏性操作（删除文件、rm -rf…）。默认关；开启后微信里没有二次确认，
    # 只靠白名单 + 敏感目录黑名单兜底 —— 属于用户显式承担风险的开关。
    #
    # ★ 必须显式解析真假值，不能用 bool()：bool("false") == True。
    #   前端/js 序列化出错（多包一层引号、表单串转义）时会把字符串 "false"
    #   发过来，直接 bool() 就等于**悄悄把删文件的权限打开了** —— 这个方向
    #   的错误不可逆，所以只认真正的 True / "true" / 1，其余一律当 False。
    if "open_destructive" in body:
        cfg["open_destructive"] = _as_bool(body["open_destructive"])
    # 手机侧 /项目 的可选列表：只存真实存在的目录，避免配置里躺着永远选不中的死路径
    if isinstance(body.get("projects"), list):
        cleaned = []
        for p in body["projects"]:
            if not isinstance(p, str) or not p.strip():
                continue
            p = p.strip()
            if not os.path.isdir(p):
                continue
            if p not in cleaned:
                cleaned.append(p)
        cfg["projects"] = cleaned
    if isinstance(body.get("wecom"), dict):
        wc = cfg.setdefault("wecom", {})
        if "bot_id" in body["wecom"]:
            wc["bot_id"] = body["wecom"]["bot_id"]
        if "secret" in body["wecom"]:
            wc["secret"] = body["wecom"]["secret"]
    if wechat_bridge is not None:
        wechat_bridge.owner_allowlist = cfg.get("owner_allowlist") or []
        wechat_bridge.allow_tools = cfg.get("allow_tools", False)
        wechat_bridge.open_destructive = _as_bool(cfg.get("open_destructive", False))
        # 重算可选项目（会重新校验目录是否存在，避免选到已删掉的路径）
        wechat_bridge.projects = wechat_bridge._load_projects(cfg)
    try:
        save_config(config)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500
    return jsonify({"ok": True, "wechat": cfg})


if __name__ == "__main__":
    init_wechat_bridge()
    # ── 启动即扫描：上一进程留下的 running 记录一律算被中断 ──
    # 少了这一步，用户永远看不到"上次有个任务没跑完"——那些进度就真的白丢了。
    # 失败只打印不中断：运行态是辅助信息，不能因为它挡住服务启动。
    try:
        _orphans = runstate.scan_interrupted(mark=True)
        if _orphans:
            print("[runstate] 上次有 %d 个任务没跑完，已标记为 interrupted" % len(_orphans))
        runstate.prune()
    except Exception as _e:
        print("[runstate] 启动扫描失败（不影响服务）: %s" % _e)
    # ── 子任务检查点同样处理：上一进程跑着的子 Agent 一律算被中断 ──
    # 少了这步，主任务 resume 时看不到"上次派出去的子任务做到哪了"，
    # 续跑就会把已跑 20 轮的子任务从零重做。
    try:
        _sub_orphans = substate.scan_interrupted(mark=True)
        if _sub_orphans:
            print("[substate] 上次有 %d 个子任务没跑完，已标记为 interrupted" % len(_sub_orphans))
        substate.prune()
    except Exception as _e:
        print("[substate] 启动扫描失败（不影响服务）: %s" % _e)
    # ── 对话历史启动备份（2026-09-23）：conversations/ 是唯一零冗余的核心数据 ──
    # 后台线程执行，不阻塞启动；失败只打印（"没有备份"退回现状）。
    try:
        from agent import backup as _backup
        _backup.startup_backup(DATA_DIR, keep=int(
            (config.get("agent") or {}).get("backup_keep", 5) or 5))
    except Exception as _e:
        print("[backup] 启动备份初始化失败（不影响服务）: %s" % _e)
    host = config.get("server", {}).get("host", "127.0.0.1")
    port = int(config.get("server", {}).get("port", 8999))
    app.run(host=host, port=port, threaded=True, debug=False)
