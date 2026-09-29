"""Provider clients.

- chat(): 统一流式对话入口，按 cfg["provider"] 自动分派
  OpenAI 兼容 (DeepSeek / Qwen / GLM / Kimi 等) 或原生 Anthropic Messages
  API (Claude)，并带模型级降级（主模型挂掉时自动切到备选）。
- generate_image(): DashScope Wanx text-to-image (async task + poll).
"""
import json
import re
import time
import base64
import requests
import sys

TIMEOUT = 60  # Reduced from 180 to fail faster

# 这些传输层错误通常是代理 / VPN 节点偶发抖动导致（常见于国内访问
# api.openai.com 走 10808 代理）。值得做有限次自动重试，让大多数请求
# 自己救回来，而不是把 SSLError/超时直接抛给用户。
_RETRYABLE = (
    requests.exceptions.SSLError,
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
    requests.exceptions.ChunkedEncodingError,
)
_STREAM_MAX_RETRIES = 3
_429_RETRY_DELAY = 3  # seconds to wait before retrying 429

# ── 「推理模型必须回传 reasoning_content」这一错误的识别 ──
# 智谱的 thinking 档（如 glm-4.6v-flash）、DeepSeek-reasoner 等模型在多轮里要求把
# 上一轮 assistant 消息的 reasoning_content 原样带回来，否则第 2 轮直接 HTTP 400：
#   "The `reasoning_content` in the thinking mode must be passed back to the API."
# 2026-09-29 起，loop.py 已在流式阶段累积 reasoning_content 并写回 assistant 消息；
# providers 在发送 OpenAI 兼容请求时，对"需要回传"的模型（见
# _requires_reasoning_passthrough）原样带回、对不需要的模型主动剥离，从而解锁
# 推理模型作为主模型使用，同时不污染其它 provider 的严格 schema。
# 下面的正则 + 进程内黑名单作为**兜底**：若出现未预见、确实要求回传却没命中
# 白名单的模型，仍按"禁用 thinking 回传要求 + 可重试"退化，避免反复烧请求。
_REASONING_REQUIRED_RE = re.compile(
    r"reasoning_content|thinking mode must be passed back", re.I)

# 被判定「要求回传 reasoning_content」的模型名（小写子串匹配），进程内记忆。
# 命中后不再重试该错误，避免拿同一个必然失败的请求反复烧次数。
_REASONING_BLOCKED = set()


def _is_reasoning_required_error(text):
    """该错误是否属于「必须回传 reasoning_content」。"""
    return bool(text and _REASONING_REQUIRED_RE.search(text))


def reasoning_blocked(model):
    """该模型是否已被判定为「要求回传 reasoning_content」（供上层给用户提示）。"""
    return (model or "").lower() in _REASONING_BLOCKED


# 别名：给 server/UI 层用更明确的读法（只读，不改任何配置）。
is_reasoning_blocked = reasoning_blocked


# ── 推理（thinking）相关：回传控制 + 思考预算 ──
# 哪些模型在 OpenAI 兼容协议下**要求**把 reasoning_content 原样带回：
#   · DeepSeek-reasoner（模型名含 "reasoner"）
#   · 智谱 GLM Z1 系列 thinking 档（模型名含 "glm" 且含 "z1"）
# 命中后我们在发送时保留 assistant 消息里的 reasoning_content；其余模型一律剥离，
# 避免把未知/被拒字段塞进严格 schema 导致 400。
def _requires_reasoning_passthrough(model):
    m = (model or "").lower()
    return ("reasoner" in m) or ("glm" in m and "z1" in m)


# 哪些模型接受 `reasoning_effort`（low/medium/high）作为思考预算旋钮：
#   · OpenAI o 系 / gpt-5 系（reasoning tokens 占 output 大头，这是最划算的省钱点）
# 其余推理模型（DeepSeek-reasoner / kimi 等）没有该标准参数，思考不可经此收口，
# 只能靠模型自身默认。返回空串表示不注入该参数。
def _supports_reasoning_effort(model):
    m = (model or "").lower()
    return bool(re.search(r"(gpt-5|o1|o3|o4)", m))


# ── 原生 Anthropic 的思考预算（extended thinking）──
# 哪些模型支持：claude-3-7 及之后的代。两种命名形态都要覆盖：
#   · 老命名：claude-3-7-sonnet-…（版本在家族名前）
#   · 新命名：claude-sonnet-4-5 / claude-opus-4-1 / claude-haiku-4-5（版本在家族名后）
# 3-5 及更早的模型没有 thinking 参数（"sonnet-2024xxxx" 中 2 不在 [4-9]，不会误命中），
# 注入会被 API 直接拒绝，必须按模型名收口。
def _supports_anthropic_thinking(model):
    m = (model or "").lower()
    return bool(re.search(r"claude-(3-7|(sonnet|opus|haiku)-[4-9])", m))


# thinking_effort → budget_tokens 换算基准。这是"给思考的预算上限"而非承诺值：
# 模型可以少想，不会超。Anthropic 硬约束：budget_tokens ≥ 1024 且 < max_tokens
# （max_tokens 包含思考部分，所以要给最终回复留出输出空间）。
_ANTHROPIC_THINKING_BUDGET = {"low": 2048, "medium": 8192, "high": 16384}


def _anthropic_thinking_budget(effort, max_tokens):
    """把 effort 档位换算成合法 budget_tokens；max_tokens 放不下返回 None（不启用）。"""
    base = _ANTHROPIC_THINKING_BUDGET.get(str(effort or "").lower())
    if not base:
        return None
    cap = int(max_tokens or 0) - 1024   # 至少留 1024 给最终回复
    if cap < 1024:
        return None
    return max(1024, min(base, cap))


def _prep_openai_messages(messages, model):
    """为 OpenAI 兼容请求准备消息：按模型决定是否保留 reasoning_content。

    不改动调用方的历史对象（浅拷贝需要剥离/保留的消息）。
    """
    need = _requires_reasoning_passthrough(model)
    out = []
    for m in messages:
        if m.get("role") == "assistant" and "reasoning_content" in m:
            if need:
                out.append(dict(m))
            else:
                out.append({k: v for k, v in m.items() if k != "reasoning_content"})
        else:
            out.append(m)
    return out


