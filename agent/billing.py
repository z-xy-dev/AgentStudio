"""Account balance queries for the providers that expose a balance API.

Supported:
  - DeepSeek  (api.deepseek.com)   -> GET /user/balance        (CNY)
  - Kimi/Moonshot (api.moonshot.cn)-> GET /v1/users/me/balance (USD)
  - 自定义接口：任何模型都可以在配置里自带 balance_url / balance_path /
    balance_currency，走一个用户自己填的余额查询端点（默认 Bearer 认证）。

OpenAI / Anthropic / Qwen(DashScope) have no public balance API
(billing lives in their web consoles), so they are reported as
`supported: False` and the UI shows a "在控制台查看" note instead of
fabricating a number.
"""
import json
import time
import threading
from concurrent.futures import ThreadPoolExecutor

import requests

TIMEOUT = 15
_CACHE_TTL = 20  # seconds; avoid hammering the balance API on every send
_CACHE = {}      # (kind, url, api_key) -> (timestamp, result)
_CACHE_LOCK = threading.Lock()


def _extra_headers(model):
    """把用户配置的 balance_headers 归一成 dict，并替换 {{api_key}} 占位符。
    接受 dict 或 JSON 字符串；非法内容静默忽略（不炸查询）。
    """
    raw = model.get("balance_headers")
    if not raw:
        return {}
    if isinstance(raw, dict):
        obj = dict(raw)
    elif isinstance(raw, str):
        try:
            obj = json.loads(raw)
        except Exception:
            return {}
        if not isinstance(obj, dict):
            return {}
    else:
        return {}
    key = (model.get("api_key") or "").strip()
    out = {}
    for k, v in obj.items():
        if isinstance(v, str) and "{{api_key}}" in v:
            v = v.replace("{{api_key}}", key)
        out[str(k)] = str(v)
    return out


def _detect(model):
    """Return a balance-spec for a model config, or None if unsupported."""
    base = (model.get("base_url") or "").lower()
    key = (model.get("api_key") or "").strip()
    # 用户自定义余额接口优先：填了 balance_url 就按自定义处理，
    # 即使 base_url 本来命中内置识别（用户显式配置的应该说了算）。
    custom_url = (model.get("balance_url") or "").strip()
    if custom_url:
        # 认证方式：bearer=默认（Authorization: Bearer <key>）；
        # raw=裸 key（Authorization: <key>，智谱大陆站这类）；none=不加认证头
        # （Cookie / x-api-key 等放 balance_headers 附加头里）。
        auth = (model.get("balance_auth") or "bearer").strip().lower()
        headers = _extra_headers(model)
        if auth == "bearer" and key:
            headers["Authorization"] = f"Bearer {key}"
        elif auth == "raw" and key:
            headers["Authorization"] = key
        return {
            "kind": "custom",
            "url": custom_url,
            "headers": headers,
            "currency": (model.get("balance_currency") or "").strip() or "CNY",
            "path": (model.get("balance_path") or "").strip(),
        }
    if not key:
        return None
    if "api.deepseek.com" in base:
        return {
            "kind": "deepseek",
            "url": "https://api.deepseek.com/user/balance",
            "headers": {"Authorization": f"Bearer {key}"},
            "currency": "CNY",
        }
    if "moonshot" in base:
        return {
            "kind": "kimi",
            "url": base.rstrip("/") + "/users/me/balance",
            "headers": {"Authorization": f"Bearer {key}"},
            "currency": "USD",
        }
    if "api.x.ai" in base:
        # xAI 没公开余额接口（/v1/billing、/v1/usage 都 404），但
        # /v1/api-key 会返 team_blocked 状态——team_blocked=true 时
        # 余额被锁无法调用，false 时余额在 console 查。这能避免"明明没钱了
        # 还在按发送"的 bug，活跃状态虽没法显示具体数字但团队状态可观察。
        return {
            "kind": "xai",
            "url": "https://api.x.ai/v1/api-key",
            "headers": {"Authorization": f"Bearer {key}"},
            "currency": "USD",
        }
    return None


def _dig(obj, path):
    """按点分路径取 JSON 里的值，数字段表示数组下标。
    例：data.available_balance / balance_infos.0.total_balance
    """
    cur = obj
    for seg in str(path or "").split("."):
        seg = seg.strip()
        if not seg:
            continue
        if isinstance(cur, list):
            try:
                cur = cur[int(seg)]
            except (ValueError, IndexError):
                raise KeyError(seg)
        elif isinstance(cur, dict):
            if seg not in cur:
                raise KeyError(seg)
            cur = cur[seg]
        else:
            raise KeyError(seg)
    return cur


