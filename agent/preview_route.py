# -*- coding: utf-8 -*-
"""预览面板的通道选择：一律走 iframe 直出（本地优先、外站次之）；内置浏览器已移除，
嵌不进去时前端提示用户用「在浏览器打开」按钮。

为什么要这个模块（2026-09-16 主人要求）
---------------------------------------
之所以需要预检，是因为 iframe 不是万能的：2026 年实测约 52% 的外站会用
`X-Frame-Options` / `Content-Security-Policy: frame-ancestors` 拒绝被嵌入
（来源：iframe 嵌入实测统计，n=184 域名，96 个全站拒绝）。
而能用 iframe 时体验最好：60fps、文字清晰、还能滚、能填表——所以本地地址一律直出。

但 iframe 不是万能的：2026 年实测约 52% 的外站会用
`X-Frame-Options` / `Content-Security-Policy: frame-ancestors` 拒绝被嵌入
（来源：iframe 嵌入实测统计，n=184 域名，96 个全站拒绝）。
所以规则是：

    本地地址            → 一律 iframe（最快，且不用发外网请求去探测）
    外站 + 允许被嵌入   → iframe（照样是原生渲染）
    外站 + 拒绝被嵌入   → 仍走 iframe（站点可能不显示，前端提示用「在浏览器打开」）

判定要点（按规范，别写错）
--------------------------
* **CSP 优先**：响应同时带 `Content-Security-Policy: frame-ancestors` 和
  `X-Frame-Options` 时，现代浏览器**只看 CSP、忽略 XFO**（OWASP / CSP 规范）。
* **只看响应头**：`frame-ancestors` 写在 `<meta>` 里是无效的，别去解析 HTML。
* `Content-Security-Policy-Report-Only` 不生效，必须忽略。
* `X-Frame-Options: ALLOW-FROM` 已被 Chrome/Firefox 废弃并忽略 → 等价于没设
  （fail open，实际能嵌进去）。
* `SAMEORIGIN` / `'self'` 对我们而言是拒绝——除非目标就是 AgentStudio 自己。

本模块**纯函数、无网络、无副作用**，方便单测（tests/_test_preview_route.py）。
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit


# 一眼就能看出是"本机"的主机名
_LOCAL_NAMES = {
    "localhost",
    "0.0.0.0",
    "::1",
    "host.docker.internal",
}

# 一眼就能看出是"本机"的域名后缀
_LOCAL_SUFFIXES = (".localhost", ".local", ".internal")


def host_of(url: str) -> str:
    """取主机名（小写、去端口、去 IPv6 方括号）。解析不出来返回空串。"""
    s = (url or "").strip()
    if not s:
        return ""
    if "://" not in s:
        s = "http://" + s
    try:
        p = urlsplit(s)
    except Exception:
        return ""
    host = (p.hostname or "").lower()
    if host:
        return host
    # 边缘情况：裸 IPv6（http://::1）urlsplit 取不出 hostname，退回 netloc 手工处理
    nl = (p.netloc or "").rsplit("@", 1)[-1]
    if nl.startswith("[") and "]" in nl:
        return nl[1:nl.index("]")].lower()
    if nl.count(":") > 1:
        return nl.lower()  # 裸 IPv6，保留冒号
    return nl.split(":")[0].lower()


def port_of(url: str, default: int = 80) -> int:
    """取端口；没写就用协议默认值（https→443，其它→80）。"""
    s = (url or "").strip()
    if not s:
        return default
    if "://" not in s:
        s = "http://" + s
    try:
        p = urlsplit(s)
    except Exception:
        return default
    if p.port:
        return int(p.port)
    return 443 if (p.scheme or "").lower() == "https" else 80


def is_local_url(url: str) -> bool:
    """是否"本机/内网"地址。本地一律走 iframe 快通道。"""
    h = host_of(url)
    if not h:
        return False
    if h in _LOCAL_NAMES:
        return True
    for suf in _LOCAL_SUFFIXES:
        if h.endswith(suf):
            return True
    if h.startswith("127."):
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    return bool(ip.is_private or ip.is_loopback or ip.is_link_local)


def origin_of(url: str) -> str:
    """取 origin（scheme://host:port），端口按协议默认值补齐。"""
    s = (url or "").strip()
    if not s:
        return ""
    if "://" not in s:
        s = "http://" + s
    try:
        p = urlsplit(s)
    except Exception:
        return ""
    scheme = (p.scheme or "http").lower()
    host = (p.hostname or "").lower()
    if not host:
        return ""
    default = 443 if scheme == "https" else 80
    port = p.port or default
    return "%s://%s:%d" % (scheme, host, port)


def _split_csp(csp_value: str):
    """把 CSP 头拆成 [(指令, [参数...]), ...]。

    多个 CSP 头会被 requests 用 ", " 拼起来，所以先按 ',' 再按 ';' 拆。
    """
    out = []
    if not csp_value:
        return out
    for policy in csp_value.split(","):
        for part in policy.split(";"):
            part = part.strip()
            if not part:
                continue
            bits = part.split()
            out.append((bits[0].lower(), bits[1:]))
    return out