def get_model_context_window(model_id, config):
    """取某个槽位能吃下的上下文窗口（token）；查不到返回 0。

    为什么需要它：agent.max_context_tokens 是"预算"，可以按大项目配得很宽，
    但绝不能超过当前模型自己的窗口——否则切到 groq-gptoss(131K) 这类小窗口
    档时，进度条会显示"才 40%"，而请求早被服务商拒了。
    取值优先级：槽位上的 context_window 字段 → 全局默认 → 0（表示未知，不参与夹取）。
    """
    try:
        cfg = config or {}
        mid = model_id or cfg.get("active_model_id")
        for m in (cfg.get("models") or []):
            if not isinstance(m, dict) or m.get("id") != mid:
                continue
            try:
                win = int(m.get("context_window") or 0)
            except Exception:
                win = 0
            if win > 0:
                return win
            break
        try:
            return int((cfg.get("agent") or {}).get("default_context_window") or 0)
        except Exception:
            return 0
    except Exception:
        return 0



class ProviderError(Exception):
    pass


# ★ 限流（HTTP 429）的用户可读文案。
#   为什么单独抽出来：限流是"等一会儿就能恢复"的临时状态，和"key 错了 / 模型不存在"
#   这类需要用户动手修的错误性质完全不同。前端和后端都要能拿到同一份措辞，
#   避免一个地方说"速率限制"、另一个地方只说"HTTP 429"。
_RATE_LIMIT_HINT = (
    "这是服务商侧的频率限制，不是本地故障。通常等几十秒到几分钟会自动恢复；"
    "如果频繁出现，可以调低连续请求的频率（比如减少同一轮的并行工具调用）。"
)


def _extract_api_message(body, limit=200):
    """从服务商的 JSON 错误体里抠出人话部分（如 error.message）。

    拿不到就返回截断的原始片段——总比把整坨 JSON 塞给用户强。
    """
    try:
        obj = json.loads(body or "")
        err = obj.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("msg")
            if msg:
                code = err.get("code")
                return f"{msg}（code={code}）" if code else str(msg)
        if isinstance(err, str) and err:
            return err
        for k in ("message", "msg", "error_description"):
            if obj.get(k):
                return str(obj[k])
    except Exception:
        pass
    return (body or "").strip()[:limit]


def _rate_limit_notice(detail, retry_no, retry_total, wait_s):
    """重试过程中的通知文案：说清"在哪一层、第几次、还要等多久"。"""
    txt = (f"⏳ 被服务商限流（第 {retry_no}/{retry_total} 次重试），"
           f"等待 {wait_s}s 后自动重试…\n"
           f"原因：{detail}\n{_RATE_LIMIT_HINT}")
    return txt


def _rate_limit_error(body, url=None):
    """重试全部耗尽后的报错文案：给出明确结论 + 可执行建议。"""
    detail = _extract_api_message(body, limit=300)
    where = ""
    try:
        from urllib.parse import urlparse
        h = urlparse(url or "").hostname
        if h:
            where = f"（{h}）"
    except Exception:
        pass
    return (f"HTTP 429 限流{where}：已自动重试 {_STREAM_MAX_RETRIES} 次仍未成功。\n"
            f"原因：{detail}\n{_RATE_LIMIT_HINT}")


def _normalize_proxies(proxy):
    """proxy: None / "http://h:p" / ["http://a", "http://b"]
    统一成代理字典列表（元素为 {"http":..,"https":..} 或 None）。"""
    if not proxy:
        return [None]
    if isinstance(proxy, (list, tuple)):
        items = [p for p in proxy if p]
        return [{"http": p, "https": p} for p in items] if items else [None]
    return [{"http": proxy, "https": proxy}]


def _stream_openai(url, headers, payload, proxy=None):
    """Yield raw JSON objects from an OpenAI-compatible SSE stream.

    proxy 可为 None / 单个地址字符串 / 地址列表。
    传输层错误（SSL 中断、连接超时等，常见于不稳定的代理节点）会：
      1) 先对当前代理做有限次重试（带退避）；
      2) 若给定多个代理，当前代理用尽重试仍失败，则自动切换到下一个；
      3) 一旦已开始产出数据则不再重试 / 切换，避免重复输出。
    """
    proxies = _normalize_proxies(proxy)
    last_exc = None
    for pi, pk in enumerate(proxies):
        if pi > 0:
            print(f"[providers] primary proxy failed, failing over to backup #{pi + 1}",
                  file=sys.stderr, flush=True)
        for attempt in range(_STREAM_MAX_RETRIES):
            emitted = False
            try:
                kwargs = {"headers": headers, "json": payload, "stream": True,
                          "timeout": (10, TIMEOUT)}  # 连接 10s 超时，读取沿用 TIMEOUT
                if pk:
                    kwargs["proxies"] = pk
                resp = requests.post(url, **kwargs)
                if resp.status_code == 429:
                    # ★ 限流必须让用户看见：重试期间界面会一直"不动"，如果什么都不说，
                    #   用户只会以为卡死了。这里每次重试前都 yield 一条 notice，
                    #   讲清"哪一层被限流 + 第几次重试 + 还要等多久"。
                    retry_left = _STREAM_MAX_RETRIES - 1 - attempt
                    if retry_left > 0:
                        wait_s = _429_RETRY_DELAY * (attempt + 1)
                        yield {"type": "notice", "text": _rate_limit_notice(
                            _extract_api_message(resp.text), attempt + 1, _STREAM_MAX_RETRIES, wait_s)}
                        time.sleep(wait_s)
                        continue
                    raise ProviderError(_rate_limit_error(resp.text, url))
                if resp.status_code != 200:
                    _body = resp.text
                    # 推理模型要求回传 reasoning_content：本项目暂不支持，直接
                    # 给出可读原因（而不是把一坨 JSON 抛给用户），并记进黑名单
                    # 供上层提示「换非 thinking 档」。
                    if _is_reasoning_required_error(_body):
                        _m = (payload.get("model") or "").lower()
                        if _m:
                            _REASONING_BLOCKED.add(_m)
                        # ★ 2026-09-29 起已支持回传 reasoning_content（见
                        # _prep_openai_messages）：命中这里说明该模型其实是推理
                        # 档、却没进 _requires_reasoning_passthrough 的识别名单，
                        # 导致 reasoning_content 被剥离而 400。所以信息要讲清
                        # "为什么没带上"，而不是老旧的"尚未支持"。
                        # ⚠️ 这里**不推荐任何具体模型名**。模型盘点随时在变，
                        # 写死的推荐会过期。只讲清原因，把选择权交回用户。
                        raise ProviderError(
                            "该模型是推理(thinking)档，要求把上一轮的 reasoning_content "
                            "原样回传；但本轮发送的消息里没有带（很可能模型名未进入"
                            "推理模型识别名单而被被动剥离：当前识别 'reasoner' / 'glm-z1'）。"
                            "可换非 thinking 档，或在模型名里带上上述标识后重试。"
                        )
                    raise ProviderError(f"HTTP {resp.status_code}: {_body[:600]}")
                for raw in resp.iter_lines():
                    if not raw:
                        continue
                    line = raw.decode("utf-8", "replace")
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        return
                    try:
                        obj = json.loads(data)
                    except Exception as e:
                        # 记录JSON解析错误，帮助调试
                        import logging
                        logging.debug(f"SSE JSON解析失败: {e}, data片段: {data[:100]}")
                        continue
                    emitted = True
                    yield obj
                return
            except ProviderError:
                raise
            except _RETRYABLE as e:
                last_exc = e
                if emitted:
                    # 流式输出中途断裂：抛出由上层转成 error 事件，不再重试以免重复
                    raise
                if attempt < _STREAM_MAX_RETRIES - 1:
                    time.sleep(0.5 * (attempt + 1))
                    continue
        # 当前代理重试耗尽 -> 切下一代理（last_exc 已记录）
    raise last_exc


