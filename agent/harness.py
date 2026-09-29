"""DSH-inspired harness layer: turn Model + Loop into a fully traceable Agent.

Implements DeepSeek Harness' headline principle — *"Every run is traceable"*
(运行全轨迹可追溯). Each agent turn produces a structured, persistent
trajectory that records every model call (token usage, cost, latency) and
every tool call (duration, status, error), plus context-budget actions and
final totals. This is the literal embodiment of the DSH formula::

    Agent = Model + Harness

where this module *is* the harness wrapper around the agent loop, and the
model is a swappable provider (already done via config["models"]).

Cost is derived from the per-model ``pricing`` block in config.json
(input/output price per ``unit`` tokens, currency), so no hard-coded rates.
"""
import os
import json
import time
import uuid
import threading

# 实时观测层（2026-09-23）：TraceRecorder 记录每一步时同步喂给 observability，
# 让 /api/runs/live 能在任务运行中看到进度与卡住告警。单向依赖（harness ->
# observability，observability 不反向 import harness），观测层任何异常都不影响轨迹。
from . import observability as _obs

# 运行中增量落盘的最小间隔（秒）：长任务每一步都全量重写 JSON 会是 O(n²)，
# 节流到 2 秒一次 —— 崩溃时最多丢最近 2 秒的步骤，换来 trace 中途不丢。
_INCREMENTAL_PERSIST_SECS = 2.0

# Base directory for persisted traces; set at startup via set_trace_dir().
_TRACE_DIR = None
_LOCK = threading.Lock()

# ── 保留策略（trace 只写不清会无限增长：本机两周就攒了 1153 个 run / 30MB）──
# 单会话保留最近 N 次 run；全局再留一道总数上限兜底（防"很多会话各留 200"）。
# 0 或负数 = 不限制。默认值刻意保守：trace 的价值在最近调试，两周前的轨迹
# 几乎不会被翻，而它的成本是永久占用磁盘。
DEFAULT_MAX_RUNS_PER_CONV = 200
DEFAULT_MAX_TOTAL_RUNS = 3000
# 每 N 次写入才扫一次目录做剪枝，避免每次 run 都遍历全量 trace。
# 代价：单会话文件数会短暂冲到「上限 + (N-1)」再回落（惰性触发，但绝无界增长）。
_PRUNE_EVERY = 50
_write_count = 0


def _as_int(v, default):
    """显式解析配置值：bool('false')==True 这类坑在数值上同样要防。"""
    try:
        if v is None or v == "":
            return default
        return int(float(v))
    except (TypeError, ValueError):
        return default


