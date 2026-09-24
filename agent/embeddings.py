"""可插拔的文本向量化层（供代码语义检索使用）。

设计约束：本项目只硬依赖 flask / requests，不能为了"语义搜索"强行塞进
torch / sentence-transformers 这种上百 MB 的依赖。因此这里做成**可插拔后端 +
优雅降级**：

  1. ``LocalSTBackend``   —— 若环境里装了 sentence-transformers 就用本地模型（离线、免费）
  2. ``RemoteBackend``    —— 调用 OpenAI 兼容的 /embeddings 端点（智谱 embedding-3 等）
  3. ``None``             —— 都不可用 → 调用方回退到纯 BM25，功能不中断

任何后端失败（网络错误、端点 404、鉴权失败）都会返回 None 并把该后端标记为
不可用，避免在长任务里反复重试拖慢每一轮。
"""
import os
import time
import threading
import logging

try:
    import requests as _rq
except Exception:  # pragma: no cover - requests 是硬依赖，理论上一定在
    _rq = None

_log = logging.getLogger("agent.embeddings")

# 用量台账（记账是旁路逻辑，失败绝不打断编码）
from agent import embedding_ledger as _ledger

# 单个文本送进 embedding 前的最大字符数。embedding 模型上下文通常只有 512~8k
# token，整块代码塞进去既慢又会被截断，这里做保守裁剪。
MAX_CHARS = int(os.environ.get("AGENTSTUDIO_EMB_MAX_CHARS", "1500"))

# 每批最多送多少条。太大容易触发 413 / 超时，太小则请求数暴涨。
BATCH_SIZE = int(os.environ.get("AGENTSTUDIO_EMB_BATCH", "32"))

_TIMEOUT = (10, 120)

# 单批失败重试次数与退避基数（秒）。2026-09-24 实测：全量重建 14 分钟后
# 一批 ReadTimeout 让所有成果作废——重试 + 保留已成功批次是硬需求。
_BATCH_RETRIES = 3
_RETRY_BACKOFF = 2

# 连续整批失败熔断阈值：连续这么多个批（各自重试耗尽）全失败，判定供应商
# 不可用（账号风控/欠费/网络中断），本会话拉黑。2026-09-24 实测：DashScope
# 400 Access denied 后每个查询都被重试拖 20 多秒，且重建空转几千批白烧时间。
# 下次进程重启 / 增量构建会自动重试（_dead 只在进程内生效）。
_MAX_CONSECUTIVE_FAILS = 5


class EmbeddingBackend:
    """向量后端基类。encode() 失败统一返回 None。"""

    name = "base"
    dim = 0

    def encode(self, texts):
        """把一批文本编码成向量。返回 list[list[float]]，失败返回 None。"""
        raise NotImplementedError


class LocalSTBackend(EmbeddingBackend):
    """本地 sentence-transformers 模型（可选依赖，未安装则不可用）。"""

    name = "sentence-transformers"

    def __init__(self, model_name=None):
        self.model_name = model_name or os.environ.get(
            "AGENTSTUDIO_EMB_MODEL", "sentence-transformers/all-MiniLM-L6-v2")
        self._model = None
        self._load_error = None

    def _load(self):
        if self._model is not None:
            return True
        if self._load_error:
            return False
        try:
            from sentence_transformers import SentenceTransformer
            self._model = SentenceTransformer(self.model_name)
            self.dim = int(self._model.get_sentence_embedding_dimension())
            return True
        except Exception as e:
            # 只在第一次报错，避免每次检索刷屏
            self._load_error = e
            _log.info("本地 embedding 模型不可用（%s），将回退其它后端", e)
            return False

    def encode(self, texts):
        if not self._load():
            return None
        try:
            vecs = self._model.encode(
                [t[:MAX_CHARS] for t in texts],
                batch_size=min(BATCH_SIZE, 16),
                convert_to_numpy=True,
                show_progress_bar=False,
                normalize_embeddings=True,
            )
            return [list(map(float, v)) for v in vecs]
        except Exception as e:
            _log.warning("本地 embedding 编码失败: %s", e)
            return None