def _try_parse_ollama_tool_call(text):
    """Try to parse Ollama-style tool call from text content.

    Some local models (e.g. qwen2.5-coder via Ollama) emit tool calls as
    raw JSON in the message content instead of using the standard tool_calls
    field. This function detects and parses such patterns.

    Supported formats:
      1. {"name": "tool_name", "arguments": {...}}
      2. {"function": {"name": "tool_name", "arguments": {...}}}
      3. <tool_call>{"name": "...", "arguments": {...}}</tool_call>  or similar
      4. Multiple tool calls concatenated: {tool1}{tool2}...

    Returns list of dicts with "name" and "arguments" keys, or None.
    """
    if not text:
        return None

    text = text.strip()
    results = []

    # Try to find all JSON objects in the text
    import re as _re

    # First, try to extract JSON from markdown code blocks
    code_blocks = _re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, _re.DOTALL)
    candidates = code_blocks if code_blocks else []

    # Also try <tool_call> tags
    tool_tag_matches = _re.findall(r"<tool_call[^>]*>(.*?)</tool_call>", text, _re.DOTALL | _re.IGNORECASE)
    candidates.extend(tool_tag_matches)

    # If no structured blocks found, try to extract JSON objects from raw text
    if not candidates:
        # Find all { ... } blocks that look like tool calls
        pos = 0
        while True:
            start = text.find("{", pos)
            if start < 0:
                break
            # Find matching closing brace
            depth = 0
            end = -1
            for i in range(start, len(text)):
                if text[i] == "{":
                    depth += 1
                elif text[i] == "}":
                    depth -= 1
                    if depth == 0:
                        end = i
                        break
            if end < 0:
                break
            candidates.append(text[start:end + 1])
            pos = end + 1

    for candidate in candidates:
        candidate = candidate.strip()
        if not candidate:
            continue
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict):
                # Format: {"name": "xxx", "arguments": {...}}
                if "name" in obj and "arguments" in obj:
                    results.append({
                        "name": str(obj["name"]),
                        "arguments": obj["arguments"]
                    })
                    continue
                # Format: {"function": {"name": "xxx", "arguments": {...}}}
                if "function" in obj and isinstance(obj["function"], dict):
                    fn = obj["function"]
                    if "name" in fn and "arguments" in fn:
                        results.append({
                            "name": str(fn["name"]),
                            "arguments": fn["arguments"]
                        })
                        continue
        except (json.JSONDecodeError, ValueError):
            pass

    return results if results else None


# ── 输出长度上限保护 ────────────────────────────────────────────────
# config 里可以把 max_tokens 调得很大（大项目需要一次性输出长文件），但各家
# API 的 max_tokens 上限不同，超了会直接 400 导致"配置调大反而全部请求失败"。
# 这里按模型名做保守封顶，未匹配到的模型一律按 8192 处理。
# 注意：这只是上限保护，不会让你多花钱——输出按实际生成量计费，不是按上限。
_MAX_TOKENS_RULES = (
    # ★ DeepSeek 8192 是 V3 时代的老经验，2026-09-19 实测（直连 api.deepseek.com）：
    # max_tokens=65536 正常接受并正常流式返回（V4.1-Flash）。旧 cap 把用户配的
    # 16384 悄悄砍半到 8192（≈6000 汉字），长报告每段必撞顶 → 反复截断/续写，
    # 用户观感就是"每次都没回答完就停"。输出按实际生成计费，上限调大不多花钱。
    (("deepseek",), 65536),
    (("glm",), 8192),
    (("kimi", "moonshot"), 8192),
    (("qwen",), 8192),
    (("mimo",), 32768),
    (("claude", "fable"), 32000),
    (("gpt-5", "o1", "o3", "o4"), 32768),
    (("grok",), 16384),
    (("hy", "hunyuan"), 8192),
)
_MAX_TOKENS_DEFAULT_CAP = 8192


def cap_max_tokens(value, model="", provider=""):
    """把 max_tokens 收敛到目标模型能接受的上限内。"""
    try:
        want = int(value or 0)
    except Exception:
        want = 0
    if want <= 0:
        return 8192
    key = f"{model or ''} {provider or ''}".lower()
    for prefixes, cap in _MAX_TOKENS_RULES:
        if any(p in key for p in prefixes):
            return min(want, cap)
    return min(want, _MAX_TOKENS_DEFAULT_CAP)