def prune_traces(max_runs_per_conv=None, max_total_runs=None,
                 keep_conv_ids=None, keep_run_ids=None):
    """按"保留最新"剪掉多余 trace，返回删除的文件数。

    Args:
        max_runs_per_conv: 单个会话目录最多保留多少个 run（按文件 mtime 倒序保留最新）。
        max_total_runs:    全局所有会话合计最多保留多少个 run。
        keep_conv_ids:     这些会话目录**完全豁免**裁剪（如需要长期留档的会话）。
        keep_run_ids:      这些 run 文件**永不删**（如"当前正在写的这一次"），
                           即便所在会话超出上限也保留。用 run_id（不含 .json）。

    注意 keep_conv_ids 与 keep_run_ids 的区别：前者豁免整个会话（该会话不参与
    任何裁剪），后者只豁免单个 run。persist() 用的是后者 —— 因为"保护正在写的
    这一次"不该连带让整个会话逃避上限，否则单会话上限会形同虚设。

    只删 ``<trace_dir>/<conv_id>/<run_id>.json``，不碰其它文件、不删目录本身。
    任何异常都吞掉 —— 剪枝失败绝不能影响 agent 运行。
    """
    if max_runs_per_conv is None:
        max_runs_per_conv = DEFAULT_MAX_RUNS_PER_CONV
    if max_total_runs is None:
        max_total_runs = DEFAULT_MAX_TOTAL_RUNS
    keep = set(keep_conv_ids or ())
    keep_runs = set(keep_run_ids or ())
    removed = 0
    try:
        root = _root()
        if not os.path.isdir(root):
            return 0
        # 汇总所有 run：(mtime, conv, path)
        all_runs = []
        for conv in os.listdir(root):
            cd = os.path.join(root, conv)
            if not os.path.isdir(cd):
                continue
            for fn in os.listdir(cd):
                if not fn.endswith(".json"):
                    continue
                fp = os.path.join(cd, fn)
                try:
                    all_runs.append((os.path.getmtime(fp), conv, fp))
                except OSError:
                    continue

        def _protected(fp):
            """单个 run 是否受保护：会话整体豁免，或该 run_id 被点名保留。"""
            conv = os.path.basename(os.path.dirname(fp))
            if conv in keep:
                return True
            return os.path.basename(fp)[:-5] in keep_runs

        doomed = []
        # ① 单会话上限（keep 会话整体跳过；keep_runs 逐个跳过）
        if max_runs_per_conv and max_runs_per_conv > 0:
            by_conv = {}
            for mt, conv, fp in all_runs:
                by_conv.setdefault(conv, []).append((mt, fp))
            for conv, items in by_conv.items():
                if conv in keep:
                    continue
                candidates = [(mt, fp) for mt, fp in items if not _protected(fp)]
                if len(items) <= max_runs_per_conv:
                    continue
                # 受保护的 run 先占额度，剩余名额再按最新分配
                protected_n = len(items) - len(candidates)
                quota = max(max_runs_per_conv - protected_n, 0)
                candidates.sort(reverse=True)     # 最新在前
                doomed.extend(fp for _, fp in candidates[quota:])

        doomed_set = set(doomed)
        # ② 全局上限（只对"未受保护且未判死"的 trace 按 mtime 裁最老的）
        #    ⚠️ 受保护的 trace 必须排除在外：否则活动会话的老 trace 会被全局
        #    裁剪连带删掉，违背"正在写的轨迹绝不被删"的承诺。
        if max_total_runs and max_total_runs > 0:
            alive = [(mt, fp) for mt, conv, fp in all_runs
                     if not _protected(fp) and fp not in doomed_set]
            alive.sort(reverse=True)
            doomed.extend(fp for _, fp in alive[max_total_runs:])

        with _LOCK:
            for fp in set(doomed):
                try:
                    os.remove(fp)
                    removed += 1
                except OSError:
                    pass
    except Exception:
        pass
    return removed


def prune_from_config(config):
    """从 config.agent 读保留策略并执行剪枝（供 persist 惰性调用）。"""
    try:
        ag = ((config or {}).get("agent") or {})
        return prune_traces(
            max_runs_per_conv=_as_int(ag.get("trace_max_runs_per_conv"), DEFAULT_MAX_RUNS_PER_CONV),
            max_total_runs=_as_int(ag.get("trace_max_total_runs"), DEFAULT_MAX_TOTAL_RUNS),
        )
    except Exception:
        return 0


def set_trace_dir(path):
    """Point the trace store at ``<project_root>/data/traces`` (called from server.py)."""
    global _TRACE_DIR
    _TRACE_DIR = path


def _root():
    return _TRACE_DIR or os.path.join(os.getcwd(), "data", "traces")


def _ensure_dir(conv_id):
    d = os.path.join(_root(), _safe(conv_id) or "default")
    os.makedirs(d, exist_ok=True)
    return d


def _safe(name):
    """Allow only [A-Za-z0-9_-] in a path segment to prevent traversal."""
    if not name:
        return ""
    return "".join(c for c in str(name) if c.isalnum() or c in "-_")[:64]


def resolve_pricing(config, model_id):
    """Return pricing dict for a model id from config["models"], or None.

    Shape: {"input": float, "output": float, "currency": str, "unit": float,
            "cache_input": float|None, "peak_multiplier": float}
    Falls back to USD / 1e6 when a model has no explicit pricing block.

    cache_input      — 缓存命中的输入单价（DeepSeek 磁盘缓存 / Claude cache_read）。
                       未配置时回退为 input 全价（老配置零影响）。
    peak_multiplier  — 高峰时段价格倍率（DeepSeek 峰谷 2x）；缺省 1（无峰谷）。
    """
    models = (config or {}).get("models") or []
    for m in models:
        if m.get("id") == model_id:
            p = m.get("pricing") or {}
            ci = p.get("cache_input")
            return {
                "input": float(p.get("input", 0) or 0),
                "output": float(p.get("output", 0) or 0),
                "currency": p.get("currency", "USD"),
                "unit": float(p.get("unit", 1000000) or 1000000),
                "cache_input": (float(ci) if ci not in (None, "") else None),
                "peak_multiplier": float(p.get("peak_multiplier", 1) or 1),
            }
    return None


