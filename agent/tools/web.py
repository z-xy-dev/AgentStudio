"""AgentStudio agent tools - web."""
import os
import re
import json
import subprocess
import glob as globlib
import time
import tempfile
import threading
import queue
import uuid
import sys
import difflib
from collections import OrderedDict

from .. import providers
from ..ignore import load_ignore
from .helpers import (
    _tool_log,
    _smart_decode,
    _strip_ansi,
    _extract_preview_url,
)
def _search_provider(cfg):
    """决定用哪个搜索后端。

    auto（默认）：配了 key 就走 Tavily（质量最好），否则走免 key 的 Bing RSS，
    保证开箱即用——参考 Cline / Roo Code / OpenClaw 等开源 agent 的做法
    （默认免 key，想提升质量再填 key）。
    """
    p = (cfg.get("provider") or "auto").strip().lower()
    if p in ("", "auto"):
        return "tavily" if (cfg.get("api_key") or "").strip() else "bing"
    return p

def _fmt_results(items):
    out = []
    for it in items:
        out.append("- %s\n  %s\n  %s" % (
            (it.get("title") or "").strip(),
            (it.get("url") or "").strip(),
            (it.get("content") or "").strip()[:400],
        ))
    return "\n".join(out) if out else "[WebSearch] 无结果"

def _parse_bing_rss(xml_text):
    """解析 Bing 的 RSS 输出（免 key 后端）。"""
    import re
    items = re.findall(r"<item>(.*?)</item>", xml_text, re.S)
    out = []
    for it in items:
        def g(tag):
            m = re.search(r"<%s>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</%s>" % (tag, tag), it, re.S)
            return (m.group(1) if m else "").strip()
        out.append({"title": g("title"), "url": g("link"), "content": g("description")})
    return out