def _mark_cache_block(msg):
    """在 Anthropic 消息末尾打 prompt-caching 断点（ephemeral）。

    缓存命中的输入 token 只收约 10% 的价格，对 agent 循环（每轮重发整个
    历史）是单项最大的省钱手段。Anthropic 单次请求最多 4 个断点。
    """
    c = msg.get("content")
    if isinstance(c, str):
        if c:
            msg["content"] = [{"type": "text", "text": c,
                               "cache_control": {"type": "ephemeral"}}]
    elif isinstance(c, list) and c:
        last = c[-1]
        if isinstance(last, dict):
            last["cache_control"] = {"type": "ephemeral"}


# 工具定义里允许出现在 OpenAI 规范中的字段。
# 我们的 TOOLS 顶层还带一个自定义的 "category"（read/write/exec），
# 供 workflow.py 过滤只读工具。OpenAI / DeepSeek 会忽略未知字段，
# 但 **Gemini 的 OpenAI 兼容层严格校验**，遇到 category 直接 400：
#   Invalid JSON payload received. Unknown name "category" at 'tools[0]'
# 所以出网前统一剥掉非规范字段（保留 type/function 两个必需键）。
_TOOL_SPEC_KEYS = ("type", "function")


def _sanitize_tools(tools):
    """把内部工具定义裁剪成 OpenAI 规范允许的形状后再发给服务商。

    只保留 type / function；其余自定义元数据（如 category）不外发。
    """
    out = []
    for t in tools or []:
        if not isinstance(t, dict):
            continue
        item = {}
        for k in _TOOL_SPEC_KEYS:
            if k in t:
                item[k] = t[k]
        # function 内也只保留规范字段（name/description/parameters）
        fn = item.get("function")
        if isinstance(fn, dict):
            item["function"] = {k: v for k, v in fn.items()
                                if k in ("name", "description", "parameters", "strict")}
        if "type" in item and "function" in item:
            out.append(item)
    return out


def _chat_once(cfg, messages, tools=None, max_tokens=8192, temperature=0.7,
               thinking_effort=None):
    """Stream chat from an OpenAI-compatible provider (single attempt, no model fallback).

    Yields dicts:
      {"type":"text","text":str}
      {"type":"thinking","text":str}
      {"type":"tool_calls","calls":[{"id","function":{"name","arguments"}}]}
      {"type":"done"}
      {"type":"error","message":str}
    """
    # ★ cap 收敛必须吭声（2026-09-19 根治）：曾把用户配的 16384 静默砍到 8192
    #   （V3 老经验值），长报告反复截断、用户不知道真实天花板被调小（截图⑥根因）。
    #   被砍就在开工前明说；notice 事件 loop/bemit 都会转发，前端会弹。
    _eff_mt = cap_max_tokens(max_tokens, cfg.get("model"), cfg.get("provider"))
    if _eff_mt < max_tokens:
        yield {"type": "notice", "text":
               f"ℹ️ 输出上限：配置值 {max_tokens} 超过模型 {cfg.get('model') or '当前模型'}"
               f"的安全上限，已按 {_eff_mt} 执行（输出按实际生成计费，调大上限不会多花钱）。"}
    max_tokens = _eff_mt
    url = cfg["base_url"].rstrip("/") + "/chat/completions"
    headers = {
        "Content-Type": "application/json",
    }
    # Only add Authorization header if api_key is set (Ollama doesn't need one)
    api_key = cfg.get("api_key", "")
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload = {
        "model": cfg["model"],
        "messages": _prep_openai_messages(messages, cfg.get("model")),
        "stream": True,
    }
    # 思考预算旋钮：只对支持 reasoning_effort 的模型注入（gpt-5 / o 系）。
    # 这是 output token（推理模型思考占大头）最直接的省钱点，且**不降级**主模型——
    # 是在用户所选模型上把"思考深度"调到与任务匹配，不是换模型。
    if thinking_effort and _supports_reasoning_effort(cfg.get("model")):
        payload["reasoning_effort"] = thinking_effort
    # OpenAI 新模型 (gpt-5 / o1 / o3 / o4 系列)：用 max_completion_tokens。
    # 推理模型（gpt-5 系、kimi-k3、kimi-k2.7 等）不允许自定义 temperature
    # （只能用默认 1），需省略该参数；旧端点（DeepSeek/Qwen 等）仍用
    # max_tokens + temperature。
    model_name = (cfg.get("model") or "").lower()
    force_legacy = cfg.get("use_max_tokens") is True
    is_gpt5_family = bool(re.search(r"^(gpt-5|o1|o3|o4)", model_name)) and not force_legacy
    if is_gpt5_family:
        payload["max_completion_tokens"] = max_tokens
    else:
        payload["max_tokens"] = max_tokens
    no_temperature = is_gpt5_family or bool(re.search(r"^kimi-(k3|k2\.7)", model_name))
    if not no_temperature:
        payload["temperature"] = temperature
    if tools:
        payload["tools"] = _sanitize_tools(tools)
        payload["tool_choice"] = "auto"
    # Ask the provider to include a final usage chunk (prompt/completion tokens).
    payload["stream_options"] = {"include_usage": True}

    tool_acc = {}  # index -> {id,name,args}
    usage = None
    finish_reason = None
    full_content = []  # capture full content for ollama-style tool call detection
    try:
        for obj in _stream_openai(url, headers, payload, proxy=cfg.get("proxy")):
            if isinstance(obj, dict) and obj.get("error"):
                yield {"type": "error", "message": str(obj["error"])}
                return
            # ★ DeepSeek 与 OpenAI 官方协议不同：没有独立的空 choices usage chunk，
            # 而是把 usage 塞进带 finish_reason 的最后一个 chunk（实测该 chunk 的
            # delta 里还带最后一段 content，stop 与 length 两种形态均如此，
            # 2026-09-19 探针实证）。旧代码在这里 continue，导致三重丢失：
            # finish_reason 永远 None → loop 的 max_tokens 截断自动续写永久失效
            # （表现：长报告生成一半戛然而止）；最后一段 content 丢失。
            # 修法：不再 continue，让该 chunk 继续走下方通用处理路径——
            # OpenAI 官方形态（choices 为空数组）走到下方也安全（无 fr 无 delta）。
            if isinstance(obj, dict) and obj.get("usage"):
                u = obj["usage"]
                usage = {
                    "prompt_tokens": u.get("prompt_tokens", 0),
                    "completion_tokens": u.get("completion_tokens", 0),
                    "total_tokens": u.get("total_tokens", 0),
                    # DeepSeek 磁盘缓存：命中部分按 cache_input 价计费（约为 input
                    # 全价的 1/30~1/75），agent 每轮重发相同前缀就是命中场景。
                    # 别家没有该字段时为 0 → harness 全部按 input 全价兜底，不受影响。
                    "prompt_cache_hit_tokens": int(u.get("prompt_cache_hit_tokens", 0) or 0),
                }
                # 故意不 continue：继续提取 finish_reason 与 delta.content
            choices = obj.get("choices") or [{}]
            if not choices:
                continue
            # capture finish_reason from the last chunk
            fr = choices[0].get("finish_reason")
            if fr:
                finish_reason = fr
            delta = choices[0].get("delta") or {}
            if delta.get("content") is not None:
                full_content.append(delta["content"])
                yield {"type": "text", "text": delta["content"]}
            if delta.get("reasoning_content"):
                yield {"type": "thinking", "text": delta["reasoning_content"]}
            for call in (delta.get("tool_calls") or []):
                idx = call.get("index", 0)
                slot = tool_acc.setdefault(idx, {"id": "", "function": {"name": "", "arguments": ""}})
                if call.get("id"):
                    slot["id"] = call["id"]
                fn = call.get("function") or {}
                if fn.get("name"):
                    slot["function"]["name"] += fn["name"]
                if fn.get("arguments"):
                    slot["function"]["arguments"] += fn["arguments"]

        # Ollama / some local models emit tool calls as raw JSON in content
        # instead of the standard tool_calls field. Detect and convert.
        if not tool_acc and tools and full_content:
            text = "".join(full_content).strip()
            parsed_list = _try_parse_ollama_tool_call(text)
            if parsed_list:
                for i, parsed in enumerate(parsed_list):
                    tool_acc[i] = {
                        "id": f"call_parsed_{i}",
                        "function": {
                            "name": parsed["name"],
                            "arguments": json.dumps(parsed["arguments"], ensure_ascii=False),
                        }
                    }

        if tool_acc:
            calls = [tool_acc[i] for i in sorted(tool_acc)]
            yield {"type": "tool_calls", "calls": calls}
        if usage:
            yield {"type": "usage", "usage": usage}
        yield {"type": "done", "finish_reason": finish_reason}
    except ProviderError as e:
        yield {"type": "error", "message": str(e)}
    except Exception as e:  # network / parse
        yield {"type": "error", "message": f"{type(e).__name__}: {e}"}