_PEAK_WINDOWS_BJ = ((9, 12), (14, 18))   # 北京时间，end 不含；与 _peak_now 保持一致


def peak_windows_bj():
    """峰值计价时段（北京时间整点区间），供前端复用，避免两处各写一份判断。

    返回 ``[{"start": 9, "end": 12}, {"start": 14, "end": 18}]``（end 不含）。
    **唯一真源是 _PEAK_WINDOWS_BJ**：前端只负责"当前小时在不在窗口里"，
    时段本身的定义由这里下发，将来改时段只需改这一个常量。
    """
    return [{"start": a, "end": b} for a, b in _PEAK_WINDOWS_BJ]


def _peak_now(_now=None):
    """现在是否处于服务商高峰时段（北京时间 9:00-12:00、14:00-18:00）。

    DeepSeek 峰谷定价：高峰全项目 2x。用 UTC+8 换算，不依赖本机时区。
    ``_now`` 仅供测试注入（time.time() 语义）。
    """
    import datetime as _dt
    ts = _now if _now is not None else time.time()
    bj = _dt.datetime.fromtimestamp(ts, _dt.timezone(_dt.timedelta(hours=8)))
    h = bj.hour
    return any(a <= h < b for a, b in _PEAK_WINDOWS_BJ)


def _cost(price, prompt_tokens, completion_tokens, cache_hit_tokens=0, _now=None):
    """按档计费：输入拆成 命中(cache_input)/未命中(input) 两段，输出按 output。

    命中数超过总输入时按总输入封顶（防御脏数据）。未配 cache_input 时命中
    部分也按 input 全价（回退 = 老行为，不会算出负数或乱价）。
    高峰时段（北京时间）整体乘 peak_multiplier（缺省 1）。
    """
    if not price:
        return 0.0
    unit = price["unit"] or 1000000
    hit = min(max(float(cache_hit_tokens or 0), 0.0), float(prompt_tokens or 0))
    miss = float(prompt_tokens or 0) - hit
    cache_price = price["cache_input"] if price.get("cache_input") is not None else price["input"]
    cost = (miss / unit) * price["input"] + (hit / unit) * cache_price \
        + (float(completion_tokens or 0) / unit) * price["output"]
    if price.get("peak_multiplier", 1) and _peak_now(_now):
        cost *= float(price["peak_multiplier"] or 1)
    return cost


# ── 币种统一 ────────────────────────────────────────────────────────
# 各家模型的定价币种并不一致（DeepSeek / Claude 是 USD，Qwen / Kimi 是 CNY），
# 把 $0.10 和 ¥20 直接相加会得到一个谁也解释不了的数字。凡是跨模型汇总
# （trace 总成本、成本熔断）都必须先换算到同一币种再做算术。
# 汇率可配（config.agent.usd_to_cny），不写死，方便按实际情况调整。
_USD_TO_CNY_FALLBACK = 7.2


def usd_to_cny_rate(config=None):
    """人民币汇率（1 USD = ? CNY）。缺省 7.2，可用 config.agent.usd_to_cny 覆盖。"""
    try:
        v = float(((config or {}).get("agent") or {}).get("usd_to_cny") or 0)
    except Exception:
        v = 0.0
    return v if v > 0 else _USD_TO_CNY_FALLBACK


def to_cny(amount, currency, config=None):
    """把金额换算成人民币。已是 CNY 或币种未知则原样返回（未知币种不猜汇率）。"""
    cur = (currency or "USD").upper()
    amount = float(amount or 0)
    if cur == "CNY":
        return amount
    if cur == "USD":
        return amount * usd_to_cny_rate(config)
    return amount


def call_cost_cny(config, model_id, prompt_tokens, completion_tokens,
                  cache_hit_tokens=0, _now=None):
    """本次模型调用折合多少人民币。模型没配 pricing 时按 0 计（不阻断任务）。

    输入按 命中(cache_input)/未命中(input) 分档计价；高峰时段（北京时间）
    应用 pricing.peak_multiplier。``_now`` 仅供测试注入。
    """
    price = resolve_pricing(config, model_id)
    if not price:
        return 0.0
    return to_cny(_cost(price, prompt_tokens, completion_tokens,
                        cache_hit_tokens=cache_hit_tokens, _now=_now),
                  price.get("currency", "USD"), config)