def _hget(headers, key: str) -> str:
    """按小写键取响应头。headers 可能是普通 dict（键名大小写不定）或
    requests 的 CaseInsensitiveDict，所以两边都试一遍。"""
    if not headers:
        return ""
    key = key.lower()
    try:
        v = headers.get(key)
        if v:
            return v
    except Exception:
        pass
    try:
        for k, v in headers.items():
            if str(k).lower() == key:
                return v or ""
    except Exception:
        pass
    return ""


def csp_frame_ancestors(headers) -> list:
    """取 CSP 的 frame-ancestors 参数列表；没有该指令返回 None（不是空列表）。

    只看 `Content-Security-Policy`，**Report-Only 不生效**。
    """
    val = _hget(headers, "content-security-policy")
    if not val:
        return None
    for name, args in _split_csp(val):
        if name == "frame-ancestors":
            return args
    return None


def _source_matches(src: str, our_origin: str, target_origin: str) -> bool:
    """CSP source 表达式是否匹配我们的 origin。"""
    src = (src or "").strip()
    if not src:
        return False
    low = src.lower()
    if low == "'none'":
        return False
    if src == "*":
        return True
    if low == "'self'":
        # 'self' = 目标站自己的 origin；只有我们把目标站本身嵌进来才算允许
        return bool(target_origin) and our_origin == target_origin
    if not our_origin:
        return False

    our_scheme, our_rest = our_origin.split("://", 1)
    our_host = our_rest.split(":")[0]
    our_port = our_rest.split(":")[1]

    # 只有协议、没有主机，如 https:
    if low.endswith(":") and "://" not in src:
        return our_scheme + ":" == low

    scheme = None
    rest = src
    if "://" in src:
        scheme, rest = src.split("://", 1)
        scheme = scheme.lower()

    hostport = rest.split("/")[0]
    hp_bits = hostport.split(":")
    hp_host = hp_bits[0].lower()
    if len(hp_bits) > 1 and hp_bits[1]:
        hp_port = hp_bits[1]
    else:
        hp_port = "443" if (scheme or our_scheme) == "https" else "80"

    if scheme and scheme != our_scheme:
        return False
    if hp_host.startswith("*."):
        base = hp_host[2:]
        if not (our_host == base or our_host.endswith("." + base)):
            return False
    elif hp_host != our_host:
        return False
    return hp_port == our_port


def embeddable(headers, our_origin: str = "http://127.0.0.1:8999",
               target_origin: str = ""):
    """判断目标站能否被我们的页面嵌进 iframe。

    返回 (bool, reason)。headers 为类 dict（键名小写）。
    """
    headers = headers or {}

    # 1) CSP frame-ancestors 优先；存在时 X-Frame-Options 被浏览器忽略
    fa = csp_frame_ancestors(headers)
    if fa is not None:
        for src in fa:
            if _source_matches(src, our_origin, target_origin):
                return True, "csp-frame-ancestors-allow"
        return False, "csp-frame-ancestors-deny"

    # 2) 老式 X-Frame-Options
    xfo = _hget(headers, "x-frame-options").strip()
    if xfo:
        v = xfo.lower()
        if v == "deny":
            return False, "xfo-deny"
        if v in ("sameorigin", "same-origin"):
            # 同源才允许（嵌我们自己时不算拦）
            return (bool(target_origin) and our_origin == target_origin), "xfo-sameorigin"
        if v.startswith("allow-from"):
            # ALLOW-FROM 已被现代浏览器废弃并忽略 → 实际能嵌
            return True, "xfo-allow-from-ignored"
        return False, "xfo-other"

    return True, "no-framing-policy"


def decide_preview_mode(url: str, headers=None,
                        our_origin: str = "http://127.0.0.1:8999",
                        reachable: bool = True):
    """综合决策：返回 (mode, reason)，mode ∈ {'iframe', 'browser'}。
    （注：内置浏览器已移除，browser 仅表示"站点拒绝被 iframe 嵌入"，前端会提示用「在浏览器打开」按钮）

    - 本地地址：直接 iframe，连外网请求都不用发。
    - 外站：交给 embeddable() 看响应头；reachable=False（预检请求本身失败）
      一律走 iframe——即使嵌入被拒，站点通常也会显示自身错误页，或用户用「在浏览器打开」按钮。
    """
    if is_local_url(url):
        return "iframe", "local"
    if not reachable:
        return "browser", "unreachable"
    if not headers:
        return "browser", "no-headers"
    ok, reason = embeddable(headers, our_origin, origin_of(url))
    return ("iframe" if ok else "browser"), reason


# 外站拒绝被 iframe 嵌入时给用户的解释（前端提示用「在浏览器打开」按钮）
FALLBACK_TEXT = {
    "unreachable": "预检不到这个地址，请用预览里的「在浏览器打开」按钮",
    "no-headers": "拿不到响应头，请用预览里的「在浏览器打开」按钮",
    "xfo-deny": "该站点禁止被嵌入（X-Frame-Options: DENY），请用「在浏览器打开」按钮",
    "xfo-sameorigin": "该站点只允许同源嵌入，请用「在浏览器打开」按钮",
    "xfo-other": "该站点设置了嵌入限制，请用「在浏览器打开」按钮",
    "csp-frame-ancestors-deny": "该站点的 CSP frame-ancestors 不允许嵌入，请用「在浏览器打开」按钮",
    "probe-error": "预检失败，请用预览里的「在浏览器打开」按钮",
}