def _stream_anthropic(url, headers, payload, proxies=None):
    """Yield parsed JSON objects from the native Anthropic SSE stream.

    Anthropic sends lines like:
        event: content_block_delta
        data: {"type":"content_block_delta",...}
    We skip `event:` lines and parse `data:` lines.

    对传输层偶发错误做有限重试（详见 _stream_openai）。
    """
    last_exc = None
    for attempt in range(_STREAM_MAX_RETRIES):
        emitted = False
        try:
            resp = requests.post(url, headers=headers, json=payload, stream=True, timeout=TIMEOUT, proxies=proxies)
            if resp.status_code == 429:
                # 与 _stream_openai 同样处理：限流要告诉用户，别让界面干等
                retry_left = _STREAM_MAX_RETRIES - 1 - attempt
                if retry_left > 0:
                    wait_s = _429_RETRY_DELAY * (attempt + 1)
                    yield {"type": "notice", "text": _rate_limit_notice(
                        _extract_api_message(resp.text), attempt + 1, _STREAM_MAX_RETRIES, wait_s)}
                    time.sleep(wait_s)
                    continue
                raise ProviderError(_rate_limit_error(resp.text, url))
            if resp.status_code != 200:
                raise ProviderError(f"HTTP {resp.status_code}: {resp.text[:600]}")
            for raw in resp.iter_lines():
                if not raw:
                    continue
                line = raw.decode("utf-8", "replace")
                if line.startswith("event:"):
                    continue
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if not data:
                    continue
                try:
                    obj = json.loads(data)
                except Exception as e:
                    # 记录JSON解析错误，帮助调试
                    import logging
                    logging.debug(f"Anthropic SSE JSON解析失败: {e}, data片段: {data[:100]}")
                    continue
                emitted = True
                yield obj
            return
        except ProviderError:
            raise
        except _RETRYABLE as e:
            last_exc = e
            if emitted:
                raise
            if attempt < _STREAM_MAX_RETRIES - 1:
                time.sleep(0.5 * (attempt + 1))
                continue
    raise last_exc


def _to_anthropic_content(content):
    """Convert OpenAI-format content (str or list of parts) to Anthropic blocks."""
    if isinstance(content, str):
        return content
    blocks = []
    for p in content:
        t = p.get("type")
        if t == "text":
            txt = p.get("text", "")
            if txt:
                blocks.append({"type": "text", "text": txt})
        elif t == "image_url":
            url = (p.get("image_url") or {}).get("url", "")
            if url.startswith("data:"):
                header, b64 = url.split(",", 1)
                media = header[5:].split(";")[0] or "image/png"
                blocks.append({"type": "image", "source": {"type": "base64", "media_type": media, "data": b64}})
            else:
                blocks.append({"type": "image", "source": {"type": "url", "url": url}})
    return blocks


