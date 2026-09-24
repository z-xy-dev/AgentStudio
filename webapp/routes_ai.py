"""提示词优化 / 补全 / 翻译—— 自 server.py 机械拆出（2026-09-23 blueprint 化，行为零变化）。

共享状态与核心 helper 在 webapp.state；全局 config 经 S.config 访问，
保持"重新赋值全局可见"的语义（5 处 global config 重赋值点均照此迁移）。
"""
import copy
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import uuid

from flask import Blueprint, Response, jsonify, request, send_from_directory

import agent.billing as billing
import agent.harness as harness
import agent.loop as agent_loop
import agent.observability as observability
import agent.providers as providers
import agent.runstate as runstate
import agent.session_state as session_state
import agent.substate as substate
import agent.usage_store as usage_store

from . import state as S
from .state import (
    ABORT, ACTIVE_TURNS, BG_TURNS, BASE_DIR, INJECT, MAX_INJECT_CHARS, NOTIFY_LOCK, NOTIFY_QUEUES,
    PENDING, PLAN_APPROVAL, READONLY_TOOLS, _CONV_ID_RE, _LOCK, _MAIN_CFG_KEYS, _MASK_PREFIX,
    _as_bool, _build_fallback_cfgs, _log, _mask_config, _norm_dir_key,
    _register_turn, _resolve_active_main, _resolve_in_project,
    _safe_project_dir, _safe_seg, _trash, _unmask_config, _unregister_turn,
    conv_path, list_conversations, load_config, load_conversation,
    new_conversation, notify_all, save_config, save_conversation,
)

bp = Blueprint("ai", __name__)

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

@bp.route("/api/optimize-prompt", methods=["POST"])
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
    tc = S.config.get("tab_complete") or {}
    base = S.config.get("helper") or S.config.get("main") or {}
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
    mode = str((S.config.get("tab_complete") or {}).get("fim", "auto")).lower()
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

@bp.route("/api/complete", methods=["POST"])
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
    if not bool((S.config.get("tab_complete") or {}).get("enabled", True)):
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

@bp.route("/api/translate", methods=["POST"])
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
            for m in S.config.get("models", []):
                if m.get("id") == model_id and m.get("enabled", True):
                    model_cfg = m
                    break
        if not model_cfg:
            model_cfg = S.config.get("main") or {}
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