def _parse_ddg_html(html):
    """解析 DuckDuckGo HTML 版结果（Bing 不可用时的兜底）。"""
    import re
    out = []
    for m in re.finditer(r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', html, re.S):
        url = m.group(1)
        title = re.sub(r"<[^>]+>", "", m.group(2)).strip()
        if url and title:
            out.append({"title": title, "url": url, "content": ""})
    if out:
        return out
    # 退化匹配：任意 http(s) 链接 + 标题
    for m in re.finditer(r'<a[^>]+href="(https?://[^"]+)"[^>]*>(.*?)</a>', html, re.S):
        title = re.sub(r"<[^>]+>", "", m.group(2)).strip()
        if title and len(title) > 8:
            out.append({"title": title, "url": m.group(1), "content": ""})
    return out

def _search_tavily(query, key, n=5, timeout=30):
    import requests
    r = requests.post("https://api.tavily.com/search",
                      json={"api_key": key, "query": query, "max_results": n},
                      timeout=timeout)
    if r.status_code != 200:
        raise RuntimeError("HTTP %s: %s" % (r.status_code, r.text[:200]))
    items = r.json().get("results", [])
    return [{"title": it.get("title", ""), "url": it.get("url", ""),
             "content": it.get("content", "")} for it in items]

def _search_brave(query, key, n=5, timeout=20):
    import requests
    r = requests.get("https://api.search.brave.com/res/v1/web/search",
                     params={"q": query, "count": n},
                     headers={"X-Subscription-Token": key, "Accept": "application/json"},
                     timeout=timeout)
    if r.status_code != 200:
        raise RuntimeError("HTTP %s: %s" % (r.status_code, r.text[:200]))
    items = (r.json().get("web") or {}).get("results") or []
    return [{"title": it.get("title", ""), "url": it.get("url", ""),
             "content": it.get("description", "")} for it in items]

def _search_bing(query, n=5, timeout=15):
    """免 key：Bing 搜索的 RSS 输出（国内可用，实测稳定）。"""
    import requests
    r = requests.get("https://www.bing.com/search",
                     params={"q": query, "format": "rss", "count": n},
                     headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
                     timeout=timeout)
    if r.status_code != 200:
        raise RuntimeError("HTTP %s" % r.status_code)
    items = _parse_bing_rss(r.text)
    return items[:n]

def _search_duckduckgo(query, n=5, timeout=15):
    """免 key 兜底：DuckDuckGo HTML 版。"""
    import requests
    r = requests.post("https://html.duckduckgo.com/html/",
                      data={"q": query},
                      headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
                      timeout=timeout)
    if r.status_code != 200:
        raise RuntimeError("HTTP %s" % r.status_code)
    return _parse_ddg_html(r.text)[:n]

def _websearch(query, config):
    cfg = config.get("search") or {}
    key = (cfg.get("api_key") or "").strip()
    provider = _search_provider(cfg)
    # 免 key 链：bing 失败自动退 duckduckgo；配了 key 的走商业 API
    chain = {"auto": ["tavily"] if key else ["bing", "duckduckgo"],
             "bing": ["bing", "duckduckgo"],
             "duckduckgo": ["duckduckgo", "bing"],
             "tavily": ["tavily"], "brave": ["brave"]}.get(provider, [provider])
    errs = []
    for p in chain:
        try:
            if p == "tavily":
                if not key:
                    errs.append("tavily: 未配置 api_key")
                    continue
                items = _search_tavily(query, key)
            elif p == "brave":
                if not key:
                    errs.append("brave: 未配置 api_key")
                    continue
                items = _search_brave(query, key)
            elif p == "bing":
                items = _search_bing(query)
            elif p == "duckduckgo":
                items = _search_duckduckgo(query)
            else:
                errs.append("%s: 未知 provider" % p)
                continue
            if items:
                return _fmt_results(items)
            errs.append("%s: 无结果" % p)
        except Exception as e:
            errs.append("%s: %s" % (p, e))
    return ("[WebSearch] 全部后端均失败 → " + " | ".join(errs) +
            "\n提示：免 key 默认走 Bing RSS；想要更好质量可在设置里填 Tavily/Brave 的 api_key。")

def _webfetch(url, max_chars=8000):
    """抓取网页正文。

    主路径：requests 直连 + 简易 HTML 去标签（快、无需 key、无外部依赖）。
    兜底：Jina Reader（https://r.jina.ai/<url>，免费 keyless，~20 RPM）——
    当直连被拦、抛异常、或只拿到近乎空白的「JS 壳」页面（SPA / 反爬常见）时启用。
    """
    if not url or not url.startswith(("http://", "https://")):
        return "[WebFetch] 错误：无效的 URL，请提供 http(s):// 开头的链接"

    # 1) 直连抓取
    direct = _webfetch_direct(url, max_chars)
    if _is_real_text(direct):
        return direct

    # 2) Jina Reader 兜底
    jina = _webfetch_jina(url, max_chars)
    if jina is not None:
        return jina

    # 两边都拿不到正文：退回直连的错误信息（若有）
    if direct is not None:
        return direct
    return "[WebFetch] 抓取失败：直连与 Jina Reader 兜底均未能取到正文（可能是反爬/付费墙/网络不通）"

def _is_real_text(result):
    """直连抓取结果是否算「拿到正文」：错误前缀或正文过短都算无效。"""
    if not result or result.startswith("[WebFetch] 错误") or result.startswith("[WebFetch] HTTP"):
        return False
    body = result.split("\n\n", 1)[-1] if "\n\n" in result else result
    return len(body.strip()) >= 200

def _webfetch_direct(url, max_chars=8000):
    """直连抓取 + HTML 去标签。出错或 HTTP 非 200 返回错误串，否则返回成功串。"""
    try:
        import requests
        headers = {
            "User-Agent": "Mozilla/5.0 (compatible; AgentStudio/1.0; bot)",
            "Accept": "text/html,text/plain,application/json;q=0.9,*/*;q=0.5",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }
        r = requests.get(url, headers=headers, timeout=20, allow_redirects=True)
        if r.status_code != 200:
            return f"[WebFetch] HTTP {r.status_code}: {r.reason}"

        content_type = r.headers.get("Content-Type", "")
        # If it's plain text or JSON, return directly
        if "text/plain" in content_type or "application/json" in content_type:
            text = r.text[:max_chars]
            return f"[WebFetch] URL: {url}\nContent-Type: {content_type}\n\n{text}"

        # Basic HTML to text extraction
        html = r.text
        # Remove script and style tags
        import re
        html = re.sub(r'<script[\s\S]*?</script>', '', html, flags=re.IGNORECASE)
        html = re.sub(r'<style[\s\S]*?</style>', '', html, flags=re.IGNORECASE)
        html = re.sub(r'<noscript[\s\S]*?</noscript>', '', html, flags=re.IGNORECASE)
        # Remove HTML comments
        html = re.sub(r'<!--[\s\S]*?-->', '', html)
        # Convert block elements to newlines
        html = re.sub(r'<(br|/p|/div|/h[1-6]|/li|/tr)[^>]*>', '\n', html, flags=re.IGNORECASE)
        # Remove all remaining tags
        text = re.sub(r'<[^>]+>', '', html)
        # Decode common HTML entities
        html_entities = {
            '&amp;': '&', '&lt;': '<', '&gt;': '>',
            '&quot;': '"', '&apos;': "'", '&nbsp;': ' ',
            '&#39;': "'", '&#x27;': "'",
        }
        for entity, char in html_entities.items():
            text = text.replace(entity, char)
        # Clean up whitespace
        lines = [line.strip() for line in text.split('\n')]
        lines = [line for line in lines if line]
        text = '\n'.join(lines)

        # Truncate
        if len(text) > max_chars:
            text = text[:max_chars] + f"\n\n... (内容过长，已截断至 {max_chars} 字符，完整内容请访问原网页)"

        return f"[WebFetch] 已抓取: {url}\n（约 {len(text)} 字符）\n\n{text}"
    except Exception as e:
        return f"[WebFetch] 抓取失败: {type(e).__name__}: {e}"

def _webfetch_jina(url, max_chars=8000):
    """Jina Reader 兜底：https://r.jina.ai/<url>，免费 keyless。取不到返回 None。"""
    try:
        import requests
        r = requests.get("https://r.jina.ai/" + url,
                         headers={"User-Agent": "Mozilla/5.0"}, timeout=25)
        if r.status_code != 200:
            return None
        text = r.text.strip()
        if len(text) < 200:
            return None
        if len(text) > max_chars:
            text = text[:max_chars] + f"\n\n... (内容过长，已截断至 {max_chars} 字符)"
        return f"[WebFetch] 已通过 Jina Reader 抓取: {url}\n（约 {len(text)} 字符）\n\n{text}"
    except Exception:
        return None

def _image_gen(prompt, size, config, emit):
    img_cfg = config.get("image") or {}
    if not img_cfg.get("api_key"):
        return "[ImageGen] 未配置生图 key（需要 DashScope / 通义万相 key）", []
    try:
        urls = providers.generate_image(img_cfg, prompt, size=size, n=1)
    except Exception as e:
        return f"[ImageGen] 生成失败: {e}", []
    images = []
    for u in urls:
        try:
            data = providers.fetch_image_b64(u)
        except Exception:
            data = u
        images.append({"url": u, "data": data})
        if emit:
            emit({"type": "image", "url": u, "data": data, "prompt": prompt})
    return json.dumps({"generated": True, "images": images}, ensure_ascii=False), images