def _chat_anthropic_once(cfg, messages, tools=None, max_tokens=8192, temperature=0.7,
                         thinking_effort=None):
    """Stream chat from the native Anthropic Messages API (single attempt, no model fallback).

    Accepts the SAME OpenAI-format messages/tools as chat() and translates
    to Anthropic's wire format internally. Yields the same event dicts:
      {"type":"text","text":str}
      {"type":"thinking","text":str}            ← extended thinking 流式思考（可选）
      {"type":"tool_calls","calls":[...], "reasoning_signature": str?}
      {"type":"done"} / {"type":"error","message":str}
    """
    # ★ 同 chat()：cap 收敛必须吭声，不静默砍用户配置
    _eff_mt = cap_max_tokens(max_tokens, cfg.get("model"), cfg.get("provider"))
    if _eff_mt < max_tokens:
        yield {"type": "notice", "text":
               f"ℹ️ 输出上限：配置值 {max_tokens} 超过模型 {cfg.get('model') or '当前模型'}"
               f"的安全上限，已按 {_eff_mt} 执行（输出按实际生成计费，调大上限不会多花钱）。"}
    max_tokens = _eff_mt
    # ★ 思考预算（2026-09-29）：thinking_effort(low/medium/high) → budget_tokens。
    #   只对支持 extended thinking 的 Claude 代际注入；max_tokens 放不下就不启用。
    #   约束自洽：本路径从不传 temperature（thinking 要求恒为 1）、不传 tool_choice
    #   （thinking 只允许 auto），所以开 thinking 不会踩这两个 400 坑。
    _thinking_budget = None
    if thinking_effort and _supports_anthropic_thinking(cfg.get("model")):
        _thinking_budget = _anthropic_thinking_budget(thinking_effort, max_tokens)
    base = cfg["base_url"].rstrip("/")
    # base may be "https://api.anthropic.com" or ".../v1"
    url = base + "/v1/messages" if not base.endswith("/v1") else base + "/messages"
    headers = {
        "x-api-key": cfg["api_key"],
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
    }

    system_text = ""
    conv = []

    def _append(role, content):
        """追加一条消息；**相邻同角色必须合并**。

        ── 为什么非合并不可（2026-09-23 端到端长任务演练实测）──
        Anthropic Messages API 要求 `messages` 里 user / assistant **严格交替**，
        相邻两条同角色会被直接拒：
            "messages: roles must alternate between 'user' and 'assistant'"
        而 OpenAI 格式允许连续同角色，本项目恰恰会**稳定产出**这类序列：

          · 自动续写    ：finish_reason=length 后半截 assistant + 续写的 assistant
                          （长任务模式的核心功能，越努力越容易踩）
          · 用户插话    ：tool 结果转成 user(tool_result) 后，再追加一条插话 user
                          （插话本来就是追加到 messages 末尾的）
          · 纯文本多段回复：连续 assistant

        OpenAI-compatible 端点对这些完全无感，所以问题只在使用 Anthropic
        原生模型时暴露 —— 配置里就有 3 个 anthropic provider 的模型。
        """
        if isinstance(content, str):
            content = ([] if content is None else [{"type": "text", "text": content}])
        if conv and conv[-1]["role"] == role:
            prev = conv[-1]["content"]
            if isinstance(prev, str):          # 旧老消息形态，兜底归一化
                prev = [{"type": "text", "text": prev}]
                conv[-1]["content"] = prev
            prev.extend(content)
            return
        conv.append({"role": role, "content": content})

    for m in messages:
        role = m.get("role")
        if role == "system":
            system_text += m.get("content", "") + "\n"
            continue
        content = m.get("content")
        if role == "assistant":
            blocks = []
            # ★ extended thinking 的工具续轮契约：开启 thinking 时，带 tool_use 的
            #   assistant 消息必须以 thinking 块开头（含 signature），否则 API 400
            #   （"Expected thinking or redacted_thinking"）。reasoning_content /
            #   reasoning_signature 由 loop.py 落盘在消息上；只在该请求本身开启
            #   thinking 时回带 —— thinking 关闭时带 thinking 块同样会被拒。
            #   已知取舍：redacted_thinking（加密思考块）暂不支持回传，极罕见。
            _rc = m.get("reasoning_content")
            if _thinking_budget and _rc and (m.get("tool_calls") or []):
                _tb = {"type": "thinking", "thinking": str(_rc)}
                if m.get("reasoning_signature"):
                    _tb["signature"] = m["reasoning_signature"]
                blocks.append(_tb)
            if isinstance(content, str) and content:
                blocks.append({"type": "text", "text": content})
            for tc in (m.get("tool_calls") or []):
                fn = tc.get("function") or {}
                try:
                    inp = json.loads(fn.get("arguments") or "{}")
                except Exception:
                    inp = {}
                blocks.append({"type": "tool_use", "id": tc.get("id"), "name": fn.get("name"), "input": inp})
            _append("assistant", blocks)
        elif role == "tool":
            _append("user", [{
                "type": "tool_result",
                "tool_use_id": m.get("tool_call_id"),
                "content": content or "",
            }])
        else:  # user
            _append("user", _to_anthropic_content(content))

    payload = {
        "model": cfg["model"],
        "max_tokens": max_tokens,
        "messages": conv,
        "stream": True,
    }
    # ★ 思考预算旋钮（extended thinking）：预算包含在 max_tokens 里，
    #   所以"思考多 → 输出少"，这正是把思考 token 关进预算笼子的机制。
    if _thinking_budget:
        payload["thinking"] = {"type": "enabled", "budget_tokens": _thinking_budget}
    # ── Prompt caching：把稳定的前缀（system / tools / 已固化的历史）标记为
    #    可缓存，命中后输入 token 只收约 10%。agent 循环每轮重发整个上下文，
    #    这是单项收益最大的省钱手段。用 cfg["prompt_cache"]=False 可关闭
    #    （部分第三方中转端点不认 cache_control 字段）。
    if cfg.get("prompt_cache", True):
        if len(conv) >= 2:
            # 断点放在倒数第二条：它之前的内容本轮起不会再变，可整段命中缓存
            _mark_cache_block(conv[-2])
    if system_text.strip():
        if cfg.get("prompt_cache", True):
            payload["system"] = [
                {"type": "text", "text": system_text.strip(),
                 "cache_control": {"type": "ephemeral"}}
            ]
        else:
            payload["system"] = system_text.strip()
    if tools:
        tlist = [
            {
                "name": (t.get("function") or t).get("name"),
                "description": (t.get("function") or t).get("description", ""),
                "input_schema": (t.get("function") or t).get("parameters", {}),
            }
            for t in tools
        ]
        if tlist and cfg.get("prompt_cache", True):
            # 工具定义每轮都一样，打在最后一个工具上即可缓存整组
            tlist[-1]["cache_control"] = {"type": "ephemeral"}
        payload["tools"] = tlist

    tool_acc = {}  # block index -> {id, name, args}
    _think_acc = {}  # block index -> {text, signature}（extended thinking 流式累积）
    prompt_tokens = 0
    completion_tokens = 0
    # Anthropic 缓存分档：input_tokens 只含"未命中且未写缓存"的部分，
    # cache_read_input_tokens（0.1x 价）和 cache_creation_input_tokens（1.25x 价）
    # 是独立字段——旧代码把后两者直接丢了，token 计数和成本都少算/虚高。
    anthropic_cache_read = 0
    anthropic_cache_write = 0
    anthropic_stop_reason = None  # 从 message_delta 的 delta.stop_reason 取，用于映射 finish_reason
    # ★ Anthropic 拒中国大陆 IP，必须走代理（model.proxy 配置）。
    # 取 _normalize_proxies() 返回列表的**第一项非 None dict**（国内档可能为 None=直连）。
    # 暂不做多 proxy failover（_stream_openai 才做）；代理挂了就返 5xx 触发上层降级链。
    proxies_list = _normalize_proxies(cfg.get("proxy"))
    proxies = next((p for p in proxies_list if p), None)
    try:
        for obj in _stream_anthropic(url, headers, payload, proxies=proxies):
            otype = obj.get("type")
            if otype == "message_start":
                _u0 = obj.get("usage") or {}
                prompt_tokens = _u0.get("input_tokens", 0) or 0
                anthropic_cache_read = _u0.get("cache_read_input_tokens", 0) or 0
                anthropic_cache_write = _u0.get("cache_creation_input_tokens", 0) or 0
                continue
            if otype == "message_delta":
                completion_tokens = (obj.get("usage") or {}).get("output_tokens", 0) or 0
                _sr = (obj.get("delta") or {}).get("stop_reason")
                if _sr:
                    anthropic_stop_reason = _sr
                continue
            if otype == "content_block_delta":
                delta = obj.get("delta") or {}
                d = delta.get("type")
                if d == "text_delta":
                    text = delta.get("text", "")
                    if text:
                        yield {"type": "text", "text": text}
                elif d == "thinking_delta":
                    # 思考增量：边流边 yield（loop.py 的 reasoning_buf 会累积并落盘），
                    # 与 OpenAI 兼容路径的 reasoning_content 行为完全一致。
                    _t = _think_acc.setdefault(obj.get("index", 0), {"text": "", "signature": ""})
                    _chunk = delta.get("thinking", "")
                    _t["text"] += _chunk
                    if _chunk:
                        yield {"type": "thinking", "text": _chunk}
                elif d == "signature_delta":
                    # 思考块签名：工具续轮回传 thinking 块时必须带上（见消息构造器）
                    _t = _think_acc.setdefault(obj.get("index", 0), {"text": "", "signature": ""})
                    _t["signature"] += delta.get("signature", "")
                elif d == "input_json_delta":
                    idx = obj.get("index", 0)
                    entry = tool_acc.get(idx)
                    if entry is not None:
                        entry["args"] += delta.get("partial_json", "")
            elif otype == "content_block_start":
                idx = obj.get("index", 0)
                block = obj.get("content_block") or {}
                if block.get("type") == "tool_use":
                    tool_acc[idx] = {"id": block.get("id"), "name": block.get("name"), "args": ""}
                elif block.get("type") == "thinking":
                    _think_acc[idx] = {"text": "", "signature": ""}
            elif otype == "error":
                err = obj.get("error") or {}
                yield {"type": "error", "message": str(err.get("message") or err)}
                return
        if tool_acc:
            calls = [{"id": v["id"], "function": {"name": v["name"], "arguments": v["args"]}}
                     for v in tool_acc.values()]
            _ev_tc = {"type": "tool_calls", "calls": calls}
            # 思考块签名随 tool_calls 一起上交：loop.py 落盘到 assistant 消息的
            # reasoning_signature，下一轮工具续轮回传 thinking 块时要用。
            _sig = next((t.get("signature") for t in reversed(list(_think_acc.values()))
                         if t.get("signature")), None)
            if _sig:
                _ev_tc["reasoning_signature"] = _sig
            yield _ev_tc
        if prompt_tokens or completion_tokens or anthropic_cache_read or anthropic_cache_write:
            yield {"type": "usage", "usage": {
                # 总输入 = 未命中 + 写缓存 + 读缓存（旧代码漏了后两者，token 计数偏小）
                "prompt_tokens": prompt_tokens + anthropic_cache_read + anthropic_cache_write,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + anthropic_cache_read + anthropic_cache_write
                                + completion_tokens,
                # 读缓存按 cache_input 价（Claude 官方即 0.1x input）；写缓存按 input
                # 全价近似（官方 1.25x，略低估成本——远好于旧代码整段丢掉）。
                "prompt_cache_hit_tokens": int(anthropic_cache_read),
                "prompt_cache_write_tokens": int(anthropic_cache_write),
            }}
        # 把 Anthropic 的 stop_reason 映射成 OpenAI 风格 finish_reason。
        # 否则 loop.py 的截断检测（turn_finish_reason == "length"）永远拿不到值，
        # 模型回答撞上 max_tokens 被截断时，不会提示用户「发『继续』接着说」，
        # 表现为「任务答到一半就没了 / 被截断」。
        _fr = None
        if anthropic_stop_reason == "max_tokens":
            _fr = "length"
        elif anthropic_stop_reason == "tool_use":
            _fr = "tool_calls"
        elif anthropic_stop_reason in ("end_turn", "stop_sequence"):
            _fr = "stop"
        yield {"type": "done", "finish_reason": _fr}
    except ProviderError as e:
        yield {"type": "error", "message": str(e)}
    except Exception as e:
        yield {"type": "error", "message": f"{type(e).__name__}: {e}"}