class RemoteBackend(EmbeddingBackend):
    """OpenAI 兼容的 /embeddings 端点（智谱 / OpenAI / 各类中转都适用）。"""

    name = "remote"

    def __init__(self, base_url, api_key, model, proxy=None, batch_size=None):
        self.base_url = (base_url or "").rstrip("/")
        self.api_key = api_key or ""
        self.model = model or ""
        self.proxy = proxy or ""
        self.dim = 0
        self._dead = False  # 失败一次就拉黑，避免后续每轮都卡超时
        self._consec_fails = 0  # 连续整批失败计数（跨批次累计，成功即清零）
        # 各端点批量上限不同：DashScope(text-embedding-v*) 单请求最多 10 条
        # （64/25 实测 400 Bad Request，10 实测 OK），其余默认 BATCH_SIZE。
        self.batch_size = int(batch_size or BATCH_SIZE)
        # 本批 encode 捕获到的 usage.total_tokens 累计（供外层记账）。
        # 远端余额查不到（DashScope balance 端点 404 实测），预算提醒
        # 只能走本地台账，计量源头就在这里。
        self._usage_lock = threading.Lock()
        self._usage_pending = 0
        # keep-alive 会话：裸 requests.post 每次重做 TLS 握手（实测单查询
        # 1.2s 里大头是握手），Session 复用连接后 ~0.4s
        self._session = _rq.Session() if _rq else None
        # ★ 不信任环境代理变量：requests 的 trust_env 会把 HTTP(S)_PROXY 拿来
        # 用（proxies=None 时回退到会话级代理），宿主 shell 若带代理 env，
        # 打国内 embedding 端点（智谱等）会全部失败且极难复现——2026-09-24
        # 实锤：server 从带代理的 shell 启动 → 探测全部走 127.0.0.1:56539 →
        # 后端 None → 索引重建时向量全丢。要走代理必须在 config 里显式配。
        if self._session is not None:
            self._session.trust_env = False

    def _endpoint(self):
        if self.base_url.endswith("/embeddings"):
            return self.base_url
        return self.base_url + "/embeddings"

    def encode(self, texts):
        """批量编码。单批失败**重试后只丢该批**（占位对齐，调用方跳过空向量），
        绝不因一批超时把已成功的几千批全部作废——2026-09-24 实测：DashScope
        全量重建 14 分钟，最后一批 ReadTimeout 让 30207 块颗粒无收。"""
        if self._dead or not self._session or not (self.base_url and self.api_key and self.model):
            return None

        out = []
        for i in range(0, len(texts), self.batch_size):
            batch = [t[:MAX_CHARS] for t in texts[i:i + self.batch_size]]
            batch_vecs = None
            for attempt in range(_BATCH_RETRIES):
                try:
                    r = self._session.post(
                        self._endpoint(),
                        headers={
                            "Authorization": "Bearer " + self.api_key,
                            "Content-Type": "application/json",
                        },
                        json={"model": self.model, "input": batch},
                        timeout=_TIMEOUT,
                        proxies=({"http": self.proxy, "https": self.proxy} if self.proxy else None),
                    )
                    # 端点不存在 / 鉴权失败 → 永久拉黑，别再浪费时间
                    if r.status_code in (401, 403, 404, 405):
                        _log.info("embedding 端点不可用（HTTP %s），本次会话禁用向量检索", r.status_code)
                        self._dead = True
                        return None
                    if r.status_code != 200:
                        _log.warning("embedding 请求失败 HTTP %s: %s", r.status_code, r.text[:200])
                        time.sleep(_RETRY_BACKOFF * (attempt + 1))
                        continue
                    data = (r.json() or {})
                    _u = (data.get("usage") or {}).get("total_tokens")
                    try:
                        _u = int(_u or 0)
                    except Exception:
                        _u = 0
                    if _u > 0:
                        with self._usage_lock:
                            self._usage_pending += _u
                    data = data.get("data") or []
                    # 部分端点不保证按 index 顺序返回，显式按 index 归位
                    by_idx = {}
                    for item in data:
                        try:
                            by_idx[int(item.get("index", len(by_idx)))] = item.get("embedding") or []
                        except Exception:
                            continue
                    batch_vecs = [_normalize(by_idx.get(k) or []) for k in range(len(batch))]
                    if batch_vecs and not self.dim:
                        self.dim = len(batch_vecs[-1])
                    break
                except Exception as e:
                    _log.warning("embedding 请求异常(第%d次): %s", attempt + 1, type(e).__name__)
                    time.sleep(_RETRY_BACKOFF * (attempt + 1))
            if batch_vecs is None:
                # 重试耗尽：这批放弃，其余批次成果保留（占位空向量对齐，
                # _build_vectors 对空向量有跳过分支）
                _log.warning("embedding 批次最终失败，跳过 %d 条（%d/%d）",
                             len(batch), i + len(batch), len(texts))
                out.extend([[]] * len(batch))
                self._consec_fails += 1
                if self._consec_fails >= _MAX_CONSECUTIVE_FAILS:
                    _log.warning("embedding 连续 %d 批全失败，判定供应商不可用，"
                                 "本会话禁用向量检索（重启或下次构建自动重试）",
                                 self._consec_fails)
                    self._dead = True
                continue
            self._consec_fails = 0
            out.extend(batch_vecs)
        return out or None


# ──────────────────────────────────────────────
# 工具函数
# ──────────────────────────────────────────────