class TraceRecorder:
    """Accumulates one agent run's trajectory and persists it to disk.

    A "run" == one call to run_agent (one user turn). ``steps`` is an ordered
    list of nodes, each tagged with ``kind``:
      - "model"  : a model inference call
      - "tool"   : a tool execution
      - "budget" : a context-budget compression action
    """

    def __init__(self, conv_id, config, user_text="", model_id="main", run_id=None):
        self.conv_id = conv_id
        self.config = config
        self.run_id = run_id or uuid.uuid4().hex[:12]
        self.model_id = model_id
        self.user_text = (user_text or "")[:400]
        self.start = time.time()
        self.steps = []
        self.totals = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cost": 0.0,
            "currency": "CNY",  # 总成本统一以人民币记账
            "tool_calls": 0,
            "errors": 0,
            "cache_hit_tokens": 0,  # 累计命中前缀缓存的输入 token
        }
        self.status = "running"
        self.duration = None
        # 增量落盘节流（见 _persist_throttled）
        self._last_persist = 0.0

    # ── recording API ────────────────────────────────────────────────
    def _after_step(self, node):
        """每记一步的公共收尾：喂观测层 + 节流增量落盘。

        观测层是旁路，任何异常都不能影响 run 本身（与 persist 同一哲学）。
        """
        try:
            _obs.touch_step(self.conv_id, node)
        except Exception:
            pass
        self._persist_throttled()

    def _persist_throttled(self):
        """运行中增量落盘：距上次落盘超过阈值才真正重写文件。

        价值：长任务跑到几十分钟时进程崩溃/被杀，此前 trace 完全丢失
        （finish 永远执行不到），现在最多丢 _INCREMENTAL_PERSIST_SECS 内的步骤。
        """
        now = time.time()
        if now - self._last_persist < _INCREMENTAL_PERSIST_SECS:
            return
        self._last_persist = now
        try:
            self.persist()
        except Exception:
            pass

    def record_model_call(self, model_id, prompt_tokens, completion_tokens,
                          latency, finish_reason=None, cache_hit_tokens=0):
        price = resolve_pricing(self.config, model_id)
        cost = _cost(price, prompt_tokens, completion_tokens,
                     cache_hit_tokens=cache_hit_tokens)
        # 总成本统一以人民币记账（见 to_cny 说明）：混币种相加没有意义
        node = {
            "kind": "model",
            "model": model_id,
            "prompt_tokens": int(prompt_tokens or 0),
            "completion_tokens": int(completion_tokens or 0),
            "total_tokens": int(prompt_tokens or 0) + int(completion_tokens or 0),
            "cache_hit_tokens": int(cache_hit_tokens or 0),
            "cost": round(cost, 6),
            "currency": (price or {}).get("currency", "USD"),
            "latency": round(float(latency or 0), 2),
            "finish_reason": finish_reason,
        }
        self.steps.append(node)
        self.totals["prompt_tokens"] += node["prompt_tokens"]
        self.totals["completion_tokens"] += node["completion_tokens"]
        self.totals["cache_hit_tokens"] = self.totals.get("cache_hit_tokens", 0) + node["cache_hit_tokens"]
        # 缓存命中率 = 命中输入 token / 总输入 token。
        # DeepSeek 每轮重发同一段系统提示前缀，命中率≈前缀缓存省钱率；
        # 稳态应很高，仅在会话首轮 / 代际重建后的首轮为 0。
        _p = self.totals["prompt_tokens"]
        _h = self.totals["cache_hit_tokens"]
        self.totals["cache_hit_rate"] = round(_h * 100.0 / _p, 1) if _p > 0 else 0.0
        # 换算成人民币再累加，否则 USD 模型与 CNY 模型的花费会被当成同一个数相加
        self.totals["cost"] += to_cny(cost, node["currency"], self.config)
        self._after_step(node)

    def record_tool_call(self, name, status, duration=None, error=None):
        node = {
            "kind": "tool",
            "name": name,
            "status": status,
        }
        if duration is not None:
            node["duration"] = round(float(duration), 3)
        if error:
            node["error"] = str(error)[:300]
        self.steps.append(node)
        self.totals["tool_calls"] += 1
        if status == "error" or error:
            self.totals["errors"] += 1
        self._after_step(node)

    def record_budget_action(self, action, detail=None, saved_tokens=0):
        node = {"kind": "budget", "action": action}
        if detail:
            node["detail"] = detail
        # ★ 2026-09-23 省 token 优化 #3：记录本次预算动作实际省下的上下文 token。
        #   这是"省 token ROI 看板"的数据源头 —— 此前 budget 步骤只记了动作名，
        #   saved_tokens 恒为 0（实测 141500 条 budget 步骤全为 0），看板无从算 ROI。
        #   saved_tokens = 本次执行前后上下文 token 之差（压缩/老化/移除/转存掉的量）。
        try:
            st = int(saved_tokens or 0)
        except Exception:
            st = 0
        if st:
            node["saved_tokens"] = st
        self.steps.append(node)

    def set_status(self, status):
        self.status = status

    # ── persistence ──────────────────────────────────────────────────
    def finish(self, status=None):
        if status:
            self.status = status
        self.duration = round(time.time() - self.start, 2)
        self.totals["cost"] = round(self.totals["cost"], 6)
        self.persist()
        # 从实时观测层注销（按 recorder 身份，防误删同会话的新 run）
        try:
            _obs.unregister(self)
        except Exception:
            pass

    def to_dict(self):
        return {
            "run_id": self.run_id,
            "conv_id": self.conv_id,
            "model_id": self.model_id,
            "user_text": self.user_text,
            "start": self.start,
            "duration": self.duration,
            "status": self.status,
            "steps": self.steps,
            "totals": self.totals,
        }

    def persist(self):
        global _write_count
        try:
            d = _ensure_dir(self.conv_id)
            with _LOCK, open(os.path.join(d, self.run_id + ".json"), "w", encoding="utf-8") as f:
                json.dump(self.to_dict(), f, ensure_ascii=False, indent=2)
        except Exception:
            # Tracing must never break the agent run.
            return
        # 惰性剪枝：每 _PRUNE_EVERY 次写入扫一次目录，避免每次 run 都遍历。
        # 只保护"这次刚写的 run"（keep_run_ids）—— 若改成保护整个会话，该会话
        # 就永远逃过单会话上限，上限会形同虚设。
        try:
            _write_count += 1
            if _PRUNE_EVERY > 0 and _write_count % _PRUNE_EVERY == 0:
                ag = ((self.config or {}).get("agent") or {})
                prune_traces(
                    max_runs_per_conv=_as_int(ag.get("trace_max_runs_per_conv"), DEFAULT_MAX_RUNS_PER_CONV),
                    max_total_runs=_as_int(ag.get("trace_max_total_runs"), DEFAULT_MAX_TOTAL_RUNS),
                    keep_run_ids=[self.run_id],
                )
        except Exception:
            pass


def list_runs(conv_id):
    """Return summary list of runs for a conversation, newest first."""
    try:
        d = _ensure_dir(conv_id)
        out = []
        for fn in sorted(os.listdir(d), reverse=True):
            if not fn.endswith(".json"):
                continue
            try:
                with open(os.path.join(d, fn), encoding="utf-8") as f:
                    j = json.load(f)
                t = j.get("totals") or {}
                out.append({
                    "run_id": j.get("run_id"),
                    "start": j.get("start"),
                    "duration": j.get("duration"),
                    "model_id": j.get("model_id"),
                    "status": j.get("status"),
                    "total_tokens": int(t.get("prompt_tokens", 0)) + int(t.get("completion_tokens", 0)),
                    "cost": t.get("cost", 0),
                    "currency": t.get("currency", "USD"),
                    "tool_calls": t.get("tool_calls", 0),
                    "errors": t.get("errors", 0),
                })
            except Exception:
                continue
        return out
    except Exception:
        return []


def get_run(conv_id, run_id):
    """Return full trace dict for a single run, or None."""
    try:
        d = _ensure_dir(conv_id)
        p = os.path.join(d, _safe(run_id) + ".json")
        if os.path.isfile(p):
            with open(p, encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return None