# ── 主模型降级（model fallback）──────────────────────────────────
# 主模型 API 挂掉 / 限流 / key 欠费时，整轮对话会直接失败——用户只能干等。
# 这里做"模型级"降级：只有在【还没吐出任何内容】时才切换，一旦已经流式输出
# 过文本就绝不重试（否则会出现重复回答）。必须在 providers 层做，
# 这样 agent 循环完全无感。
# 候选列表由 server.py 按 config.models 里其它可用模型注入（_fallback_cfgs）。

def _chat_via(cfg, messages, tools, max_tokens, temperature, thinking_effort=None):
    """按候选配置的 provider 选择对应实现。"""
    if (cfg or {}).get("provider") == "anthropic":
        return _chat_anthropic_once(cfg, messages, tools, max_tokens, temperature,
                                    thinking_effort=thinking_effort)
    return _chat_once(cfg, messages, tools, max_tokens, temperature,
                     thinking_effort=thinking_effort)


def _pick_fallbacks(cfg):
    """取候选备选配置：必须自带 base_url 和 model。"""
    out = []
    for c in (cfg.get("_fallback_cfgs") or []):
        if isinstance(c, dict) and c.get("base_url") and c.get("model"):
            out.append(c)
    return out


def chat(cfg, messages, tools=None, max_tokens=8192, temperature=0.7,
          thinking_effort=None):
    """带模型降级的流式对话（OpenAI 兼容 / Anthropic 自动分派）。

    失败判定与切换规则：
      - 已经产出过 text/thinking/tool_calls → 直接报错，不切换（避免重复输出）；
      - 一个 token 都没产出就失败 → 静默切到下一个候选模型，并 emit 一条 notice；
      - 所有候选都失败 → 报出最后一个错误。
    """
    candidates = [cfg] + _pick_fallbacks(cfg)
    last_error = None
    for idx, c in enumerate(candidates):
        is_last = idx == len(candidates) - 1
        emitted_any = False
        got_done = False
        failed = False
        try:
            for ev in _chat_via(c, messages, tools, max_tokens, temperature,
                                thinking_effort=thinking_effort):
                t = ev.get("type")
                if t == "error":
                    last_error = ev.get("message") or "未知错误"
                    if emitted_any or is_last:
                        yield {"type": "error", "message": last_error}
                        return
                    failed = True
                    break
                if t in ("text", "thinking", "tool_calls", "usage"):
                    emitted_any = True
                if t == "done":
                    got_done = True
                yield ev
        except ProviderError as e:
            last_error = str(e)
            if emitted_any or is_last:
                yield {"type": "error", "message": last_error}
                return
            failed = True
        except Exception as e:
            last_error = f"{type(e).__name__}: {e}"
            if emitted_any or is_last:
                yield {"type": "error", "message": last_error}
                return
            failed = True

        if got_done:
            return
        if not failed and emitted_any:
            # 有输出但流意外结束（无 done）：按既有行为返回，不切换
            return
        if not failed and not emitted_any:
            # 空流：视为【本候选】失败。注意不能沿用 last_error——它是跨候选
            # 累积的，此时还留着上一个模型的报错，直接拿来用会让用户以为是
            # 主模型出问题，而实际是备用模型没输出，排查方向会被带偏。
            this_err = "模型未返回任何内容"
            if is_last:
                yield {"type": "error", "message": this_err}
                return
            last_error = this_err
            failed = True
        if failed:
            nxt = candidates[idx + 1]
            label = nxt.get("model") or nxt.get("base_url")
            tail = "，正在尝试备用模型" if not is_last else ""
            # 告知上层真实使用的模型，便于 trace / 计费按备选模型的价格计算
            yield {"type": "model_switched", "id": nxt.get("id"), "model": nxt.get("model")}
            yield {"type": "notice",
                   "text": f"⚠️ 主模型调用失败（{last_error}），已自动切换到备用模型 {label}{tail}"
                           f"（本次回答由备用模型生成）"}
            continue