def _normalize(vec):
    """L2 归一化，便于之后直接用点积算余弦相似度。"""
    if not vec:
        return []
    s = 0.0
    for v in vec:
        s += float(v) * float(v)
    s = s ** 0.5
    if s <= 0:
        return []
    return [float(v) / s for v in vec]


def cosine(a, b):
    """两个已归一化向量的余弦相似度（等于点积）。"""
    if not a or not b or len(a) != len(b):
        return 0.0
    s = 0.0
    for x, y in zip(a, b):
        s += x * y
    return s


# ──────────────────────────────────────────────
# 后端选择（进程内缓存）
# ──────────────────────────────────────────────

_BACKEND = None
_BACKEND_LOCK = threading.Lock()
_BACKEND_KEY = None


def _cfg_pick(config, key, default=""):
    v = (config or {}).get(key)
    return v if isinstance(v, str) else default


def get_backend(config=None, refresh=False):
    """按优先级挑一个可用的 embedding 后端，全部不可用则返回 None。

    配置读取顺序：config["embedding"] → config["helper"] → config["main"]。
    这样用户即使不额外配置，只要 helper/main 的端点支持 /embeddings 就能用上。
    """
    global _BACKEND, _BACKEND_KEY
    config = config or {}
    key = repr(sorted(((config.get("embedding") or {}) or {}).items())) + \
          repr(str((config.get("helper") or {}).get("base_url"))) + \
          repr(str((config.get("main") or {}).get("base_url")))

    with _BACKEND_LOCK:
        # ★ 负缓存：_BACKEND 为 None（探测失败，如供应商风控 400）也要记住
        # key，否则每个查询都重新探测一轮（重试 3 次 ≈ 20 多秒延迟）。
        # 配置变更走 reset_backend() 或 key 变化自然失效。
        if not refresh and _BACKEND_KEY == key:
            return _BACKEND
        _BACKEND = _build_backend(config)
        _BACKEND_KEY = key
        return _BACKEND


def _build_backend(config):
    emb = config.get("embedding") or {}

    # 1) 显式关闭
    if emb and emb.get("enabled") is False:
        return None

    # 2) 本地模型（仅在显式要求 provider=local 或装了依赖时尝试）
    want_local = (emb.get("provider") or "").lower() in ("local", "sentence-transformers", "st")
    if want_local or os.environ.get("AGENTSTUDIO_EMB_LOCAL"):
        b = LocalSTBackend(emb.get("model") or None)
        probe = b.encode(["probe"])
        if probe:
            return b

    # 3) 远程端点：embedding 槽位 → helper → main
    cands = []
    if emb.get("base_url") and emb.get("api_key"):
        cands.append(emb)
    for slot in ("helper", "main"):
        s = config.get(slot) or {}
        if s.get("base_url") and s.get("api_key"):
            cands.append(s)

    # embedding 专用模型名；各槽位默认用 embedding-3（智谱）/ text-embedding-3-small（OpenAI）
    default_model = emb.get("model") or os.environ.get(
        "AGENTSTUDIO_EMB_REMOTE_MODEL", "embedding-3")

    for c in cands:
        b = RemoteBackend(
            base_url=c.get("base_url", ""),
            api_key=c.get("api_key", ""),
            model=c.get("embedding_model") or default_model,
            proxy=c.get("proxy") or "",
            batch_size=(10 if "dashscope" in (c.get("base_url") or "").lower() else None),
        )
        probe = b.encode(["probe"])
        if probe and probe[0]:
            _log.info("embedding 后端就绪: %s (dim=%d)", b.base_url, b.dim or len(probe[0]))
            return b
    return None


def reset_backend():
    """丢弃缓存的后端（配置变更后调用）。"""
    global _BACKEND, _BACKEND_KEY
    with _BACKEND_LOCK:
        _BACKEND = None
        _BACKEND_KEY = None


def encode(texts, config=None):
    """编码一批文本；无可用后端时返回 None（调用方应回退 BM25）。"""
    b = get_backend(config)
    if b is None or not texts:
        return None
    t0 = time.time()
    vecs = b.encode(list(texts))
    if vecs:
        _log.debug("embedding 编码 %d 条，耗时 %.2fs", len(vecs), time.time() - t0)
    # 用量记账（旁路）：把本批捕获的真实 usage.total_tokens 记进台账，
    # 并做预算阈值检查（跨阈值提醒入暂存槽，agent 循环 / 搜索响应取走展示）。
    try:
        pending = getattr(b, "_usage_pending", 0)
        if pending:
            with getattr(b, "_usage_lock", threading.Lock()):
                b._usage_pending = 0
            _ledger.record(pending, config)
    except Exception:
        pass
    return vecs


def pop_pending_alert():
    """取走 embedding 预算提醒（有则展示一条 notice），无则 None。"""
    return _ledger.pop_pending_alert()