def _to_float(v):
    """余额值宽容转 float：直接是数字就用；字符串去掉常见货币符号/千分位。"""
    if isinstance(v, bool):
        raise ValueError("布尔值不是余额")
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    for sym in ("¥", "$", "€", "£", ",", "CNY", "USD", "RMB"):
        s = s.replace(sym, "")
    return float(s.strip())


def query_balance(model):
    """Query one model's balance (live). Returns a dict:
    {supported, ok, balance, currency, error, raw}
    """
    spec = _detect(model)
    if not spec:
        return {"supported": False}
    # 国际档模型必须走代理（原代码没传 proxies 是 bug，xAI 等一直 502）。
    # 国内档（DeepSeek/Kimi）不设 proxy，proxies=None 走直连。
    proxy = (model.get("proxy") or "").strip() or None
    proxies = {"http": proxy, "https": proxy} if proxy else None
    try:
        r = requests.get(spec["url"], headers=spec["headers"], timeout=TIMEOUT, proxies=proxies)
    except Exception as e:
        return {"supported": True, "ok": False, "error": f"{type(e).__name__}: {e}",
                "currency": spec["currency"]}
    if r.status_code != 200:
        # 非 200（密钥无效/欠费/限流）绝不能把错误响应体解析成 0 余额，
        # 否则发送前的余额检查会误判"余额不足"把正常消息拦下来。
        return {"supported": True, "ok": False, "error": f"HTTP {r.status_code}",
                "currency": spec["currency"]}
    try:
        data = r.json() if r.content else {}
    except Exception as e:
        return {"supported": True, "ok": False, "error": f"{type(e).__name__}: {e}",
                "currency": spec["currency"]}
    try:
        if spec["kind"] == "custom":
            path = spec.get("path") or ""
            val = _dig(data, path) if path else data
            bal = _to_float(val)
            return {"supported": True, "ok": True, "balance": bal,
                    "currency": spec["currency"], "raw": data}
        if spec["kind"] == "deepseek":
            infos = (data.get("balance_infos") or [])
            bal = float(infos[0].get("total_balance", 0)) if infos else 0.0
            cur = infos[0].get("currency", spec["currency"]) if infos else spec["currency"]
            return {"supported": True, "ok": True, "balance": bal,
                    "currency": cur, "raw": data}
        if spec["kind"] == "xai":
            # /v1/api-key 响应没具体余额字段；用 team_blocked 反映状态。
            # team_blocked=true 余额被锁等同 0（拦截会用上）；
            # team_blocked=false 时无法获知具体数字，留 None 给 UI 显示「活跃」。
            blocked = bool(data.get("team_blocked"))
            if blocked:
                return {"supported": True, "ok": True, "balance": 0.0,
                        "currency": "USD",
                        "note": "team blocked（余额被锁，到 console 充值/开数据共享）",
                        "raw": data}
            return {"supported": True, "ok": True, "balance": None,
                    "currency": "USD",
                    "note": "active（无公开余额接口，到 console 看实际余额）",
                    "raw": data}
        else:  # kimi
            d = data.get("data") or {}
            bal = float(d.get("available_balance", 0) or 0)
            return {"supported": True, "ok": True, "balance": bal,
                    "currency": spec["currency"], "raw": data}
    except Exception as e:
        return {"supported": True, "ok": False, "error": f"parse: {e}",
                "currency": spec["currency"], "raw": data}


def query_balance_cached(model):
    """Like query_balance but caches the result for _CACHE_TTL seconds so that
    the per-send balance check does not hammer the provider on every message."""
    spec = _detect(model)
    if not spec:
        return {"supported": False}
    # 缓存键带 URL：不同自定义接口可能用同一个 api_key，只用 kind 会串缓存
    key = (spec["kind"], spec["url"], (model.get("api_key") or "").strip())
    now = time.time()
    with _CACHE_LOCK:
        c = _CACHE.get(key)
        if c and (now - c[0]) < _CACHE_TTL:
            return c[1]
    res = query_balance(model)
    with _CACHE_LOCK:
        _CACHE[key] = (now, res)
    return res


def query_all_balances(config):
    """Return a list of {id, label, threshold, ...balance} for every enabled model."""
    models = [m for m in (config.get("models") or []) if m.get("enabled")]
    results = {}

    def worker(m):
        results[m["id"]] = query_balance(m)

    with ThreadPoolExecutor(max_workers=min(len(models), 6) or 1) as ex:
        list(ex.map(worker, models))
    out = []
    for m in models:
        b = results.get(m["id"], {"supported": False})
        out.append({
            "id": m["id"],
            "label": m.get("label") or m.get("model") or m["id"],
            "threshold": m.get("balance_threshold", 0) or 0,
            "console_url": m.get("console_url") or "",
            "pricing": m.get("pricing") or None,
            **b,
        })
    return out