def generate_image(cfg, prompt, size=None, n=1):
    """DashScope Wanx text-to-image. Returns list of image URLs (http)."""
    url = cfg["base_url"]
    headers = {
        "Authorization": f"Bearer {cfg['api_key']}",
        "Content-Type": "application/json",
        "X-DashScope-Async": "enable",
    }
    size = size or cfg.get("default_size", "1024*1024")
    payload = {
        "model": cfg["model"],
        "input": {"prompt": prompt},
        "parameters": {"size": size, "n": n},
    }
    r = requests.post(url, headers=headers, json=payload, timeout=TIMEOUT)
    if r.status_code != 200:
        raise ProviderError(f"Wanx HTTP {r.status_code}: {r.text[:600]}")
    task = r.json()
    task_id = (task.get("output") or {}).get("task_id")
    if not task_id:
        raise ProviderError("Wanx no task_id: " + json.dumps(task, ensure_ascii=False)[:300])

    poll_url = f"https://dashscope.aliyuncs.com/api/v1/tasks/{task_id}"
    poll_headers = {"Authorization": f"Bearer {cfg['api_key']}"}
    for _ in range(90):
        time.sleep(2)
        pr = requests.get(poll_url, headers=poll_headers, timeout=TIMEOUT)
        if pr.status_code != 200:
            raise ProviderError(f"Wanx poll HTTP {pr.status_code}")
        pj = pr.json()
        status = (pj.get("output") or {}).get("task_status")
        if status == "SUCCEEDED":
            results = (pj.get("output") or {}).get("results") or []
            urls = [x.get("url") for x in results if x.get("url")]
            if urls:
                return urls[:n]
            raise ProviderError("Wanx succeeded but returned no url")
        if status in ("FAILED", "UNKNOWN"):
            raise ProviderError("Wanx failed: " + json.dumps(pj.get("output") or {}, ensure_ascii=False)[:300])
    raise ProviderError("Wanx generation timed out")


def fetch_image_b64(url, timeout=30):
    """Download an image URL and return a data: URL string."""
    r = requests.get(url, timeout=timeout)
    r.raise_for_status()
    ctype = r.headers.get("Content-Type", "image/png").split(";")[0] or "image/png"
    b64 = base64.b64encode(r.content).decode()
    return f"data:{ctype};base64,{b64}"
